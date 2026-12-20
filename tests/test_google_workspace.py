"""Mocked unit & integration tests for Google Workspace (Gmail, Docs, Drive)."""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from agent import BrowserAgent
from brain import ActionCall, AgentDecision
from config import BASE_DIR, Settings
from distiller import PageSnapshot
from google_workspace import GoogleWorkspaceClient
from memory import MemoryStore
from safety import SafetyGuard
from web_server import create_app


class _Exec:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


def _make_mock_service_factory(recorded: list[tuple[str, dict]]):
    def factory(name: str, version: str):
        if name == "docs":
            class _Docs:
                def documents(self):
                    return self

                def create(self, body):
                    recorded.append(("docs.create", body))
                    return _Exec({"documentId": "doc_123", "title": body["title"]})

                def get(self, documentId):
                    recorded.append(("docs.get", {"documentId": documentId}))
                    return _Exec(
                        {
                            "documentId": documentId,
                            "title": "Project Update",
                            "body": {
                                "content": [
                                    {
                                        "endIndex": 15,
                                        "paragraph": {
                                            "elements": [{"textRun": {"content": "Hello World!\n"}}]
                                        },
                                    }
                                ]
                            },
                        }
                    )

                def batchUpdate(self, documentId, body):
                    recorded.append(("docs.batchUpdate", {"documentId": documentId, "body": body}))
                    return _Exec({})

            return _Docs()

        if name == "drive":
            class _Drive:
                def files(self):
                    return self

                def permissions(self):
                    return self

                def list(self, **kwargs):
                    recorded.append(("drive.list", kwargs))
                    return _Exec(
                        {
                            "files": [
                                {
                                    "id": "doc_123",
                                    "name": "Project Update",
                                    "webViewLink": "https://docs.google.com/document/d/doc_123/edit",
                                }
                            ]
                        }
                    )

                def create(self, fileId, body, fields):
                    recorded.append(("drive.permissions.create", {"fileId": fileId, "body": body}))
                    return _Exec({"id": "perm_1"})

                def get(self, fileId, fields):
                    return _Exec(
                        {
                            "id": fileId,
                            "name": "Project Update",
                            "webViewLink": f"https://docs.google.com/document/d/{fileId}/edit",
                        }
                    )

                def export(self, fileId, mimeType):
                    recorded.append(("drive.export", {"fileId": fileId, "mimeType": mimeType}))
                    return _Exec(b"%PDF-1.4 fake pdf bytes")

            return _Drive()

        class _Gmail:
            def users(self):
                return self

            def messages(self):
                return self

            def drafts(self):
                return self

            def getProfile(self, userId):
                return _Exec({"emailAddress": "me@example.com"})

            def list(self, **kwargs):
                recorded.append(("gmail.list", kwargs))
                return _Exec({"messages": [{"id": "m_1"}]})

            def get(self, userId, id, format="full", metadataHeaders=None):
                b64 = base64.urlsafe_b64encode(b"Body text here").decode("ascii")
                return _Exec(
                    {
                        "id": id,
                        "threadId": "t_1",
                        "snippet": "Body text here",
                        "payload": {
                            "mimeType": "text/plain",
                            "headers": [
                                {"name": "From", "value": "boss@example.com"},
                                {"name": "To", "value": "me@example.com"},
                                {"name": "Subject", "value": "Status?"},
                            ],
                            "body": {"data": b64},
                        },
                    }
                )

            def create(self, userId, body):
                recorded.append(("gmail.draft", body))
                return _Exec({"id": "draft_1"})

            def send(self, userId, body):
                recorded.append(("gmail.send", body))
                return _Exec({"id": "sent_1"})

        return _Gmail()

    return factory


def test_google_workspace_client_docs_drive_and_gmail(tmp_path):
    recorded: list[tuple[str, dict]] = []
    client = GoogleWorkspaceClient(
        credentials_path=tmp_path / "google_credentials.json",
        token_path=tmp_path / "google_token.json",
        exports_dir=tmp_path / "exports",
        service_factory=_make_mock_service_factory(recorded),
    )

    st = client.get_status()
    assert st["connected"] is True
    assert st["email"] == "me@example.com"

    created = client.docs_create("Project Update", "Summary bullet 1")
    assert created["document_id"] == "doc_123"
    assert created["url"] == "https://docs.google.com/document/d/doc_123/edit"

    read_doc = client.docs_read("doc_123")
    assert "Hello World!" in read_doc["text"]

    appended = client.docs_append("doc_123", "\nMore details")
    assert appended["appended_chars"] == len("\nMore details")

    shared = client.drive_share_link("doc_123", role="reader", anyone_with_link=True)
    assert shared["role"] == "reader"
    assert "doc_123" in shared["url"]

    pdf_path = client.drive_export("doc_123", export_format="pdf", filename="Project Update")
    assert pdf_path.exists()
    assert pdf_path.suffix == ".pdf"

    found_emails = client.gmail_search("Status")
    assert len(found_emails) == 1
    assert found_emails[0]["subject"] == "Status?"

    full_email = client.gmail_read("m_1")
    assert full_email["body"] == "Body text here"

    draft = client.gmail_draft(to="alex@example.com", subject="Doc", body=shared["url"], attachment_path=pdf_path)
    assert draft["draft_id"] == "draft_1"

    sent = client.gmail_send(to="alex@example.com", subject="Doc", body=shared["url"])
    assert sent["message_id"] == "sent_1"


def test_google_workspace_safety_guardrails():
    guard = SafetyGuard()
    # Read tools always allowed
    assert guard.evaluate({"tool": "gmail_search", "query": "test"}, None, "", "readonly").decision == "allow"
    assert guard.evaluate({"tool": "docs_read", "document_id": "1"}, None, "", "readonly").decision == "allow"

    # gmail_send & drive_share_link follow Trust Mode
    assert guard.evaluate({"tool": "gmail_send", "to": "a@b.com", "subject": "Hi"}, None, "", "balanced").decision == "confirm"
    assert guard.evaluate({"tool": "gmail_send", "to": "a@b.com", "subject": "Hi"}, None, "", "strict").decision == "confirm"
    assert guard.evaluate({"tool": "gmail_send", "to": "a@b.com", "subject": "Hi"}, None, "", "readonly").decision == "block"
    assert guard.evaluate({"tool": "gmail_send", "to": "a@b.com", "subject": "Hi"}, None, "", "turbo").decision == "allow"

    assert guard.evaluate({"tool": "drive_share_link", "file_id": "f1"}, None, "", "balanced").decision == "confirm"
    assert guard.evaluate({"tool": "drive_share_link", "file_id": "f1"}, None, "", "readonly").decision == "block"
    assert guard.evaluate({"tool": "drive_share_link", "file_id": "f1"}, None, "", "turbo").decision == "allow"


def test_agent_create_doc_auto_opens_edge_tab_and_chains_gmail_send(tmp_path):
    recorded: list[tuple[str, dict]] = []
    gw = GoogleWorkspaceClient(
        credentials_path=tmp_path / "creds.json",
        token_path=tmp_path / "token.json",
        exports_dir=tmp_path / "exports",
        service_factory=_make_mock_service_factory(recorded),
    )

    class _FakeBrowser:
        def __init__(self):
            self.page = SimpleNamespace(url="https://example.com")
            self.opened_tabs = []

        def get_active_page(self):
            return self.page

        def open_new_tab(self, url=None):
            self.opened_tabs.append(url)
            self.page.url = url or "about:blank"
            return self.page

    class _FakeDistiller:
        def distill(self, page, max_chars=9000):
            return PageSnapshot(
                url=page.url,
                title="Page",
                visible_text="ok",
                elements=[],
                elements_by_id={},
                page_hash="h1",
                flags={"has_password_field": False, "has_captcha": False},
                formatted_text="URL: " + page.url,
            )

    class _FakeBrain:
        def __init__(self):
            self.decisions = [
                AgentDecision(
                    reason="Create the requested Google Doc",
                    progress_update="Creating doc",
                    actions=[ActionCall(tool="docs_create", doc_title="Weekly Report", doc_content="All green.")],
                ),
                AgentDecision(
                    reason="Send the Doc link via Gmail",
                    progress_update="Sending email",
                    actions=[
                        ActionCall(
                            tool="gmail_send",
                            to="alex@example.com",
                            subject="Weekly Report",
                            body="Here is the doc: https://docs.google.com/document/d/doc_123/edit",
                        )
                    ],
                ),
                AgentDecision(
                    reason="Finished chaining doc create and email",
                    progress_update="Done",
                    actions=[ActionCall(tool="done", summary="Created Weekly Report doc and emailed the link to alex@example.com.")],
                ),
            ]

        def decide(self, **kwargs):
            return self.decisions.pop(0)

    class _FakeUI:
        def __init__(self):
            self.confirms = []

        def info(self, msg): pass
        def status(self, msg): pass
        def warn(self, msg): pass
        def confirm(self, prompt):
            self.confirms.append(prompt)
            return ("approve", "")
        def ask_user(self, q, opts=None): return ("answer", "ok")
        def manual_pause(self, m): return "continue"

    browser = _FakeBrowser()
    ui = _FakeUI()
    with MemoryStore(tmp_path / "gw_agent.db") as mem:
        agent = BrowserAgent(
            settings=Settings(gemini_api_key="k", trust_mode="balanced", db_path=tmp_path / "gw_agent.db"),
            browser=browser,
            distiller=_FakeDistiller(),
            brain=_FakeBrain(),
            safety=SafetyGuard(),
            memory=mem,
            ui=ui,
            google_workspace=gw,
        )
        res = agent.run("Create a doc Weekly Report and send it to alex@example.com")
        assert res["status"] == "done"
        assert browser.opened_tabs == ["https://docs.google.com/document/d/doc_123/edit"]
        assert len(ui.confirms) == 1
        assert "alex@example.com" in ui.confirms[0]
        assert any(call[0] == "gmail.send" for call in recorded)


def test_web_server_google_endpoints_and_ui_card(tmp_path):
    token = "gw-web-token"
    gw = GoogleWorkspaceClient(
        credentials_path=tmp_path / "creds.json",
        token_path=tmp_path / "token.json",
        exports_dir=tmp_path / "exports",
        service_factory=_make_mock_service_factory([]),
    )
    app = create_app(
        settings=Settings(gemini_api_key="AIzaKey1234567890", db_path=tmp_path / "gw_web.db"),
        google_workspace=gw,
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as client:
        hdrs = {"Authorization": f"Bearer {token}", "X-Session-Token": token}
        r_status = client.get("/api/google/status", headers=hdrs)
        assert r_status.status_code == 200
        assert r_status.json()["connected"] is True
        assert r_status.json()["email"] == "me@example.com"

        r_disc = client.post("/api/google/disconnect", headers=hdrs)
        assert r_disc.status_code == 200

        html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
        assert 'id="btn-google-connect"' in html
        assert 'id="google-ws-badge"' in html
        assert 'id="google-account-select"' in html


def test_google_workspace_multi_account_migration_switch_and_fallback(tmp_path):
    import json

    legacy_token = tmp_path / "google_token.json"
    tokens_dir = tmp_path / "google_tokens"
    legacy_token.write_text(
        json.dumps({"token": "fake-legacy", "account_email": "personal@gmail.com"}),
        encoding="utf-8",
    )

    client = GoogleWorkspaceClient(
        credentials_path=tmp_path / "google_credentials.json",
        token_path=legacy_token,
        tokens_dir=tokens_dir,
        exports_dir=tmp_path / "exports",
    )

    # Legacy google_token.json migrated automatically as 'default'
    accts = client.list_accounts()
    assert len(accts) == 1
    assert accts[0]["name"] == "default"
    assert accts[0]["email"] == "personal@gmail.com"
    assert accts[0]["active"] is True

    # Add a second saved account token directly
    (tokens_dir / "work.json").write_text(
        json.dumps({"token": "fake-work", "account_email": "work@company.com"}),
        encoding="utf-8",
    )
    accts2 = client.list_accounts()
    assert [a["name"] for a in accts2] == ["default", "work"]

    # Switch active account to 'work'
    st_work = client.set_active_account("work")
    assert st_work["active_account"] == "work"
    assert any(a["name"] == "work" and a["active"] for a in st_work["accounts"])

    # Test Web API /api/google/use
    token = "multi-gw-token"
    app = create_app(
        settings=Settings(gemini_api_key="AIzaKey1234567890", db_path=tmp_path / "gw_multi.db"),
        google_workspace=client,
        session_token=token,
        env_file=tmp_path / ".env",
    )
    with TestClient(app) as http:
        hdrs = {"Authorization": f"Bearer {token}", "X-Session-Token": token}
        r_use = http.post("/api/google/use", headers=hdrs, json={"name": "default"})
        assert r_use.status_code == 200
        assert r_use.json()["active_account"] == "default"

    # Disconnecting 'default' falls back cleanly to 'work'
    st_after = client.disconnect("default")
    assert st_after["active_account"] == "work"
    assert [a["name"] for a in st_after["accounts"]] == ["work"]
