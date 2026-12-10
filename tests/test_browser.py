"""Unit tests for CDP attach error handling in browser.py."""

import pytest

import browser as browser_mod
from browser import BrowserController, CDPAttachError
from config import Settings


def test_attach_cdp_returns_false_when_port_not_listening(monkeypatch):
    monkeypatch.setattr(browser_mod, "_is_cdp_http_ready", lambda port, timeout=1.5: False)
    controller = BrowserController(Settings(cdp_port=9222))
    assert controller.attach_cdp(9222) is False


def test_attach_cdp_raises_when_cdp_endpoint_ready_but_handshake_times_out(monkeypatch):
    monkeypatch.setattr(browser_mod, "_is_cdp_http_ready", lambda port, timeout=1.5: True)

    class _FakeChromium:
        def connect_over_cdp(self, endpoint, timeout=10000):
            raise TimeoutError("Timeout 10000ms exceeded")

    class _FakePlaywright:
        chromium = _FakeChromium()

        def stop(self):
            pass

    controller = BrowserController(Settings(cdp_port=9222))
    controller._playwright = _FakePlaywright()  # type: ignore[assignment]

    with pytest.raises(CDPAttachError) as exc_info:
        controller.attach_cdp(9222)
    assert "9222" in str(exc_info.value)
    assert "run_agent.bat" in str(exc_info.value)


def test_click_handles_label_intercepted_radio_button():
    from playwright.sync_api import sync_playwright
    from distiller import PageDistiller

    html = """
    <!doctype html>
    <html>
    <head>
      <style>
        .choice { position: relative; display: inline-block; width: 160px; height: 40px; }
        .choice input[type="radio"] { position: absolute; inset: 0; width: 100%; height: 100%; z-index: 1; }
        .choice label { position: absolute; inset: 0; z-index: 2; background: #eee; display: flex; align-items: center; padding-left: 12px; cursor: pointer; }
      </style>
    </head>
    <body>
      <main>
        <div class="choice">
          <input value="3" type="radio" name="answer" id="answer_3">
          <label for="answer_3">Often</label>
        </div>
      </main>
    </body>
    </html>
    """
    settings = Settings(highlight_ms=0, post_click_wait_ms=0)
    distiller = PageDistiller()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.set_content(html)

        snap = distiller.distill(page)
        radio = next(el for el in snap.elements if el.label == "Often")

        controller = BrowserController(settings)
        controller.active_page = page
        ok, detail = controller.execute_action({"tool": "click", "element_id": radio.id})

        assert ok is True, detail
        assert page.locator("#answer_3").is_checked() is True
        browser.close()


def test_custom_combobox_select_and_range_slider_and_sr_only_radio():
    from playwright.sync_api import sync_playwright
    from distiller import PageDistiller

    html = """
    <!doctype html>
    <html>
    <head>
      <style>
        .sr-only { opacity: 0; width: 0; height: 0; position: absolute; }
        .card { display: inline-block; width: 140px; height: 40px; background: #ddd; cursor: pointer; }
        #combo { width: 180px; height: 36px; border: 1px solid #333; cursor: pointer; }
        #listbox { display: none; border: 1px solid #666; width: 180px; }
        #listbox.open { display: block; }
        [role="option"] { padding: 6px; cursor: pointer; }
      </style>
    </head>
    <body>
      <main>
        <input id="r_often" type="radio" name="sat" class="sr-only">
        <label for="r_often" class="card">Often Card</label>

        <div id="combo" role="combobox" aria-expanded="false" aria-label="Satisfaction">Select one</div>
        <div id="listbox" role="listbox">
          <div role="option" onclick="pick('Rarely')">Rarely</div>
          <div role="option" onclick="pick('Often')">Often</div>
        </div>

        <input id="slider" type="range" min="0" max="100" value="20" aria-label="Rating">
        <span id="slider_out">20</span>
      </main>
      <script>
        document.getElementById('combo').addEventListener('click', () => {
          const lb = document.getElementById('listbox');
          lb.classList.add('open');
          document.getElementById('combo').setAttribute('aria-expanded', 'true');
        });
        function pick(val) {
          document.getElementById('combo').innerText = val;
          document.getElementById('combo').dataset.chosen = val;
          document.getElementById('listbox').classList.remove('open');
        }
        document.getElementById('slider').addEventListener('change', (e) => {
          document.getElementById('slider_out').innerText = e.target.value;
        });
      </script>
    </body>
    </html>
    """
    settings = Settings(highlight_ms=0, post_click_wait_ms=0)
    distiller = PageDistiller()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)

        snap = distiller.distill(page)
        by_label = {el.label: el for el in snap.elements}

        controller = BrowserController(settings)
        controller.active_page = page

        # 1. Click hidden sr-only radio via its visible card label
        ok1, _ = controller.execute_action({"tool": "click", "element_id": by_label["Often Card"].id})
        assert ok1 is True
        assert page.locator("#r_often").is_checked() is True

        # 2. Select option on custom ARIA combobox
        ok2, _ = controller.execute_action({"tool": "select", "element_id": by_label["Satisfaction"].id, "value": "Often"})
        assert ok2 is True
        assert page.locator("#combo").get_attribute("data-chosen") == "Often"

        # 3. Set value on range slider and verify change event fired
        ok3, _ = controller.execute_action({"tool": "type", "element_id": by_label["Rating"].id, "text": "85"})
        assert ok3 is True
        assert page.locator("#slider_out").inner_text() == "85"

        browser.close()


def test_browser_clicks_and_types_multiline_inside_iframe_editor():
    from playwright.sync_api import sync_playwright
    from distiller import PageDistiller

    iframe_doc = (
        "<!doctype html><html><body>"
        "<button id='btn_bold' type='button' "
        "onclick='this.dataset.clicked=&quot;yes&quot;'>Bold</button>"
        "<div id='WACViewPanel_EditingElement' role='textbox' aria-multiline='true' "
        "aria-label='Document Canvas' contenteditable='true' "
        "style='width:800px;height:400px;border:1px solid #ccc;'></div>"
        "</body></html>"
    )
    outer_html = f"""
    <!doctype html>
    <html>
    <head><title>Word Online Shell</title></head>
    <body>
      <iframe id="WacFrame_Word_0" style="width:1000px;height:600px;border:0;" srcdoc="{iframe_doc}"></iframe>
    </body>
    </html>
    """
    settings = Settings(highlight_ms=0, post_click_wait_ms=0)
    distiller = PageDistiller()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(outer_html)
        page.wait_for_timeout(150)

        snap = distiller.distill(page)
        by_label = {el.label: el for el in snap.elements}

        controller = BrowserController(settings)
        controller.active_page = page

        # 1. Click Ribbon button inside the iframe
        ok1, d1 = controller.execute_action({"tool": "click", "element_id": by_label["Bold"].id})
        assert ok1 is True, d1
        frame_loc = page.frame_locator("#WacFrame_Word_0")
        assert frame_loc.locator("#btn_bold").get_attribute("data-clicked") == "yes"

        # 2. Type multiline text inside the iframe document canvas
        doc_id = by_label["Document Canvas"].id
        ok2, d2 = controller.execute_action(
            {"tool": "type", "element_id": doc_id, "text": "Title Line\nSecond paragraph"}
        )
        assert ok2 is True, d2
        editor_text = frame_loc.locator("#WACViewPanel_EditingElement").inner_text()
        assert "Title Line" in editor_text
        assert "Second paragraph" in editor_text

        # 3. Consecutive type appends without wiping existing paragraphs
        ok3, d3 = controller.execute_action(
            {"tool": "type", "element_id": doc_id, "text": "\nThird paragraph"}
        )
        assert ok3 is True, d3
        editor_text_after = frame_loc.locator("#WACViewPanel_EditingElement").inner_text()
        assert "Title Line" in editor_text_after
        assert "Second paragraph" in editor_text_after
        assert "Third paragraph" in editor_text_after

        # 4. clear_first=True replaces existing content cleanly
        ok4, d4 = controller.execute_action(
            {"tool": "type", "element_id": doc_id, "text": "Fresh draft", "clear_first": True}
        )
        assert ok4 is True, d4
        replaced_text = frame_loc.locator("#WACViewPanel_EditingElement").inner_text().strip()
        assert "Fresh draft" in replaced_text
        assert "Title Line" not in replaced_text

        browser.close()


def test_remote_cdp_endpoint_attach(monkeypatch):
    monkeypatch.setattr(browser_mod, "_is_cdp_endpoint_ready", lambda ep, timeout=1.5: True)

    seen_endpoints = []

    class _FakeBrowser:
        contexts = [type("_FakeContext", (), {})()]

    class _FakeChromium:
        def connect_over_cdp(self, endpoint, timeout=10000):
            seen_endpoints.append(endpoint)
            return _FakeBrowser()

    class _FakePlaywright:
        chromium = _FakeChromium()

        def stop(self):
            pass

    controller = BrowserController(Settings(cdp_url="http://192.168.1.50:9222/"))
    controller._playwright = _FakePlaywright()  # type: ignore[assignment]

    assert controller.attach_cdp() is True
    assert controller.cdp_endpoint == "http://192.168.1.50:9222"
    assert seen_endpoints == ["http://192.168.1.50:9222"]


def test_direct_js_execution_and_cdp_session_on_live_edge():
    import json
    from playwright.sync_api import sync_playwright

    iframe_html = "<!doctype html><html><body><p id='inner'>Inside Frame</p></body></html>"
    outer_html = f"""
    <!doctype html>
    <html>
    <head><title>JS and CDP Test Page</title></head>
    <body>
      <h1>Hello CDP</h1>
      <iframe name="child_frame" srcdoc="{iframe_html}"></iframe>
    </body>
    </html>
    """
    settings = Settings(highlight_ms=0, post_click_wait_ms=0)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.set_content(outer_html)
        page.wait_for_timeout(120)

        controller = BrowserController(settings)
        controller.active_page = page

        # 1. Direct JS expression & multi-statement block
        ok1, res1 = controller.execute_action({"tool": "run_js", "script": "document.title"})
        assert ok1 is True, res1
        assert json.loads(res1) == "JS and CDP Test Page"

        ok2, res2 = controller.execute_js("const a = 4; const b = 5; return {sum: a + b};")
        assert ok2 is True, res2
        assert json.loads(res2) == {"sum": 9}

        # 2. Direct JS inside matching iframe
        ok3, res3 = controller.execute_js(
            "document.getElementById('inner').textContent",
            frame_url_contains="srcdoc",
        )
        assert ok3 is True, res3
        assert json.loads(res3) == "Inside Frame"

        # 3. Raw CDP session command
        cdp_res = controller.send_cdp("Runtime.evaluate", {"expression": "6 * 7", "returnByValue": True})
        assert cdp_res["result"]["value"] == 42

        browser.close()


def test_browser_scrolls_sidebar_container_and_press_key_escape():
    from playwright.sync_api import sync_playwright

    rows_html = "\n".join(f"<div style='height:80px;'>Chat {i}</div>" for i in range(1, 25))
    html = f"""
    <!doctype html>
    <html>
    <head>
      <style>
        html, body {{ margin: 0; height: 100%; overflow: hidden; }}
        #sidebar {{ width: 320px; height: 500px; overflow-y: auto; border: 1px solid #ccc; }}
      </style>
    </head>
    <body>
      <aside id="sidebar">{rows_html}</aside>
      <div id="overlay" data-open="yes">Blocking Modal</div>
      <script>
        document.addEventListener('keydown', (e) => {{
          if (e.key === 'Escape') {{
            document.getElementById('overlay').dataset.open = 'no';
          }}
        }});
      </script>
    </body>
    </html>
    """
    settings = Settings(highlight_ms=0, post_click_wait_ms=0)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1000, "height": 600})
        page.set_content(html)

        controller = BrowserController(settings)
        controller.active_page = page

        ok_scroll, detail_scroll = controller.execute_action({"tool": "scroll", "direction": "down"})
        assert ok_scroll is True, detail_scroll
        assert "container" in detail_scroll
        assert page.evaluate("document.getElementById('sidebar').scrollTop") > 0

        ok_key, detail_key = controller.execute_action({"tool": "press_key", "key": "Escape"})
        assert ok_key is True, detail_key
        assert page.locator("#overlay").get_attribute("data-open") == "no"

        browser.close()


def test_browser_captures_native_js_confirm_dialog_without_hanging():
    from playwright.sync_api import sync_playwright
    from distiller import PageDistiller

    html = """
    <!doctype html>
    <html>
    <body>
      <button id="del_btn" type="button" onclick="window.__ans = confirm('Install this add-on?')">Trigger Confirm</button>
    </body>
    </html>
    """
    settings = Settings(highlight_ms=0, post_click_wait_ms=0, trust_mode="balanced")
    distiller = PageDistiller()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.set_content(html)

        controller = BrowserController(settings)
        controller.active_page = page
        snap = distiller.distill(page)
        btn = next(el for el in snap.elements if el.label == "Trigger Confirm")

        ok, detail = controller.execute_action({"tool": "click", "element_id": btn.id})
        assert ok is True, detail
        dialogs = controller.pop_dialogs()
        assert len(dialogs) == 1
        assert dialogs[0]["type"] == "confirm"
        assert "Install this add-on?" in dialogs[0]["message"]
        assert dialogs[0]["action"] == "dismissed"

        browser.close()


def test_navigate_gracefully_handles_timeouts_commit_fallback_and_network_errors():
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    from browser import _navigate_gracefully

    # 1. Normal fast load
    class _FastPage:
        url = "about:blank"

        def goto(self, url, wait_until="domcontentloaded", timeout=12000):
            self.url = url

    ok1, msg1 = _navigate_gracefully(_FastPage(), "https://example.com")
    assert ok1 is True
    assert "Navigated to https://example.com" in msg1

    # 2. Timeout after URL committed (slow third-party script spinning) -> graceful success
    class _SpinningPage:
        url = "about:blank"
        waited = 0

        def goto(self, url, wait_until="domcontentloaded", timeout=12000):
            self.url = url
            raise PlaywrightTimeoutError("Timeout 12000ms exceeded")

        def wait_for_timeout(self, ms):
            self.waited += ms

    sp = _SpinningPage()
    ok2, msg2 = _navigate_gracefully(sp, "https://slow-site.example/page")
    assert ok2 is True
    assert "background scripts still loading" in msg2
    assert sp.waited == 400

    # 3. Timeout before commit -> falls back to wait_until='commit'
    class _CommitFallbackPage:
        url = "about:blank"
        calls = []

        def goto(self, url, wait_until="domcontentloaded", timeout=12000):
            self.calls.append(wait_until)
            if wait_until == "domcontentloaded":
                raise PlaywrightTimeoutError("Timeout before commit")
            self.url = url

        def evaluate(self, _expr):
            return "loading"

        def wait_for_timeout(self, _ms):
            pass

    cfp = _CommitFallbackPage()
    ok3, msg3 = _navigate_gracefully(cfp, "https://heavy.example")
    assert ok3 is True
    assert cfp.calls == ["domcontentloaded", "commit"]
    assert "background scripts still loading" in msg3

    # 4. Real network error (non-timeout) -> clean failure
    class _BrokenPage:
        url = "about:blank"

        def goto(self, url, wait_until="domcontentloaded", timeout=12000):
            raise RuntimeError("net::ERR_NAME_NOT_RESOLVED")

    ok4, msg4 = _navigate_gracefully(_BrokenPage(), "https://nonexistent.invalid")
    assert ok4 is False
    assert "ERR_NAME_NOT_RESOLVED" in msg4


def test_launch_persistent_includes_disable_background_mode_flags(tmp_path):
    captured_kwargs = {}

    class _FakeChromium:
        def launch_persistent_context(self, **kwargs):
            captured_kwargs.update(kwargs)
            return object()

    class _FakePW:
        chromium = _FakeChromium()

    settings = Settings(default_browser="edge", profiles_dir=tmp_path / "profiles")
    ctrl = BrowserController(settings)
    ctrl._playwright = _FakePW()  # type: ignore[assignment]
    ctrl.launch_persistent("edge")

    assert "--disable-background-mode" in captured_kwargs["args"]
    assert "--no-first-run" in captured_kwargs["args"]
    assert "--no-default-browser-check" in captured_kwargs["args"]
    assert captured_kwargs["channel"] == "msedge"

