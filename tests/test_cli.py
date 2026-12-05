"""Tests for CLI parsing and automatic tab selection in main.py."""

from types import SimpleNamespace

from main import _auto_select_tab, _build_parser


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
