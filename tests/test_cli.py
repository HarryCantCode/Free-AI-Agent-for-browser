"""Tests for CLI parsing and automatic tab selection in main.py."""

from types import SimpleNamespace

from config import Settings
from main import (
    _auto_select_tab,
    _build_parser,
    _handle_continue_or_new_task,
    _handle_reason_command,
)
from memory import MemoryStore


class _FakeBrowserForTabs:
    def __init__(self, tabs):
        self._tabs = tabs
        self.selected = None
        self.opened_new = False

    def list_tabs(self):
        return list(self._tabs)

    def select_tab(self, index: int):
        self.selected = index

    def open_new_tab(self, url=None):
        self.opened_new = True
        return SimpleNamespace(url=url or "about:blank")


def test_cli_parser_accepts_positional_prompt_and_pick_tab():
    parser = _build_parser()
    args = parser.parse_args(["--pick-tab", "--speed", "careful", "Go", "to", "YouTube"])
    assert args.pick_tab is True
    assert args.speed == "careful"
    assert args.prompt == ["Go", "to", "YouTube"]

    args_empty = parser.parse_args([])
    assert args_empty.pick_tab is False
    assert args_empty.speed is None
    assert args_empty.prompt == []

    args_data = parser.parse_args(["--show-data", "4", "--recall", "laptop"])
    assert args_data.show_data == 4
    assert args_data.recall == "laptop"


def test_auto_select_tab_prefers_latest_http_tab():
    browser = _FakeBrowserForTabs(
        [
            {"index": 1, "title": "New Tab", "url": "edge://newtab/"},
            {"index": 2, "title": "YouTube", "url": "https://www.youtube.com/"},
            {"index": 3, "title": "Blank", "url": "about:blank"},
        ]
    )
    _auto_select_tab(browser)
    assert browser.selected == 2
    assert browser.opened_new is False


def test_auto_select_tab_opens_new_tab_when_none_exist():
    browser = _FakeBrowserForTabs([])
    _auto_select_tab(browser)
    assert browser.selected is None
    assert browser.opened_new is True


def test_session_aware_continue_and_new_task_isolation(tmp_path):
    class _StubUI:
        def __init__(self, answers=None):
            self.answers = list(answers or [])
            self.warns = []

        def warn(self, msg):
            self.warns.append(msg)

        def ask_user(self, question, options=None):
            return self.answers.pop(0) if self.answers else ("answer", options[0])

    with MemoryStore(tmp_path / "cli_resume.db") as mem:
        ui = _StubUI()
        # 1. 'continue' with no unfinished tasks warns cleanly instead of guessing
        mode, rid, prompt = _handle_continue_or_new_task("continue", mem, ui, session_task_id=None)
        assert mode == "noop" and rid is None
        assert any("No unfinished task" in w for w in ui.warns)

        # 2. Create a failed task in the current session -> 'CONTINUE' resumes it
        tid = mem.create_task("Draft Word report", "edge", "balanced", "https://word.local/doc")
        mem.update_task(tid, status="failed", progress_summary="Wrote intro", stop_reason="Network timeout")

        mode2, rid2, _ = _handle_continue_or_new_task("CONTINUE", mem, ui, session_task_id=tid)
        assert mode2 == "resume"
        assert rid2 == tid

        # 3. Typing a brand-new task while unfinished task exists asks & marks old task abandoned
        ui_new = _StubUI(answers=[("answer", f"Start new task (mark #{tid} abandoned)")])
        mode3, rid3, prompt3 = _handle_continue_or_new_task("Open YouTube", mem, ui_new, session_task_id=tid)
        assert mode3 == "new"
        assert rid3 is None
        assert prompt3 == "Open YouTube"
        old_task = mem.get_task(tid)
        assert old_task is not None and old_task["status"] == "abandoned"


def test_reason_command_and_no_reason_cli_flag():
    parser = _build_parser()
    assert parser.parse_args([]).no_reason is False
    assert parser.parse_args(["--no-reason"]).no_reason is True

    class _StubUI:
        def __init__(self):
            self.connections = []
            self.warns = []

        def show_connection(self, msg):
            self.connections.append(msg)

        def warn(self, msg):
            self.warns.append(msg)

    settings = Settings()
    ui = _StubUI()
    assert settings.reasoning_mode is True

    # Bare /reason toggles OFF -> ON
    _handle_reason_command("/reason", settings, ui)
    assert settings.reasoning_mode is False
    assert "OFF" in ui.connections[-1]

    _handle_reason_command("/reason", settings, ui)
    assert settings.reasoning_mode is True
    assert "ON" in ui.connections[-1]

    # Explicit off / on / invalid
    _handle_reason_command("/reason off", settings, ui)
    assert settings.reasoning_mode is False
    _handle_reason_command("/reason on", settings, ui)
    assert settings.reasoning_mode is True
    _handle_reason_command("/reason maybe", settings, ui)
    assert settings.reasoning_mode is True
    assert any("Usage: /reason" in w for w in ui.warns)
