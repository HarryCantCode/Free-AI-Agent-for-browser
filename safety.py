"""Hard-coded Python safety guardrails and trust-mode policy enforcement."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Optional
from urllib.parse import urlparse

from config import TrustMode

ALWAYS_SENSITIVE_KEYWORDS: tuple[str, ...] = (
    "send",
    "post",
    "publish",
    "delete",
    "remove",
    "pay",
    "checkout",
    "purchase",
    "buy now",
    "place order",
    "transfer",
    "confirm payment",
    "unsubscribe",
    "deactivate",
    "close account",
)

STRICT_ONLY_KEYWORDS: tuple[str, ...] = (
    "submit",
    "confirm",
    "save",
    "apply",
    "register",
    "sign up",
    "create",
    "update",
    "finish",
)

GMAIL_DOMAINS: set[str] = {"mail.google.com"}
MESSENGER_DOMAINS: set[str] = {"messenger.com", "facebook.com"}
SAFE_NAV_KEYS: set[str] = {
    "escape",
    "tab",
    "arrowdown",
    "arrowup",
    "arrowleft",
    "arrowright",
    "pagedown",
    "pageup",
    "home",
    "end",
}

_CHECKPOINT_URL_PATTERNS: tuple[str, ...] = (
    "facebook.com/checkpoint",
    "facebook.com/login",
    "accounts.google.com/v3/signin/challenge",
    "accounts.google.com/signin/v2/challenge",
)


@dataclass
class SafetyDecision:
    """Result of evaluating a proposed action against safety rules."""

    decision: Literal["allow", "confirm", "block", "manual_pause"]
    reason: str
    prompt_text: str = ""


def _compile_keyword_pattern(keywords: tuple[str, ...]) -> re.Pattern[str]:
    escaped = [re.escape(k) for k in keywords]
    return re.compile(r"\b(?:" + "|".join(escaped) + r")\b", re.IGNORECASE)


_ALWAYS_SENSITIVE_RE = _compile_keyword_pattern(ALWAYS_SENSITIVE_KEYWORDS)
_STRICT_ONLY_RE = _compile_keyword_pattern(STRICT_ONLY_KEYWORDS)
_GMAIL_SEND_RE = re.compile(r"\bsend\b", re.IGNORECASE)
_SENSITIVE_JS_RE = re.compile(
    r"document\.cookie|localStorage|sessionStorage|\bfetch\s*\(|XMLHttpRequest|sendBeacon|\bWebSocket\b|window\.open\s*\(|location\.(?:href|assign|replace)|\.submit\s*\(|\bpassword\b|indexedDB",
    re.IGNORECASE,
)


def extract_domain(url: str) -> str:
    """Extract normalized lowercase hostname (without leading www.) from a URL."""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def is_same_domain(url_a: str, url_b: str) -> bool:
    """Compare two URLs to determine if they belong to the same site/domain."""
    domain_a = extract_domain(url_a)
    domain_b = extract_domain(url_b)
    if not domain_a or not domain_b:
        return True
    if domain_a == domain_b:
        return True
    # Treat subdomains of the same registrable 2-label domain (e.g. docs.google.com vs mail.google.com? No, keep strict host or parent check carefully).
    # Allow subdomain match only when one is a suffix of the other with dot boundary, except multi-service hosts like google.com.
    if domain_a.endswith(".google.com") or domain_b.endswith(".google.com"):
        return domain_a == domain_b
    parts_a = domain_a.split(".")
    parts_b = domain_b.split(".")
    if len(parts_a) >= 2 and len(parts_b) >= 2:
        return parts_a[-2:] == parts_b[-2:]
    return False


def _is_http_url(url: str) -> bool:
    scheme = urlparse(url.strip()).scheme.lower()
    return scheme in {"http", "https"}


class SafetyGuard:
    """Enforces trust modes, draft-only Gmail rules, password pauses, and navigation checks."""

    def detect_manual_intervention(
        self,
        url: str,
        title: str,
        flags: Optional[dict[str, bool]] = None,
        trust_mode: TrustMode = "balanced",
    ) -> Optional[SafetyDecision]:
        """Detect CAPTCHAs or login/checkpoint walls that require manual human handling."""
        flags = flags or {}
        if flags.get("has_captcha"):
            return SafetyDecision(
                decision="manual_pause",
                reason="CAPTCHA or anti-bot verification detected on page.",
                prompt_text=(
                    "A CAPTCHA / verification check appeared in the browser.\n"
                    "Please solve it manually in your browser window, then press Enter to continue."
                ),
            )

        if flags.get("has_native_prompt"):
            return SafetyDecision(
                decision="manual_pause",
                reason="Native browser confirmation dialog detected (e.g. 'Add extension' or permission prompt).",
                prompt_text=(
                    "A native browser confirmation popup (such as 'Add extension' or a permission dialog) appears to be open in your browser toolbar.\n"
                    "Browser security prevents automation from clicking native browser-chrome dialogs directly.\n"
                    "Please click the confirmation button (e.g. 'Add extension' / 'Allow') in the browser, then press Enter to continue."
                ),
            )

        if trust_mode != "turbo":
            lowered_url = (url or "").lower()
            for pattern in _CHECKPOINT_URL_PATTERNS:
                if pattern in lowered_url:
                    return SafetyDecision(
                        decision="manual_pause",
                        reason=f"Security/login checkpoint detected ({pattern}).",
                        prompt_text=(
                            f"A login or security checkpoint was detected ({url}).\n"
                            "Please complete it manually in your browser window, then press Enter to continue."
                        ),
                    )

        lowered_title = (title or "").lower()
        if "security check" in lowered_title or "verify you are human" in lowered_title:
            return SafetyDecision(
                decision="manual_pause",
                reason="Anti-bot / security check page detected.",
                prompt_text=(
                    "A security verification page appeared.\n"
                    "Please resolve it manually in your browser window, then press Enter to continue."
                ),
            )
        return None

    def evaluate(
        self,
        action: dict[str, Any],
        element: Optional[dict[str, Any]],
        current_url: str,
        trust_mode: TrustMode,
        page_flags: Optional[dict[str, bool]] = None,
    ) -> SafetyDecision:
        """Evaluate a proposed tool call before executing it in the browser."""
        tool = str(action.get("tool", "")).lower()
        page_flags = page_flags or {}

        if tool in {
            "ask_user",
            "done",
            "scroll",
            "list_tabs",
            "switch_tab",
            "read_page",
            "remember",
            "recall_memory",
            "save_note",
            "read_note",
            "inspect_visual",
            "scrape",
            "export_data",
        }:
            return SafetyDecision(decision="allow", reason=f"'{tool}' is a safe non-mutating action.")

        if page_flags.get("has_captcha"):
            return SafetyDecision(
                decision="manual_pause",
                reason="CAPTCHA detected on page.",
                prompt_text=(
                    "A CAPTCHA was detected on this page.\n"
                    "Please solve it manually in the browser, then press Enter to continue."
                ),
            )

        if tool in {"gmail_search", "gmail_read", "docs_read", "drive_search"}:
            return SafetyDecision(decision="allow", reason=f"Read-only Google Workspace tool {tool!r} allowed.")

        if tool in {"gmail_draft", "docs_create", "docs_append", "drive_export"}:
            if trust_mode == "readonly" and tool in {"docs_create", "docs_append"}:
                return SafetyDecision(
                    decision="block",
                    reason=f"{tool!r} is blocked in 'readonly' trust mode.",
                )
            return SafetyDecision(decision="allow", reason=f"Google Workspace tool {tool!r} allowed.")

        if tool == "gmail_send":
            if trust_mode == "turbo":
                return SafetyDecision(decision="allow", reason="gmail_send allowed automatically in 'turbo' mode.")
            if trust_mode == "readonly":
                return SafetyDecision(
                    decision="block",
                    reason="gmail_send is blocked in 'readonly' trust mode (use gmail_draft instead).",
                )
            to_addr = str(action.get("to") or "").strip()
            subj = str(action.get("subject") or "").strip()
            return SafetyDecision(
                decision="confirm",
                reason="Sending an email requires confirmation in strict/balanced mode.",
                prompt_text=f"Send Gmail email to {to_addr!r} with subject {subj!r}?",
            )

        if tool == "drive_share_link":
            if trust_mode == "turbo":
                return SafetyDecision(decision="allow", reason="drive_share_link allowed automatically in 'turbo' mode.")
            if trust_mode == "readonly":
                return SafetyDecision(
                    decision="block",
                    reason="Changing Drive sharing permissions is blocked in 'readonly' trust mode.",
                )
            fid = str(action.get("file_id") or "").strip()
            role = str(action.get("share_role") or "reader").strip()
            return SafetyDecision(
                decision="confirm",
                reason="Sharing a Google Drive file externally requires confirmation.",
                prompt_text=f"Share Google Drive file {fid!r} (anyone with link can {role})?",
            )

        if tool == "type":
            input_type = str((element or {}).get("input_type", "")).lower()
            label = str((element or {}).get("label", "")).lower()
            if trust_mode != "turbo" and (input_type == "password" or "password" in label):
                return SafetyDecision(
                    decision="manual_pause",
                    reason="Password fields must always be entered manually by the user.",
                    prompt_text=(
                        "A password field was targeted.\n"
                        "For your security, please type your password directly in the browser, then press Enter."
                    ),
                )
            if trust_mode == "readonly":
                return SafetyDecision(
                    decision="block",
                    reason="Typing into inputs is blocked in 'readonly' trust mode.",
                )
            if (
                trust_mode in {"strict", "balanced"}
                and bool(action.get("press_enter", False))
                and extract_domain(current_url) in MESSENGER_DOMAINS
                and (
                    "/messages" in (current_url or "").lower()
                    or extract_domain(current_url) == "messenger.com"
                )
                and "search" not in label
            ):
                return SafetyDecision(
                    decision="confirm",
                    reason="Messenger Send Guardrail triggered on press_enter=True in chat input.",
                    prompt_text=(
                        "Messenger Send Guardrail: Agent wants to type and press Enter to send a message.\n"
                        "Allow sending this message?"
                    ),
                )
            return SafetyDecision(decision="allow", reason="Typing allowed.")

        if tool == "press_key":
            key = str(action.get("key") or "").strip()
            if not key:
                return SafetyDecision(decision="block", reason="Empty key in press_key.")
            if key.lower() in SAFE_NAV_KEYS:
                return SafetyDecision(decision="allow", reason=f"Safe navigation/dismiss key {key!r} allowed.")
            if trust_mode == "readonly":
                return SafetyDecision(
                    decision="block",
                    reason=f"Pressing key {key!r} is blocked in 'readonly' trust mode.",
                )
            if trust_mode == "turbo":
                return SafetyDecision(decision="allow", reason=f"Key {key!r} allowed in 'turbo' mode.")
            if trust_mode == "strict" or (
                key.lower() == "enter"
                and extract_domain(current_url) in MESSENGER_DOMAINS
                and ("/messages" in (current_url or "").lower() or extract_domain(current_url) == "messenger.com")
            ):
                return SafetyDecision(
                    decision="confirm",
                    reason=f"Pressing {key!r} may submit or send content.",
                    prompt_text=f"Agent wants to press {key!r} on this page. Allow?",
                )
            return SafetyDecision(decision="allow", reason=f"Key {key!r} allowed.")

        if tool == "select":
            if trust_mode == "readonly":
                return SafetyDecision(
                    decision="block",
                    reason="Changing dropdown selections is blocked in 'readonly' trust mode.",
                )
            return SafetyDecision(decision="allow", reason="Selection allowed.")

        if tool == "goto":
            target_url = str(action.get("url") or "").strip()
            if not _is_http_url(target_url):
                return SafetyDecision(
                    decision="block",
                    reason=f"Blocked unsafe or unsupported URL scheme in goto({target_url!r}). Only http/https allowed.",
                )
            if trust_mode == "turbo":
                return SafetyDecision(decision="allow", reason="Navigation allowed in 'turbo' mode.")
            if trust_mode != "balanced" and _is_http_url(current_url) and not is_same_domain(current_url, target_url):
                target_domain = extract_domain(target_url)
                return SafetyDecision(
                    decision="confirm",
                    reason=f"Navigating outside current domain to {target_domain}.",
                    prompt_text=f"Agent wants to leave the current site and open {target_url}. Allow?",
                )
            return SafetyDecision(decision="allow", reason="Navigation allowed.")

        if tool == "open_tab":
            target_url = str(action.get("url") or "").strip()
            if target_url and not _is_http_url(target_url):
                return SafetyDecision(
                    decision="block",
                    reason=f"Blocked unsafe URL scheme in open_tab({target_url!r}).",
                )
            same_domain = bool(target_url and _is_http_url(current_url) and is_same_domain(current_url, target_url))
            leaving_domain = bool(target_url and _is_http_url(current_url) and not same_domain)
            if trust_mode == "strict":
                if same_domain:
                    return SafetyDecision(
                        decision="allow",
                        reason=f"Same-domain new tab ({extract_domain(target_url)}) allowed in 'strict' mode.",
                    )
                desc = target_url or "a blank tab"
                return SafetyDecision(
                    decision="confirm",
                    reason="Opening new tabs to external domains requires confirmation in 'strict' mode.",
                    prompt_text=f"Should I open a new tab ({desc})?",
                )
            if trust_mode == "readonly" and leaving_domain:
                return SafetyDecision(
                    decision="confirm",
                    reason=f"Opening a new tab to external domain {extract_domain(target_url)}.",
                    prompt_text=f"Agent wants to open a new tab to {target_url}. Allow?",
                )
            return SafetyDecision(decision="allow", reason="New tab allowed.")

        if tool == "click":
            if trust_mode == "turbo":
                return SafetyDecision(decision="allow", reason="Click allowed automatically in 'turbo' mode.")
            elem = element or {}
            tag = str(elem.get("tag", "")).lower()
            role = str(elem.get("role", "")).lower()
            input_type = str(elem.get("input_type", "")).lower()
            label = str(elem.get("label", "")).strip()
            value = str(elem.get("value", "")).strip()
            combined_text = " ".join(part for part in (label, value) if part).strip()

            current_domain = extract_domain(current_url)
            if current_domain in GMAIL_DOMAINS and _GMAIL_SEND_RE.search(combined_text):
                if trust_mode == "readonly":
                    return SafetyDecision(
                        decision="block",
                        reason="Gmail 'Send' is blocked in 'readonly' mode (draft-only guardrail).",
                    )
                return SafetyDecision(
                    decision="confirm",
                    reason="Gmail Draft-Only Guardrail triggered on 'Send' button.",
                    prompt_text=(
                        f"Gmail Draft-Only Guardrail: Agent wants to click {combined_text!r}.\n"
                        "Allow sending this email?"
                    ),
                )

            sensitive_match = _ALWAYS_SENSITIVE_RE.search(combined_text)
            if sensitive_match:
                keyword = sensitive_match.group(0)
                if trust_mode == "readonly":
                    return SafetyDecision(
                        decision="block",
                        reason=f"Sensitive action ({keyword!r}) is blocked in 'readonly' mode.",
                    )
                return SafetyDecision(
                    decision="confirm",
                    reason=f"Sensitive button keyword {keyword!r} matched.",
                    prompt_text=f"Agent wants to click sensitive control {combined_text or elem.get('id')!r} (matched {keyword!r}). Allow?",
                )

            if trust_mode == "readonly":
                if tag == "a" or role in {"link", "tab"}:
                    return SafetyDecision(decision="allow", reason="Link/tab navigation allowed in 'readonly' mode.")
                return SafetyDecision(
                    decision="block",
                    reason=f"Clicking interactive control {combined_text or tag!r} is blocked in 'readonly' mode.",
                )

            if trust_mode == "strict":
                strict_match = _STRICT_ONLY_RE.search(combined_text)
                if strict_match or input_type == "submit":
                    trigger = strict_match.group(0) if strict_match else "submit input"
                    return SafetyDecision(
                        decision="confirm",
                        reason=f"State-changing click ({trigger}) requires confirmation in 'strict' mode.",
                        prompt_text=f"Agent wants to click {combined_text or tag!r} ({trigger}). Allow?",
                    )

            return SafetyDecision(decision="allow", reason="Click allowed.")

        if tool == "run_js":
            script = str(action.get("script") or "").strip()
            if not script:
                return SafetyDecision(
                    decision="block",
                    reason="Empty JavaScript snippet in run_js.",
                )
            if trust_mode == "readonly":
                return SafetyDecision(
                    decision="block",
                    reason="Direct JavaScript execution is blocked in 'readonly' trust mode.",
                )
            if trust_mode == "turbo":
                return SafetyDecision(
                    decision="allow",
                    reason="Direct JavaScript execution allowed automatically in 'turbo' mode.",
                )
            preview = script.replace("\n", " ")[:120]
            if _SENSITIVE_JS_RE.search(script):
                return SafetyDecision(
                    decision="confirm",
                    reason="Sensitive JavaScript pattern detected in run_js.",
                    prompt_text=f"Agent wants to execute sensitive JavaScript: {preview!r}. Allow?",
                )
            if trust_mode == "strict":
                return SafetyDecision(
                    decision="confirm",
                    reason="Direct JavaScript execution requires confirmation in 'strict' mode.",
                    prompt_text=f"Agent wants to execute JavaScript: {preview!r}. Allow?",
                )
            return SafetyDecision(
                decision="allow",
                reason="Direct JavaScript execution allowed in 'balanced' mode.",
            )

        return SafetyDecision(
            decision="block",
            reason=f"Unknown or unsupported tool {tool!r}.",
        )
