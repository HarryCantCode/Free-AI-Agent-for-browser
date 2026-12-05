"""DOM-based structured data scraper and safe file exporter (CSV, JSON, Markdown)."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any, Literal, Optional

from distiller import evaluate_with_nav_retry, is_captcha_frame_url

ScrapeMode = Literal["auto", "tables", "cards", "links", "selector"]
ExportFormat = Literal["csv", "json", "md"]

VALID_SCRAPE_MODES: tuple[str, ...] = ("auto", "tables", "cards", "links", "selector")
VALID_EXPORT_FORMATS: tuple[str, ...] = ("csv", "json", "md")

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")


SCRAPE_JS = r"""
({ mode, selector, fields, maxItems }) => {
  const clean = (txt, maxLen = 300) => {
    if (txt == null) return '';
    const s = String(txt).replace(/\s+/g, ' ').trim();
    return s.length <= maxLen ? s : s.slice(0, maxLen - 3) + '...';
  };

  const isVisible = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  const safeHref = (raw) => {
    if (!raw) return '';
    const s = String(raw).trim();
    if (/^javascript:/i.test(s) || /^data:/i.test(s) || /^vbscript:/i.test(s)) return '';
    try {
      return new URL(s, window.location.href).href;
    } catch {
      return s;
    }
  };

  const safeText = (el) => {
    if (!el) return '';
    if (el.tagName === 'INPUT' && (el.type || '').toLowerCase() === 'password') {
      return '[REDACTED]';
    }
    return clean(el.innerText || el.textContent || '');
  };

  const parseFieldSpec = (spec) => {
    // Format: "fieldName=cssSelector" or "fieldName=cssSelector@attr"
    const eqIdx = spec.indexOf('=');
    if (eqIdx <= 0) return null;
    const name = spec.slice(0, eqIdx).trim();
    const rhs = spec.slice(eqIdx + 1).trim();
    if (!name || !rhs) return null;
    const atIdx = rhs.lastIndexOf('@');
    if (atIdx > 0) {
      return { name, css: rhs.slice(0, atIdx).trim(), attr: rhs.slice(atIdx + 1).trim() };
    }
    return { name, css: rhs, attr: null };
  };

  const extractTables = () => {
    const rowsOut = [];
    const tables = Array.from(document.querySelectorAll('table, [role="table"], [role="grid"]')).filter(isVisible);
    for (const tbl of tables) {
      if (rowsOut.length >= maxItems) break;
      const isNative = tbl.tagName === 'TABLE';
      let headers = [];
      if (isNative) {
        const theadRow = tbl.querySelector('thead tr');
        const headerCells = theadRow
          ? Array.from(theadRow.querySelectorAll('th, td'))
          : Array.from(tbl.querySelectorAll('tr:first-child th'));
        headers = headerCells.map((c, idx) => clean(c.innerText || '', 60) || `col_${idx + 1}`);
        const bodyRows = Array.from(tbl.querySelectorAll('tbody tr')).length
          ? Array.from(tbl.querySelectorAll('tbody tr'))
          : Array.from(tbl.querySelectorAll('tr')).slice(headers.length ? 1 : 0);
        for (const tr of bodyRows) {
          if (rowsOut.length >= maxItems) break;
          if (!isVisible(tr)) continue;
          const cells = Array.from(tr.querySelectorAll('td, th'));
          if (!cells.length) continue;
          const rec = {};
          cells.forEach((cell, idx) => {
            const key = headers[idx] || `col_${idx + 1}`;
            rec[key] = safeText(cell);
          });
          if (Object.values(rec).some(Boolean)) rowsOut.push(rec);
        }
      } else {
        headers = Array.from(tbl.querySelectorAll('[role="columnheader"]')).map(
          (c, idx) => clean(c.innerText || '', 60) || `col_${idx + 1}`
        );
        const ariaRows = Array.from(tbl.querySelectorAll('[role="row"]')).filter(isVisible);
        for (const row of ariaRows) {
          if (rowsOut.length >= maxItems) break;
          const cells = Array.from(row.querySelectorAll('[role="cell"], [role="gridcell"]'));
          if (!cells.length) continue;
          const rec = {};
          cells.forEach((cell, idx) => {
            const key = headers[idx] || `col_${idx + 1}`;
            rec[key] = safeText(cell);
          });
          if (Object.values(rec).some(Boolean)) rowsOut.push(rec);
        }
      }
    }
    return rowsOut;
  };

  const extractLinks = () => {
    const out = [];
    const seen = new Set();
    const anchors = Array.from(document.querySelectorAll('a[href]')).filter(isVisible);
    for (const a of anchors) {
      if (out.length >= maxItems) break;
      const url = safeHref(a.getAttribute('href'));
      if (!url) continue;
      const text = clean(a.getAttribute('aria-label') || a.innerText || a.getAttribute('title') || '', 120);
      const key = `${text}|${url}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ text: text || url, url });
    }
    return out;
  };

  const extractCardNode = (el) => {
    const heading = el.querySelector('h1, h2, h3, h4, [role="heading"]');
    const linkEl = el.tagName === 'A' ? el : el.querySelector('a[href]');
    const title = clean(
      (heading && (heading.innerText || heading.textContent)) ||
      (linkEl && (linkEl.getAttribute('aria-label') || linkEl.innerText)) ||
      '',
      140
    );
    const text = safeText(el);
    const url = linkEl ? safeHref(linkEl.getAttribute('href')) : '';
    const rec = {};
    if (title) rec.title = title;
    if (text && text !== title) rec.text = text;
    if (url) rec.url = url;
    return rec;
  };

  const extractBySelector = (css, fieldSpecs) => {
    let nodes = [];
    try {
      nodes = Array.from(document.querySelectorAll(css)).filter(isVisible);
    } catch (err) {
      return { error: `Invalid CSS selector ${JSON.stringify(css)}: ${err.message}`, items: [] };
    }
    const parsedFields = (fieldSpecs || []).map(parseFieldSpec).filter(Boolean);
    const out = [];
    for (const node of nodes) {
      if (out.length >= maxItems) break;
      if (parsedFields.length > 0) {
        const rec = {};
        for (const f of parsedFields) {
          let target = null;
          try {
            target = f.css === ':self' ? node : node.querySelector(f.css);
          } catch {
            target = null;
          }
          if (!target) {
            rec[f.name] = '';
            continue;
          }
          if (f.attr) {
            const rawAttr = target.getAttribute(f.attr) || '';
            rec[f.name] = (f.attr.toLowerCase() === 'href' || f.attr.toLowerCase() === 'src')
              ? safeHref(rawAttr)
              : clean(rawAttr, 200);
          } else {
            rec[f.name] = safeText(target);
          }
        }
        if (Object.values(rec).some(Boolean)) out.push(rec);
      } else {
        const rec = extractCardNode(node);
        if (Object.keys(rec).length > 0) out.push(rec);
      }
    }
    return { error: '', items: out };
  };

  const extractAutoCards = () => {
    const root = document.querySelector('main, [role="main"]') || document.body;
    if (!root) return [];
    const candidateSelectors = ['article', '[role="listitem"]', 'li', '.card', '[data-testid*="card" i]'];
    for (const sel of candidateSelectors) {
      const nodes = Array.from(root.querySelectorAll(sel)).filter(n => {
        if (!isVisible(n)) return false;
        const txt = (n.innerText || '').trim();
        return txt.length >= 10 && txt.length <= 1200;
      });
      if (nodes.length >= 2) {
        const out = [];
        for (const n of nodes) {
          if (out.length >= maxItems) break;
          const rec = extractCardNode(n);
          if (Object.keys(rec).length > 0) out.push(rec);
        }
        if (out.length >= 2) return out;
      }
    }
    return [];
  };

  let effectiveMode = mode || 'auto';
  if (effectiveMode === 'selector' || (selector && selector.trim())) {
    const res = extractBySelector(selector.trim(), fields);
    return { mode: 'selector', error: res.error, items: res.items };
  }
  if (effectiveMode === 'tables') {
    return { mode: 'tables', error: '', items: extractTables() };
  }
  if (effectiveMode === 'links') {
    return { mode: 'links', error: '', items: extractLinks() };
  }
  if (effectiveMode === 'cards') {
    return { mode: 'cards', error: '', items: extractAutoCards() };
  }

  // auto mode: prefer tables -> cards -> links
  const tables = extractTables();
  if (tables.length > 0) return { mode: 'tables', error: '', items: tables };
  const cards = extractAutoCards();
  if (cards.length > 0) return { mode: 'cards', error: '', items: cards };
  return { mode: 'links', error: '', items: extractLinks() };
}
"""


def _sanitize_csv_cell(value: Any) -> str:
    """Prevent CSV formula injection (OWASP) when opening exports in spreadsheets."""
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def sanitize_export_filename(filename: Optional[str], default_stem: str = "scraped_data") -> str:
    """Strip path traversal segments and non-safe characters from export filenames."""
    raw = (filename or "").strip()
    if not raw:
        return default_stem
    # Take basename only (strip any directory components like ../../)
    base = Path(raw).name
    stem = Path(base).stem if "." in base else base
    cleaned = _SAFE_FILENAME_RE.sub("_", stem).strip("_-")
    if not cleaned:
        return default_stem
    return cleaned[:80]


def export_records(
    items: list[dict[str, Any]],
    *,
    exports_dir: Path,
    filename: Optional[str] = None,
    fmt: ExportFormat = "csv",
) -> Path:
    """Export scraped records safely inside exports_dir as CSV, JSON, or Markdown."""
    if fmt not in VALID_EXPORT_FORMATS:
        raise ValueError(f"Unsupported export format {fmt!r}. Use one of {VALID_EXPORT_FORMATS}.")

    target_dir = Path(exports_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_stem = sanitize_export_filename(filename)
    out_path = (target_dir / f"{safe_stem}.{fmt}").resolve()

    # Defense-in-depth path confinement check
    if target_dir not in out_path.parents:
        raise ValueError("Blocked export path outside exports directory.")

    if fmt == "json":
        out_path.write_text(
            json.dumps(items, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return out_path

    # Compute deterministic column order across all dicts
    columns: list[str] = []
    seen_cols: set[str] = set()
    for row in items:
        for key in row.keys():
            if key not in seen_cols:
                seen_cols.add(key)
                columns.append(str(key))
    if not columns:
        columns = ["value"]

    if fmt == "csv":
        with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(columns)
            for row in items:
                writer.writerow([_sanitize_csv_cell(row.get(col, "")) for col in columns])
        return out_path

    # Markdown table
    def _md_cell(val: Any) -> str:
        return str("" if val is None else val).replace("|", "\\|").replace("\n", " ").strip()

    lines = [
        "| " + " | ".join(_md_cell(c) for c in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    for row in items:
        lines.append("| " + " | ".join(_md_cell(row.get(c, "")) for c in columns) + " |")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


class DataScraper:
    """Extracts structured datasets from a Playwright Page using DOM queries only."""

    def scrape_page(
        self,
        page: Any,
        *,
        mode: ScrapeMode = "auto",
        selector: Optional[str] = None,
        fields: Optional[list[str]] = None,
        max_items: int = 100,
    ) -> dict[str, Any]:
        """Run bounded DOM extraction and return {mode, items, error}."""
        if mode not in VALID_SCRAPE_MODES:
            return {
                "mode": mode,
                "items": [],
                "error": f"Invalid scrape_mode {mode!r}. Use one of {VALID_SCRAPE_MODES}.",
            }
        bounded_max = max(1, min(int(max_items), 500))
        payload = {
            "mode": mode,
            "selector": selector or "",
            "fields": list(fields or []),
            "maxItems": bounded_max,
        }
        raw = evaluate_with_nav_retry(page, SCRAPE_JS, payload)
        result = {
            "mode": str(raw.get("mode", mode)),
            "items": list(raw.get("items") or []),
            "error": str(raw.get("error") or ""),
        }
        if not result["items"] and not result["error"] and getattr(page, "frames", None):
            main_frame = getattr(page, "main_frame", None) or page.frames[0]
            for fr in page.frames:
                if fr == main_frame:
                    continue
                try:
                    if hasattr(fr, "is_detached") and fr.is_detached():
                        continue
                    if is_captcha_frame_url(str(getattr(fr, "url", "") or "")):
                        continue
                    fr_raw = evaluate_with_nav_retry(fr, SCRAPE_JS, payload, retries=1)
                except Exception:
                    continue
                fr_items = list(fr_raw.get("items") or [])
                if fr_items:
                    return {
                        "mode": str(fr_raw.get("mode", mode)),
                        "items": fr_items,
                        "error": str(fr_raw.get("error") or ""),
                    }
        return result
