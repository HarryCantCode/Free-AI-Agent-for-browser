"""Built-in Google Workspace integration (Gmail, Google Docs, Google Drive) via OAuth 2.0."""

from __future__ import annotations

import base64
import json
import mimetypes
import re
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Optional

from config import BASE_DIR

GOOGLE_WORKSPACE_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/drive",
)

DEFAULT_CREDENTIALS_PATH = BASE_DIR / "google_credentials.json"
DEFAULT_TOKEN_PATH = BASE_DIR / "google_token.json"
DEFAULT_TOKENS_DIR = BASE_DIR / "google_tokens"

EXPORT_MIME_TYPES: dict[str, tuple[str, str]] = {
    "pdf": ("application/pdf", ".pdf"),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".docx",
    ),
    "txt": ("text/plain", ".txt"),
}


class GoogleWorkspaceError(RuntimeError):
    """Raised when Google Workspace authentication or an API call fails."""


def _sanitize_filename(raw_name: str, fallback: str = "google_doc") -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in {"-", "_", " "} else "_" for ch in (raw_name or "").strip())
    cleaned = "_".join(cleaned.split())[:80]
    return cleaned or fallback


def _extract_email_body(payload: dict[str, Any]) -> str:
    """Recursively extract plain-text (or stripped HTML) body from a Gmail message payload."""
    mime = str(payload.get("mimeType") or "")
    body_data = (payload.get("body") or {}).get("data")
    if body_data and mime == "text/plain":
        try:
            return base64.urlsafe_b64decode(body_data.encode("ascii")).decode("utf-8", errors="replace").strip()
        except Exception:
            pass

    for part in payload.get("parts") or []:
        if isinstance(part, dict):
            extracted = _extract_email_body(part)
            if extracted:
                return extracted

    if body_data:
        try:
            return base64.urlsafe_b64decode(body_data.encode("ascii")).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
    return ""


def _extract_doc_text(doc_json: dict[str, Any]) -> str:
    """Flatten a Google Docs API document JSON body into plain text."""
    lines: list[str] = []
    body = doc_json.get("body") or {}
    for elem in body.get("content") or []:
        para = elem.get("paragraph")
        if not isinstance(para, dict):
            continue
        chunks: list[str] = []
        for pe in para.get("elements") or []:
            text_run = pe.get("textRun")
            if isinstance(text_run, dict) and text_run.get("content"):
                chunks.append(str(text_run["content"]))
        if chunks:
            lines.append("".join(chunks))
    return "".join(lines).strip()


def _sanitize_account_name(raw_name: str, fallback: str = "default") -> str:
    """Normalize a Google account profile name to a safe lowercase filename stem."""
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", (raw_name or "").strip().lower()).strip("-_")
    return cleaned[:48] or fallback


class GoogleWorkspaceClient:
    """Manages local OAuth 2.0 tokens (supporting multiple named accounts) for Gmail, Docs, and Drive."""

    def __init__(
        self,
        *,
        credentials_path: Optional[Path] = None,
        token_path: Optional[Path] = None,
        tokens_dir: Optional[Path] = None,
        exports_dir: Optional[Path] = None,
        service_factory: Optional[Any] = None,
    ) -> None:
        self.credentials_path = Path(credentials_path) if credentials_path else DEFAULT_CREDENTIALS_PATH
        self.token_path = Path(token_path) if token_path else DEFAULT_TOKEN_PATH
        self.tokens_dir = Path(tokens_dir) if tokens_dir else (self.token_path.parent / "google_tokens")
        self._active_file = self.tokens_dir / "active.txt"
        self.exports_dir = Path(exports_dir) if exports_dir else (BASE_DIR / "exports")
        self._service_factory = service_factory
        self._creds: Any = None
        self._services: dict[str, Any] = {}
        self._connected_email: str = ""
        self._active_account: str = ""
        self._migrate_legacy_token()

    def _migrate_legacy_token(self) -> None:
        """Auto-migrate legacy single google_token.json into google_tokens/default.json once."""
        if not self.token_path.exists():
            return
        if self._list_token_files():
            return
        try:
            self.tokens_dir.mkdir(parents=True, exist_ok=True)
            dest = self.tokens_dir / "default.json"
            dest.write_text(self.token_path.read_text(encoding="utf-8"), encoding="utf-8")
            self._write_active_account("default")
        except Exception:
            pass

    def _list_token_files(self) -> list[Path]:
        if not self.tokens_dir.exists():
            return []
        return sorted(p for p in self.tokens_dir.glob("*.json") if p.is_file())

    def _read_active_account(self) -> str:
        if self._active_account:
            return self._active_account
        if self._active_file.exists():
            try:
                val = self._active_file.read_text(encoding="utf-8").strip()
                if val:
                    self._active_account = _sanitize_account_name(val)
                    return self._active_account
            except Exception:
                pass
        files = self._list_token_files()
        if files:
            self._active_account = files[0].stem
            return self._active_account
        return ""

    def _write_active_account(self, name: str) -> None:
        cleaned = _sanitize_account_name(name)
        self.tokens_dir.mkdir(parents=True, exist_ok=True)
        self._active_file.write_text(cleaned, encoding="utf-8")
        self._active_account = cleaned

    def _token_file_for(self, name: str) -> Path:
        cleaned = _sanitize_account_name(name)
        resolved = (self.tokens_dir / f"{cleaned}.json").resolve()
        if self.tokens_dir.resolve() not in resolved.parents:
            raise GoogleWorkspaceError(f"Invalid account name: {name!r}")
        return resolved

    def list_accounts(self) -> list[dict[str, Any]]:
        """Return saved Google account names and active flag (never exposes OAuth tokens)."""
        self._migrate_legacy_token()
        active = self._read_active_account()
        accounts: list[dict[str, Any]] = []
        for path in self._list_token_files():
            email = ""
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                email = str(raw.get("account_email") or "")
            except Exception:
                email = ""
            accounts.append(
                {
                    "name": path.stem,
                    "email": email,
                    "active": path.stem == active,
                }
            )
        return accounts

    def set_active_account(self, name: str) -> dict[str, Any]:
        """Switch the active Google Workspace account instantly without re-signing in."""
        cleaned = _sanitize_account_name(name)
        target = self._token_file_for(cleaned)
        if not target.exists():
            raise GoogleWorkspaceError(f"Google account {name!r} is not saved.")
        self._write_active_account(cleaned)
        self._creds = None
        self._services.clear()
        self._connected_email = ""
        return self.get_status()

    def _resolve_credentials_path(self) -> Path:
        """Return google_credentials.json, or fallback to a single client_secret*.json in BASE_DIR."""
        if self.credentials_path.exists():
            return self.credentials_path
        matches = sorted(self.credentials_path.parent.glob("client_secret*.json"))
        if matches:
            return matches[0]
        return self.credentials_path

    def has_credentials_file(self) -> bool:
        return self._resolve_credentials_path().exists()

    def is_connected(self) -> bool:
        if self._service_factory is not None:
            return True
        if self._creds is not None and getattr(self._creds, "valid", False):
            return True
        active = self._read_active_account()
        if active and self._token_file_for(active).exists():
            return True
        return self.token_path.exists()

    def get_status(self) -> dict[str, Any]:
        """Return safe status metadata without ever exposing OAuth tokens or client secrets."""
        has_creds = self.has_credentials_file()
        connected = self.is_connected()
        active_account = self._read_active_account()
        accounts = self.list_accounts()
        email = self._connected_email
        if connected and not email:
            try:
                profile = self._get_service("gmail", "v1").users().getProfile(userId="me").execute()
                email = str(profile.get("emailAddress") or "")
                self._connected_email = email
                if active_account and email:
                    self._save_account_email_meta(active_account, email)
                    accounts = self.list_accounts()
            except Exception:
                email = ""
        return {
            "connected": connected,
            "has_credentials_file": has_creds,
            "credentials_file": self.credentials_path.name,
            "email": email,
            "active_account": active_account,
            "accounts": accounts,
            "services": ["gmail", "docs", "drive"],
            "setup_doc": "docs/google-workspace-setup.md",
        }

    def _save_account_email_meta(self, account_name: str, email: str) -> None:
        """Store non-secret display email alongside the token JSON for the account dropdown."""
        try:
            tf = self._token_file_for(account_name)
            if not tf.exists():
                return
            data = json.loads(tf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("account_email") != email:
                data["account_email"] = email
                tf.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_credentials(self) -> Any:
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
        except ImportError as exc:
            raise GoogleWorkspaceError(
                "Google API libraries are not installed. Run: pip install -r requirements.txt"
            ) from exc

        if self._creds is not None and getattr(self._creds, "valid", False):
            return self._creds

        active = self._read_active_account()
        candidate_file = self._token_file_for(active) if active else self.token_path
        if not candidate_file.exists() and self.token_path.exists():
            candidate_file = self.token_path

        if candidate_file.exists():
            creds = Credentials.from_authorized_user_file(
                str(candidate_file),
                scopes=list(GOOGLE_WORKSPACE_SCOPES),
            )
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
                candidate_file.write_text(creds.to_json(), encoding="utf-8")
            if creds and creds.valid:
                self._creds = creds
                return creds

        raise GoogleWorkspaceError(
            "Google Workspace is not connected yet. Click 'Connect Google' in the Web UI "
            "or run '/google connect' in the CLI."
        )

    def connect_oauth(self, *, account_name: str = "", open_browser: bool = True) -> dict[str, Any]:
        """Run local Desktop OAuth 2.0 flow and save refreshable token under google_tokens/<name>.json."""
        creds_path = self._resolve_credentials_path()
        if not creds_path.exists():
            raise GoogleWorkspaceError(
                f"Missing {self.credentials_path.name}. Follow docs/google-workspace-setup.md "
                f"to download your OAuth Desktop client JSON to {self.credentials_path}."
            )
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
        except ImportError as exc:
            raise GoogleWorkspaceError(
                "google-auth-oauthlib is not installed. Run: pip install -r requirements.txt"
            ) from exc

        flow = InstalledAppFlow.from_client_secrets_file(
            str(creds_path),
            scopes=list(GOOGLE_WORKSPACE_SCOPES),
        )
        creds = flow.run_local_server(port=0, open_browser=open_browser)

        # Fetch account email so blank account_name gets a readable label
        self._creds = creds
        self._services.clear()
        self._connected_email = ""
        detected_email = ""
        try:
            profile = self._get_service("gmail", "v1").users().getProfile(userId="me").execute()
            detected_email = str(profile.get("emailAddress") or "")
            self._connected_email = detected_email
        except Exception:
            detected_email = ""

        fallback_name = detected_email.split("@", 1)[0] if detected_email else f"account-{len(self._list_token_files()) + 1}"
        target_name = _sanitize_account_name(account_name or fallback_name)
        token_data = json.loads(creds.to_json())
        if detected_email:
            token_data["account_email"] = detected_email
        self.tokens_dir.mkdir(parents=True, exist_ok=True)
        self._token_file_for(target_name).write_text(json.dumps(token_data, indent=2), encoding="utf-8")
        self._write_active_account(target_name)
        return self.get_status()

    def disconnect(self, account_name: Optional[str] = None) -> dict[str, Any]:
        """Remove a saved Google account token (defaults to active) and fall back to another if available."""
        target_name = _sanitize_account_name(account_name) if account_name else self._read_active_account()
        if target_name:
            tf = self._token_file_for(target_name)
            if tf.exists():
                try:
                    tf.unlink()
                except Exception as exc:
                    raise GoogleWorkspaceError(f"Could not delete token file: {exc}") from exc
        if not account_name and self.token_path.exists():
            try:
                self.token_path.unlink()
            except Exception:
                pass

        if target_name == self._read_active_account() or not account_name:
            self._creds = None
            self._services.clear()
            self._connected_email = ""
            remaining = self._list_token_files()
            if remaining:
                self._write_active_account(remaining[0].stem)
            else:
                self._active_account = ""
                if self._active_file.exists():
                    try:
                        self._active_file.unlink()
                    except Exception:
                        pass
        return self.get_status()

    def _get_service(self, name: str, version: str) -> Any:
        key = f"{name}:{version}"
        if key in self._services:
            return self._services[key]
        if self._service_factory is not None:
            svc = self._service_factory(name, version)
            self._services[key] = svc
            return svc
        try:
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise GoogleWorkspaceError(
                "google-api-python-client is not installed. Run: pip install -r requirements.txt"
            ) from exc
        creds = self._load_credentials()
        svc = build(name, version, credentials=creds, cache_discovery=False)
        self._services[key] = svc
        return svc

    # ------------------------------------------------------------------
    # Google Docs
    # ------------------------------------------------------------------

    def docs_create(self, title: str, content: str = "") -> dict[str, Any]:
        """Create a new Google Doc, optionally insert initial text, and return metadata + URL."""
        cleaned_title = (title or "Untitled Document").strip()[:160]
        docs = self._get_service("docs", "v1")
        created = docs.documents().create(body={"title": cleaned_title}).execute()
        doc_id = str(created.get("documentId") or "")
        if not doc_id:
            raise GoogleWorkspaceError("Google Docs API did not return a documentId.")
        if content:
            docs.documents().batchUpdate(
                documentId=doc_id,
                body={
                    "requests": [
                        {
                            "insertText": {
                                "location": {"index": 1},
                                "text": content,
                            }
                        }
                    ]
                },
            ).execute()
        url = f"https://docs.google.com/document/d/{doc_id}/edit"
        return {
            "document_id": doc_id,
            "title": cleaned_title,
            "url": url,
        }

    def docs_read(self, document_id: str, max_chars: int = 8000) -> dict[str, Any]:
        cleaned_id = (document_id or "").strip()
        if not cleaned_id:
            raise GoogleWorkspaceError("document_id is required.")
        docs = self._get_service("docs", "v1")
        doc = docs.documents().get(documentId=cleaned_id).execute()
        text = _extract_doc_text(doc)
        return {
            "document_id": cleaned_id,
            "title": str(doc.get("title") or ""),
            "url": f"https://docs.google.com/document/d/{cleaned_id}/edit",
            "text": text[:max_chars],
        }

    def docs_append(self, document_id: str, text: str) -> dict[str, Any]:
        cleaned_id = (document_id or "").strip()
        if not cleaned_id:
            raise GoogleWorkspaceError("document_id is required.")
        if not text:
            raise GoogleWorkspaceError("text to append cannot be empty.")
        docs = self._get_service("docs", "v1")
        doc = docs.documents().get(documentId=cleaned_id).execute()
        body_content = (doc.get("body") or {}).get("content") or []
        end_index = 1
        if body_content:
            end_index = max(1, int(body_content[-1].get("endIndex") or 2) - 1)
        docs.documents().batchUpdate(
            documentId=cleaned_id,
            body={
                "requests": [
                    {
                        "insertText": {
                            "location": {"index": end_index},
                            "text": text,
                        }
                    }
                ]
            },
        ).execute()
        return {
            "document_id": cleaned_id,
            "url": f"https://docs.google.com/document/d/{cleaned_id}/edit",
            "appended_chars": len(text),
        }

    # ------------------------------------------------------------------
    # Google Drive
    # ------------------------------------------------------------------

    def drive_search(self, query: str = "", max_results: int = 10) -> list[dict[str, Any]]:
        drive = self._get_service("drive", "v3")
        bounded = max(1, min(int(max_results), 30))
        q_clean = (query or "").replace("'", "\\'").strip()
        drive_q = f"trashed = false and name contains '{q_clean}'" if q_clean else "trashed = false"
        res = (
            drive.files()
            .list(
                q=drive_q,
                pageSize=bounded,
                fields="files(id, name, mimeType, webViewLink, modifiedTime)",
                orderBy="modifiedTime desc",
            )
            .execute()
        )
        return [dict(f) for f in (res.get("files") or [])]

    def drive_share_link(
        self,
        file_id: str,
        *,
        role: str = "reader",
        anyone_with_link: bool = True,
    ) -> dict[str, Any]:
        """Return a shareable Google Drive link, optionally granting anyone-with-link access."""
        cleaned_id = (file_id or "").strip()
        if not cleaned_id:
            raise GoogleWorkspaceError("file_id is required.")
        norm_role = role.strip().lower()
        if norm_role not in {"reader", "commenter", "writer"}:
            raise GoogleWorkspaceError(f"Invalid share role {role!r}. Use reader, commenter, or writer.")
        drive = self._get_service("drive", "v3")
        if anyone_with_link:
            drive.permissions().create(
                fileId=cleaned_id,
                body={"type": "anyone", "role": norm_role},
                fields="id",
            ).execute()
        meta = (
            drive.files()
            .get(fileId=cleaned_id, fields="id, name, webViewLink")
            .execute()
        )
        link = str(meta.get("webViewLink") or f"https://drive.google.com/file/d/{cleaned_id}/view")
        return {
            "file_id": cleaned_id,
            "name": str(meta.get("name") or ""),
            "url": link,
            "role": norm_role if anyone_with_link else "unchanged",
        }

    def drive_export(
        self,
        file_id: str,
        *,
        export_format: str = "pdf",
        filename: str = "",
    ) -> Path:
        """Export a Google Doc to exports/<filename>.<pdf|docx|txt> and return its path."""
        cleaned_id = (file_id or "").strip()
        if not cleaned_id:
            raise GoogleWorkspaceError("file_id is required.")
        fmt = (export_format or "pdf").strip().lower()
        if fmt not in EXPORT_MIME_TYPES:
            raise GoogleWorkspaceError(f"Unsupported export format {fmt!r}. Use pdf, docx, or txt.")
        mime, ext = EXPORT_MIME_TYPES[fmt]
        drive = self._get_service("drive", "v3")
        raw_bytes = drive.files().export(fileId=cleaned_id, mimeType=mime).execute()
        if isinstance(raw_bytes, str):
            raw_bytes = raw_bytes.encode("utf-8")

        self.exports_dir.mkdir(parents=True, exist_ok=True)
        base = _sanitize_filename(filename or f"doc_{cleaned_id[:8]}")
        out_path = (self.exports_dir / f"{base}{ext}").resolve()
        if self.exports_dir.resolve() not in out_path.parents:
            raise GoogleWorkspaceError("Export path escapes exports directory.")
        out_path.write_bytes(bytes(raw_bytes))
        return out_path

    # ------------------------------------------------------------------
    # Gmail
    # ------------------------------------------------------------------

    def gmail_search(self, query: str = "", max_results: int = 8) -> list[dict[str, Any]]:
        gmail = self._get_service("gmail", "v1")
        bounded = max(1, min(int(max_results), 25))
        res = (
            gmail.users()
            .messages()
            .list(userId="me", q=(query or "").strip(), maxResults=bounded)
            .execute()
        )
        items: list[dict[str, Any]] = []
        for entry in res.get("messages") or []:
            mid = str(entry.get("id") or "")
            if not mid:
                continue
            msg = (
                gmail.users()
                .messages()
                .get(
                    userId="me",
                    id=mid,
                    format="metadata",
                    metadataHeaders=["From", "To", "Subject", "Date"],
                )
                .execute()
            )
            headers = {
                str(h.get("name", "")).lower(): str(h.get("value", ""))
                for h in (msg.get("payload") or {}).get("headers") or []
            }
            items.append(
                {
                    "id": mid,
                    "thread_id": str(msg.get("threadId") or ""),
                    "from": headers.get("from", ""),
                    "to": headers.get("to", ""),
                    "subject": headers.get("subject", "(no subject)"),
                    "date": headers.get("date", ""),
                    "snippet": str(msg.get("snippet") or "")[:200],
                }
            )
        return items

    def gmail_read(self, message_id: str, max_chars: int = 6000) -> dict[str, Any]:
        cleaned_id = (message_id or "").strip()
        if not cleaned_id:
            raise GoogleWorkspaceError("message_id is required.")
        gmail = self._get_service("gmail", "v1")
        msg = gmail.users().messages().get(userId="me", id=cleaned_id, format="full").execute()
        payload = msg.get("payload") or {}
        headers = {
            str(h.get("name", "")).lower(): str(h.get("value", ""))
            for h in payload.get("headers") or []
        }
        body = _extract_email_body(payload)
        return {
            "id": cleaned_id,
            "from": headers.get("from", ""),
            "to": headers.get("to", ""),
            "subject": headers.get("subject", "(no subject)"),
            "date": headers.get("date", ""),
            "body": body[:max_chars],
        }

    def _build_mime_message(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        attachment_path: Optional[Path] = None,
    ) -> str:
        if not (to or "").strip():
            raise GoogleWorkspaceError("Recipient email address ('to') is required.")
        msg = EmailMessage()
        msg["To"] = to.strip()
        msg["Subject"] = (subject or "").strip()
        msg.set_content(body or "")

        if attachment_path is not None:
            resolved = Path(attachment_path).resolve()
            if not resolved.exists() or self.exports_dir.resolve() not in resolved.parents:
                raise GoogleWorkspaceError("Attachment must exist inside the exports directory.")
            mime_type, _ = mimetypes.guess_type(str(resolved))
            maintype, subtype = (mime_type or "application/octet-stream").split("/", 1)
            msg.add_attachment(
                resolved.read_bytes(),
                maintype=maintype,
                subtype=subtype,
                filename=resolved.name,
            )
        return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")

    def gmail_draft(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        attachment_path: Optional[Path] = None,
    ) -> dict[str, Any]:
        raw = self._build_mime_message(to=to, subject=subject, body=body, attachment_path=attachment_path)
        gmail = self._get_service("gmail", "v1")
        created = (
            gmail.users()
            .drafts()
            .create(userId="me", body={"message": {"raw": raw}})
            .execute()
        )
        return {
            "draft_id": str(created.get("id") or ""),
            "to": to.strip(),
            "subject": (subject or "").strip(),
        }

    def gmail_send(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        attachment_path: Optional[Path] = None,
    ) -> dict[str, Any]:
        raw = self._build_mime_message(to=to, subject=subject, body=body, attachment_path=attachment_path)
        gmail = self._get_service("gmail", "v1")
        sent = (
            gmail.users()
            .messages()
            .send(userId="me", body={"raw": raw})
            .execute()
        )
        return {
            "message_id": str(sent.get("id") or ""),
            "to": to.strip(),
            "subject": (subject or "").strip(),
        }
