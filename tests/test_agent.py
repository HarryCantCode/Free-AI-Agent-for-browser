"""End-to-end orchestration tests for agent.py with mocked browser and brain."""

from types import SimpleNamespace

from agent import BrowserAgent
from brain import ActionCall, AgentDecision, TaskPlan
from browser import StaleElementError
from config import Settings
from distiller import DistilledElement, PageSnapshot
from memory import MemoryStore
from safety import SafetyGuard


class _FakeUI:
    def __init__(self, confirms=None, answers=None, manual=None):
        self.confirms = list(confirms or [])
        self.answers = list(answers or [])
        self.manual = list(manual or [])
        self.infos = []
        self.statuses = []
        self.warns = []
        self.ask_calls = []

    def info(self, message: str) -> None:
        self.infos.append(message)

    def status(self, message: str) -> None:
        self.statuses.append(message)

    def warn(self, message: str) -> None:
        self.warns.append(message)

    def confirm(self, prompt: str):
        return self.confirms.pop(0) if self.confirms else ("approve", "")

    def ask_user(self, question: str, options=None):
        self.ask_calls.append((question, options))
        return self.answers.pop(0) if self.answers else ("answer", "Option 1")

    def manual_pause(self, message: str):
        return self.manual.pop(0) if self.manual else "continue"


class _FakeBrowser:
    def __init__(self, initial_url="https://quiz.local/1", actions_fn=None):
        self.page = SimpleNamespace(url=initial_url)
        self.actions_fn = actions_fn
        self.executed = []

    def get_active_page(self):
        return self.page

    def execute_action(self, action):
        self.executed.append(dict(action))
        if self.actions_fn:
            return self.actions_fn(action, self.page)
        return True, "ok"


class _FakeDistiller:
    def __init__(self, snapshots):
        self._snapshots = list(snapshots)
        self._last = None

    def distill(self, page, max_chars=5500):
        if self._snapshots:
            self._last = self._snapshots.pop(0)
        return self._last


class _FakeBrain:
    def __init__(self, decisions):
        self._decisions = list(decisions)
        self.calls = []

    def decide(self, **kwargs):
        self.calls.append(kwargs)
        nxt = self._decisions.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


def _snap(url, page_hash, elements=None):
    elems = elements or []
    return PageSnapshot(
        url=url,
        title="Test Page",
        visible_text="Sample text",
        elements=elems,
        elements_by_id={e.id: e for e in elems},
        page_hash=page_hash,
        flags={"has_password_field": False, "has_captcha": False},
        formatted_text=f"URL: {url}",
    )


def test_agent_batch_navigation_and_done(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m.db")
    memory = MemoryStore(settings.db_path)

    e1 = DistilledElement(1, "input", "", "radio", "HTTP")
    e2 = DistilledElement(2, "button", "button", "", "Next")
    snaps = [
        _snap("https://quiz.local/1", "h1", [e1, e2]),
        _snap("https://quiz.local/2", "h2", []),
    ]

    def exec_fn(action, page):
        if action.get("element_id") == 2:
            page.url = "https://quiz.local/2"
        return True, "ok"

    browser = _FakeBrowser("https://quiz.local/1", actions_fn=exec_fn)
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Pick HTTP and click Next",
                progress_update="1/2 done",
                actions=[
                    ActionCall(tool="click", element_id=1),
                    ActionCall(tool="click", element_id=2),
                    ActionCall(tool="scroll", direction="down"),  # must not run after URL change
                ],
            ),
            AgentDecision(
                reason="Quiz finished",
                progress_update="2/2 done",
                actions=[ActionCall(tool="done", summary="Completed quiz")],
            ),
        ]
    )
    ui = _FakeUI()
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui,
    )

    result = agent.run("Complete quiz")
    assert result["status"] == "done"
    assert len(browser.executed) == 2  # scroll skipped after page URL changed
    task = memory.get_task(result["task_id"])
    assert task["status"] == "done"
    memory.close()


def test_agent_confirm_override_and_ask_user(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="strict", db_path=tmp_path / "m2.db")
    memory = MemoryStore(settings.db_path)
    send_el = DistilledElement(5, "button", "button", "", "Send")
    snaps = [
        _snap("https://mail.google.com/mail/u/0/#inbox", "gm1", [send_el]),
        _snap("https://mail.google.com/mail/u/0/#inbox", "gm2", [send_el]),
        _snap("https://mail.google.com/mail/u/0/#inbox", "gm3", [send_el]),
    ]
    browser = _FakeBrowser("https://mail.google.com/mail/u/0/#inbox")
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Clicking Send",
                progress_update="Ready to send",
                actions=[ActionCall(tool="click", element_id=5)],
            ),
            AgentDecision(
                reason="Ask tone",
                progress_update="Asking user",
                actions=[ActionCall(tool="ask_user", question="What tone?", options=["Casual", "Formal"])],
            ),
            AgentDecision(
                reason="Save draft only",
                progress_update="Draft saved",
                actions=[ActionCall(tool="done", summary="Created draft")],
            ),
        ]
    )
    ui = _FakeUI(
        confirms=[("override", "No, leave it as a draft")],
        answers=[("answer", "Formal")],
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui,
    )
    res = agent.run("Draft email")
    assert res["status"] == "done"
    assert browser.executed == []  # Send was overridden, never clicked
    assert "No, leave it as a draft" in brain.calls[1]["extra_feedback"]
    assert "Formal" in brain.calls[2]["extra_feedback"]
    memory.close()


def test_agent_stuck_detection_and_stale_retry(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m3.db")
    memory = MemoryStore(settings.db_path)
    btn = DistilledElement(1, "button", "button", "", "Next")
    btn_reindexed = DistilledElement(9, "button", "button", "", "Next")

    # Same state hash 4 times triggers warning at 2 and ask_user at 3; then stale retry succeeds
    snaps = [
        _snap("https://quiz.local/1", "same", [btn]),
        _snap("https://quiz.local/1", "same", [btn]),
        _snap("https://quiz.local/1", "same", [btn]),
        _snap("https://quiz.local/1", "same", [btn]),
        _snap("https://quiz.local/1", "same", [btn]),
        _snap("https://quiz.local/1", "same", [btn_reindexed]),  # used on stale retry
        _snap("https://quiz.local/2", "donehash", []),
    ]

    attempts = {"count": 0}

    def exec_fn(action, page):
        attempts["count"] += 1
        if attempts["count"] == 4:
            raise StaleElementError("detached")
        if attempts["count"] == 5:
            assert action["element_id"] == 9  # re-mapped after re-distill!
            page.url = "https://quiz.local/2"
        return True, "ok"

    browser = _FakeBrowser("https://quiz.local/1", actions_fn=exec_fn)
    brain = _FakeBrain(
        [
            AgentDecision(reason="Try 1", progress_update="1", actions=[ActionCall(tool="click", element_id=1)]),
            AgentDecision(reason="Try 2", progress_update="1", actions=[ActionCall(tool="click", element_id=1)]),
            AgentDecision(reason="Try 3", progress_update="1", actions=[ActionCall(tool="click", element_id=1)]),
            AgentDecision(reason="Try after user help", progress_update="1", actions=[ActionCall(tool="click", element_id=1)]),
            AgentDecision(reason="Done", progress_update="2", actions=[ActionCall(tool="done", summary="Done")]),
        ]
    )
    ui = _FakeUI(answers=[("answer", "Try clicking Next again")])
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui,
    )
    res = agent.run("Test stuck and stale")
    assert res["status"] == "done"
    assert len(ui.ask_calls) == 1
    assert "did not change" in brain.calls[2]["extra_feedback"]
    memory.close()


def test_agent_ctrl_c_cancel_and_resume(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m4.db")
    memory = MemoryStore(settings.db_path)
    snaps = [_snap("https://quiz.local/1", "h1"), _snap("https://quiz.local/1", "h1")]
    browser = _FakeBrowser("https://quiz.local/1")

    brain1 = _FakeBrain([KeyboardInterrupt()])
    ui1 = _FakeUI()
    agent1 = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain1,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui1,
    )
    res1 = agent1.run("50-page quiz")
    assert res1["status"] == "cancelled"
    tid = res1["task_id"]
    assert memory.get_task(tid)["status"] == "cancelled"

    brain2 = _FakeBrain(
        [AgentDecision(reason="Finish", progress_update="50/50", actions=[ActionCall(tool="done", summary="All done")])]
    )
    agent2 = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain2,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res2 = agent2.run("", resume_task_id=tid)
    assert res2["status"] == "done"
    assert res2["task_id"] == tid
    assert memory.get_task(tid)["status"] == "done"
    memory.close()


def test_agent_switch_tab_and_open_tabs_context(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m5.db")
    memory = MemoryStore(settings.db_path)
    snaps = [
        _snap("https://www.youtube.com/", "yt1"),
        _snap("https://mail.google.com/mail/u/0/#inbox", "gm1"),
    ]

    class _TabAwareBrowser(_FakeBrowser):
        def __init__(self):
            super().__init__("https://www.youtube.com/")
            self.active_tab_idx = 1

        def list_tabs(self):
            return [
                {"index": 1, "title": "YouTube", "url": "https://www.youtube.com/", "active": self.active_tab_idx == 1},
                {"index": 2, "title": "Gmail", "url": "https://mail.google.com/mail/u/0/#inbox", "active": self.active_tab_idx == 2},
            ]

        def execute_action(self, action):
            self.executed.append(dict(action))
            if action.get("tool") == "switch_tab":
                self.active_tab_idx = int(action["tab_index"])
                self.page.url = "https://mail.google.com/mail/u/0/#inbox"
                return True, "Switched to tab [2]"
            return True, "ok"

    browser = _TabAwareBrowser()
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Switch to tab 2 as requested",
                progress_update="Switching tab",
                actions=[
                    ActionCall(tool="switch_tab", tab_index=2),
                    ActionCall(tool="scroll", direction="down"),  # must stop batch after switch_tab
                ],
            ),
            AgentDecision(
                reason="On Gmail tab 2 now",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Switched to Gmail tab 2")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Use tab 2")
    assert res["status"] == "done"
    assert len(browser.executed) == 1
    assert browser.executed[0] == {"tool": "switch_tab", "tab_index": 2}
    assert brain.calls[0]["open_tabs"][1]["url"] == "https://mail.google.com/mail/u/0/#inbox"
    memory.close()


def test_agent_read_page_feeds_dom_into_next_step(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m6.db")
    memory = MemoryStore(settings.db_path)

    class _DeepDistiller(_FakeDistiller):
        def read_page(self, page, focus="all", max_chars=9000):
            return f"DEEP_DOM({focus}): [1] [dialog] textbox 'To recipients'"

    snaps = [
        _snap("https://mail.google.com/mail/u/0/#inbox?compose=new", "gm1"),
        _snap("https://mail.google.com/mail/u/0/#inbox?compose=new", "gm1"),
    ]
    browser = _FakeBrowser("https://mail.google.com/mail/u/0/#inbox?compose=new")
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Read the open compose dialog",
                progress_update="Reading dialog",
                actions=[ActionCall(tool="read_page", focus="dialog")],
            ),
            AgentDecision(
                reason="Got dialog fields",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Read dialog DOM")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_DeepDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Read dialog")
    assert res["status"] == "done"
    assert "<untrusted_webpage>" in brain.calls[1]["extra_feedback"]
    assert "DEEP_DOM(dialog): [1] [dialog] textbox 'To recipients'" in brain.calls[1]["extra_feedback"]
    memory.close()


def test_agent_remember_tool_target_labels_and_esc_cancel_confirm(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m7.db")
    memory = MemoryStore(settings.db_path)

    r4 = DistilledElement(4, "input", "", "radio", "4/5 - Often")
    nxt = DistilledElement(5, "button", "button", "", "Next")
    snaps = [
        _snap("https://survey.local/1", "s1", [r4, nxt]),
        _snap("https://survey.local/2", "s2", [r4, nxt]),
        _snap("https://survey.local/2", "s2", [r4, nxt]),
    ]

    class _EscUI(_FakeUI):
        def __init__(self, esc_sequence, confirms_esc):
            super().__init__()
            self._esc_seq = list(esc_sequence)
            self._confirms_esc = list(confirms_esc)
            self.esc_prompts = 0

        def consume_esc_pressed(self) -> bool:
            return self._esc_seq.pop(0) if self._esc_seq else False

        def confirm_esc_cancel(self) -> bool:
            self.esc_prompts += 1
            return self._confirms_esc.pop(0) if self._confirms_esc else True

    browser = _FakeBrowser("https://survey.local/1")
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Save rule and click 4/5",
                progress_update="Q1",
                actions=[
                    ActionCall(tool="remember", note="Always answer 4/5 - Often, never 5/5"),
                    ActionCall(tool="click", element_id=4),
                ],
            ),
            AgentDecision(
                reason="Continue on page 2",
                progress_update="Q2",
                actions=[ActionCall(tool="click", element_id=5)],
            ),
        ]
    )
    # First ESC -> user says No (continue); later ESC -> user says Yes (cancel)
    ui = _EscUI(esc_sequence=[True, False, False, False, False, False, True], confirms_esc=[False, True])
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui,
    )
    res = agent.run("Answer survey with 4/5 rating")
    assert res["status"] == "cancelled"
    assert ui.esc_prompts == 2

    # Persistent task_notes stored original goal + remembered rule and fed into step 2
    notes = memory.get_task_notes(res["task_id"])
    contents = [n["content"] for n in notes]
    assert any("Answer survey with 4/5 rating" in c for c in contents)
    assert "Always answer 4/5 - Often, never 5/5" in contents
    assert any(n["content"] == "Always answer 4/5 - Often, never 5/5" for n in brain.calls[1]["task_notes"])

    # Action history recorded readable target_label for element 4
    recent = memory.get_recent_actions(res["task_id"], limit=5)
    click_act = next(a for a in recent if a["action"].get("tool") == "click")
    assert click_act["action"].get("target_label") == "4/5 - Often"
    memory.close()


def test_agent_multi_page_scrape_and_export_csv(tmp_path):
    exports_dir = tmp_path / "exports"
    settings = Settings(
        gemini_api_key="k",
        trust_mode="readonly",
        db_path=tmp_path / "m8.db",
        exports_dir=exports_dir,
    )
    memory = MemoryStore(settings.db_path)

    next_link = DistilledElement(2, "a", "link", "", "Next")
    snaps = [
        _snap("https://shop.local/p1", "p1", [next_link]),
        _snap("https://shop.local/p1", "p1", [next_link]),
        _snap("https://shop.local/p2", "p2", []),
        _snap("https://shop.local/p2", "p2", []),
        _snap("https://shop.local/p2", "p2", []),
    ]

    class _FakeScraper:
        def scrape_page(self, page, **kwargs):
            if page.url.endswith("/p1"):
                return {"mode": "cards", "error": "", "items": [{"title": "Keyboard", "price": "$89"}]}
            return {
                "mode": "cards",
                "error": "",
                "items": [{"title": "Keyboard", "price": "$89"}, {"title": "Mouse", "price": "$49"}],
            }

    def exec_fn(action, page):
        if action.get("tool") == "click":
            page.url = "https://shop.local/p2"
        return True, "ok"

    browser = _FakeBrowser("https://shop.local/p1", actions_fn=exec_fn)
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Scrape page 1",
                progress_update="Scraping page 1",
                actions=[ActionCall(tool="scrape", scrape_mode="cards")],
            ),
            AgentDecision(
                reason="Go to page 2",
                progress_update="Going to page 2",
                actions=[ActionCall(tool="click", element_id=2)],
            ),
            AgentDecision(
                reason="Scrape page 2",
                progress_update="Scraping page 2",
                actions=[ActionCall(tool="scrape", scrape_mode="cards")],
            ),
            AgentDecision(
                reason="Export collected data",
                progress_update="Exporting CSV",
                actions=[ActionCall(tool="export_data", filename="catalog", export_format="csv")],
            ),
            AgentDecision(
                reason="All done",
                progress_update="Exported 2 products",
                actions=[ActionCall(tool="done", summary="Scraped and exported 2 products")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
        scraper=_FakeScraper(),
    )
    res = agent.run("Scrape products across 2 pages and export CSV")
    assert res["status"] == "done"

    out_csv = exports_dir / "catalog.csv"
    assert out_csv.exists()
    content = out_csv.read_text(encoding="utf-8-sig")
    assert "Keyboard" in content
    assert "Mouse" in content
    assert content.count("Keyboard") == 1  # deduplicated across pages
    memory.close()


def test_agent_recall_memory_retrieves_previous_task_scraped_data(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m9.db")
    memory = MemoryStore(settings.db_path)

    # Previous task stored scraped items and a note
    prev_tid = memory.create_task("Scrape laptops", "edge", "balanced", "https://shop.local")
    memory.add_scraped_items(
        prev_tid,
        "https://shop.local",
        [{"title": "ThinkPad X1", "price": "$1200"}, {"title": "XPS 13", "price": "$999"}],
    )
    memory.add_task_note(prev_tid, "fact", "User prefers 16GB RAM laptops")
    memory.update_task(prev_tid, status="done")

    snaps = [_snap("https://shop.local", "p1"), _snap("https://shop.local", "p1")]
    browser = _FakeBrowser("https://shop.local")
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Recall previously scraped laptop list from SQLite",
                progress_update="Recalling from memory",
                actions=[ActionCall(tool="recall_memory", recall_scope="all")],
            ),
            AgentDecision(
                reason="Present recalled list to user",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="1. ThinkPad X1 ($1200)\n2. XPS 13 ($999)")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Show me the laptop list you scraped earlier")
    assert res["status"] == "done"
    assert "ThinkPad X1" in brain.calls[1]["extra_feedback"]
    assert "User prefers 16GB RAM laptops" in brain.calls[1]["extra_feedback"]
    memory.close()


def test_agent_verifies_prompt_creates_checklist_and_tracks_progress(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m10.db")
    memory = MemoryStore(settings.db_path)

    class _FakePlanningBrain:
        def __init__(self):
            self.plan_calls = []
            self.calls = []
            self._decisions = [
                AgentDecision(
                    reason="Clarified and typing answer",
                    progress_update="Typed answer",
                    completed_checklist_steps=[1, 2],
                    actions=[ActionCall(tool="type", element_id=1, text="Hello Word")],
                ),
                AgentDecision(
                    reason="Finished all checklist steps",
                    progress_update="Complete",
                    completed_checklist_steps=[3],
                    actions=[ActionCall(tool="done", summary="Verified and completed")],
                ),
            ]

        def plan_task(self, **kwargs):
            self.plan_calls.append(kwargs)
            return TaskPlan(
                understood_goal="Clarify topic and write in editor.",
                needs_clarification=True,
                clarification_question="Which topic should I write about?",
                clarification_options=["Renewable Energy", "Cloud Security"],
                checklist=["Type greeting", "Draft topic details", "Review and finish"],
            )

        def decide(self, **kwargs):
            self.calls.append(kwargs)
            return self._decisions.pop(0)

    editor_el = DistilledElement(1, "div", "textbox", "", "Document Canvas", in_iframe=True)
    snaps = [
        _snap("https://word.local/doc", "w1", [editor_el]),
        _snap("https://word.local/doc", "w2", [editor_el]),
    ]
    browser = _FakeBrowser("https://word.local/doc")
    brain = _FakePlanningBrain()
    ui = _FakeUI(answers=[("answer", "Renewable Energy")])
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui,
    )

    res = agent.run("Write a short piece")
    assert res["status"] == "done"
    assert len(brain.plan_calls) == 1
    assert ui.ask_calls[0][0] == "Which topic should I write about?"
    assert "Renewable Energy" in brain.calls[0]["extra_feedback"]
    assert brain.calls[0]["checklist"][0]["done"] is False
    # Checklist steps 1 & 2 marked done by first decision, visible to second decision
    assert brain.calls[1]["checklist"][0]["done"] is True
    assert brain.calls[1]["checklist"][1]["done"] is True
    assert brain.calls[1]["checklist"][2]["done"] is False
    memory.close()


def test_agent_caches_other_tab_context_and_stops_tab_ping_pong(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m11.db")
    memory = MemoryStore(settings.db_path)

    class _TwoTabBrowser:
        def __init__(self):
            self.tabs = [
                SimpleNamespace(url="https://tab1.local/instructions"),
                SimpleNamespace(url="https://tab2.local/word"),
            ]
            self.active_idx = 1  # 1-based
            self.executed = []

        def get_active_page(self):
            return self.tabs[self.active_idx - 1]

        def list_tabs(self):
            return [
                {"index": 1, "title": "Instructions Tab", "url": self.tabs[0].url, "active": self.active_idx == 1},
                {"index": 2, "title": "MS Word Online", "url": self.tabs[1].url, "active": self.active_idx == 2},
            ]

        def execute_action(self, action):
            self.executed.append(dict(action))
            if action.get("tool") == "switch_tab":
                self.active_idx = int(action["tab_index"])
                return True, f"Switched to tab [{self.active_idx}]"
            return True, "ok"

    snap_tab1 = PageSnapshot(
        url="https://tab1.local/instructions",
        title="Instructions Tab",
        visible_text="Instructions: Write a 3-sentence summary about oceans.",
        elements=[],
        elements_by_id={},
        page_hash="t1",
        flags={"has_password_field": False, "has_captcha": False},
        formatted_text="URL: https://tab1.local/instructions\nTitle: Instructions Tab",
    )
    editor = DistilledElement(1, "div", "textbox", "", "Document Canvas", in_iframe=True)
    snap_tab2 = PageSnapshot(
        url="https://tab2.local/word",
        title="MS Word Online",
        visible_text="[IFRAME] Blank Word document canvas",
        elements=[editor],
        elements_by_id={1: editor},
        page_hash="t2",
        flags={"has_password_field": False, "has_captcha": False},
        formatted_text="URL: https://tab2.local/word\nTitle: MS Word Online\n[1] [iframe] textbox \"Document Canvas\"",
    )

    class _PingPongDistiller:
        def distill(self, page, max_chars=5500):
            return snap_tab1 if "tab1" in page.url else snap_tab2

    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Switch to Tab 2 Word Online",
                progress_update="Going to Tab 2",
                actions=[ActionCall(tool="switch_tab", tab_index=2)],
            ),
            AgentDecision(
                reason="Ping-pong switch back to Tab 1",
                progress_update="Checking Tab 1 again",
                actions=[ActionCall(tool="switch_tab", tab_index=1)],
            ),
            AgentDecision(
                reason="Ping-pong back to Tab 2",
                progress_update="Going to Tab 2",
                actions=[ActionCall(tool="switch_tab", tab_index=2)],
            ),
            AgentDecision(
                reason="Switch once more (4th consecutive switch)",
                progress_update="Switching again",
                actions=[ActionCall(tool="switch_tab", tab_index=1)],
            ),
            AgentDecision(
                reason="Switch to Tab 2 after user guidance",
                progress_update="Going to Word",
                actions=[ActionCall(tool="switch_tab", tab_index=2)],
            ),
            AgentDecision(
                reason="Type output into Word canvas",
                progress_update="Writing summary",
                actions=[ActionCall(tool="type", element_id=1, text="Oceans cover most of Earth.")],
            ),
            AgentDecision(
                reason="Finish task",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Wrote ocean summary in Word")],
            ),
        ]
    )

    ui = _FakeUI(answers=[("answer", "Stay on this tab and execute now")])
    agent = BrowserAgent(
        settings=settings,
        browser=_TwoTabBrowser(),
        distiller=_PingPongDistiller(),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui,
    )

    res = agent.run("Follow Tab 1 and write output in Tab 2")
    assert res["status"] == "done"

    # After switching to Tab 2, Tab 1 instructions were automatically supplied via other_tabs_context
    other_ctx = brain.calls[1]["other_tabs_context"]
    assert other_ctx is not None
    assert any("Write a 3-sentence summary about oceans." in item["text"] for item in other_ctx)

    # 2nd consecutive switch injected STOP SWITCHING TABS warning
    assert "STOP SWITCHING TABS" in brain.calls[2]["extra_feedback"]

    # 4th consecutive switch paused cleanly to ask_user
    assert any("switched between tabs 4 times" in q[0].lower() for q in ui.ask_calls)
    memory.close()


def test_agent_executes_run_js_and_isolates_output_for_next_step(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m12.db")
    memory = MemoryStore(settings.db_path)

    def exec_fn(action, page):
        if action.get("tool") == "run_js":
            return True, '{"heading_count": 3}'
        return True, "ok"

    snaps = [
        _snap("https://app.local", "a1"),
        _snap("https://app.local", "a1"),
    ]
    browser = _FakeBrowser("https://app.local", actions_fn=exec_fn)
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Count headings using Direct JS Execution",
                progress_update="Inspecting DOM",
                actions=[ActionCall(tool="run_js", script="({heading_count: document.querySelectorAll('h2').length})")],
            ),
            AgentDecision(
                reason="Report count",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Found 3 headings.")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Count the headings via JS")
    assert res["status"] == "done"
    assert browser.executed[0]["tool"] == "run_js"
    fb = brain.calls[1]["extra_feedback"]
    assert "<untrusted_webpage>" in fb
    assert '{"heading_count": 3}' in fb
    memory.close()


def test_agent_blocker_recovery_injects_alternative_strategies_on_repeated_errors(tmp_path):
    settings = Settings(
        gemini_api_key="k",
        trust_mode="balanced",
        enable_alternative_strategies=True,
        db_path=tmp_path / "m13.db",
    )
    memory = MemoryStore(settings.db_path)

    btn = DistilledElement(1, "div", "button", "", "Missing Contact")
    search = DistilledElement(2, "input", "combobox", "search", "Search Messenger")
    snaps = [
        _snap("https://www.facebook.com/messages/", "fb1", [btn, search]),
        _snap("https://www.facebook.com/messages/", "fb2", [btn, search]),
        _snap("https://www.facebook.com/messages/", "fb3", [btn, search]),
        _snap("https://www.facebook.com/messages/", "fb4", [btn, search]),
    ]

    def exec_fn(action, page):
        if action.get("tool") == "click" and action.get("element_id") == 1:
            return False, "Element [1] intercepted by overlay"
        return True, "ok"

    browser = _FakeBrowser("https://www.facebook.com/messages/", actions_fn=exec_fn)
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Try clicking contact directly",
                progress_update="Attempt 1",
                actions=[ActionCall(tool="click", element_id=1)],
            ),
            AgentDecision(
                reason="Retry clicking contact",
                progress_update="Attempt 2",
                actions=[ActionCall(tool="click", element_id=1)],
            ),
            AgentDecision(
                reason="Switch to alternative strategy: use Search Messenger",
                progress_update="Searching Messenger",
                actions=[ActionCall(tool="type", element_id=2, text="Maria Santos", press_enter=False)],
            ),
            AgentDecision(
                reason="Found contact via alternative search",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Found Maria Santos via Search Messenger")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Find Maria Santos on Facebook Messenger")
    assert res["status"] == "done"
    # After 2 consecutive failures, blocker recovery prompt is injected listing the failed approach
    recovery_fb = brain.calls[2]["extra_feedback"]
    assert "BLOCKER RECOVERY" in recovery_fb
    assert "DO NOT repeat these" in recovery_fb
    assert "Missing Contact" in recovery_fb
    memory.close()


def test_agent_stops_infinite_read_page_loop_on_unchanged_page(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m14.db")
    memory = MemoryStore(settings.db_path)

    chk_btn = DistilledElement(1, "button", "button", "", "Checking...", disabled=True)
    snaps = [
        _snap("https://example.com/install", "same_chk", [chk_btn]),
        _snap("https://example.com/install", "same_chk", [chk_btn]),
        _snap("https://example.com/install", "same_chk", [chk_btn]),
    ]
    browser = _FakeBrowser("https://example.com/install")
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Read page 1",
                progress_update="Checking",
                actions=[ActionCall(tool="read_page", focus="all")],
            ),
            AgentDecision(
                reason="Read page 2",
                progress_update="Still checking",
                actions=[ActionCall(tool="read_page", focus="all")],
            ),
            AgentDecision(
                reason="Stop looping and ask user",
                progress_update="Waiting on native popup",
                actions=[ActionCall(tool="done", summary="Paused for browser confirmation")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Install extension")
    assert res["status"] == "done"
    assert "called read_page multiple times" in brain.calls[2]["extra_feedback"]
    memory.close()


def test_agent_resume_injects_strict_anchor_and_offers_url_navigation(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m15.db")
    memory = MemoryStore(settings.db_path)

    tid = memory.create_task("Finish quiz Q4-Q5", "edge", "balanced", "https://quiz.local/q4")
    memory.update_task(
        tid,
        status="failed",
        current_url="https://quiz.local/q4",
        step_count=8,
        progress_summary="Completed Q1-Q3",
        stop_reason="Rate limit exhausted",
    )

    def exec_fn(action, page):
        if action.get("tool") == "goto":
            page.url = action["url"]
        return True, "ok"

    browser = _FakeBrowser("https://other.local/home", actions_fn=exec_fn)
    snaps = [_snap("https://quiz.local/q4", "q4_hash")]
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Continuing from Q4 toward Original Goal",
                progress_update="Completed Q4-Q5",
                actions=[ActionCall(tool="done", summary="Finished quiz Q4-Q5")],
            )
        ]
    )
    ui = _FakeUI(answers=[("answer", "Navigate back to saved URL (https://quiz.local/q4)")])
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui,
    )

    res = agent.run("", resume_task_id=tid)
    assert res["status"] == "done"
    assert browser.executed[0] == {"tool": "goto", "url": "https://quiz.local/q4"}
    anchor = brain.calls[0]["resume_anchor"]
    assert anchor is not None
    assert anchor["task_id"] == tid
    assert anchor["goal"] == "Finish quiz Q4-Q5"
    assert anchor["progress_summary"] == "Completed Q1-Q3"
    assert anchor["stop_reason"] == "Rate limit exhausted"
    assert anchor["last_url"] == "https://quiz.local/q4"
    memory.close()


def test_agent_scratchpad_list_tabs_and_on_demand_inspect_visual(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m16.db")
    memory = MemoryStore(settings.db_path)

    class _VisualBrowser(_FakeBrowser):
        def __init__(self):
            super().__init__("https://canvas.local/app")
            self.screenshots = 0

        def list_tabs(self):
            return [
                {"index": 1, "title": "Instructions", "url": "https://lms.local", "active": False},
                {"index": 2, "title": "Canvas App", "url": "https://canvas.local/app", "active": True},
            ]

        def capture_viewport_jpeg(self, quality=60):
            self.screenshots += 1
            return b"\xff\xd8\xffFAKEJPEG"

    snaps = [
        _snap("https://canvas.local/app", "c1"),
        _snap("https://canvas.local/app", "c1"),
        _snap("https://canvas.local/app", "c1"),
        _snap("https://canvas.local/app", "c1"),
    ]
    browser = _VisualBrowser()
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Save note to scratchpad and list tabs",
                progress_update="Saving note",
                actions=[
                    ActionCall(tool="save_note", note_key="rules", note_content="Include 3 bullet points"),
                    ActionCall(tool="list_tabs"),
                ],
            ),
            AgentDecision(
                reason="Read scratchpad note back",
                progress_update="Reading note",
                actions=[ActionCall(tool="read_note", note_key="rules")],
            ),
            AgentDecision(
                reason="Page is canvas-heavy, request one-shot visual screenshot",
                progress_update="Inspecting visually",
                actions=[ActionCall(tool="inspect_visual", visual_reason="Canvas chart has no DOM text")],
            ),
            AgentDecision(
                reason="Finish using visual info",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Read canvas chart and applied 3 bullet points")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Analyze canvas chart using rules")
    assert res["status"] == "done"
    assert browser.screenshots == 1
    assert "Instructions" in brain.calls[1]["extra_feedback"]
    assert "Include 3 bullet points" in brain.calls[2]["extra_feedback"]
    # Visual JPEG attached ONLY on the single step immediately following inspect_visual
    assert brain.calls[0]["visual_jpeg"] is None
    assert brain.calls[2]["visual_jpeg"] is None
    assert brain.calls[3]["visual_jpeg"] == b"\xff\xd8\xffFAKEJPEG"
    memory.close()


def test_agent_mid_task_429_offers_verified_profile_switch(tmp_path, monkeypatch):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m17.db")
    memory = MemoryStore(settings.db_path)
    memory.upsert_llm_profile(
        name="gemini-main",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        env_var="GEMINI_API_KEY",
        verified=True,
        is_active=True,
    )
    memory.upsert_llm_profile(
        name="groq-backup",
        provider="groq",
        model="llama-3.3-70b-versatile",
        base_url="https://api.groq.com/openai/v1",
        env_var="LLM_KEY_GROQ_BACKUP",
        verified=True,
        is_active=False,
    )
    monkeypatch.setenv("LLM_KEY_GROQ_BACKUP", "gsk_valid_backup_key")

    class _QuotaSwitchBrain:
        def __init__(self):
            self.active_provider_name = "gemini-main"
            self.switched_to = []
            self.calls = 0

        def set_providers(self, providers):
            self.active_provider_name = providers[0].name
            self.switched_to.append(providers[0].name)

        def decide(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("429 RESOURCE_EXHAUSTED: daily quota exceeded")
            return AgentDecision(
                reason="Continued on Groq backup",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Finished on groq-backup")],
            )

    brain = _QuotaSwitchBrain()
    ui = _FakeUI(answers=[("answer", "Switch to groq-backup (groq:llama-3.3-70b-versatile)")])
    agent = BrowserAgent(
        settings=settings,
        browser=_FakeBrowser("https://example.com"),
        distiller=_FakeDistiller([_snap("https://example.com", "h1"), _snap("https://example.com", "h1")]),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui,
    )
    res = agent.run("Finish task after 429")
    assert res["status"] == "done"
    assert brain.switched_to == ["groq-backup"]
    assert memory.get_active_llm_profile()["name"] == "groq-backup"
    memory.close()


def test_agent_reasoning_mode_on_injects_memory_and_off_skips_memory_and_ui_print(tmp_path):
    db_path = tmp_path / "reason_mode.db"
    memory = MemoryStore(db_path)

    # Seed an earlier completed task on the same domain so memory recall has a lesson
    old_tid = memory.create_task("Check billing portal", "edge", "balanced", "https://portal.example.com/home")
    memory.update_task(
        old_tid,
        status="done",
        current_url="https://portal.example.com/home",
        progress_summary="Clicked Invoices tab to view balance.",
    )

    # 1. Reasoning mode ON: injects reasoning_context, prints [AI] reason, saves outcome lesson
    settings_on = Settings(gemini_api_key="k", reasoning_mode=True, db_path=db_path)
    brain_on = _FakeBrain(
        [
            AgentDecision(
                reason="Recalled Invoices tab from past task on portal.example.com",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Checked portal balance via Invoices tab.")],
            )
        ]
    )
    ui_on = _FakeUI()
    agent_on = BrowserAgent(
        settings=settings_on,
        browser=_FakeBrowser("https://portal.example.com/home"),
        distiller=_FakeDistiller([_snap("https://portal.example.com/home", "p1")]),
        brain=brain_on,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui_on,
    )
    res_on = agent_on.run("Check billing balance")
    assert res_on["status"] == "done"
    assert brain_on.calls[0]["reasoning_mode"] is True
    r_ctx = brain_on.calls[0]["reasoning_context"]
    assert r_ctx is not None
    assert any(l["task_id"] == old_tid for l in r_ctx["past_lessons"])
    assert any("[AI] Recalled Invoices tab" in msg for msg in ui_on.infos)
    saved_notes = memory.get_task_notes(res_on["task_id"])
    assert any("Outcome: Checked portal balance" in n["content"] for n in saved_notes)

    # 2. Reasoning mode OFF: skips memory recall & suppresses [AI] terminal print, but keeps SQLite audit log
    settings_off = Settings(gemini_api_key="k", reasoning_mode=False, db_path=db_path)
    brain_off = _FakeBrain(
        [
            AgentDecision(
                reason="Silent fast completion",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Fast mode done.")],
            )
        ]
    )
    ui_off = _FakeUI()
    agent_off = BrowserAgent(
        settings=settings_off,
        browser=_FakeBrowser("https://portal.example.com/home"),
        distiller=_FakeDistiller([_snap("https://portal.example.com/home", "p1")]),
        brain=brain_off,
        safety=SafetyGuard(),
        memory=memory,
        ui=ui_off,
    )
    res_off = agent_off.run("Quick check billing balance")
    assert res_off["status"] == "done"
    assert brain_off.calls[0]["reasoning_mode"] is False
    assert brain_off.calls[0]["reasoning_context"] is None
    assert not any(msg.startswith("[AI]") for msg in ui_off.infos)
    actions = memory.get_recent_actions(res_off["task_id"])
    assert len(actions) == 1
    assert actions[0]["reason"] == "Silent fast completion"
    memory.close()


def test_agent_batches_consecutive_open_tab_calls_and_stops_before_click(tmp_path):
    from brain import SYSTEM_PROMPT

    assert "MULTI-TAB / MULTI-ITEM TASKS" in SYSTEM_PROMPT

    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m_tabs.db")
    memory = MemoryStore(settings.db_path)

    def exec_fn(action, page):
        if action.get("tool") == "open_tab":
            page.url = action.get("url") or "about:blank"
            return True, f"Opened {page.url}"
        return True, "ok"

    browser = _FakeBrowser("https://www.youtube.com/watch?v=song1", actions_fn=exec_fn)
    btn = DistilledElement(1, "a", "link", "", "Play Song 4")
    snaps = [
        _snap("https://www.youtube.com/watch?v=song1", "yt1", [btn]),
        _snap("https://www.youtube.com/results?search_query=song+4", "yt2", [btn]),
    ]
    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Open 3 songs in separate tabs without overwriting song 1",
                progress_update="Opening tabs",
                actions=[
                    ActionCall(tool="open_tab", url="https://www.youtube.com/results?search_query=song+2"),
                    ActionCall(tool="open_tab", url="https://www.youtube.com/results?search_query=song+3"),
                    ActionCall(tool="open_tab", url="https://www.youtube.com/results?search_query=song+4"),
                    # Page-dependent click after open_tab must wait for next snapshot observation
                    ActionCall(tool="click", element_id=1),
                ],
            ),
            AgentDecision(
                reason="Done opening songs",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Opened 3 new YouTube song tabs.")],
            ),
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=browser,
        distiller=_FakeDistiller(snaps),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Play 4 different YouTube songs")
    assert res["status"] == "done"
    opened_urls = [a["url"] for a in browser.executed if a.get("tool") == "open_tab"]
    assert opened_urls == [
        "https://www.youtube.com/results?search_query=song+2",
        "https://www.youtube.com/results?search_query=song+3",
        "https://www.youtube.com/results?search_query=song+4",
    ]
    # Click after open_tab was NOT executed blindly on stale snapshot
    assert not any(a.get("tool") == "click" for a in browser.executed)
    memory.close()


def test_agent_run_injects_conversation_history_for_same_session(tmp_path):
    settings = Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "m_conv.db")
    memory = MemoryStore(settings.db_path)
    cid = memory.create_conversation()
    memory.add_conversation_message(cid, "user", "Play a Lo-fi beats video on YouTube")
    t_prev = memory.create_task("Play a Lo-fi beats video on YouTube", "edge", "balanced", conversation_id=cid)
    memory.add_task_note(t_prev, "fact", "Playing Lo-fi beats in Tab 1")
    memory.add_conversation_message(cid, "assistant", "Opened Lo-fi beats in Tab 1.", task_id=t_prev)

    brain = _FakeBrain(
        [
            AgentDecision(
                reason="Open 2 more Lo-fi beats videos",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Opened 2 more Lo-fi tabs.")],
            )
        ]
    )
    agent = BrowserAgent(
        settings=settings,
        browser=_FakeBrowser("https://www.youtube.com/watch?v=lofi1"),
        distiller=_FakeDistiller([_snap("https://www.youtube.com/watch?v=lofi1", "h1")]),
        brain=brain,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    res = agent.run("Open 2 more like that", conversation_id=cid)
    assert res["status"] == "done"
    conv_hist = brain.calls[0]["conversation_history"]
    assert conv_hist is not None
    assert any("Lo-fi beats" in m["content"] for m in conv_hist["messages"])
    assert any("Playing Lo-fi beats in Tab 1" in f for f in conv_hist["session_facts"])
    memory.close()


def test_agent_learns_site_playbook_on_done_and_reuses_on_next_task(tmp_path):
    db_path = tmp_path / "playbook_agent.db"
    memory = MemoryStore(db_path)
    settings = Settings(gemini_api_key="k", reasoning_mode=True, db_path=db_path)

    # Task 1 finishes on docs.example.com and learns a playbook tip automatically
    brain1 = _FakeBrain(
        [
            AgentDecision(
                reason="Used keyboard shortcut to open export menu",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Exported document via File > Download > PDF.")],
            )
        ]
    )
    agent1 = BrowserAgent(
        settings=settings,
        browser=_FakeBrowser("https://docs.example.com/edit/123"),
        distiller=_FakeDistiller([_snap("https://docs.example.com/edit/123", "d1")]),
        brain=brain1,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    assert agent1.run("Export doc as PDF")["status"] == "done"
    pb = memory.get_site_playbook("docs.example.com")
    assert len(pb) == 1
    assert "File > Download > PDF" in pb[0]["tip"]

    # Task 2 on the same domain automatically receives the learned site_playbook in reasoning_context
    brain2 = _FakeBrain(
        [
            AgentDecision(
                reason="Reusing playbook",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Done again.")],
            )
        ]
    )
    agent2 = BrowserAgent(
        settings=settings,
        browser=_FakeBrowser("https://docs.example.com/edit/456"),
        distiller=_FakeDistiller([_snap("https://docs.example.com/edit/456", "d2")]),
        brain=brain2,
        safety=SafetyGuard(),
        memory=memory,
        ui=_FakeUI(),
    )
    assert agent2.run("Export another doc")["status"] == "done"
    r_ctx = brain2.calls[0]["reasoning_context"]
    assert r_ctx is not None
    assert any("File > Download > PDF" in item["tip"] for item in r_ctx["site_playbook"])
    memory.close()
