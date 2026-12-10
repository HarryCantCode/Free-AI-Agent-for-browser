"""Playwright browser controller supporting CDP Attach Mode and Persistent Launch Mode."""

from __future__ import annotations

import json
import urllib.request
from typing import Any, Optional
from urllib.parse import urlparse

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from config import BrowserType, Settings
from distiller import is_navigation_context_error


class StaleElementError(Exception):
    """Raised when a distilled data-agent-id element is missing or detached."""


class CDPAttachError(RuntimeError):
    """Raised when a browser is listening on the CDP port but Playwright cannot attach."""


def _navigate_gracefully(page: Any, url: str, timeout_ms: int = 12000) -> tuple[bool, str]:
    """Navigate to url without hanging on slow third-party scripts or trackers."""
    def _is_timeout(exc: Exception) -> bool:
        return isinstance(exc, (PlaywrightTimeoutError, TimeoutError)) or "timeout" in type(exc).__name__.lower() or "timeout" in str(exc).lower()

    def _is_committed() -> bool:
        cur = str(getattr(page, "url", "") or "").strip()
        if cur.startswith(("http://", "https://")) and cur != "about:blank":
            return True
        try:
            ready = str(page.evaluate("() => document.readyState") or "").lower()
            return ready in {"interactive", "complete"}
        except Exception:
            return False

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        return True, f"Navigated to {getattr(page, 'url', url) or url}"
    except Exception as exc:
        if not _is_timeout(exc):
            return False, f"Failed to navigate to {url}: {exc}"

        if _is_committed():
            try:
                page.wait_for_timeout(400)
            except Exception:
                pass
            return True, f"Navigated to {getattr(page, 'url', url) or url} (background scripts still loading)"

        try:
            page.goto(url, wait_until="commit", timeout=8000)
            try:
                page.wait_for_timeout(400)
            except Exception:
                pass
            return True, f"Navigated to {getattr(page, 'url', url) or url} (background scripts still loading)"
        except Exception as commit_exc:
            return False, f"Failed to navigate to {url}: {commit_exc}"


def _is_cdp_http_ready(port: int, timeout: float = 1.5) -> bool:
    """Return True if a Chromium CDP /json/version endpoint responds on localhost."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _is_cdp_endpoint_ready(endpoint: str, timeout: float = 1.5) -> bool:
    """Return True when a remote HTTP(S) or WebSocket CDP endpoint looks reachable."""
    cleaned = endpoint.strip().rstrip("/")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme in {"ws", "wss"}:
        return bool(parsed.netloc)
    if scheme in {"http", "https"} and parsed.netloc:
        try:
            with urllib.request.urlopen(f"{cleaned}/json/version", timeout=timeout) as resp:
                return resp.status == 200
        except Exception:
            return False
    return False


class BrowserController:
    """Manages Playwright lifecycle, tab scoping, element highlighting, and actions."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._mode: Optional[str] = None  # "attach" | "launch"
        self._cdp_endpoint: str = ""
        self.active_page: Optional[Page] = None
        self.allowed_pages: list[Page] = []
        self._dialog_listener_pages: set[int] = set()
        self._pending_dialogs: list[dict[str, str]] = []
        self._protected_origins: set[str] = set()

    def set_protected_origins(self, origins: list[str] | tuple[str, ...] | set[str]) -> None:
        """Register Web UI origins (e.g. http://127.0.0.1:8000) that the agent must never automate or close."""
        normalized: set[str] = set()
        for raw in origins:
            parsed = urlparse(str(raw or "").strip())
            if parsed.scheme and parsed.netloc:
                normalized.add(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
        self._protected_origins = normalized

    def is_protected_url(self, url: str) -> bool:
        """Return True if url belongs to a protected origin (such as the Agent's own Web Chat UI)."""
        if not self._protected_origins or not url:
            return False
        parsed = urlparse(str(url).strip())
        if not parsed.scheme or not parsed.netloc:
            return False
        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        return origin in self._protected_origins

    def _controllable_pages(self) -> list[Page]:
        """Return open non-closed pages excluding any protected Web UI tabs."""
        if self._context is None:
            return []
        return [
            p
            for p in self._context.pages
            if not p.is_closed() and not self.is_protected_url(str(getattr(p, "url", "") or ""))
        ]

    @property
    def connection_mode(self) -> Optional[str]:
        return self._mode

    @property
    def cdp_endpoint(self) -> str:
        return self._cdp_endpoint

    def _ensure_playwright(self) -> Playwright:
        if self._playwright is None:
            self._playwright = sync_playwright().start()
        return self._playwright

    def attach_cdp(
        self,
        port: Optional[int] = None,
        endpoint_url: Optional[str] = None,
    ) -> bool:
        """Attempt to attach via CDP to a local port or remote http/https/ws/wss endpoint."""
        remote_url = (endpoint_url if endpoint_url is not None else self.settings.cdp_url).strip()
        target_port = port if port is not None else self.settings.cdp_port

        if remote_url:
            parsed = urlparse(remote_url)
            if parsed.scheme.lower() not in {"http", "https", "ws", "wss"} or not parsed.netloc:
                raise ValueError(f"Unsupported CDP endpoint URL: {remote_url!r}")
            if not _is_cdp_endpoint_ready(remote_url):
                return False
            endpoint = remote_url.rstrip("/")
        else:
            if not _is_cdp_http_ready(target_port):
                return False
            endpoint = f"http://127.0.0.1:{target_port}"

        pw = self._ensure_playwright()
        try:
            self._browser = pw.chromium.connect_over_cdp(endpoint, timeout=10000)
        except Exception as exc:
            hint = (
                f"Fix: Verify the remote browser is running with --remote-debugging-port and reachable at {endpoint}."
                if remote_url
                else "This usually happens when Edge's built-in New Tab page (edge://newtab/) or an extension blocks CDP.\n"
                "Fix: Close the Agent-Ready Edge window and run run_agent.bat again."
            )
            raise CDPAttachError(
                f"A browser is reachable at {endpoint}, but Playwright timed out attaching ({type(exc).__name__}).\n"
                f"{hint}"
            ) from exc

        contexts = self._browser.contexts
        if contexts:
            self._context = contexts[0]
        else:
            self._context = self._browser.new_context(viewport=None)
        self._mode = "attach"
        self._cdp_endpoint = endpoint
        return True

    def launch_persistent(self, browser_type: Optional[BrowserType] = None) -> None:
        """Launch a visible browser with a dedicated persistent user profile folder."""
        btype: BrowserType = browser_type or self.settings.default_browser
        pw = self._ensure_playwright()

        profile_dir = self.settings.profiles_dir / btype
        profile_dir.mkdir(parents=True, exist_ok=True)

        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": False,
            "slow_mo": self.settings.action_slow_mo_ms,
            "viewport": None,
            "args": [
                "--disable-background-mode",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        }
        if btype == "edge":
            launch_kwargs["channel"] = "msedge"
        elif btype == "chrome":
            launch_kwargs["channel"] = "chrome"

        try:
            self._context = pw.chromium.launch_persistent_context(**launch_kwargs)
        except PlaywrightError as exc:
            msg = str(exc)
            if "existing browser session" in msg.lower() or "already in use" in msg.lower():
                raise RuntimeError(
                    f"Another {btype} window is already using the agent profile ({profile_dir}).\n"
                    "Fix: Close that Agent-Ready browser window and run run_agent.bat again."
                ) from exc
            raise
        self._mode = "launch"

    def list_tabs(self) -> list[dict[str, Any]]:
        """Return 1-based metadata for open controllable pages (excluding protected Web UI tabs)."""
        if self._context is None:
            return []
        tabs: list[dict[str, Any]] = []
        pages = self._controllable_pages()
        for idx, page in enumerate(pages, start=1):
            try:
                title = page.title() or "(untitled)"
            except Exception:
                title = "(loading...)"
            tabs.append(
                {
                    "index": idx,
                    "title": title,
                    "url": page.url or "about:blank",
                    "active": page == self.active_page,
                }
            )
        return tabs

    def select_tab(self, index: int) -> None:
        """Select a 1-based controllable open tab as the active scoped tab."""
        if self._context is None:
            raise RuntimeError("Browser context is not connected.")
        pages = self._controllable_pages()
        if index < 1 or index > len(pages):
            raise ValueError(f"Tab index {index} out of range (1..{len(pages)}).")
        page = pages[index - 1]
        page.bring_to_front()
        self.active_page = page
        if page not in self.allowed_pages:
            self.allowed_pages.append(page)

    def open_new_tab(self, url: Optional[str] = None) -> Page:
        """Open a new scoped automation tab and optionally navigate to a URL."""
        if self._context is None:
            raise RuntimeError("Browser context is not connected.")
        if url and self.is_protected_url(url):
            raise ValueError("Cannot open a controllable automation tab to the protected Web UI origin.")
        page = self._context.new_page()
        page.bring_to_front()
        self.active_page = page
        self.allowed_pages.append(page)
        if url:
            ok, detail = _navigate_gracefully(page, url)
            if not ok:
                raise RuntimeError(detail)
        return page

    def _attach_dialog_listener(self, page: Any) -> None:
        """Attach a one-time Playwright listener to capture native JS alert/confirm/prompt dialogs."""
        pid = id(page)
        if pid in self._dialog_listener_pages or not hasattr(page, "on"):
            return
        self._dialog_listener_pages.add(pid)

        def _on_dialog(dialog: Any) -> None:
            dtype = str(getattr(dialog, "type", "alert") or "alert").lower()
            dmsg = str(getattr(dialog, "message", "") or "")
            action_taken = "accepted"
            try:
                if dtype == "alert" or self.settings.trust_mode == "turbo":
                    dialog.accept()
                    action_taken = "accepted"
                else:
                    dialog.dismiss()
                    action_taken = "dismissed"
            except Exception:
                action_taken = "observed"
            self._pending_dialogs.append(
                {"type": dtype, "message": dmsg[:500], "action": action_taken}
            )
            if len(self._pending_dialogs) > 10:
                self._pending_dialogs.pop(0)

        try:
            page.on("dialog", _on_dialog)
        except Exception:
            pass

    def pop_dialogs(self) -> list[dict[str, str]]:
        """Return and clear any native JS alert/confirm/prompt dialogs captured since the last turn."""
        items = list(self._pending_dialogs)
        self._pending_dialogs.clear()
        return items

    def capture_viewport_jpeg(self, quality: int = 60) -> bytes:
        """Capture a compressed JPEG screenshot of the current viewport for on-demand inspect_visual."""
        page = self.get_active_page()
        bounded_quality = max(20, min(90, int(quality)))
        return bytes(page.screenshot(type="jpeg", quality=bounded_quality, full_page=False))

    def get_active_page(self) -> Page:
        """Return the currently scoped active page (never a protected Web UI tab)."""
        if self.active_page is None or self.active_page.is_closed():
            if self._context is not None:
                controllable = self._controllable_pages()
                if controllable:
                    self.active_page = controllable[-1]
                else:
                    return self.open_new_tab()
            else:
                raise RuntimeError("No active browser tab is available.")
        if self.is_protected_url(str(getattr(self.active_page, "url", "") or "")):
            controllable = self._controllable_pages()
            if controllable:
                self.active_page = controllable[-1]
            else:
                return self.open_new_tab()
        self._attach_dialog_listener(self.active_page)
        return self.active_page

    def send_cdp(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Execute a raw Chrome DevTools Protocol (CDP) command on the active page."""
        cleaned_method = (method or "").strip()
        if not cleaned_method:
            raise ValueError("CDP method name cannot be empty.")
        page = self.get_active_page()
        cdp_session = page.context.new_cdp_session(page)
        try:
            res = cdp_session.send(cleaned_method, params or {})
            return dict(res) if isinstance(res, dict) else {"result": res}
        finally:
            try:
                cdp_session.detach()
            except Exception:
                pass

    def execute_js(
        self,
        script: str,
        *,
        frame_url_contains: Optional[str] = None,
        max_result_chars: int = 4000,
    ) -> tuple[bool, str]:
        """Directly execute JavaScript in the active page or matching iframe and return JSON output."""
        raw_script = (script or "").strip()
        if not raw_script:
            return False, "JavaScript snippet cannot be empty."

        page = self.get_active_page()
        target: Any = page
        if frame_url_contains:
            needle = frame_url_contains.strip().lower()
            matched_frame = None
            for fr in getattr(page, "frames", []) or []:
                try:
                    if hasattr(fr, "is_detached") and fr.is_detached():
                        continue
                except Exception:
                    continue
                if needle in str(getattr(fr, "url", "") or "").lower():
                    matched_frame = fr
                    break
            if matched_frame is None:
                return False, f"No iframe matching {frame_url_contains!r} found."
            target = matched_frame

        try:
            if raw_script.startswith(("(", "async ", "function")):
                value = target.evaluate(raw_script)
            else:
                try:
                    value = target.evaluate(f"() => {{ return ({raw_script}); }}")
                except Exception as expr_exc:
                    if "syntaxerror" in str(expr_exc).lower() or "unexpected" in str(expr_exc).lower():
                        value = target.evaluate(f"() => {{ {raw_script} }}")
                    else:
                        raise
        except Exception as exc:
            if is_navigation_context_error(exc):
                raise StaleElementError(f"Page navigated during JS execution: {exc}") from exc
            return False, f"JS execution error: {exc}"

        serialized = json.dumps(value, ensure_ascii=False, default=str)
        if len(serialized) > max_result_chars:
            serialized = serialized[: max_result_chars - 3] + "..."
        return True, serialized

    def _locate_agent_element(self, page: Page, element_id: int) -> tuple[Any, Any]:
        """Find [data-agent-id=element_id] across the main page and any live child iframes."""
        sel = f'[data-agent-id="{element_id}"]'
        main_owner = getattr(page, "main_frame", None) or page
        main_loc = page.locator(sel).first
        if main_loc.count() > 0:
            return main_loc, main_owner

        for fr in getattr(page, "frames", []) or []:
            if fr == main_owner:
                continue
            try:
                if hasattr(fr, "is_detached") and fr.is_detached():
                    continue
                floc = fr.locator(sel).first
                if floc.count() > 0:
                    return floc, fr
            except Exception:
                continue

        raise StaleElementError(
            f"Element [{element_id}] was not found on the page or its iframes."
        )

    def highlight_element(self, element_id: int, duration_ms: Optional[int] = None) -> None:
        """Briefly draw a bright outline around [data-agent-id=element_id] in a single RPC."""
        page = self.get_active_page()
        wait_ms = self.settings.highlight_ms if duration_ms is None else duration_ms
        locator, _owner = self._locate_agent_element(page, element_id)
        if wait_ms <= 0:
            return

        try:
            locator.evaluate(
                """(el, ms) => {
                    el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
                    const prevOutline = el.style.outline || '';
                    const prevOffset = el.style.outlineOffset || '';
                    el.style.outline = '3px solid #ff5722';
                    el.style.outlineOffset = '2px';
                    window.setTimeout(() => {
                        el.style.outline = prevOutline;
                        el.style.outlineOffset = prevOffset;
                    }, ms);
                }""",
                wait_ms,
            )
            page.wait_for_timeout(wait_ms)
        except PlaywrightTimeoutError as exc:
            raise StaleElementError(f"Timed out locating element [{element_id}].") from exc
        except PlaywrightError as exc:
            if (
                "not attached" in str(exc).lower()
                or "waiting for selector" in str(exc).lower()
                or is_navigation_context_error(exc)
            ):
                raise StaleElementError(f"Element [{element_id}] became stale.") from exc

    def execute_action(self, action: dict[str, Any]) -> tuple[bool, str]:
        """Execute a single validated browser action and return (ok, detail_or_error)."""
        page = self.get_active_page()
        tool = str(action.get("tool", "")).lower()

        if tool == "goto":
            url = str(action.get("url") or "").strip()
            if self.is_protected_url(url):
                return False, "Cannot navigate the automation tab to the protected Web UI origin."
            return _navigate_gracefully(page, url)

        if tool == "open_tab":
            url = str(action.get("url") or "").strip() or None
            try:
                new_page = self.open_new_tab(url)
                return True, f"Opened new tab ({new_page.url})"
            except Exception as exc:
                return False, f"Failed to open tab: {exc}"

        if tool == "switch_tab":
            try:
                tab_index = int(action["tab_index"])
                self.select_tab(tab_index)
                active = self.get_active_page()
                return True, f"Switched to tab [{tab_index}] ({active.url})"
            except Exception as exc:
                return False, f"Failed to switch tab: {exc}"

        if tool == "scroll":
            direction = str(action.get("direction") or "down").lower()
            factor = -0.75 if direction == "up" else 0.75
            target_elem_id = action.get("element_id")
            try:
                if target_elem_id is not None:
                    locator, _owner = self._locate_agent_element(page, int(target_elem_id))
                    locator.evaluate(
                        """(el, f) => {
                            let node = el;
                            while (node && node !== document.body && node.scrollHeight <= node.clientHeight + 10) {
                                node = node.parentElement;
                            }
                            const scroller = (node && node.scrollHeight > node.clientHeight + 10) ? node : el;
                            scroller.scrollBy(0, Math.floor((scroller.clientHeight || window.innerHeight) * f));
                        }""",
                        factor,
                    )
                    page.wait_for_timeout(120)
                    return True, f"Scrolled container [{target_elem_id}] {direction}"

                scrolled_target = str(
                    page.evaluate(
                        """(f) => {
                            const beforeY = window.scrollY;
                            window.scrollBy(0, Math.floor(window.innerHeight * f));
                            if (window.scrollY !== beforeY) return 'window';
                            // Fallback for SPAs (Messenger, Slack, Gmail) where a sidebar/pane scrolls instead of window
                            const candidates = Array.from(document.querySelectorAll('div, aside, section, main, ul, [role="grid"], [role="listbox"], [role="navigation"]'))
                              .filter(el => {
                                const st = window.getComputedStyle(el);
                                if (!st || !/(auto|scroll)/.test(st.overflowY)) return false;
                                const r = el.getBoundingClientRect();
                                return r.width >= 150 && r.height >= 150 && el.scrollHeight > el.clientHeight + 20;
                              })
                              .sort((a, b) => (b.clientHeight * b.clientWidth) - (a.clientHeight * a.clientWidth));
                            for (const c of candidates) {
                              const prev = c.scrollTop;
                              c.scrollBy(0, Math.floor(c.clientHeight * f));
                              if (c.scrollTop !== prev) return 'container';
                            }
                            return 'window';
                        }""",
                        factor,
                    )
                )
                page.wait_for_timeout(120)
                return True, f"Scrolled {scrolled_target} {direction}"
            except Exception as exc:
                return False, f"Failed to scroll {direction}: {exc}"

        if tool == "press_key":
            key = str(action.get("key") or "").strip()
            if not key:
                return False, "Key name cannot be empty in press_key."
            try:
                page.keyboard.press(key)
                if self.settings.post_click_wait_ms > 0:
                    page.wait_for_timeout(self.settings.post_click_wait_ms)
                return True, f"Pressed key {key!r}"
            except Exception as exc:
                return False, f"Failed to press key {key!r}: {exc}"

        if tool == "click":
            element_id = int(action["element_id"])
            self.highlight_element(element_id)
            locator, owner = self._locate_agent_element(page, element_id)
            try:
                # For custom-styled radio/checkbox controls (e.g. surveys/LMS),
                # a <label> often sits on top of the <input> and intercepts pointer events.
                click_target = locator
                meta = locator.evaluate(
                    """(el) => {
                        const tag = el.tagName.toLowerCase();
                        const type = (el.type || '').toLowerCase();
                        const isCheckable = tag === 'input' && (type === 'radio' || type === 'checkbox');
                        if (!isCheckable) return { isCheckable: false, useLabel: false, elemId: '' };
                        const rect = el.getBoundingClientRect();
                        const cx = rect.left + rect.width / 2;
                        const cy = rect.top + rect.height / 2;
                        const hit = document.elementFromPoint(cx, cy);
                        const coveredByLabel = Boolean(hit && hit !== el && hit.closest('label'));
                        return { isCheckable: true, useLabel: coveredByLabel, elemId: el.id || '' };
                    }"""
                )
                if meta.get("isCheckable") and meta.get("useLabel"):
                    elem_html_id = str(meta.get("elemId") or "")
                    if elem_html_id:
                        lbl = owner.locator(f'label[for="{elem_html_id}"]').first
                        if lbl.count() > 0:
                            click_target = lbl
                    if click_target is locator:
                        anc_lbl = locator.locator("xpath=ancestor::label[1]").first
                        if anc_lbl.count() > 0:
                            click_target = anc_lbl

                try:
                    click_target.click(timeout=4000)
                except PlaywrightTimeoutError as exc:
                    if "intercepts pointer events" in str(exc).lower():
                        # Fallback: try associated label if not already tried, else force click
                        recovered = False
                        elem_html_id = str(meta.get("elemId") or "")
                        if click_target is locator and elem_html_id:
                            lbl = owner.locator(f'label[for="{elem_html_id}"]').first
                            if lbl.count() > 0:
                                try:
                                    lbl.click(timeout=2000)
                                    recovered = True
                                except Exception:
                                    recovered = False
                        if not recovered:
                            locator.click(force=True, timeout=3000)
                    else:
                        raise

                if self.settings.post_click_wait_ms > 0:
                    page.wait_for_timeout(self.settings.post_click_wait_ms)
                return True, f"Clicked [{element_id}]"
            except PlaywrightTimeoutError as exc:
                return False, f"Timed out clicking [{element_id}]: {exc}"
            except PlaywrightError as exc:
                if "detached" in str(exc).lower() or is_navigation_context_error(exc):
                    raise StaleElementError(f"Element [{element_id}] detached during click.") from exc
                return False, f"Error clicking [{element_id}]: {exc}"

        if tool == "type":
            element_id = int(action["element_id"])
            text = str(action.get("text") or "")
            press_enter = bool(action.get("press_enter", False))
            clear_first = bool(action.get("clear_first", False))
            self.highlight_element(element_id)
            locator, _owner = self._locate_agent_element(page, element_id)
            try:
                elem_kind = locator.evaluate(
                    """(el) => ({
                        tag: el.tagName.toLowerCase(),
                        type: (el.type || '').toLowerCase(),
                        role: (el.getAttribute('role') || '').toLowerCase(),
                        ariaLabel: (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('aria-placeholder') || '').toLowerCase(),
                        ariaMultiline: el.getAttribute('aria-multiline') === 'true',
                        isContentEditable: Boolean(el.isContentEditable),
                        isRichCanvas: Boolean(
                            el.isContentEditable ||
                            el.id === 'WACViewPanel_EditingElement' ||
                            el.classList.contains('EditingSurface') ||
                            (el.getAttribute('role') || '').toLowerCase() === 'document'
                        )
                    })"""
                )

                def _type_multiline(raw_text: str) -> None:
                    lines = raw_text.replace("\r\n", "\n").split("\n")
                    for idx, line in enumerate(lines):
                        if line:
                            page.keyboard.type(line, delay=5)
                        if idx < len(lines) - 1:
                            page.keyboard.press("Enter")

                is_rich_editor = elem_kind.get("tag") not in {"input", "textarea"} and (
                    elem_kind.get("isRichCanvas")
                    or elem_kind.get("ariaMultiline")
                    or elem_kind.get("role") == "textbox"
                )

                if elem_kind.get("tag") == "input" and elem_kind.get("type") == "range":
                    locator.evaluate(
                        """(el, val) => {
                            const setter = Object.getOwnPropertyDescriptor(
                                window.HTMLInputElement.prototype, 'value'
                            )?.set;
                            if (setter) setter.call(el, val);
                            else el.value = val;
                            el.dispatchEvent(new Event('input', { bubbles: true }));
                            el.dispatchEvent(new Event('change', { bubbles: true }));
                        }""",
                        text,
                    )
                elif is_rich_editor:
                    try:
                        locator.click(timeout=5000)
                    except PlaywrightTimeoutError as exc:
                        if "intercepts pointer events" in str(exc).lower():
                            locator.click(force=True, timeout=3000)
                        else:
                            raise
                    if clear_first:
                        page.keyboard.press("Control+A")
                        page.keyboard.press("Backspace")
                    else:
                        page.keyboard.press("Control+End")
                    _type_multiline(text)
                else:
                    try:
                        locator.fill(text, timeout=6000)
                    except PlaywrightError as fill_exc:
                        if "not an <input>" in str(fill_exc) or "cannot be filled" in str(fill_exc):
                            locator.click(timeout=4000)
                            _type_multiline(text)
                        else:
                            raise
                if press_enter:
                    page.keyboard.press("Enter")
                    if self.settings.post_click_wait_ms > 0:
                        page.wait_for_timeout(self.settings.post_click_wait_ms)
                elif self.settings.post_click_wait_ms > 0 and (
                    elem_kind.get("role") in {"searchbox", "combobox"}
                    or elem_kind.get("type") == "search"
                    or "search" in str(elem_kind.get("ariaLabel") or "")
                ):
                    # Allow async SPA search dropdowns (e.g. Messenger contact search) to populate
                    page.wait_for_timeout(min(1500, max(1200, self.settings.post_click_wait_ms * 4)))
                return True, f"Typed into [{element_id}]" + (" + Enter" if press_enter else "")
            except PlaywrightTimeoutError as exc:
                return False, f"Timed out typing into [{element_id}]: {exc}"
            except PlaywrightError as exc:
                if "detached" in str(exc).lower() or is_navigation_context_error(exc):
                    raise StaleElementError(f"Element [{element_id}] detached during type.") from exc
                return False, f"Error typing into [{element_id}]: {exc}"

        if tool == "select":
            element_id = int(action["element_id"])
            value = str(action.get("value") or "")
            self.highlight_element(element_id)
            locator, owner = self._locate_agent_element(page, element_id)
            try:
                tag = str(locator.evaluate("el => el.tagName.toLowerCase()"))
                if tag == "select":
                    try:
                        locator.select_option(label=value, timeout=3000)
                    except Exception:
                        try:
                            locator.select_option(value=value, timeout=3000)
                        except Exception:
                            matched_val = locator.evaluate(
                                """(el, target) => {
                                    const norm = target.trim().toLowerCase();
                                    const opts = Array.from(el.options || []);
                                    const exact = opts.find(o => (o.text || '').trim().toLowerCase() === norm || (o.value || '').trim().toLowerCase() === norm);
                                    if (exact) return exact.value;
                                    const partial = opts.find(o => (o.text || '').toLowerCase().includes(norm));
                                    return partial ? partial.value : null;
                                }""",
                                value,
                            )
                            if matched_val is None:
                                raise ValueError(f"Option {value!r} not found in <select>.")
                            locator.select_option(value=str(matched_val), timeout=3000)
                    return True, f"Selected {value!r} on [{element_id}]"

                # Custom dropdown / combobox component (MUI, Radix, AntD, Bootstrap, Headless UI)
                if locator.get_attribute("aria-expanded") != "true":
                    locator.click(timeout=4000)
                    page.wait_for_timeout(200)

                option_js = """(target) => {
                            const norm = target.trim().toLowerCase();
                            const candidates = Array.from(
                                document.querySelectorAll('[role="option"], [role="menuitem"], [role="menuitemradio"], [role="listbox"] li, [data-value]')
                            ).filter(el => {
                                const st = window.getComputedStyle(el);
                                const r = el.getBoundingClientRect();
                                return st && st.display !== 'none' && st.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                            });
                            const getTxt = (el) => ((el.getAttribute('aria-label') || el.innerText || el.getAttribute('data-value') || '').replace(/\\s+/g, ' ').trim().toLowerCase());
                            const chosen = candidates.find(el => getTxt(el) === norm)
                                || candidates.find(el => getTxt(el).includes(norm));
                            if (!chosen) return false;
                            chosen.scrollIntoView({ block: 'nearest' });
                            chosen.click();
                            return true;
                        }"""
                option_clicked = bool(owner.evaluate(option_js, value))
                if (
                    not option_clicked
                    and owner is not page
                    and owner is not getattr(page, "main_frame", None)
                ):
                    option_clicked = bool(page.evaluate(option_js, value))
                if not option_clicked:
                    return False, f"Opened custom dropdown [{element_id}], but option {value!r} was not found."
                if self.settings.post_click_wait_ms > 0:
                    page.wait_for_timeout(self.settings.post_click_wait_ms)
                return True, f"Selected {value!r} on custom dropdown [{element_id}]"
            except Exception as exc:
                return False, f"Failed to select {value!r} on [{element_id}]: {exc}"

        if tool == "run_js":
            return self.execute_js(
                str(action.get("script") or ""),
                frame_url_contains=action.get("frame_url_contains"),
            )

        return False, f"Unsupported browser tool: {tool!r}"

    def close(self) -> None:
        """Cleanly disconnect Playwright without closing user's attached browser."""
        try:
            if self._mode == "launch" and self._context is not None:
                self._context.close()
        except Exception:
            pass
        finally:
            self._context = None
            self._browser = None
            if self._playwright is not None:
                try:
                    self._playwright.stop()
                except Exception:
                    pass
                self._playwright = None
