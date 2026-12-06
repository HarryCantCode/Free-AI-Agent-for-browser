"""Playwright integration tests for distiller.py using headless Microsoft Edge."""

from playwright.sync_api import sync_playwright

from distiller import PageDistiller


HTML_FIXTURE = """
<!doctype html>
<html>
<head><title>Quiz Page 1</title></head>
<body>
  <nav><a href="/home">Home Nav</a></nav>
  <main>
    <h1>Question 1: Which protocol is stateless?</h1>
    <p>Choose the best answer below.</p>
    <form>
      <label><input type="radio" name="q1" value="http"> HTTP</label>
      <label><input type="radio" name="q1" value="ftp"> FTP</label>
      <label for="notes">Notes</label>
      <input id="notes" type="text" placeholder="Optional notes" value="test note">
      <input id="secret" type="password" aria-label="Secret Password" value="my-real-pw">
      <select aria-label="Confidence">
        <option value="high">High</option>
        <option value="low">Low</option>
      </select>
      <button type="button" style="display:none">Hidden Button</button>
      <button type="button">Next</button>
    </form>
  </main>
</body>
</html>
"""


def test_distiller_extracts_elements_and_redacts_password():
    distiller = PageDistiller()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.set_content(HTML_FIXTURE)

        snap = distiller.distill(page, max_chars=2500)

        assert snap.title == "Quiz Page 1"
        assert "Question 1: Which protocol is stateless?" in snap.visible_text
        assert snap.flags["has_password_field"] is True
        assert snap.flags["has_captcha"] is False
        assert len(snap.formatted_text) <= 2500

        labels = [el.label for el in snap.elements]
        assert "Hidden Button" not in labels
        assert any("HTTP" in lbl for lbl in labels)
        assert "Next" in labels

        # Password value must be redacted and never exposed
        assert "my-real-pw" not in snap.formatted_text
        pw_elems = [el for el in snap.elements if el.input_type == "password"]
        assert len(pw_elems) == 1
        assert pw_elems[0].value == "[REDACTED]"

        # data-agent-id attributes stamped in live DOM
        next_elem = next(el for el in snap.elements if el.label == "Next")
        assert page.locator(f'[data-agent-id="{next_elem.id}"]').count() == 1

        # Deterministic hash
        snap2 = distiller.distill(page, max_chars=2500)
        assert snap.page_hash == snap2.page_hash

        browser.close()


def test_distiller_prioritizes_gmail_style_dialog_over_150_background_elements():
    distiller = PageDistiller()
    inbox_rows = "\n".join(
        f'<div><button type="button">Inbox Row {i}</button> <a href="#mail{i}">Mail {i}</a></div>'
        for i in range(1, 155)
    )
    html_hidden_dialog = f"""
    <!doctype html>
    <html>
    <head><title>Gmail Inbox</title></head>
    <body>
      <main>
        <div role="button">Compose</div>
        {inbox_rows}
      </main>
      <div role="dialog" style="display:none">
        <input type="text" aria-label="To recipients">
      </div>
    </body>
    </html>
    """
    html_open_dialog = f"""
    <!doctype html>
    <html>
    <head><title>Gmail Inbox</title></head>
    <body>
      <main>
        <div role="button">Compose</div>
        {inbox_rows}
      </main>
      <div role="dialog" aria-label="New Message">
        <h2>New Message</h2>
        <input type="text" aria-label="To recipients">
        <input type="text" aria-label="Subject">
        <div role="textbox" aria-label="Message Body" contenteditable="true"></div>
        <div role="button">Send</div>
      </div>
    </body>
    </html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()

        page.set_content(html_hidden_dialog)
        snap_before = distiller.distill(page, max_chars=5500)

        page.set_content(html_open_dialog)
        snap_after = distiller.distill(page, max_chars=5500)

        assert snap_before.page_hash != snap_after.page_hash
        assert "[DIALOG]" in snap_after.visible_text

        dialog_elems = [el for el in snap_after.elements if el.in_dialog]
        dialog_labels = [el.label for el in dialog_elems]
        assert "To recipients" in dialog_labels
        assert "Subject" in dialog_labels
        assert "Message Body" in dialog_labels
        assert "Send" in dialog_labels

        # Dialog elements must be prioritized at the top (IDs 1..4) ahead of 150+ background rows
        assert all(el.id <= 4 for el in dialog_elems)
        assert "[dialog]" in dialog_elems[0].format_line()

        deep_dialog = distiller.read_page(page, focus="dialog")
        assert "To recipients" in deep_dialog
        assert "Message Body" in deep_dialog
        assert "Inbox Row 100" not in deep_dialog

        browser.close()


def test_distiller_detects_hidden_inputs_custom_tiles_switches_and_shadow_dom():
    distiller = PageDistiller()
    html = """
    <!doctype html>
    <html>
    <head>
      <style>
        .sr-only-radio { opacity: 0; position: absolute; width: 0; height: 0; }
        .pill-label { display: inline-block; padding: 8px 16px; background: #e0f2fe; cursor: pointer; }
        .likert-tile { display: inline-block; width: 120px; height: 38px; cursor: pointer; background: #f3f4f6; }
      </style>
    </head>
    <body>
      <main>
        <!-- Hidden opacity:0 radio paired with visible label -->
        <input id="opt_often" class="sr-only-radio" type="radio" name="freq">
        <label for="opt_often" class="pill-label">Often Pill</label>

        <!-- ARIA switch -->
        <div role="switch" aria-checked="false" aria-label="Dark Mode" style="width:48px;height:24px;"></div>

        <!-- Native accordion -->
        <details>
          <summary style="width:200px;height:28px;">More Details</summary>
          <p>Hidden body</p>
        </details>

        <!-- Non-ARIA React/Vue style clickable div with nested span -->
        <div class="likert-tile" id="tile_agree"><span style="cursor:pointer">Strongly Agree</span></div>

        <!-- Web Component with open Shadow DOM -->
        <div id="shadow_host"></div>
      </main>
      <script>
        const host = document.getElementById('shadow_host');
        const root = host.attachShadow({ mode: 'open' });
        root.innerHTML = '<button type="button" style="width:120px;height:32px;">Shadow Submit</button>';
      </script>
    </body>
    </html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)

        snap = distiller.distill(page)
        by_label = {el.label: el for el in snap.elements}

        # 1. Hidden radio paired with visible label
        assert "Often Pill" in by_label
        assert by_label["Often Pill"].input_type == "radio"
        assert by_label["Often Pill"].checked is False

        # 2. ARIA switch
        assert "Dark Mode" in by_label
        assert by_label["Dark Mode"].role == "switch"
        assert by_label["Dark Mode"].checked is False

        # 3. Accordion summary with collapsed state
        assert "More Details" in by_label
        assert by_label["More Details"].expanded is False
        assert "collapsed" in by_label["More Details"].format_line()

        # 4. Custom cursor:pointer Likert tile (deduplicated — only 1 entry)
        agree_matches = [el for el in snap.elements if "Strongly Agree" in el.label]
        assert len(agree_matches) == 1

        # 5. Shadow DOM button pierced and stamped
        assert "Shadow Submit" in by_label
        shadow_id = by_label["Shadow Submit"].id
        assert page.locator(f'[data-agent-id="{shadow_id}"]').count() == 1

        browser.close()


def test_distiller_retries_when_navigation_destroys_execution_context():
    class _NavigatingPage:
        url = "https://example.com/next"

        def __init__(self):
            self.calls = 0
            self.waited_load = False

        def evaluate(self, script):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError(
                    "Page.evaluate: Execution context was destroyed, most likely because of a navigation"
                )
            return {
                "url": self.url,
                "title": "Next Page",
                "visible_text": "Loaded cleanly",
                "dialog_text": "",
                "elements": [],
                "flags": {"has_password_field": False, "has_captcha": False},
            }

        def wait_for_load_state(self, state, timeout=5000):
            self.waited_load = True

        def wait_for_timeout(self, ms):
            pass

    page = _NavigatingPage()
    snap = PageDistiller().distill(page)
    assert page.calls == 2
    assert page.waited_load is True
    assert snap.title == "Next Page"
    assert "Loaded cleanly" in snap.visible_text


def test_distiller_pierces_iframe_like_ms_word_online():
    distiller = PageDistiller()
    iframe_doc = (
        "<!doctype html><html><body>"
        "<div role='toolbar'>"
        "<button type='button'>File</button>"
        "<button type='button'>Bold</button>"
        "</div>"
        "<div id='WACViewPanel_EditingElement' role='textbox' aria-multiline='true' "
        "aria-label='Document Canvas' contenteditable='true' "
        "style='width:800px;height:400px;'>Welcome to Word</div>"
        "</body></html>"
    )
    outer_html = f"""
    <!doctype html>
    <html>
    <head><title>Word Online Shell</title></head>
    <body>
      <header><button type="button">Office App Launcher</button></header>
      <iframe id="WacFrame_Word_0" style="width:1000px;height:600px;border:0;" srcdoc="{iframe_doc}"></iframe>
    </body>
    </html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(outer_html)
        page.wait_for_timeout(150)

        snap = distiller.distill(page, max_chars=5500)
        by_label = {el.label: el for el in snap.elements}

        assert "Office App Launcher" in by_label
        assert by_label["Office App Launcher"].in_iframe is False

        assert "File" in by_label
        assert "Bold" in by_label
        assert "Document Canvas" in by_label
        assert by_label["File"].in_iframe is True
        assert by_label["Bold"].in_iframe is True
        assert by_label["Document Canvas"].in_iframe is True
        assert "[iframe]" in by_label["Document Canvas"].format_line()

        assert "[IFRAME]" in snap.visible_text
        assert "Welcome to Word" in snap.visible_text
        assert [el.id for el in snap.elements] == list(range(1, len(snap.elements) + 1))

        inputs_view = distiller.read_page(page, focus="inputs")
        assert "Document Canvas" in inputs_view

        browser.close()


def test_distiller_prioritizes_iframe_editor_above_outer_shell_buttons():
    distiller = PageDistiller()
    shell_buttons = "\n".join(
        f'<button type="button">Shell Tool {i}</button>' for i in range(1, 66)
    )
    iframe_doc = (
        "<!doctype html><html><body>"
        "<div id='WACViewPanel_EditingElement' aria-label='Document Canvas' "
        "contenteditable='true' style='width:800px;height:400px;'>Draft area</div>"
        "</body></html>"
    )
    outer_html = f"""
    <!doctype html>
    <html>
    <head><title>MS Word Online</title></head>
    <body>
      <main>{shell_buttons}</main>
      <iframe id="WacFrame_Word_0" style="width:1000px;height:600px;border:0;" srcdoc="{iframe_doc}"></iframe>
    </body>
    </html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(outer_html)
        page.wait_for_timeout(150)

        snap = distiller.distill(page, max_chars=1800)
        assert "Document Canvas" in snap.formatted_text
        elems_section = snap.formatted_text.split("--- INTERACTIVE ELEMENTS ---\n", 1)[1]
        first_elem_line = elems_section.splitlines()[0]
        assert "[iframe]" in first_elem_line
        assert "Document Canvas" in first_elem_line

        browser.close()


def test_distiller_deep_dom_reads_sidebar_shadow_text_and_off_viewport_controls():
    distiller = PageDistiller()
    html = """
    <!doctype html>
    <html>
    <head>
      <title>Deep DOM Page</title>
      <style>
        .off-fold-card { margin-top: 2000px; width: 220px; height: 42px; cursor: pointer; background: #eef; }
      </style>
    </head>
    <body>
      <main>
        <h1>Primary Task Instructions</h1>
        <p>Complete Part 1 and Part 2.</p>
        <div id="shadow_info"></div>
        <div class="off-fold-card">Proceed to Part 2</div>
      </main>
      <aside>
        <h2>Sidebar Rubric</h2>
        <p>Include 3 examples in your answer.</p>
      </aside>
      <script>
        const host = document.getElementById('shadow_info');
        const root = host.attachShadow({ mode: 'open' });
        root.innerHTML = '<p>Shadow Component Hint: Use formal tone.</p>';
      </script>
    </body>
    </html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)

        snap = distiller.distill(page)
        assert "Primary Task Instructions" in snap.visible_text
        assert "Include 3 examples in your answer." in snap.visible_text
        assert "Shadow Component Hint: Use formal tone." in snap.visible_text
        assert any("Proceed to Part 2" in el.label for el in snap.elements)

        browser.close()


def test_distiller_extracts_cdp_accessibility_tree():
    distiller = PageDistiller()
    html = """
    <!doctype html>
    <html>
    <head><title>Accessibility Tree Test</title></head>
    <body>
      <main>
        <h1>Quarterly Revenue Report</h1>
        <label for="q_input">Filter Department</label>
        <input id="q_input" type="text" value="Engineering">
        <button type="button" aria-expanded="false">Export Report</button>
      </main>
    </body>
    </html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.set_content(html)

        a11y_view = distiller.read_page(page, focus="a11y")
        assert "ACCESSIBILITY TREE (CDP)" in a11y_view
        assert "Quarterly Revenue Report" in a11y_view
        assert "Filter Department" in a11y_view
        assert "Export Report" in a11y_view

        browser.close()


def test_distiller_extracts_facebook_messenger_roles_and_contenteditable():
    distiller = PageDistiller()
    html = """
    <!doctype html>
    <html>
    <head><title>Messenger</title></head>
    <body>
      <header>
        <input type="search" aria-label="Search Facebook" placeholder="Search Facebook">
      </header>
      <aside>
        <input type="search" role="combobox" aria-label="Search Messenger" placeholder="Search Messenger">
        <div role="listbox" aria-label="Search results">
          <div role="option" tabindex="0">Maria Santos</div>
        </div>
        <div role="grid" aria-label="Chats">
          <div role="row" tabindex="0">
            <div role="gridcell">Juan Dela Cruz · Active now</div>
          </div>
        </div>
      </aside>
      <main>
        <div role="textbox" contenteditable="true" aria-label="Message" aria-placeholder="Aa" style="width:400px;height:40px;"></div>
        <div role="button" aria-label="Press enter to send">Send</div>
      </main>
    </body>
    </html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)

        snap = distiller.distill(page)
        labels = [el.label for el in snap.elements]
        roles = {el.role for el in snap.elements}

        assert "Search Messenger" in labels
        assert "Search Facebook" in labels
        assert any("Maria Santos" in lbl for lbl in labels)
        assert any("Juan Dela Cruz" in lbl for lbl in labels)
        assert "Message" in labels
        assert {"combobox", "option", "row", "gridcell", "textbox"}.issubset(roles)

        browser.close()


def test_distiller_detects_web_toasts_and_native_extension_prompt():
    distiller = PageDistiller()
    toast_html = """
    <!doctype html>
    <html>
    <head><title>Dashboard</title></head>
    <body>
      <main>
        <h1>Settings</h1>
        <button type="button">Save Changes</button>
      </main>
      <div role="alert" class="toast-banner" style="position:fixed;top:12px;right:12px;">
        <span>Extension settings saved successfully.</span>
        <button type="button">Undo</button>
      </div>
    </body>
    </html>
    """
    addons_html = """
    <!doctype html>
    <html>
    <head><title>Adblock Plus - Microsoft Edge Addons</title></head>
    <body>
      <main>
        <h1>Adblock Plus - free ad blocker</h1>
        <button type="button" disabled>Checking...</button>
      </main>
    </body>
    </html>
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})

        # 1. Web toast & action button inside toast
        page.set_content(toast_html)
        snap = distiller.distill(page)
        assert "[TOAST]" in snap.visible_text
        assert "Extension settings saved successfully." in snap.toast_text
        undo_el = next(el for el in snap.elements if el.label == "Undo")
        assert undo_el.in_toast is True
        assert "[toast]" in undo_el.format_line()
        assert undo_el.id == 1  # prioritized at top ahead of background button

        # 2. Native browser confirmation prompt detection on Edge Add-ons store ('Checking...')
        from distiller import detect_native_prompt_flag

        page.set_content(addons_html)
        snap_addons = distiller.distill(page)
        assert any(el.label == "Checking..." and el.disabled for el in snap_addons.elements)
        assert detect_native_prompt_flag(
            "https://microsoftedge.microsoft.com/addons/detail/adblock-plus",
            snap_addons.elements,
        ) is True
        assert detect_native_prompt_flag("https://example.com", snap_addons.elements) is False

        browser.close()
