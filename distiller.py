"""Page Distiller: turns a live webpage into a compact, numbered snapshot for Gemini."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class DistilledElement:
    """Normalized representation of a visible interactive element on the page."""

    id: int
    tag: str
    role: str
    input_type: str
    label: str
    value: str = ""
    checked: Optional[bool] = None
    expanded: Optional[bool] = None
    options: list[str] = field(default_factory=list)
    disabled: bool = False
    in_dialog: bool = False
    in_iframe: bool = False
    in_toast: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tag": self.tag,
            "role": self.role,
            "input_type": self.input_type,
            "label": self.label,
            "value": self.value,
            "checked": self.checked,
            "expanded": self.expanded,
            "options": list(self.options),
            "disabled": self.disabled,
            "in_dialog": self.in_dialog,
            "in_iframe": self.in_iframe,
            "in_toast": self.in_toast,
        }

    def format_line(self) -> str:
        kind = self.input_type if (self.tag == "input" and self.input_type) else (self.role or self.tag)
        label_part = f' "{self.label}"' if self.label else ""
        details: list[str] = []
        if self.checked is True:
            details.append("checked")
        elif self.checked is False:
            details.append("unchecked")
        if self.expanded is True:
            details.append("expanded")
        elif self.expanded is False:
            details.append("collapsed")
        if self.value:
            details.append(f"value={self.value!r}")
        if self.options:
            preview = ", ".join(self.options[:6])
            suffix = ", ..." if len(self.options) > 6 else ""
            details.append(f"options=[{preview}{suffix}]")
        if self.disabled:
            details.append("disabled")
        detail_str = f" ({', '.join(details)})" if details else ""
        prefixes: list[str] = []
        if self.in_dialog:
            prefixes.append("[dialog]")
        if self.in_toast:
            prefixes.append("[toast]")
        if self.in_iframe:
            prefixes.append("[iframe]")
        prefix = (" ".join(prefixes) + " ") if prefixes else ""
        return f"[{self.id}] {prefix}{kind}{label_part}{detail_str}"


@dataclass
class PageSnapshot:
    """Distilled state of the active browser tab."""

    url: str
    title: str
    visible_text: str
    elements: list[DistilledElement]
    elements_by_id: dict[int, DistilledElement]
    page_hash: str
    flags: dict[str, bool]
    formatted_text: str
    dialog_text: str = ""
    toast_text: str = ""


DISTILL_JS = r"""
(opts) => {
  const startId = (opts && Number(opts.startId)) || 1;
  const deep = (opts && typeof opts.deep === 'boolean') ? opts.deep : true;
  const maxElements = (opts && Number(opts.maxElements)) || (deep ? 180 : 120);
  const maxTextChars = (opts && Number(opts.maxTextChars)) || (deep ? 8000 : 4000);

  // Collect all roots (document + open Shadow DOM roots)
  const getAllRoots = () => {
    const roots = [document];
    const queue = [document.documentElement];
    while (queue.length > 0) {
      const node = queue.shift();
      if (!node) continue;
      if (node.shadowRoot) {
        roots.push(node.shadowRoot);
        queue.push(node.shadowRoot);
      }
      const children = node.children || [];
      for (let i = 0; i < children.length; i++) {
        queue.push(children[i]);
      }
    }
    return roots;
  };

  const allRoots = getAllRoots();

  // 1. Clear stale data-agent-id markers across document and open shadow roots
  for (const r of allRoots) {
    r.querySelectorAll('[data-agent-id]').forEach(el => {
      el.removeAttribute('data-agent-id');
    });
  }

  const queryAllDeep = (sel) => {
    const out = [];
    for (const r of allRoots) {
      r.querySelectorAll(sel).forEach(el => out.push(el));
    }
    return out;
  };

  const isVisible = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (el.getAttribute('aria-hidden') === 'true') return false;
    if (el.tagName === 'INPUT' && (el.type || '').toLowerCase() === 'hidden') return false;
    const style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) {
      return false;
    }
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    return true;
  };

  const inViewport = (el) => {
    const rect = el.getBoundingClientRect();
    return (
      rect.bottom >= 0 &&
      rect.right >= 0 &&
      rect.top <= (window.innerHeight || document.documentElement.clientHeight) &&
      rect.left <= (window.innerWidth || document.documentElement.clientWidth)
    );
  };

  const cleanText = (txt, maxLen = 80) => {
    if (!txt) return '';
    const collapsed = String(txt).replace(/\s+/g, ' ').trim();
    if (collapsed.length <= maxLen) return collapsed;
    return collapsed.slice(0, maxLen - 3) + '...';
  };

  const findAssociatedLabel = (el) => {
    if (!el) return null;
    if (el.id) {
      const escapedId = (window.CSS && CSS.escape) ? CSS.escape(el.id) : el.id.replace(/"/g, '\\"');
      const rootNode = el.getRootNode ? el.getRootNode() : document;
      const assoc = (rootNode.querySelector ? rootNode.querySelector(`label[for="${escapedId}"]`) : null)
        || document.querySelector(`label[for="${escapedId}"]`);
      if (assoc) return assoc;
    }
    return el.closest ? el.closest('label') : null;
  };

  const getLabel = (el, fallbackEl = null) => {
    const sources = fallbackEl && fallbackEl !== el ? [el, fallbackEl] : [el];
    for (const src of sources) {
      const aria = src.getAttribute('aria-label');
      if (aria && aria.trim()) return cleanText(aria);

      const labelledBy = src.getAttribute('aria-labelledby');
      if (labelledBy) {
        const parts = labelledBy.split(/\s+/).map(id => {
          const ref = document.getElementById(id);
          return ref ? ref.innerText : '';
        }).filter(Boolean);
        if (parts.length) return cleanText(parts.join(' '));
      }
    }

    const assoc = findAssociatedLabel(fallbackEl || el) || findAssociatedLabel(el);
    if (assoc && assoc.innerText && assoc.innerText.trim()) {
      return cleanText(assoc.innerText);
    }

    for (const src of sources) {
      const placeholder = src.getAttribute('placeholder') || src.getAttribute('aria-placeholder');
      if (placeholder && placeholder.trim()) return cleanText(placeholder);

      const inner = src.innerText || src.textContent || '';
      if (inner && inner.trim() && src.tagName !== 'SELECT') return cleanText(inner);

      const title = src.getAttribute('title');
      if (title && title.trim()) return cleanText(title);

      const alt = src.getAttribute('alt');
      if (alt && alt.trim()) return cleanText(alt);

      const dataVal = src.getAttribute('data-value') || src.getAttribute('data-label');
      if (dataVal && dataVal.trim()) return cleanText(dataVal);

      const name = src.getAttribute('name');
      if (name && name.trim()) return cleanText(name);

      const val = (src.tagName === 'INPUT' && ['submit', 'button', 'reset'].includes((src.type || '').toLowerCase()))
        ? src.value
        : '';
      if (val && val.trim()) return cleanText(val);
    }
    return '';
  };

  // 2. Scan semantic, ARIA, and custom interactive elements
  const selector = [
    'a[href]',
    'button',
    'input',
    'textarea',
    'select',
    'summary',
    '[role="button"]',
    '[role="link"]',
    '[role="radio"]',
    '[role="checkbox"]',
    '[role="switch"]',
    '[role="textbox"]',
    '[role="searchbox"]',
    '[role="combobox"]',
    '[role="listbox"]',
    '[role="option"]',
    '[role="menuitem"]',
    '[role="menuitemcheckbox"]',
    '[role="menuitemradio"]',
    '[role="tab"]',
    '[role="slider"]',
    '[role="spinbutton"]',
    '[role="treeitem"]',
    '[role="row"]',
    '[role="gridcell"]',
    '[role="document"]',
    '[aria-multiline="true"]',
    '[contenteditable="true"]',
    '[contenteditable="plaintext-only"]',
    '[contenteditable=""]',
    '.EditingSurface',
    '#WACViewPanel_EditingElement',
    '[onclick]',
    '[ng-click]',
    '[data-action]',
    '[aria-expanded]',
    '[aria-pressed]',
    '[aria-checked]',
    '[aria-selected]',
    '[tabindex]:not([tabindex="-1"])'
  ].join(', ');

  const nonInteractiveContainers = new Set(['BODY', 'HTML', 'MAIN', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER', 'NAV', 'ASIDE', 'FORM', 'UL', 'OL', 'TABLE', 'TBODY']);

  const rawCandidates = queryAllDeep(selector);
  const seen = new Set();
  const claimedNodes = new Set();
  // Each item is { targetEl: Element (receives data-agent-id), stateEl: Element (holds input/aria state), customRole: string }
  const candidateEntries = [];

  for (const el of rawCandidates) {
    if (seen.has(el)) continue;

    const tag = el.tagName.toLowerCase();
    const inputType = tag === 'input' ? (el.type || 'text').toLowerCase() : '';

    // Skip generic container elements that only matched [tabindex="0"] without an interactive role
    if (
      nonInteractiveContainers.has(el.tagName) &&
      !el.getAttribute('role') &&
      !el.getAttribute('onclick') &&
      !el.isContentEditable
    ) {
      continue;
    }

    // For role="row" (e.g. Messenger contact list / chat rows), keep interactive or labeled rows
    // and skip plain static table rows that only wrap other controls.
    if ((el.getAttribute('role') || '').toLowerCase() === 'row') {
      const rowStyle = window.getComputedStyle(el);
      const isRowInteractive = Boolean(
        el.getAttribute('aria-label') ||
        el.getAttribute('onclick') ||
        (el.hasAttribute('tabindex') && el.getAttribute('tabindex') !== '-1') ||
        (rowStyle && rowStyle.cursor === 'pointer') ||
        (el.closest && el.closest('[role="grid"], [role="listbox"]'))
      );
      if (!isRowInteractive) {
        continue;
      }
    }

    // Handle visually hidden radio/checkbox/file inputs paired with a visible <label> (Bootstrap btn-check, Tailwind sr-only, custom cards/switches)
    if (tag === 'input' && ['radio', 'checkbox', 'file'].includes(inputType) && !isVisible(el)) {
      const assocLabel = findAssociatedLabel(el);
      if (assocLabel && isVisible(assocLabel) && !seen.has(assocLabel)) {
        seen.add(el);
        seen.add(assocLabel);
        claimedNodes.add(assocLabel);
        candidateEntries.push({ targetEl: assocLabel, stateEl: el, customRole: '' });
      }
      continue;
    }

    if (!isVisible(el)) continue;
    seen.add(el);
    claimedNodes.add(el);
    if (tag === 'input' && ['radio', 'checkbox'].includes(inputType)) {
      const assocLabel = findAssociatedLabel(el);
      if (assocLabel) claimedNodes.add(assocLabel);
    }
    candidateEntries.push({ targetEl: el, stateEl: el, customRole: '' });
  }

  // 2b. Detect custom non-ARIA clickable widgets (cursor: pointer cards, Likert tiles, stars, custom dropdown items)
  const pointerTags = 'div, span, li, td, label';
  const pointerCandidates = queryAllDeep(pointerTags);
  for (const el of pointerCandidates) {
    if (seen.has(el) || claimedNodes.has(el)) continue;
    if (!isVisible(el)) continue;
    if (!deep && !inViewport(el)) continue;
    const style = window.getComputedStyle(el);
    if (!style || style.cursor !== 'pointer') continue;

    const rect = el.getBoundingClientRect();
    if (rect.width < 12 || rect.height < 12 || rect.width > 600 || rect.height > 140) continue;

    // Skip if inside an already-captured interactive control, or if it wraps already-captured controls
    let ancestorCaptured = false;
    let parent = el.parentElement;
    while (parent) {
      if (claimedNodes.has(parent)) {
        ancestorCaptured = true;
        break;
      }
      parent = parent.parentElement;
    }
    if (ancestorCaptured) continue;

    let wrapsCaptured = false;
    for (const captured of claimedNodes) {
      if (el.contains && el.contains(captured)) {
        wrapsCaptured = true;
        break;
      }
    }
    if (wrapsCaptured) continue;

    const rawTxt = (el.getAttribute('aria-label') || el.getAttribute('title') || el.innerText || '').trim();
    if (!rawTxt || rawTxt.length > 120) continue;

    seen.add(el);
    claimedNodes.add(el);
    candidateEntries.push({ targetEl: el, stateEl: el, customRole: 'button' });
  }

  const dialogSelector = '[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open]';
  const toastSelector = '[role="alert"], [role="status"], [aria-live="assertive"], [aria-live="polite"], [class*="toast" i], [class*="snackbar" i], [data-sonner-toast]';
  const popupSelector = '[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open], [role="listbox"], [role="menu"]';
  const isInOpenPopup = (el) => Boolean(el.closest && el.closest(popupSelector));
  const isInToast = (el) => Boolean(el.closest && el.closest(toastSelector));
  const isEditableControl = (el) => {
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    return (
      tag === 'input' ||
      tag === 'textarea' ||
      tag === 'select' ||
      role === 'textbox' ||
      role === 'searchbox' ||
      role === 'combobox' ||
      role === 'slider' ||
      role === 'spinbutton' ||
      role === 'document' ||
      el.getAttribute('aria-multiline') === 'true' ||
      el.classList.contains('EditingSurface') ||
      el.id === 'WACViewPanel_EditingElement' ||
      Boolean(el.isContentEditable)
    );
  };

  // Prioritize: (1) open dialogs/dropdown popups or focused element, (2) in-viewport inputs/editors,
  // (3) remaining in-viewport controls, (4) off-viewport controls — capped at 120.
  const bucket1 = [];
  const bucket2 = [];
  const bucket3 = [];
  const bucket4 = [];
  for (const entry of candidateEntries) {
    const tEl = entry.targetEl;
    const sEl = entry.stateEl;
    if (isInOpenPopup(tEl) || isInToast(tEl) || tEl === document.activeElement || sEl === document.activeElement) {
      bucket1.push(entry);
    } else if (inViewport(tEl) && isEditableControl(sEl)) {
      bucket2.push(entry);
    } else if (inViewport(tEl)) {
      bucket3.push(entry);
    } else {
      bucket4.push(entry);
    }
  }
  const selected = bucket1.concat(bucket2, bucket3, bucket4).slice(0, maxElements);

  let hasPasswordField = false;
  const elements = [];

  selected.forEach((entry, idx) => {
    const id = startId + idx;
    const targetEl = entry.targetEl;
    const stateEl = entry.stateEl;
    targetEl.setAttribute('data-agent-id', String(id));

    const tag = stateEl.tagName.toLowerCase();
    let role = (stateEl.getAttribute('role') || entry.customRole || '').toLowerCase();
    if (
      !role &&
      (
        stateEl.isContentEditable ||
        stateEl.id === 'WACViewPanel_EditingElement' ||
        stateEl.classList.contains('EditingSurface')
      )
    ) {
      role = 'textbox';
    }
    const inputType = tag === 'input' ? ((stateEl.type || 'text').toLowerCase()) : '';
    const isPassword = tag === 'input' && inputType === 'password';
    if (isPassword) hasPasswordField = true;

    let checked = null;
    if (
      (tag === 'input' && (inputType === 'checkbox' || inputType === 'radio')) ||
      ['checkbox', 'radio', 'switch', 'menuitemcheckbox', 'menuitemradio'].includes(role)
    ) {
      if (typeof stateEl.checked === 'boolean' && tag === 'input') {
        checked = stateEl.checked;
      } else {
        const ariaChecked = stateEl.getAttribute('aria-checked') || targetEl.getAttribute('aria-checked');
        if (ariaChecked === 'true') checked = true;
        else if (ariaChecked === 'false') checked = false;
      }
    } else if (role === 'option' || stateEl.hasAttribute('aria-selected')) {
      const ariaSel = stateEl.getAttribute('aria-selected');
      if (ariaSel === 'true') checked = true;
      else if (ariaSel === 'false') checked = false;
    } else if (stateEl.hasAttribute('aria-pressed')) {
      const ariaPressed = stateEl.getAttribute('aria-pressed');
      if (ariaPressed === 'true') checked = true;
      else if (ariaPressed === 'false') checked = false;
    }

    let expanded = null;
    const ariaExp = stateEl.getAttribute('aria-expanded') || targetEl.getAttribute('aria-expanded');
    if (ariaExp === 'true') expanded = true;
    else if (ariaExp === 'false') expanded = false;
    else if (tag === 'summary' && stateEl.parentElement && stateEl.parentElement.tagName === 'DETAILS') {
      expanded = Boolean(stateEl.parentElement.open);
    }

    let value = '';
    if (isPassword) {
      value = stateEl.value ? '[REDACTED]' : '';
    } else if (tag === 'input' && !['checkbox', 'radio', 'button', 'submit', 'reset'].includes(inputType)) {
      value = cleanText(stateEl.value || '', 60);
    } else if (tag === 'textarea') {
      value = cleanText(stateEl.value || '', 60);
    } else if (tag === 'select') {
      const opt = stateEl.options && stateEl.selectedIndex >= 0 ? stateEl.options[stateEl.selectedIndex] : null;
      value = opt ? cleanText(opt.text || opt.value || '', 40) : '';
    } else if (role === 'slider' || role === 'spinbutton') {
      value = cleanText(stateEl.getAttribute('aria-valuetext') || stateEl.getAttribute('aria-valuenow') || '', 40);
    } else if (role === 'combobox') {
      value = cleanText(stateEl.value || stateEl.innerText || '', 50);
    } else if (
      stateEl.isContentEditable ||
      role === 'document' ||
      stateEl.getAttribute('aria-multiline') === 'true' ||
      stateEl.id === 'WACViewPanel_EditingElement' ||
      stateEl.classList.contains('EditingSurface')
    ) {
      value = cleanText(stateEl.innerText || '', 60);
    }

    let options = [];
    if (tag === 'select' && stateEl.options) {
      options = Array.from(stateEl.options).slice(0, 12).map(o => cleanText(o.text || o.value || '', 40)).filter(Boolean);
    }

    const disabled = Boolean(
      stateEl.disabled ||
      stateEl.getAttribute('aria-disabled') === 'true' ||
      targetEl.getAttribute('aria-disabled') === 'true'
    );
    let label = getLabel(targetEl, stateEl);
    if (
      !label &&
      (
        stateEl.id === 'WACViewPanel_EditingElement' ||
        stateEl.classList.contains('EditingSurface') ||
        role === 'document'
      )
    ) {
      label = 'Document Editor';
    }
    const inDialog = isInOpenPopup(targetEl);
    const inToast = !inDialog && isInToast(targetEl);

    elements.push({
      id,
      tag,
      role,
      input_type: inputType,
      label,
      value,
      checked,
      expanded,
      options,
      disabled,
      in_dialog: inDialog,
      in_toast: inToast,
    });
  });

  // 3. Detect CAPTCHA frames/widgets and native browser extension-install confirmation prompts
  const captchaSelectors = [
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha"]',
    'iframe[src*="challenges.cloudflare.com"]',
    '.g-recaptcha',
    '.h-captcha',
    '.cf-turnstile',
    '[data-sitekey]'
  ];
  const hasCaptcha = captchaSelectors.some(sel => {
    const node = document.querySelector(sel);
    return node && isVisible(node);
  });

  const hrefLower = (window.location.href || '').toLowerCase();
  const isExtensionStore = (
    hrefLower.includes('microsoftedge.microsoft.com/addons') ||
    hrefLower.includes('chromewebstore.google.com') ||
    hrefLower.includes('chrome.google.com/webstore') ||
    hrefLower.includes('addons.mozilla.org')
  );
  let hasNativePrompt = false;
  if (isExtensionStore) {
    hasNativePrompt = elements.some(e => {
      const lbl = (e.label || '').trim().toLowerCase();
      return /^(checking|adding|installing)(\.\.\.|…)?$/.test(lbl);
    });
  }

  // 4. Extract open dialog text first, then main visible text (+ sidebars/body & shadow text in deep mode) without mutating DOM
  const ignoredTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'SVG', 'NAV', 'FOOTER']);
  const textChunks = [];
  let charTotal = 0;
  const walkedNodes = new Set();

  const walk = (node, skipSet = null) => {
    if (charTotal >= maxTextChars) return;
    if (node.nodeType === 3) {
      const t = node.nodeValue ? node.nodeValue.replace(/\s+/g, ' ').trim() : '';
      if (t) {
        textChunks.push(t);
        charTotal += t.length + 1;
      }
      return;
    }
    if (node.nodeType !== 1 && node.nodeType !== 11) return;
    if (node.nodeType === 1) {
      if (ignoredTags.has(node.tagName)) return;
      if (skipSet && skipSet.has(node)) return;
      const st = window.getComputedStyle(node);
      if (st && (st.display === 'none' || st.visibility === 'hidden')) return;
      if (deep && node.shadowRoot) {
        walk(node.shadowRoot, skipSet);
      }
    }
    for (const child of node.childNodes) {
      walk(child, skipSet);
      if (charTotal >= maxTextChars) break;
    }
  };

  const openDialogs = Array.from(document.querySelectorAll(dialogSelector)).filter(isVisible);
  for (const dlg of openDialogs) {
    if (charTotal >= maxTextChars) break;
    walkedNodes.add(dlg);
    textChunks.push('[DIALOG]');
    charTotal += 9;
    walk(dlg, null);
  }
  const dialogText = textChunks.join(' ').trim();

  const toastStartIdx = textChunks.length;
  const openToasts = queryAllDeep(toastSelector).filter(el => isVisible(el) && !walkedNodes.has(el));
  for (const toast of openToasts) {
    if (charTotal >= maxTextChars) break;
    const rawToast = (toast.innerText || toast.textContent || '').replace(/\s+/g, ' ').trim();
    if (!rawToast || rawToast.length > 500) continue;
    walkedNodes.add(toast);
    textChunks.push('[TOAST]');
    charTotal += 8;
    walk(toast, null);
  }
  const toastText = textChunks.slice(toastStartIdx).join(' ').trim();

  const primaryRoot = document.querySelector('main, article, [role="main"]') || document.body;
  if (primaryRoot) {
    walk(primaryRoot, walkedNodes);
    walkedNodes.add(primaryRoot);
  }
  if (deep && charTotal < maxTextChars && document.body && primaryRoot !== document.body) {
    walk(document.body, walkedNodes);
  }

  return {
    url: window.location.href || '',
    title: document.title || '',
    visible_text: textChunks.join(' ').slice(0, maxTextChars).trim(),
    dialog_text: dialogText.slice(0, maxTextChars).trim(),
    toast_text: toastText.slice(0, 1500).trim(),
    elements,
    flags: {
      has_password_field: hasPasswordField,
      has_captcha: hasCaptcha,
      has_native_prompt: hasNativePrompt,
    },
  };
}
"""


def format_snapshot(
    url: str,
    title: str,
    visible_text: str,
    elements: list[DistilledElement],
    max_chars: int = 9000,
) -> str:
    """Format URL, title, visible text, and numbered elements within max_chars."""
    header = f"URL: {url}\nTitle: {title}\n"
    if any(el.in_iframe for el in elements):
        def _display_priority(el: DistilledElement) -> int:
            if el.in_dialog:
                return 0
            if el.in_iframe and (
                el.role in {"textbox", "document", "searchbox", "combobox"}
                or el.tag in {"input", "textarea", "select"}
            ):
                return 1
            return 2

        ordered_elements = sorted(elements, key=_display_priority)
    else:
        ordered_elements = elements

    elem_lines = [el.format_line() for el in ordered_elements]
    elems_header = "\n--- INTERACTIVE ELEMENTS ---\n"
    text_header = "\n--- VISIBLE TEXT ---\n"

    # Allocate space so elements are preserved as much as possible alongside visible text
    reserved_for_elems = len(elems_header) + sum(len(line) + 1 for line in elem_lines)
    available_for_text = max_chars - len(header) - len(text_header) - min(reserved_for_elems, max_chars // 2)
    available_for_text = max(0, available_for_text)

    trimmed_text = visible_text.strip()
    if len(trimmed_text) > available_for_text:
        if available_for_text > 3:
            trimmed_text = trimmed_text[: available_for_text - 3].rstrip() + "..."
        else:
            trimmed_text = trimmed_text[:available_for_text]

    body_parts = [header, text_header, trimmed_text, "\n", elems_header]
    current_len = sum(len(p) for p in body_parts)

    included_lines: list[str] = []
    for line in elem_lines:
        addition = len(line) + 1
        if current_len + addition > max_chars:
            break
        included_lines.append(line)
        current_len += addition

    result = "".join(body_parts) + "\n".join(included_lines)
    if len(result) > max_chars:
        result = result[:max_chars]
    return result


def compute_page_hash(url: str, formatted_text: str) -> str:
    """Compute a short deterministic hash of the distilled page state."""
    payload = f"{url}\n{formatted_text}".encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()[:16]


def is_captcha_frame_url(url: str) -> bool:
    """Return True if an iframe URL belongs to a known CAPTCHA provider."""
    lowered = (url or "").lower()
    return any(
        marker in lowered
        for marker in ("recaptcha", "hcaptcha", "challenges.cloudflare.com")
    )


def detect_native_prompt_flag(url: str, elements: list[DistilledElement]) -> bool:
    """Detect browser-chrome confirmation prompts (e.g. Edge/Chrome 'Add extension' while button shows 'Checking...')."""
    href = (url or "").lower()
    is_store = any(
        host in href
        for host in (
            "microsoftedge.microsoft.com/addons",
            "chromewebstore.google.com",
            "chrome.google.com/webstore",
            "addons.mozilla.org",
        )
    )
    if not is_store:
        return False
    for el in elements:
        lbl = (el.label or "").strip().lower().rstrip(".…")
        if lbl in {"checking", "adding", "installing"}:
            return True
    return False


def is_navigation_context_error(exc: Exception) -> bool:
    """Return True when Playwright threw because the page navigated mid-evaluate."""
    msg = str(exc).lower()
    return (
        "execution context was destroyed" in msg
        or "cannot find context with specified id" in msg
        or "most likely because of a navigation" in msg
    )


def evaluate_with_nav_retry(
    page: Any,
    script: str,
    arg: Any = None,
    *,
    retries: int = 2,
) -> Any:
    """Run page.evaluate and retry briefly if a navigation destroyed the JS context."""
    for attempt in range(retries + 1):
        try:
            return page.evaluate(script) if arg is None else page.evaluate(script, arg)
        except Exception as exc:
            if attempt < retries and is_navigation_context_error(exc):
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
                try:
                    page.wait_for_timeout(150)
                except Exception:
                    pass
                continue
            raise


def _parse_ax_prop(val_obj: Any) -> Any:
    if isinstance(val_obj, dict):
        return val_obj.get("value")
    return val_obj


def extract_accessibility_tree(
    page: Any,
    *,
    max_nodes: int = 120,
    max_chars: int = 6000,
) -> str:
    """Extract a compact semantic Accessibility Tree via CDP (or Playwright ARIA snapshot fallback)."""
    lines: list[str] = []
    if hasattr(page, "context") and hasattr(page.context, "new_cdp_session"):
        cdp = None
        try:
            cdp = page.context.new_cdp_session(page)
            ax_resp = cdp.send("Accessibility.getFullAXTree")
            nodes = ax_resp.get("nodes") or []
            if nodes:
                by_id = {str(n.get("nodeId")): n for n in nodes if n.get("nodeId")}
                root_id = str(nodes[0].get("nodeId", ""))
                visited: set[str] = set()
                skipped_roles = {"none", "generic", "InlineTextBox", "LineBreak", "StaticText"}

                def _walk_ax(node_id: str, depth: int) -> None:
                    if len(lines) >= max_nodes or depth > 14 or node_id in visited:
                        return
                    visited.add(node_id)
                    node = by_id.get(node_id)
                    if not node:
                        return

                    ignored = bool(node.get("ignored", False))
                    role = str(_parse_ax_prop(node.get("role")) or "").strip()
                    name = str(_parse_ax_prop(node.get("name")) or "").strip()
                    val = str(_parse_ax_prop(node.get("value")) or "").strip()

                    emitted = False
                    if not ignored and role and role not in skipped_roles:
                        props_list: list[str] = []
                        if val:
                            props_list.append(f"value={val[:50]!r}")
                        for prop in node.get("properties") or []:
                            pname = str(prop.get("name") or "")
                            pval = _parse_ax_prop(prop.get("value"))
                            if pname in {"checked", "expanded", "selected", "pressed", "focused", "disabled"} and pval:
                                props_list.append(f"{pname}={pval}" if pval is not True else pname)
                            elif pname == "level" and pval is not None:
                                props_list.append(f"level={pval}")

                        if name or props_list or role not in {"RootWebArea", "Section", "Group", "LayoutTable"}:
                            indent = "  " * min(depth, 6)
                            name_part = f' "{name[:90]}"' if name else ""
                            prop_part = f" ({', '.join(props_list)})" if props_list else ""
                            lines.append(f"{indent}- {role}{name_part}{prop_part}")
                            emitted = True

                    next_depth = depth + (1 if emitted else 0)
                    for child_id in node.get("childIds") or []:
                        if len(lines) >= max_nodes:
                            break
                        _walk_ax(str(child_id), next_depth)

                if root_id:
                    _walk_ax(root_id, 0)
        except Exception:
            lines = []
        finally:
            if cdp is not None:
                try:
                    cdp.detach()
                except Exception:
                    pass

    if lines:
        out = "\n".join(lines)
        return out if len(out) <= max_chars else (out[: max_chars - 3].rstrip() + "...")

    # Fallback: Playwright native ARIA snapshot
    try:
        aria_fn = getattr(page.locator("body"), "aria_snapshot", None)
        if callable(aria_fn):
            snap_text = str(aria_fn() or "").strip()
            if snap_text:
                return snap_text if len(snap_text) <= max_chars else (snap_text[: max_chars - 3].rstrip() + "...")
    except Exception:
        pass
    return ""


def _parse_elements(
    raw_items: list[dict[str, Any]],
    *,
    in_iframe: bool,
) -> list[DistilledElement]:
    """Convert serialized element dicts from DISTILL_JS into DistilledElement objects."""
    parsed: list[DistilledElement] = []
    for item in raw_items:
        parsed.append(
            DistilledElement(
                id=int(item["id"]),
                tag=str(item.get("tag", "")),
                role=str(item.get("role", "")),
                input_type=str(item.get("input_type", "")),
                label=str(item.get("label", "")),
                value=str(item.get("value", "")),
                checked=item.get("checked"),
                expanded=item.get("expanded"),
                options=list(item.get("options") or []),
                disabled=bool(item.get("disabled", False)),
                in_dialog=bool(item.get("in_dialog", False)),
                in_iframe=in_iframe,
                in_toast=bool(item.get("in_toast", False)),
            )
        )
    return parsed


class PageDistiller:
    """Extracts a compact, numbered interactive snapshot from a Playwright Page."""

    def distill(
        self,
        page: Any,
        max_chars: int = 9000,
        *,
        deep: bool = True,
    ) -> PageSnapshot:
        frames = getattr(page, "frames", None)
        captcha_from_frame = False
        eligible_child_frames: list[Any] = []
        main_frame = page

        if frames:
            main_frame = getattr(page, "main_frame", None) or frames[0]
            for fr in frames:
                if fr == main_frame:
                    continue
                try:
                    if hasattr(fr, "is_detached") and fr.is_detached():
                        continue
                except Exception:
                    continue
                fr_url = str(getattr(fr, "url", "") or "")
                if is_captcha_frame_url(fr_url):
                    captcha_from_frame = True
                    continue
                eligible_child_frames.append(fr)

        frame_text_limit = 8000 if deep else 4000
        if not frames or not eligible_child_frames:
            target = main_frame if frames else page
            eval_arg = None if deep else {"startId": 1, "maxElements": 120, "deep": False, "maxTextChars": 4000}
            raw = evaluate_with_nav_retry(target, DISTILL_JS, eval_arg)
            url = str(raw.get("url") or getattr(page, "url", "") or "")
            title = str(raw.get("title") or "")
            visible_text = str(raw.get("visible_text") or "")
            dialog_text = str(raw.get("dialog_text") or "")
            toast_text = str(raw.get("toast_text") or "")
            flags = {
                "has_password_field": bool((raw.get("flags") or {}).get("has_password_field", False)),
                "has_captcha": bool((raw.get("flags") or {}).get("has_captcha", False)) or captcha_from_frame,
                "has_native_prompt": bool((raw.get("flags") or {}).get("has_native_prompt", False)),
            }
            elements = _parse_elements(list(raw.get("elements") or []), in_iframe=False)
            elements_by_id = {el.id: el for el in elements}
        else:
            total_max = 180 if deep else 120
            main_max = 110 if deep else 80
            raw = evaluate_with_nav_retry(
                main_frame,
                DISTILL_JS,
                {"startId": 1, "maxElements": main_max, "deep": deep, "maxTextChars": frame_text_limit},
            )
            url = str(raw.get("url") or getattr(page, "url", "") or "")
            title = str(raw.get("title") or "")
            flags = {
                "has_password_field": bool((raw.get("flags") or {}).get("has_password_field", False)),
                "has_captcha": bool((raw.get("flags") or {}).get("has_captcha", False)) or captcha_from_frame,
                "has_native_prompt": bool((raw.get("flags") or {}).get("has_native_prompt", False)),
            }
            elements = _parse_elements(list(raw.get("elements") or []), in_iframe=False)
            elements_by_id: dict[int, DistilledElement] = {el.id: el for el in elements}

            visible_parts: list[str] = []
            if main_text := str(raw.get("visible_text") or "").strip():
                visible_parts.append(main_text)
            dialog_parts: list[str] = []
            if main_dialog := str(raw.get("dialog_text") or "").strip():
                dialog_parts.append(main_dialog)
            toast_parts: list[str] = []
            if main_toast := str(raw.get("toast_text") or "").strip():
                toast_parts.append(main_toast)

            next_id = 1 + len(elements)
            for fr in eligible_child_frames:
                remaining = total_max - len(elements)
                if remaining <= 0:
                    break
                try:
                    fr_raw = evaluate_with_nav_retry(
                        fr,
                        DISTILL_JS,
                        {
                            "startId": next_id,
                            "maxElements": remaining,
                            "deep": deep,
                            "maxTextChars": frame_text_limit,
                        },
                        retries=1,
                    )
                except Exception:
                    continue

                fr_flags = fr_raw.get("flags") or {}
                flags["has_password_field"] = flags["has_password_field"] or bool(
                    fr_flags.get("has_password_field", False)
                )
                flags["has_captcha"] = flags["has_captcha"] or bool(
                    fr_flags.get("has_captcha", False)
                )
                flags["has_native_prompt"] = flags["has_native_prompt"] or bool(
                    fr_flags.get("has_native_prompt", False)
                )
                fr_elems = _parse_elements(list(fr_raw.get("elements") or []), in_iframe=True)
                for el in fr_elems:
                    elements.append(el)
                    elements_by_id[el.id] = el
                next_id += len(fr_elems)

                if fr_text := str(fr_raw.get("visible_text") or "").strip():
                    visible_parts.append(f"[IFRAME] {fr_text}")
                if fr_dialog := str(fr_raw.get("dialog_text") or "").strip():
                    dialog_parts.append(fr_dialog)
                if fr_toast := str(fr_raw.get("toast_text") or "").strip():
                    toast_parts.append(fr_toast)

            visible_text = "\n".join(visible_parts)[: (9000 if deep else 6000)]
            dialog_text = "\n".join(dialog_parts)[: (5000 if deep else 4000)]
            toast_text = "\n".join(toast_parts)[:1500]

        flags["has_native_prompt"] = flags.get("has_native_prompt", False) or detect_native_prompt_flag(
            url, elements
        )

        if len(elements) < 3 and hasattr(page, "context"):
            ax_tree = extract_accessibility_tree(page, max_nodes=60, max_chars=2000)
            if ax_tree:
                prefix = (visible_text.strip() + "\n\n") if visible_text.strip() else ""
                visible_text = (prefix + "--- ACCESSIBILITY TREE ---\n" + ax_tree)[: (9000 if deep else 6000)]

        formatted_text = format_snapshot(
            url=url,
            title=title,
            visible_text=visible_text,
            elements=elements,
            max_chars=max_chars,
        )
        page_hash = compute_page_hash(url, formatted_text)
        return PageSnapshot(
            url=url,
            title=title,
            visible_text=visible_text,
            elements=elements,
            elements_by_id=elements_by_id,
            page_hash=page_hash,
            flags=flags,
            formatted_text=formatted_text,
            dialog_text=dialog_text,
            toast_text=toast_text,
        )

    def read_page(self, page: Any, focus: str = "all", max_chars: int = 12000) -> str:
        """Read the active page DOM or CDP Accessibility Tree deeply without screenshots."""
        mode = (focus or "all").lower()
        if mode in {"a11y", "accessibility"}:
            url = str(getattr(page, "url", "") or "")
            try:
                title = str(page.title() or "")
            except Exception:
                title = ""
            tree = extract_accessibility_tree(page, max_nodes=160, max_chars=max_chars)
            header = f"URL: {url}\nTitle: {title}\n\n--- ACCESSIBILITY TREE (CDP) ---\n"
            body = tree or "(No accessibility tree nodes available on this page)"
            return (header + body)[:max_chars]

        snap = self.distill(page, max_chars=max_chars, deep=True)

        if mode == "text":
            header = f"URL: {snap.url}\nTitle: {snap.title}\n\n--- FULL VISIBLE TEXT ---\n"
            return (header + snap.visible_text)[:max_chars]

        if mode == "dialog":
            dialog_elems = [el for el in snap.elements if el.in_dialog]
            if not dialog_elems:
                return f"(No open dialog elements detected)\n{snap.formatted_text}"[:max_chars]
            return format_snapshot(
                url=snap.url,
                title=snap.title,
                visible_text=snap.dialog_text or snap.visible_text,
                elements=dialog_elems,
                max_chars=max_chars,
            )

        if mode == "inputs":
            input_elems = [
                el
                for el in snap.elements
                if el.in_dialog
                or el.tag in {"input", "textarea", "select"}
                or el.role in {"textbox", "combobox", "document", "searchbox"}
            ]
            if not input_elems:
                return f"(No input controls detected)\n{snap.formatted_text}"[:max_chars]
            return format_snapshot(
                url=snap.url,
                title=snap.title,
                visible_text=snap.visible_text,
                elements=input_elems,
                max_chars=max_chars,
            )

        return snap.formatted_text
