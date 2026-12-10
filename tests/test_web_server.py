"""Tests for web_server.py (FastAPI REST, WebSocket auth/streaming, WebUI prompts, and launchers)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from brain import ActionCall, AgentDecision
from browser import BrowserController
from config import BASE_DIR, Settings
from distiller import DistilledElement, PageSnapshot
from memory import MemoryStore
from web_server import create_app, main as web_main, open_web_ui_in_agent_browser


class _StubBrowser:
    def __init__(self, initial_url: str = "https://example.com") -> None:
        self.connection_mode = "attach"
        self.cdp_endpoint = "http://127.0.0.1:9222"
        self.page = SimpleNamespace(url=initial_url)
        self._tabs = [
            {"index": 1, "title": "Example", "url": initial_url, "active": True},
            {"index": 2, "title": "Docs", "url": "https://docs.example.com", "active": False},
        ]
        self.executed: list[dict] = []

    def attach_cdp(self, port=None, endpoint_url=None) -> bool:
        self.connection_mode = "attach"
        return True

    def launch_persistent(self, browser_type=None) -> None:
        self.connection_mode = "launch"

    def list_tabs(self):
        return [dict(t) for t in self._tabs]

    def select_tab(self, index: int):
        for t in self._tabs:
            t["active"] = t["index"] == index
            if t["active"]:
                self.page.url = t["url"]

    def open_new_tab(self, url=None):
        new_url = url or "about:blank"
        for t in self._tabs:
            t["active"] = False
        self._tabs.append({"index": len(self._tabs) + 1, "title": "New Tab", "url": new_url, "active": True})
        self.page.url = new_url
        return self.page

    def get_active_page(self):
        return self.page

    def execute_action(self, action):
        self.executed.append(dict(action))
        return True, "ok"

    def close(self):
        pass


class _StubDistiller:
    def __init__(self, snapshots):
        self._snapshots = list(snapshots)
        self._last = None

    def distill(self, page, max_chars=9000):
        if self._snapshots:
            self._last = self._snapshots.pop(0)
        return self._last


class _StubBrain:
    def __init__(self, decisions=None, smoke_result=None):
        self._decisions = list(decisions or [])
        self._smoke_result = smoke_result or {
            "ok": True,
            "supports_json_mode": True,
            "error_kind": "",
            "message": "Verified profile (json_mode=on).",
            "suggested_models": [],
        }
        self.active_provider_name = "gemini-main"
        self.providers_history = []

    def set_providers(self, providers):
        self.providers_history.append(providers)
        if providers:
            self.active_provider_name = providers[0].name or providers[0].model

    def smoke_test_profile(self, candidate):
        return dict(self._smoke_result)

    def decide(self, **kwargs):
        return self._decisions.pop(0)


def _snap(url: str, page_hash: str, elements=None) -> PageSnapshot:
    elems = elements or []
    return PageSnapshot(
        url=url,
        title="Test Page",
        visible_text="Sample content",
        elements=elems,
        elements_by_id={e.id: e for e in elems},
        page_hash=page_hash,
        flags={"has_password_field": False, "has_captcha": False},
        formatted_text=f"URL: {url}",
    )


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-Session-Token": token,
    }


def test_static_routes_security_headers_and_token_auth(tmp_path):
    token = "test-session-token-123"
    settings = Settings(gemini_api_key="AIzaTestKey1234567890", db_path=tmp_path / "web1.db")
    app = create_app(
        settings=settings,
        browser=_StubBrowser(),
        brain=_StubBrain(),
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as client:
        # Static shell loads without auth headers
        r_index = client.get("/")
        assert r_index.status_code == 200
        assert "text/html" in r_index.headers["content-type"]
        assert r_index.headers["x-content-type-options"] == "nosniff"
        assert r_index.headers["x-frame-options"] == "DENY"
        assert r_index.headers["referrer-policy"] == "no-referrer"

        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200

        # /api/* requires valid token
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/state", headers=_headers("wrong-token")).status_code == 401

        r_state = client.get("/api/state", headers=_headers(token))
        assert r_state.status_code == 200
        body = r_state.json()
        assert body["settings"]["trust_mode"] == "balanced"
        assert body["settings"]["reasoning_mode"] is True
        # Raw API key must never appear in API payload
        assert "AIzaTestKey1234567890" not in r_state.text


def test_websocket_origin_guard_first_frame_auth_and_ping(tmp_path):
    token = "ws-secret-token"
    settings = Settings(gemini_api_key="k", db_path=tmp_path / "web_ws.db")
    app = create_app(
        settings=settings,
        browser=_StubBrowser(),
        brain=_StubBrain(),
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as client:
        # 1. Cross-origin WebSocket rejected
        with pytest.raises(Exception):
            with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}):
                pass

        # 2. Invalid first-frame auth token returns error and closes
        with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8000"}) as ws:
            ws.send_json({"type": "auth", "token": "bad-token"})
            err = ws.receive_json()
            assert err["type"] == "error"
            assert err["data"]["code"] == "unauthorized"

        # 3. Valid first-frame auth succeeds and receives auth_ok + state_snapshot + pong
        with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8000"}) as ws:
            ws.send_json({"type": "auth", "token": token})
            m1 = ws.receive_json()
            m2 = ws.receive_json()
            assert m1["type"] == "auth_ok"
            assert m2["type"] == "state_snapshot"
            assert "settings" in m2["data"]
            ws.send_json({"type": "ping"})
            m3 = ws.receive_json()
            assert m3["type"] == "pong"


def test_settings_tabs_workflows_and_llm_add_smoke_test(tmp_path, monkeypatch):
    token = "crud-token"
    env_file = tmp_path / ".env"
    settings = Settings(gemini_api_key="", db_path=tmp_path / "web_crud.db")
    brain = _StubBrain(
        smoke_result={
            "ok": False,
            "supports_json_mode": True,
            "error_kind": "not_found",
            "message": "Model 'bad-model' was not found (404).",
            "suggested_models": ["llama-3.3-70b-versatile"],
        }
    )
    app = create_app(
        settings=settings,
        browser=_StubBrowser(),
        brain=brain,
        session_token=token,
        env_file=env_file,
    )
    with TestClient(app) as client:
        hdrs = _headers(token)

        # Settings PATCH
        r_set = client.patch(
            "/api/settings",
            headers=hdrs,
            json={"trust_mode": "turbo", "speed_profile": "careful", "reasoning_mode": False},
        )
        assert r_set.status_code == 200
        assert r_set.json()["settings"]["trust_mode"] == "turbo"
        assert r_set.json()["settings"]["speed_profile"] == "careful"
        assert r_set.json()["settings"]["reasoning_mode"] is False

        # Tabs select & new (plus rejecting javascript: URL)
        r_tabs = client.get("/api/tabs", headers=hdrs)
        assert r_tabs.status_code == 200
        assert len(r_tabs.json()["tabs"]) == 2
        r_sel = client.post("/api/tabs/select", headers=hdrs, json={"index": 2})
        assert r_sel.status_code == 200
        assert r_sel.json()["active_tab_index"] == 2
        assert client.post("/api/tabs/new", headers=hdrs, json={"url": "javascript:alert(1)"}).status_code == 400
        r_new = client.post("/api/tabs/new", headers=hdrs, json={"url": "https://news.ycombinator.com"})
        assert r_new.status_code == 200
        assert len(r_new.json()["tabs"]) == 3

        # Workflows CRUD
        r_wf = client.post(
            "/api/workflows",
            headers=hdrs,
            json={"name": "daily-check", "goal": "Check inbox", "start_url": "https://mail.google.com", "trust_mode": "readonly"},
        )
        assert r_wf.status_code == 200
        assert len(r_wf.json()["workflows"]) == 1
        assert client.delete("/api/workflows/daily-check", headers=hdrs).status_code == 200
        assert client.get("/api/workflows", headers=hdrs).json()["workflows"] == []

        # LLM add failing smoke test does NOT save
        r_fail = client.post(
            "/api/llms/add",
            headers=hdrs,
            json={
                "name": "groq-main",
                "provider": "groq",
                "model": "bad-model",
                "api_key": "gsk_super_secret_123456",
            },
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["ok"] is False
        assert r_fail.json()["saved"] is False
        assert "llama-3.3-70b-versatile" in r_fail.json()["smoke_test"]["suggested_models"]

        # LLM add passing smoke test saves key to temp .env and masks key in response
        brain._smoke_result = {
            "ok": True,
            "supports_json_mode": True,
            "error_kind": "",
            "message": "Verified groq-main",
            "suggested_models": [],
        }
        r_ok = client.post(
            "/api/llms/add",
            headers=hdrs,
            json={
                "name": "groq-main",
                "provider": "groq",
                "model": "llama-3.3-70b-versatile",
                "api_key": "gsk_super_secret_123456",
                "set_active": True,
            },
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["ok"] is True
        assert r_ok.json()["saved"] is True
        assert "gsk_super_secret_123456" not in r_ok.text
        assert r_ok.json()["llms"]["active_profile"] == "groq-main"
        assert env_file.exists()

        # Delete LLM profile
        r_del = client.delete("/api/llms/groq-main", headers=hdrs)
        assert r_del.status_code == 200
        monkeypatch.delenv("LLM_KEY_GROQ_MAIN", raising=False)


def test_end_to_end_task_confirm_card_and_slash_recall(tmp_path):
    token = "e2e-token"
    settings = Settings(gemini_api_key="k", trust_mode="strict", db_path=tmp_path / "web_e2e.db")
    submit_btn = DistilledElement(1, "button", "button", "submit", "Pay & Submit Order")
    snaps = [
        _snap("https://shop.example.com/checkout", "s1", [submit_btn]),
        _snap("https://shop.example.com/done", "s2", []),
    ]
    brain = _StubBrain(
        decisions=[
            AgentDecision(
                reason="Clicking Submit Order button",
                progress_update="Submitting",
                actions=[ActionCall(tool="click", element_id=1)],
            ),
            AgentDecision(
                reason="Order submitted cleanly",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Order submitted successfully.")],
            ),
        ]
    )
    app = create_app(
        settings=settings,
        browser=_StubBrowser("https://shop.example.com/checkout"),
        distiller=_StubDistiller(snaps),
        brain=brain,
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as client:
        hdrs = _headers(token)
        with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8000"}) as ws:
            ws.send_json({"type": "auth", "token": token})
            assert ws.receive_json()["type"] == "auth_ok"
            assert ws.receive_json()["type"] == "state_snapshot"

            # Start task that will pause on balanced-mode confirm for Submit button
            r_start = client.post("/api/tasks/start", headers=hdrs, json={"goal": "Submit the checkout order"})
            assert r_start.status_code == 200
            assert r_start.json()["started"] is True

            seen_types: list[str] = []
            finished_event = None
            for _ in range(30):
                evt = ws.receive_json()
                etype = evt["type"]
                seen_types.append(etype)
                if etype == "prompt_confirm":
                    pid = evt["data"]["prompt_id"]
                    r_resp = client.post(
                        "/api/tasks/respond",
                        headers=hdrs,
                        json={"prompt_id": pid, "action": "approve", "text": ""},
                    )
                    assert r_resp.status_code == 200
                elif etype == "task_finished":
                    finished_event = evt
                    break

            assert "task_started" in seen_types
            assert "agent_reasoning" in seen_types
            assert "prompt_confirm" in seen_types
            assert "prompt_resolved" in seen_types
            assert finished_event is not None
            assert finished_event["data"]["status"] == "done"
            assert "Order submitted successfully." in finished_event["data"]["summary_text"]

            # Utility slash command /recall works via /api/tasks/start
            r_slash = client.post("/api/tasks/start", headers=hdrs, json={"goal": "/recall checkout"})
            assert r_slash.status_code == 200
            assert r_slash.json()["command_handled"] is True


def test_launcher_scripts_and_non_loopback_host_rejected():
    sh_path = BASE_DIR / "launch_web_app.sh"
    bat_path = BASE_DIR / "launch_web_app.bat"
    assert sh_path.exists()
    assert bat_path.exists()
    sh_text = sh_path.read_text(encoding="utf-8")
    assert 'HOST="127.0.0.1"' in sh_text
    assert "--token" in sh_text
    assert "web_server.py" in sh_text
    assert "open_web_ui_in_agent_browser" in sh_text
    assert "/api/browser/connect" in sh_text

    # web_server.py refuses non-loopback host binding
    rc = web_main(["--host", "0.0.0.0", "--no-browser"])
    assert rc == 1


def test_browser_controller_protects_web_ui_tab_and_opens_fresh_automation_tab(tmp_path):
    class _FakePage:
        def __init__(self, url: str, title: str = "Tab"):
            self.url = url
            self._title = title
            self._closed = False
            self.brought_to_front = False

        def is_closed(self) -> bool:
            return self._closed

        def title(self) -> str:
            return self._title

        def bring_to_front(self) -> None:
            self.brought_to_front = True

        def goto(self, url: str, **kwargs) -> None:
            self.url = url

    class _FakeContext:
        def __init__(self, pages):
            self.pages = list(pages)

        def new_page(self):
            p = _FakePage("about:blank", "New Automation Tab")
            self.pages.append(p)
            return p

    settings = Settings(profiles_dir=tmp_path / "profiles")
    ctrl = BrowserController(settings)
    ctrl.set_protected_origins(["http://127.0.0.1:8000", "http://localhost:8000"])

    # 1. With Web UI tab + normal tab: list_tabs hides Web UI tab and select_tab(1) selects normal tab
    ui_page = _FakePage("http://127.0.0.1:8000/?token=secret", "AI Agent Web UI")
    work_page = _FakePage("https://example.com", "Example")
    ctrl._context = _FakeContext([ui_page, work_page])

    tabs = ctrl.list_tabs()
    assert len(tabs) == 1
    assert tabs[0]["url"] == "https://example.com"
    ctrl.select_tab(1)
    assert ctrl.active_page is work_page

    # Navigating automation tab onto protected Web UI origin is blocked
    ok, msg = ctrl.execute_action({"tool": "goto", "url": "http://127.0.0.1:8000/"})
    assert ok is False
    assert "protected Web UI" in msg

    # 2. If ONLY the Web UI tab is open, get_active_page opens a dedicated automation tab
    ctrl_only_ui = BrowserController(settings)
    ctrl_only_ui.set_protected_origins(["http://127.0.0.1:8000"])
    only_ui_page = _FakePage("http://127.0.0.1:8000/", "AI Agent Web UI")
    ctrl_only_ui._context = _FakeContext([only_ui_page])
    ctrl_only_ui.active_page = only_ui_page

    assert ctrl_only_ui.list_tabs() == []
    active = ctrl_only_ui.get_active_page()
    assert active is not only_ui_page
    assert active.url == "about:blank"
    assert len(ctrl_only_ui.list_tabs()) == 1


def test_open_web_ui_in_agent_browser_launches_and_reuses_same_cdp_profile(tmp_path, monkeypatch):
    import web_server as ws_mod

    settings = Settings(
        default_browser="edge",
        cdp_port=9222,
        profiles_dir=tmp_path / "profiles",
    )
    fake_exe = tmp_path / "msedge.exe"
    fake_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(ws_mod, "find_browser_executable", lambda _b: str(fake_exe))

    launched_cmds: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        launched_cmds.append(list(cmd))
        return SimpleNamespace(pid=1234)

    # 1. CDP NOT listening yet -> launches unified Edge with --remote-debugging-port and --user-data-dir
    monkeypatch.setattr(ws_mod, "_is_cdp_http_ready", lambda port, timeout=1.0: False)
    ok1, desc1 = open_web_ui_in_agent_browser("http://127.0.0.1:8000/?token=abc", settings, popen_fn=fake_popen)
    assert ok1 is True
    assert "launched unified edge" in desc1
    assert "--remote-debugging-port=9222" in launched_cmds[0]
    assert f"--user-data-dir={tmp_path / 'profiles' / 'edge'}" in launched_cmds[0]
    assert "http://127.0.0.1:8000/?token=abc" in launched_cmds[0]

    # 2. CDP ALREADY listening -> reuses running Edge with same --user-data-dir (no duplicate window)
    monkeypatch.setattr(ws_mod, "_is_cdp_http_ready", lambda port, timeout=1.0: True)
    ok2, desc2 = open_web_ui_in_agent_browser("http://127.0.0.1:8000/?token=xyz", settings, popen_fn=fake_popen)
    assert ok2 is True
    assert "reused running edge" in desc2
    assert "--remote-debugging-port=9222" not in launched_cmds[1]
    assert f"--user-data-dir={tmp_path / 'profiles' / 'edge'}" in launched_cmds[1]
    assert "http://127.0.0.1:8000/?token=xyz" in launched_cmds[1]


def test_workflow_delete_with_special_chars_and_chat_reset_preserves_data(tmp_path):
    token = "reset-wf-token"
    settings = Settings(gemini_api_key="AIzaKey1234567890", db_path=tmp_path / "web_reset.db")
    app = create_app(
        settings=settings,
        browser=_StubBrowser(),
        brain=_StubBrain(),
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as client:
        hdrs = _headers(token)

        # 1. Save workflows including one with spaces and a slash, then delete via encoded path
        r_save1 = client.post(
            "/api/workflows",
            headers=hdrs,
            json={"name": "work/daily check", "goal": "Check daily standup"},
        )
        assert r_save1.status_code == 200
        r_save2 = client.post(
            "/api/workflows",
            headers=hdrs,
            json={"name": "keep-me", "goal": "Keep this workflow"},
        )
        assert r_save2.status_code == 200

        r_del = client.delete("/api/workflows/work%2Fdaily%20check", headers=hdrs)
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True
        remaining = [w["name"] for w in r_del.json()["workflows"]]
        assert remaining == ["keep-me"]

        # 2. Seed LLM usage stat & connect WS, then call POST /api/chat/reset
        runtime = app.state.runtime
        runtime.memory.record_llm_usage(
            profile_name="gemini-main",
            task_id=None,
            prompt_tokens=300,
            output_tokens=80,
            latency_ms=250,
            status="ok",
        )
        initial_state = client.get("/api/state", headers=hdrs).json()
        old_conv_id = initial_state["conversation_id"]
        runtime.memory.add_conversation_message(old_conv_id, "user", "Seeded prompt before reset")

        with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8000"}) as ws:
            ws.send_json({"type": "auth", "token": token})
            assert ws.receive_json()["type"] == "auth_ok"
            assert ws.receive_json()["type"] == "state_snapshot"

            r_reset = client.post("/api/chat/reset", headers=hdrs, json={"cancel_running": False})
            assert r_reset.status_code == 200
            body = r_reset.json()
            assert body["reset"] is True
            assert body["conversation_id"] != old_conv_id
            assert body["active_task"]["status"] == "idle"
            assert body["active_task"]["task_id"] is None

            evt = ws.receive_json()
            assert evt["type"] == "chat_reset"
            assert evt["data"]["conversation_id"] == body["conversation_id"]

        # Workflows and LLM profiles/stats are preserved after chat reset
        after_state = client.get("/api/state", headers=hdrs).json()
        assert [w["name"] for w in after_state["workflows"]] == ["keep-me"]
        assert len(after_state["llms"]["stats"]) == 1
        assert after_state["llms"]["stats"][0]["total_prompt_tokens"] == 300

        # Confirm dialog in static/index.html uses explicit type="button" & New Chat button exists
        html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
        assert 'id="btn-new-chat"' in html
        assert 'id="chat-history-container"' in html
        assert 'type="button" id="btn-confirm-danger"' in html
        assert 'type="button" id="btn-confirm-keep"' in html


def test_web_conversations_persist_switch_and_delete(tmp_path):
    token = "conv-token"
    settings = Settings(gemini_api_key="AIzaKey1234567890", db_path=tmp_path / "web_conv.db")
    app = create_app(
        settings=settings,
        browser=_StubBrowser(),
        brain=_StubBrain(),
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as client:
        hdrs = _headers(token)
        runtime = app.state.runtime
        conv1 = runtime._conversation_id
        runtime.memory.add_conversation_message(conv1, "user", "First chat message")
        runtime.memory.add_conversation_message(conv1, "assistant", "First chat reply")

        # New Chat creates a fresh conversation while keeping conv1 in Chat History
        r_reset = client.post("/api/chat/reset", headers=hdrs, json={"cancel_running": False})
        assert r_reset.status_code == 200
        conv2 = r_reset.json()["conversation_id"]
        assert conv2 != conv1
        runtime.memory.add_conversation_message(conv2, "user", "Second chat message")

        r_list = client.get("/api/conversations", headers=hdrs)
        assert r_list.status_code == 200
        ids = [c["id"] for c in r_list.json()["conversations"]]
        assert conv1 in ids and conv2 in ids

        # Switch back to conv1 -> restores its messages
        r_sel = client.post(f"/api/conversations/{conv1}/select", headers=hdrs)
        assert r_sel.status_code == 200
        assert r_sel.json()["conversation_id"] == conv1
        assert [m["content"] for m in r_sel.json()["messages"]] == [
            "First chat message",
            "First chat reply",
        ]

        # GET /api/state includes active conversation_id, conversations, and messages
        r_state = client.get("/api/state", headers=hdrs)
        assert r_state.status_code == 200
        assert r_state.json()["conversation_id"] == conv1
        assert len(r_state.json()["messages"]) == 2

        # Delete conv2
        r_del = client.delete(f"/api/conversations/{conv2}", headers=hdrs)
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True
        assert conv2 not in [c["id"] for c in r_del.json()["conversations"]]


def test_chat_history_persists_slash_failed_resumed_and_avoids_empty_duplicates(tmp_path):
    token = "persist-gaps-token"
    settings = Settings(gemini_api_key="AIzaKey1234567890", db_path=tmp_path / "web_persist.db")

    class _FailThenSucceedBrain(_StubBrain):
        def __init__(self):
            super().__init__()
            self._calls = 0

        def decide(self, **kwargs):
            self._calls += 1
            if self._calls == 1:
                raise RuntimeError("Transient boom")
            return AgentDecision(
                reason="Resumed and finished",
                progress_update="Done",
                actions=[ActionCall(tool="done", summary="Resumed task completed.")],
            )

    app = create_app(
        settings=settings,
        browser=_StubBrowser("https://example.com"),
        distiller=_StubDistiller([_snap("https://example.com", "p1"), _snap("https://example.com", "p1")]),
        brain=_FailThenSucceedBrain(),
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as client:
        hdrs = _headers(token)
        runtime = app.state.runtime
        empty_id = runtime._conversation_id

        # 1. Calling /api/chat/reset while already on an empty conversation reuses it (no duplicate empty rows)
        r_reset_empty = client.post("/api/chat/reset", headers=hdrs, json={"cancel_running": False})
        assert r_reset_empty.status_code == 200
        assert r_reset_empty.json()["conversation_id"] == empty_id
        assert len(r_reset_empty.json()["conversations"]) == 1

        # 2. Slash command /recall persists both user & assistant messages
        r_slash = client.post("/api/tasks/start", headers=hdrs, json={"goal": "/recall test"})
        assert r_slash.status_code == 200
        msgs_after_slash = runtime.memory.get_conversation_messages(empty_id)
        assert [m["role"] for m in msgs_after_slash] == ["user", "assistant"]
        assert msgs_after_slash[0]["content"] == "/recall test"

        # 3. Reset after real messages creates a brand-new conversation while keeping the old one saved
        r_reset_new = client.post("/api/chat/reset", headers=hdrs, json={"cancel_running": False})
        assert r_reset_new.status_code == 200
        conv2 = r_reset_new.json()["conversation_id"]
        assert conv2 != empty_id

        # 4. Run a failing task -> failure message is persisted; then resume -> resume & completion persisted
        with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8000"}) as ws:
            ws.send_json({"type": "auth", "token": token})
            assert ws.receive_json()["type"] == "auth_ok"
            assert ws.receive_json()["type"] == "state_snapshot"

            assert client.post("/api/tasks/start", headers=hdrs, json={"goal": "Check portal"}).status_code == 200
            for _ in range(25):
                if ws.receive_json()["type"] == "task_finished":
                    break

            failed_msgs = runtime.memory.get_conversation_messages(conv2)
            assert any("Stopped due to RuntimeError" in m["content"] for m in failed_msgs)

            # Resume the failed task
            r_res = client.post("/api/tasks/resume", headers=hdrs, json={})
            assert r_res.status_code == 200
            for _ in range(25):
                if ws.receive_json()["type"] == "task_finished":
                    break

            resumed_msgs = runtime.memory.get_conversation_messages(conv2)
            assert any(m["content"].startswith("Resumed task #") for m in resumed_msgs)
            assert any("Resumed task completed." in m["content"] for m in resumed_msgs)

        # Verify GET /api/conversations returns both saved sessions with accurate counts & preview
        convs = client.get("/api/conversations", headers=hdrs).json()["conversations"]
        assert {c["id"] for c in convs} == {empty_id, conv2}
        conv2_meta = next(c for c in convs if c["id"] == conv2)
        assert conv2_meta["title"] == "Check portal"
        assert conv2_meta["message_count"] >= 4
        assert "Resumed task completed." in conv2_meta["preview"]


def test_no_store_cache_headers_and_task_conversation_id_race_guard(tmp_path):
    token = "cache-race-token"
    settings = Settings(gemini_api_key="AIzaKey1234567890", db_path=tmp_path / "web_cache_race.db")
    app = create_app(
        settings=settings,
        browser=_StubBrowser(),
        brain=_StubBrain(),
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as client:
        # 1. No-store cache headers & cache-busted static asset links
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "no-store" in r_idx.headers.get("cache-control", "")
        assert "/static/app.js?v=" in r_idx.text
        assert "/static/styles.css?v=" in r_idx.text

        r_js = client.get("/static/app.js")
        assert r_js.status_code == 200
        assert "no-store" in r_js.headers.get("cache-control", "")

        # 2. Task-to-conversation race guard: summary writes to task's conv_id even after New Chat reset
        runtime = app.state.runtime
        conv_a = runtime._conversation_id
        runtime.memory.add_conversation_message(conv_a, "user", "Task A prompt")
        tid = runtime.memory.create_task("Task A prompt", "edge", "balanced", conversation_id=conv_a)
        runtime.ui.reset_for_task(conversation_id=conv_a)

        # Simulate user switching/resetting to a brand-new conversation conv_b before summary fires
        conv_b = runtime.memory.create_conversation()
        runtime._conversation_id = conv_b

        runtime.ui.show_task_summary(
            task_id=tid,
            status="done",
            elapsed_sec=1.0,
            stats={"total": 1, "ok": 1, "error": 0, "rejected": 0, "skipped": 0, "issues": []},
            summary_text="Task A finished cleanly.",
        )

        msgs_a = runtime.memory.get_conversation_messages(conv_a)
        msgs_b = runtime.memory.get_conversation_messages(conv_b)
        assert any("Task A finished cleanly." in m["content"] for m in msgs_a)
        assert msgs_b == []
