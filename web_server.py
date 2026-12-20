"""Localhost-secured FastAPI + WebSocket backend for the Personal Browser AI Agent Web UI."""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import json
import os
import re
import secrets
import subprocess
import threading
import time
import uuid
import webbrowser
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import unquote, urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agent import BrowserAgent
from brain import GeminiBrain, UserCancelRequested
from browser import BrowserController, CDPAttachError, _is_cdp_http_ready
from config import (
    BASE_DIR,
    ConfigError,
    DEFAULT_GEMINI_MODEL,
    LLMProviderConfig,
    OPENAI_COMPAT_PRESETS,
    Settings,
    VALID_BROWSERS,
    VALID_SPEED_PROFILES,
    VALID_TRUST_MODES,
    apply_speed_profile,
    find_browser_executable,
    has_valid_api_key,
    load_settings,
    make_profile_env_var,
    mask_api_key,
    resolve_profile_providers,
    upsert_env_var,
)
from distiller import PageDistiller
from google_workspace import GoogleWorkspaceClient, GoogleWorkspaceError
from memory import MemoryStore
from safety import SafetyGuard
from scraper import DataScraper, VALID_EXPORT_FORMATS, VALID_SCRAPE_MODES, export_records

STATIC_DIR = BASE_DIR / "static"
RESUMABLE_STATUSES = {"running", "paused", "cancelled", "failed"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_allowed_localhost_origin(origin: Optional[str]) -> bool:
    """Allow missing Origin (non-browser clients) or loopback http(s) origins only."""
    if not origin:
        return True
    parsed = urlparse(origin.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def open_web_ui_in_agent_browser(
    launch_url: str,
    settings: Settings,
    *,
    popen_fn: Any = subprocess.Popen,
) -> tuple[bool, str]:
    """Open the Web Chat UI inside the exact same Edge/Chrome instance controlled by the agent.

    - If the agent's browser is already listening on `127.0.0.1:<cdp_port>`, opens the Web UI URL
      as a new tab inside that running instance (using the same `--user-data-dir`).
    - Otherwise, launches a single browser window with `--remote-debugging-port=<cdp_port>` and
      `--user-data-dir=<profiles/<browser>>` directly to `launch_url` so only ONE window opens.
    """
    exe = find_browser_executable(settings.default_browser)
    profile_dir = settings.profiles_dir / settings.default_browser
    profile_dir.mkdir(parents=True, exist_ok=True)

    if exe:
        cdp_ready = _is_cdp_http_ready(settings.cdp_port, timeout=1.0)
        if cdp_ready:
            cmd = [
                str(exe),
                f"--user-data-dir={profile_dir}",
                launch_url,
            ]
            mode_desc = f"reused running {settings.default_browser} (CDP :{settings.cdp_port})"
        else:
            cmd = [
                str(exe),
                f"--remote-debugging-port={settings.cdp_port}",
                f"--user-data-dir={profile_dir}",
                "--disable-background-mode",
                "--no-first-run",
                "--no-default-browser-check",
                launch_url,
            ]
            mode_desc = f"launched unified {settings.default_browser} (CDP :{settings.cdp_port})"
        try:
            popen_fn(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, mode_desc
        except Exception as exc:
            return False, f"Failed to launch {exe}: {exc}"

    try:
        webbrowser.open(launch_url)
        return True, "opened default system browser (agent browser executable not found)"
    except Exception as exc:
        return False, f"Could not open browser: {exc}"


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class SettingsPatchRequest(BaseModel):
    trust_mode: Optional[str] = None
    speed_profile: Optional[str] = None
    reasoning_mode: Optional[bool] = None
    enable_alternative_strategies: Optional[bool] = None
    default_browser: Optional[str] = None


class BrowserConnectRequest(BaseModel):
    browser_type: Optional[str] = None
    mode: Literal["auto", "attach", "launch"] = "auto"
    cdp_port: Optional[int] = None
    cdp_url: Optional[str] = None


class TabSelectRequest(BaseModel):
    index: int = Field(..., ge=1)


class TabNewRequest(BaseModel):
    url: str = ""


class WorkflowSaveRequest(BaseModel):
    name: str
    goal: str
    start_url: str = ""
    trust_mode: str = ""


class TaskStartRequest(BaseModel):
    goal: str
    abandon_task_id: Optional[int] = None


class TaskResumeRequest(BaseModel):
    task_id: Optional[int] = None


class PromptRespondRequest(BaseModel):
    prompt_id: str
    action: Literal["approve", "reject", "override", "answer", "continue", "cancel"]
    text: str = ""


class LLMAddRequest(BaseModel):
    name: str
    provider: str
    model: str
    base_url: str = ""
    api_key: str = ""
    force_save_unverified: bool = False
    set_active: bool = True


class LLMUseRequest(BaseModel):
    name: str


class GoogleAccountRequest(BaseModel):
    name: str = ""


class ChatResetRequest(BaseModel):
    cancel_running: bool = False


# ---------------------------------------------------------------------------
# WebSocket Connection Manager
# ---------------------------------------------------------------------------


class ConnectionManager:
    """Tracks authenticated WebSocket clients and broadcasts JSON events safely from any thread."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def register(self, ws: WebSocket) -> None:
        with self._lock:
            self._clients.add(ws)

    async def unregister(self, ws: WebSocket) -> None:
        with self._lock:
            self._clients.discard(ws)

    async def send_event(self, ws: WebSocket, event_type: str, data: dict[str, Any]) -> None:
        payload = {
            "type": event_type,
            "timestamp": _utc_now_iso(),
            "data": data,
        }
        await ws.send_json(payload)

    async def broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {
            "type": event_type,
            "timestamp": _utc_now_iso(),
            "data": data,
        }
        with self._lock:
            clients = list(self._clients)
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        if stale:
            with self._lock:
                for ws in stale:
                    self._clients.discard(ws)

    def broadcast_threadsafe(self, event_type: str, data: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self.broadcast(event_type, data), loop)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# WebUI Bridge (Implements AgentUI for BrowserAgent on Worker Thread)
# ---------------------------------------------------------------------------


class WebUI:
    """Bridges synchronous BrowserAgent UI hooks to WebSocket broadcasts & blocking prompt events."""

    def __init__(self, runtime: "WebAgentRuntime") -> None:
        self.runtime = runtime
        self._prompt_lock = threading.Lock()
        self._cancel_requested = threading.Event()
        self._pending_event: Optional[threading.Event] = None
        self._pending_prompt_id: Optional[str] = None
        self._pending_kind: Optional[str] = None
        self._pending_result: Optional[tuple[str, str]] = None
        self._task_conversation_id: str = ""

    def reset_for_task(self, conversation_id: str = "") -> None:
        self._cancel_requested.clear()
        with self._prompt_lock:
            self._pending_event = None
            self._pending_prompt_id = None
            self._pending_kind = None
            self._pending_result = None
            self._task_conversation_id = conversation_id.strip()

    def request_cancel(self) -> None:
        self._cancel_requested.set()
        with self._prompt_lock:
            if self._pending_event is not None and self._pending_prompt_id is not None:
                pid = self._pending_prompt_id
                self._pending_result = ("cancel", "")
                self._pending_event.set()
                self.runtime.clear_pending_prompt()
                self.runtime.ws_manager.broadcast_threadsafe(
                    "prompt_resolved",
                    {
                        "prompt_id": pid,
                        "task_id": self.runtime.active_task_id,
                        "resolution": "Cancelled by user",
                    },
                )

    def consume_esc_pressed(self) -> bool:
        return self._cancel_requested.is_set()

    def confirm_esc_cancel(self) -> bool:
        return self._cancel_requested.is_set()

    def resolve_prompt(self, prompt_id: str, action: str, text: str = "") -> tuple[bool, str]:
        with self._prompt_lock:
            if self._pending_event is None or self._pending_prompt_id != prompt_id:
                return False, "Prompt is no longer active or already resolved."
            kind = self._pending_kind or ""
            cleaned = text.strip()
            if kind == "confirm":
                if action == "override" and not cleaned:
                    return False, "Override instruction cannot be empty."
                if action not in {"approve", "reject", "override", "cancel"}:
                    return False, f"Invalid action {action!r} for confirm prompt."
            elif kind == "ask_user":
                if action == "answer" and not cleaned:
                    return False, "Reply text cannot be empty."
                if action not in {"answer", "cancel"}:
                    return False, f"Invalid action {action!r} for ask_user prompt."
            elif kind == "manual_pause":
                if action not in {"continue", "cancel"}:
                    return False, f"Invalid action {action!r} for manual_pause prompt."

            self._pending_result = (action, cleaned)
            self._pending_event.set()
            self.runtime.clear_pending_prompt()

        label = action if not cleaned else f"{action}: {cleaned}"
        self.runtime.ws_manager.broadcast_threadsafe(
            "prompt_resolved",
            {
                "prompt_id": prompt_id,
                "task_id": self.runtime.active_task_id,
                "resolution": label,
            },
        )
        return True, "Resolved"

    def _wait_for_prompt(
        self,
        *,
        kind: Literal["confirm", "ask_user", "manual_pause"],
        payload: dict[str, Any],
        event_name: str,
    ) -> tuple[str, str]:
        if self._cancel_requested.is_set():
            return "cancel", ""
        prompt_id = uuid.uuid4().hex[:12]
        ev = threading.Event()
        full_payload = {"prompt_id": prompt_id, "task_id": self.runtime.active_task_id, **payload}
        pending_record = {"kind": kind, **full_payload}
        with self._prompt_lock:
            self._pending_event = ev
            self._pending_prompt_id = prompt_id
            self._pending_kind = kind
            self._pending_result = None
        self.runtime.set_pending_prompt(pending_record)
        self.runtime.ws_manager.broadcast_threadsafe(event_name, full_payload)
        ev.wait()
        with self._prompt_lock:
            res = self._pending_result or ("cancel", "")
            self._pending_event = None
            self._pending_prompt_id = None
            self._pending_kind = None
            self._pending_result = None
        return res

    # --- AgentUI Protocol Methods ---

    def info(self, message: str) -> None:
        text = str(message or "")
        if text.startswith("[AI] "):
            self.runtime.ws_manager.broadcast_threadsafe(
                "agent_reasoning",
                {
                    "task_id": self.runtime.active_task_id,
                    "step_num": self.runtime.active_step_count,
                    "reason": text[5:].strip(),
                },
            )
            return

        chk_match = re.match(r"^Checklist #(\d+) complete:\s*(.+)$", text)
        if chk_match:
            idx = int(chk_match.group(1))
            item_text = chk_match.group(2).strip()
            updated_list = self.runtime.mark_checklist_done(idx)
            self.runtime.ws_manager.broadcast_threadsafe(
                "checklist_progress",
                {
                    "task_id": self.runtime.active_task_id,
                    "completed_index": idx,
                    "text": item_text,
                    "checklist": updated_list,
                },
            )
            return

        self.runtime.ws_manager.broadcast_threadsafe(
            "agent_step",
            {
                "task_id": self.runtime.active_task_id,
                "level": "info",
                "message": text,
                "step_num": self.runtime.active_step_count,
            },
        )

    def status(self, message: str) -> None:
        self.runtime.ws_manager.broadcast_threadsafe(
            "task_status",
            {
                "task_id": self.runtime.active_task_id,
                "message": str(message or ""),
            },
        )

    def warn(self, message: str) -> None:
        self.runtime.ws_manager.broadcast_threadsafe(
            "agent_step",
            {
                "task_id": self.runtime.active_task_id,
                "level": "warn",
                "message": str(message or ""),
                "step_num": self.runtime.active_step_count,
            },
        )

    def error(self, message: str) -> None:
        self.runtime.ws_manager.broadcast_threadsafe(
            "agent_step",
            {
                "task_id": self.runtime.active_task_id,
                "level": "error",
                "message": str(message or ""),
                "step_num": self.runtime.active_step_count,
            },
        )

    def show_connection(self, message: str) -> None:
        self.runtime.ws_manager.broadcast_threadsafe(
            "agent_step",
            {
                "task_id": self.runtime.active_task_id,
                "level": "connection",
                "message": str(message or ""),
                "step_num": self.runtime.active_step_count,
            },
        )

    def show_task_start(
        self,
        task_id: int,
        goal: str,
        trust_mode: str,
        speed_profile: str,
        *,
        resumed: bool = False,
        step_count: int = 0,
        progress_summary: str = "",
    ) -> None:
        self.runtime.on_task_started(
            task_id=task_id,
            goal=goal,
            step_count=step_count,
        )
        self.runtime.ws_manager.broadcast_threadsafe(
            "task_started",
            {
                "task_id": task_id,
                "goal": goal,
                "trust_mode": trust_mode,
                "speed_profile": speed_profile,
                "resumed": resumed,
                "step_count": step_count,
                "progress_summary": progress_summary,
            },
        )

    def show_checklist(
        self,
        understood_goal: str,
        checklist: list[dict[str, Any]],
        *,
        title: str = "✓ Verified Prompt & Execution Checklist",
    ) -> None:
        copied = [
            {
                "index": int(item.get("index", i + 1)),
                "text": str(item.get("text", "")),
                "done": bool(item.get("done", False)),
            }
            for i, item in enumerate(checklist or [])
        ]
        self.runtime.set_checklist(understood_goal, copied)
        self.runtime.ws_manager.broadcast_threadsafe(
            "task_checklist",
            {
                "task_id": self.runtime.active_task_id,
                "understood_goal": understood_goal,
                "checklist": copied,
            },
        )

    def show_records(self, title: str, items: list[dict[str, Any]], limit: int = 25) -> None:
        self.runtime.ws_manager.broadcast_threadsafe(
            "scraped_records",
            {
                "task_id": self.runtime.active_task_id,
                "title": title,
                "items": list(items[:limit]),
                "total_count": len(items),
            },
        )

    def show_memory_recall(self, recalled: dict[str, Any]) -> None:
        self.runtime.ws_manager.broadcast_threadsafe("memory_recall", recalled)

    def show_task_summary(
        self,
        *,
        task_id: int,
        status: str,
        elapsed_sec: float,
        stats: dict[str, Any],
        summary_text: str,
    ) -> None:
        self.runtime.on_task_finished(task_id=task_id, final_status=status)
        with self._prompt_lock:
            task_conv_id = self._task_conversation_id
        conv_id = task_conv_id or self.runtime.active_conversation_id
        if conv_id:
            msg_text = (summary_text or "").strip() or f"Task #{task_id} {status}."
            self.runtime.memory.add_conversation_message(conv_id, "assistant", msg_text, task_id=task_id)
        self.runtime.ws_manager.broadcast_threadsafe(
            "task_finished",
            {
                "task_id": task_id,
                "status": status,
                "elapsed_sec": round(float(elapsed_sec), 2),
                "stats": stats,
                "summary_text": summary_text or "",
            },
        )
        self.runtime.broadcast_tasks_updated()
        self.runtime.broadcast_llms_updated()
        self.runtime.broadcast_conversations_updated()

    def confirm(
        self, prompt: str
    ) -> tuple[Literal["approve", "reject", "cancel", "override"], str]:
        action, text = self._wait_for_prompt(
            kind="confirm",
            payload={"prompt": prompt},
            event_name="prompt_confirm",
        )
        if action not in {"approve", "reject", "cancel", "override"}:
            return "cancel", ""
        return action, text  # type: ignore[return-value]

    def ask_user(
        self, question: str, options: Optional[list[str]] = None
    ) -> tuple[Literal["answer", "cancel"], str]:
        action, text = self._wait_for_prompt(
            kind="ask_user",
            payload={"question": question, "options": list(options or [])},
            event_name="prompt_ask_user",
        )
        if action == "answer":
            return "answer", text
        return "cancel", ""

    def manual_pause(self, message: str) -> Literal["continue", "cancel"]:
        action, _ = self._wait_for_prompt(
            kind="manual_pause",
            payload={"message": message},
            event_name="prompt_manual_pause",
        )
        return "continue" if action == "continue" else "cancel"


# ---------------------------------------------------------------------------
# Runtime State & Dedicated Playwright Worker
# ---------------------------------------------------------------------------


class WebAgentRuntime:
    """Owns Settings, MemoryStore, BrowserController, GeminiBrain, and single-thread Playwright executor."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        memory: Optional[MemoryStore] = None,
        browser: Optional[Any] = None,
        brain: Optional[Any] = None,
        distiller: Optional[Any] = None,
        google_workspace: Optional[Any] = None,
        env_file: Optional[Path] = None,
        web_port: int = 8000,
    ) -> None:
        self.env_file = env_file if env_file is not None else (BASE_DIR / ".env")
        self.web_port = web_port
        self.settings: Settings = settings if settings is not None else load_settings(env_file=self.env_file)
        self.memory: MemoryStore = memory if memory is not None else MemoryStore(self.settings.db_path)
        self._owns_memory = memory is None
        self.memory.ensure_default_gemini_profile(
            self.settings.gemini_model,
            has_key=has_valid_api_key(self.settings),
        )

        self.browser: Any = browser if browser is not None else BrowserController(self.settings)
        self._owns_browser = browser is None
        if hasattr(self.browser, "set_protected_origins"):
            self.browser.set_protected_origins(
                [
                    f"http://127.0.0.1:{self.web_port}",
                    f"http://localhost:{self.web_port}",
                ]
            )
        self.distiller: Any = distiller if distiller is not None else PageDistiller()
        self.google_workspace: Any = (
            google_workspace
            if google_workspace is not None
            else GoogleWorkspaceClient(exports_dir=self.settings.exports_dir)
        )
        self.safety = SafetyGuard()
        self.ws_manager = ConnectionManager()
        self.ui = WebUI(self)

        self._injected_brain = brain is not None
        self.brain: Any = brain
        if self.brain is None:
            self._init_brain_from_settings()

        # Dedicated single-thread executor for ALL Playwright sync operations
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="agent-playwright",
        )
        self._state_lock = threading.RLock()
        self._browser_connected = browser is not None and getattr(browser, "connection_mode", None) is not None
        self._browser_error = ""
        self._cached_tabs: list[dict[str, Any]] = []
        existing_convs = self.memory.list_conversations(limit=1)
        if existing_convs:
            self._conversation_id: str = str(existing_convs[0]["id"])
        else:
            self._conversation_id = self.memory.create_conversation()

        self._active_task: dict[str, Any] = {
            "running": False,
            "task_id": None,
            "goal": "",
            "status": "idle",
            "step_count": 0,
            "understood_goal": "",
            "checklist": [],
            "pending_prompt": None,
        }

    def _usage_callback(self, **kwargs: Any) -> None:
        self.memory.record_llm_usage(**kwargs)
        self.broadcast_llms_updated()

    def _init_brain_from_settings(self) -> None:
        resolved = resolve_profile_providers(self.settings, self.memory.list_llm_profiles())
        if resolved or has_valid_api_key(self.settings) or self.settings.llm_providers:
            try:
                new_brain = GeminiBrain(self.settings, usage_callback=self._usage_callback)
                if resolved:
                    new_brain.set_providers(list(resolved))
                self.brain = new_brain
                return
            except ConfigError:
                pass
        self.brain = None

    def _ensure_brain_ready(self) -> Any:
        if self.brain is None and not self._injected_brain:
            self._init_brain_from_settings()
        if self.brain is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No LLM API key or provider is configured yet. Click '+ Add LLM API' in the right panel first.",
            )
        return self.brain

    # --- Active Task State Helpers ---

    @property
    def active_conversation_id(self) -> str:
        with self._state_lock:
            return self._conversation_id

    @property
    def active_task_id(self) -> Optional[int]:
        with self._state_lock:
            return self._active_task["task_id"]

    @property
    def active_step_count(self) -> int:
        with self._state_lock:
            return int(self._active_task["step_count"])

    def is_task_running(self) -> bool:
        with self._state_lock:
            return bool(self._active_task["running"])

    def on_task_started(self, *, task_id: int, goal: str, step_count: int = 0) -> None:
        with self._state_lock:
            self._active_task["running"] = True
            self._active_task["task_id"] = task_id
            self._active_task["goal"] = goal
            self._active_task["status"] = "running"
            self._active_task["step_count"] = step_count
            self._active_task["understood_goal"] = ""
            self._active_task["checklist"] = []
            self._active_task["pending_prompt"] = None

    def set_checklist(self, understood_goal: str, checklist: list[dict[str, Any]]) -> None:
        with self._state_lock:
            self._active_task["understood_goal"] = understood_goal
            self._active_task["checklist"] = checklist

    def mark_checklist_done(self, index: int) -> list[dict[str, Any]]:
        with self._state_lock:
            for item in self._active_task["checklist"]:
                if int(item.get("index", -1)) == index:
                    item["done"] = True
            return [dict(item) for item in self._active_task["checklist"]]

    def set_pending_prompt(self, prompt_data: dict[str, Any]) -> None:
        with self._state_lock:
            self._active_task["pending_prompt"] = prompt_data

    def clear_pending_prompt(self) -> None:
        with self._state_lock:
            self._active_task["pending_prompt"] = None

    def on_task_finished(self, *, task_id: int, final_status: str) -> None:
        with self._state_lock:
            self._active_task["running"] = False
            self._active_task["task_id"] = task_id
            self._active_task["status"] = final_status
            self._active_task["pending_prompt"] = None

    # --- Snapshots matching docs/web-ui-contract.md ---

    def get_settings_snapshot(self) -> dict[str, Any]:
        s = self.settings
        return {
            "default_browser": s.default_browser,
            "cdp_port": s.cdp_port,
            "cdp_url": s.cdp_url,
            "trust_mode": s.trust_mode,
            "speed_profile": s.speed_profile,
            "reasoning_mode": s.reasoning_mode,
            "enable_alternative_strategies": s.enable_alternative_strategies,
            "deep_dom_read": s.deep_dom_read,
            "max_steps": s.max_steps,
        }

    def get_browser_snapshot(self) -> dict[str, Any]:
        mode = getattr(self.browser, "connection_mode", None)
        endpoint = getattr(self.browser, "cdp_endpoint", "") or (
            self.settings.cdp_url or (f"http://127.0.0.1:{self.settings.cdp_port}" if mode == "attach" else "")
        )
        with self._state_lock:
            connected = bool(self._browser_connected or mode is not None)
            err = self._browser_error
        return {
            "connected": connected,
            "mode": mode,
            "browser_type": self.settings.default_browser,
            "cdp_endpoint": endpoint,
            "error": err,
        }

    def _refresh_tabs_sync(self) -> list[dict[str, Any]]:
        """Must ONLY be called on the dedicated Playwright worker thread."""
        list_fn = getattr(self.browser, "list_tabs", None)
        if not callable(list_fn):
            return []
        try:
            tabs = list_fn()
            with self._state_lock:
                self._cached_tabs = list(tabs)
                if tabs or getattr(self.browser, "connection_mode", None) is not None:
                    self._browser_connected = True
                    self._browser_error = ""
            return list(tabs)
        except Exception as exc:
            with self._state_lock:
                self._browser_error = str(exc)
            return []

    def get_tabs_payload(self, *, refresh: bool = False) -> dict[str, Any]:
        if refresh and not self.is_task_running():
            try:
                tabs = self._executor.submit(self._refresh_tabs_sync).result(timeout=5.0)
            except Exception:
                with self._state_lock:
                    tabs = list(self._cached_tabs)
        else:
            with self._state_lock:
                tabs = list(self._cached_tabs)
        active_idx = next((int(t["index"]) for t in tabs if t.get("active")), None)
        return {
            "browser": self.get_browser_snapshot(),
            "tabs": tabs,
            "active_tab_index": active_idx,
        }

    def get_llms_snapshot(self) -> dict[str, Any]:
        profiles_raw = self.memory.list_llm_profiles()
        profiles: list[dict[str, Any]] = []
        active_profile = ""
        for p in profiles_raw:
            prov = str(p.get("provider", ""))
            env_var = str(p.get("env_var", ""))
            if prov == "ollama":
                masked = "(local)"
            else:
                raw_key = os.environ.get(env_var, "") if env_var else ""
                if not raw_key and env_var == "GEMINI_API_KEY":
                    raw_key = self.settings.gemini_api_key
                masked = mask_api_key(raw_key)
            is_act = bool(p.get("is_active"))
            if is_act:
                active_profile = str(p.get("name", ""))
            profiles.append(
                {
                    "name": str(p.get("name", "")),
                    "provider": prov,
                    "model": str(p.get("model", "")),
                    "base_url": str(p.get("base_url", "")),
                    "env_var": env_var,
                    "masked_key": masked,
                    "supports_json_mode": bool(p.get("supports_json_mode", True)),
                    "verified": bool(p.get("verified", False)),
                    "is_active": is_act,
                    "created_at": str(p.get("created_at", "")),
                }
            )

        active_label = (
            getattr(self.brain, "active_provider_name", "")
            if self.brain is not None
            else (active_profile or self.settings.gemini_model)
        )
        stats = self.memory.get_llm_usage_stats()
        return {
            "active_profile": active_profile,
            "active_provider_label": active_label,
            "profiles": profiles,
            "stats": stats,
        }

    def get_workflows_list(self) -> list[dict[str, Any]]:
        return self.memory.list_workflows()

    def get_recent_tasks(self, limit: int = 15) -> list[dict[str, Any]]:
        rows = self.memory.list_tasks(limit=limit)
        items: list[dict[str, Any]] = []
        for r in rows:
            st = str(r.get("status", ""))
            items.append(
                {
                    "id": int(r["id"]),
                    "goal": str(r.get("goal", "")),
                    "browser": str(r.get("browser", "")),
                    "trust_mode": str(r.get("trust_mode", "")),
                    "status": st,
                    "current_url": str(r.get("current_url", "")),
                    "step_count": int(r.get("step_count", 0)),
                    "progress_summary": str(r.get("progress_summary", "")),
                    "stop_reason": str(r.get("stop_reason", "")),
                    "resumable": st in RESUMABLE_STATUSES,
                    "created_at": str(r.get("created_at", "")),
                    "updated_at": str(r.get("updated_at", "")),
                }
            )
        return items

    def get_active_task_snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "running": bool(self._active_task["running"]),
                "task_id": self._active_task["task_id"],
                "goal": str(self._active_task["goal"]),
                "status": str(self._active_task["status"]),
                "step_count": int(self._active_task["step_count"]),
                "understood_goal": str(self._active_task["understood_goal"]),
                "checklist": [dict(c) for c in self._active_task["checklist"]],
                "pending_prompt": (
                    dict(self._active_task["pending_prompt"])
                    if isinstance(self._active_task["pending_prompt"], dict)
                    else None
                ),
            }

    def get_full_state(self, *, refresh_tabs: bool = False) -> dict[str, Any]:
        tabs_payload = self.get_tabs_payload(refresh=refresh_tabs)
        conv_id = self._conversation_id
        return {
            "conversation_id": conv_id,
            "conversations": self.memory.list_conversations(limit=30, include_empty_id=conv_id),
            "messages": self.memory.get_conversation_messages(conv_id, limit=100),
            "settings": self.get_settings_snapshot(),
            "browser": tabs_payload["browser"],
            "tabs": tabs_payload["tabs"],
            "active_tab_index": tabs_payload["active_tab_index"],
            "llms": self.get_llms_snapshot(),
            "workflows": self.get_workflows_list(),
            "recent_tasks": self.get_recent_tasks(limit=15),
            "active_task": self.get_active_task_snapshot(),
            "google": self.google_workspace.get_status(),
        }

    # --- Broadcast Helpers ---

    def broadcast_conversations_updated(self) -> None:
        self.ws_manager.broadcast_threadsafe(
            "conversations_updated",
            {
                "conversation_id": self._conversation_id,
                "conversations": self.memory.list_conversations(
                    limit=30, include_empty_id=self._conversation_id
                ),
            },
        )

    def broadcast_settings_updated(self) -> None:
        self.ws_manager.broadcast_threadsafe("settings_updated", {"settings": self.get_settings_snapshot()})

    def broadcast_browser_updated(self) -> None:
        self.ws_manager.broadcast_threadsafe("browser_updated", self.get_tabs_payload(refresh=False))

    def broadcast_llms_updated(self) -> None:
        self.ws_manager.broadcast_threadsafe("llms_updated", self.get_llms_snapshot())

    def broadcast_workflows_updated(self) -> None:
        self.ws_manager.broadcast_threadsafe("workflows_updated", {"workflows": self.get_workflows_list()})

    def broadcast_tasks_updated(self) -> None:
        self.ws_manager.broadcast_threadsafe("tasks_updated", {"recent_tasks": self.get_recent_tasks(limit=15)})

    # --- Browser Operations (Serialized on Playwright Worker Thread) ---

    def _connect_browser_sync(
        self,
        *,
        browser_type: Optional[str] = None,
        mode: Literal["auto", "attach", "launch"] = "auto",
        cdp_port: Optional[int] = None,
        cdp_url: Optional[str] = None,
    ) -> dict[str, Any]:
        if browser_type:
            self.settings.default_browser = browser_type  # type: ignore[assignment]
        if cdp_port is not None:
            self.settings.cdp_port = cdp_port
        if cdp_url is not None:
            self.settings.cdp_url = cdp_url.strip()

        remote_endpoint = self.settings.cdp_url.strip() or None
        try:
            if mode == "attach":
                ok = self.browser.attach_cdp(self.settings.cdp_port, endpoint_url=remote_endpoint)
                if not ok:
                    target = remote_endpoint or f"http://127.0.0.1:{self.settings.cdp_port}"
                    raise CDPAttachError(f"No browser listening on CDP endpoint {target}.")
            elif mode == "launch":
                self.browser.launch_persistent(self.settings.default_browser)
            else:
                if not self.browser.attach_cdp(self.settings.cdp_port, endpoint_url=remote_endpoint):
                    if remote_endpoint:
                        raise CDPAttachError(f"Could not reach remote CDP endpoint: {remote_endpoint}")
                    self.browser.launch_persistent(self.settings.default_browser)

            tabs = self._refresh_tabs_sync()
            if not tabs:
                self.browser.open_new_tab()
                tabs = self._refresh_tabs_sync()
            elif not any(t.get("active") for t in tabs):
                http_tabs = [t for t in tabs if str(t.get("url", "")).startswith(("http://", "https://"))]
                chosen = http_tabs[-1] if http_tabs else tabs[-1]
                self.browser.select_tab(int(chosen["index"]))
                tabs = self._refresh_tabs_sync()

            with self._state_lock:
                self._browser_connected = True
                self._browser_error = ""
            payload = self.get_tabs_payload(refresh=False)
            self.broadcast_browser_updated()
            return payload
        except Exception as exc:
            with self._state_lock:
                self._browser_connected = False
                self._browser_error = str(exc)
            raise

    def connect_browser(self, req: BrowserConnectRequest) -> dict[str, Any]:
        if self.is_task_running():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot reconnect browser while a task is actively running.",
            )
        if req.browser_type is not None and req.browser_type not in VALID_BROWSERS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid browser_type {req.browser_type!r}. Must be one of {VALID_BROWSERS}.",
            )
        if req.cdp_url:
            parsed = urlparse(req.cdp_url.strip())
            if parsed.scheme.lower() not in {"http", "https", "ws", "wss"} or not parsed.netloc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="cdp_url must be a valid http/https/ws/wss URL.",
                )
        try:
            return self._executor.submit(
                self._connect_browser_sync,
                browser_type=req.browser_type,
                mode=req.mode,
                cdp_port=req.cdp_port,
                cdp_url=req.cdp_url,
            ).result(timeout=35.0)
        except (CDPAttachError, RuntimeError) as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Browser connect failed: {exc}") from exc

    def select_tab(self, index: int) -> dict[str, Any]:
        if self.is_task_running():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot switch tabs manually while a task is actively running.",
            )

        def _do() -> dict[str, Any]:
            self.browser.select_tab(index)
            self._refresh_tabs_sync()
            payload = self.get_tabs_payload(refresh=False)
            self.broadcast_browser_updated()
            return payload

        try:
            return self._executor.submit(_do).result(timeout=10.0)
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    def open_new_tab(self, url: str = "") -> dict[str, Any]:
        if self.is_task_running():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot open a new tab while a task is actively running.",
            )
        cleaned = url.strip()
        if cleaned:
            parsed = urlparse(cleaned)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Tab URL must start with http:// or https://.",
                )

        def _do() -> dict[str, Any]:
            self.browser.open_new_tab(cleaned or None)
            self._refresh_tabs_sync()
            payload = self.get_tabs_payload(refresh=False)
            self.broadcast_browser_updated()
            return payload

        try:
            return self._executor.submit(_do).result(timeout=15.0)
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # --- Task Execution ---

    def _run_agent_worker(
        self,
        *,
        goal: str = "",
        resume_task_id: Optional[int] = None,
        conversation_id: str = "",
        workflow_start_url: str = "",
        workflow_trust_mode: str = "",
    ) -> None:
        prev_trust = self.settings.trust_mode
        if workflow_trust_mode in VALID_TRUST_MODES:
            self.settings.trust_mode = workflow_trust_mode  # type: ignore[assignment]
            self.broadcast_settings_updated()

        conv_id = conversation_id or self._conversation_id
        try:
            if not self._browser_connected and getattr(self.browser, "connection_mode", None) is None:
                self._connect_browser_sync(mode="auto")

            if workflow_start_url:
                ok_nav, nav_msg = self.browser.execute_action({"tool": "goto", "url": workflow_start_url})
                if not ok_nav:
                    self.ui.warn(f"Workflow start_url navigation warning: {nav_msg}")

            agent = BrowserAgent(
                settings=self.settings,
                browser=self.browser,
                distiller=self.distiller,
                brain=self.brain,
                safety=self.safety,
                memory=self.memory,
                ui=self.ui,
                google_workspace=self.google_workspace,
            )
            res = agent.run(goal, resume_task_id=resume_task_id, conversation_id=conv_id)
            if isinstance(res, dict) and res.get("task_id") is not None:
                tid = int(res["task_id"])
                final_status = str(res.get("status", "done"))
                self.on_task_finished(task_id=tid, final_status=final_status)
        except UserCancelRequested:
            tid = self.active_task_id
            with self._state_lock:
                self._active_task["running"] = False
                self._active_task["status"] = "cancelled"
                self._active_task["pending_prompt"] = None
            if conv_id:
                self.memory.add_conversation_message(
                    conv_id, "assistant", "Task cancelled by user.", task_id=tid
                )
            self.ws_manager.broadcast_threadsafe(
                "task_finished",
                {
                    "task_id": tid or 0,
                    "status": "cancelled",
                    "elapsed_sec": 0.0,
                    "stats": {"total": 0, "ok": 0, "error": 0, "rejected": 0, "skipped": 0, "issues": []},
                    "summary_text": "Task cancelled by user.",
                },
            )
        except Exception as exc:
            tid = self.active_task_id
            err_summary = f"Stopped due to {type(exc).__name__}: {exc}"
            with self._state_lock:
                self._active_task["running"] = False
                self._active_task["status"] = "failed"
                self._active_task["pending_prompt"] = None
            if conv_id:
                self.memory.add_conversation_message(conv_id, "assistant", err_summary, task_id=tid)
            self.ws_manager.broadcast_threadsafe(
                "error",
                {"code": type(exc).__name__, "message": str(exc)},
            )
            self.ws_manager.broadcast_threadsafe(
                "task_finished",
                {
                    "task_id": tid or 0,
                    "status": "failed",
                    "elapsed_sec": 0.0,
                    "stats": {"total": 0, "ok": 0, "error": 1, "rejected": 0, "skipped": 0, "issues": []},
                    "summary_text": err_summary,
                },
            )
        finally:
            if workflow_trust_mode in VALID_TRUST_MODES:
                self.settings.trust_mode = prev_trust
                self.broadcast_settings_updated()
            with self._state_lock:
                self._active_task["running"] = False
                self._active_task["pending_prompt"] = None
            try:
                self._refresh_tabs_sync()
                self.broadcast_browser_updated()
            except Exception:
                pass
            self.broadcast_tasks_updated()
            self.broadcast_llms_updated()
            self.broadcast_conversations_updated()

    def handle_slash_command(self, raw_cmd: str) -> dict[str, Any]:
        """Handle optional CLI-style utility slash commands typed into the web chat box."""
        conv_id = self._conversation_id
        cleaned_cmd = raw_cmd.strip()
        lowered = cleaned_cmd.lower()

        def _finish_slash(msg: str) -> dict[str, Any]:
            if conv_id:
                self.memory.add_conversation_message(conv_id, "user", cleaned_cmd)
                self.memory.add_conversation_message(conv_id, "assistant", msg)
                self.broadcast_conversations_updated()
            return {"started": False, "command_handled": True, "message": msg}

        if lowered.startswith("/recall") or lowered.startswith("/memory"):
            parts = cleaned_cmd.split(maxsplit=1)
            query = parts[1].strip() if len(parts) == 2 else ""
            recalled = self.memory.search_memory(query=query, limit=25)
            self.ui.show_memory_recall(recalled)
            return _finish_slash(f"Recalled memory for query={query!r}.")

        if lowered.startswith("/data"):
            parts = cleaned_cmd.split()
            req_tid = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
            req_limit = max(1, min(int(parts[2]), 200)) if len(parts) >= 3 and parts[2].isdigit() else 30
            found_tid, stored = self.memory.get_latest_scraped_items(limit=req_limit, task_id=req_tid)
            if not stored:
                self.ui.warn("No scraped data stored in SQLite yet.")
                return _finish_slash("No scraped data found.")
            self.ui.show_records(f"Stored Scraped Data (Task #{found_tid} — {len(stored)} items)", stored, limit=req_limit)
            return _finish_slash(f"Displayed {len(stored)} scraped items.")

        if lowered == "/reload":
            self.reload_settings()
            return _finish_slash("Reloaded .env settings and LLM providers.")

        if lowered in {"/read", "/a11y"} or lowered.startswith(("/js ", "/cdp ", "/scrape")):
            if self.is_task_running():
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A task is already running.")

            def _exec_browser_cmd() -> str:
                if not self._browser_connected and getattr(self.browser, "connection_mode", None) is None:
                    self._connect_browser_sync(mode="auto")
                page = self.browser.get_active_page()
                if lowered == "/read":
                    dom_text = self.distiller.read_page(page, focus="all")
                    self.ui.info(dom_text[:3000])
                    return "Read current page DOM."
                if lowered == "/a11y":
                    ax_text = self.distiller.read_page(page, focus="a11y")
                    self.ui.info(ax_text[:3000])
                    return "Read CDP Accessibility Tree."
                if lowered.startswith("/js "):
                    script = cleaned_cmd.split(maxsplit=1)[1].strip()
                    ok_js, js_out = self.browser.execute_js(script)
                    if ok_js:
                        self.ui.info(f"JS result:\n{js_out[:3000]}")
                        return "Executed JavaScript."
                    self.ui.warn(js_out)
                    return js_out
                if lowered.startswith("/cdp "):
                    parts = cleaned_cmd.split(maxsplit=2)
                    method = parts[1].strip()
                    params = json.loads(parts[2].strip()) if len(parts) == 3 and parts[2].strip() else None
                    res = self.browser.send_cdp(method, params)
                    self.ui.info(f"CDP {method}:\n{json.dumps(res, indent=2, ensure_ascii=False, default=str)[:3000]}")
                    return f"Executed CDP {method}."
                if lowered.startswith("/scrape"):
                    parts = cleaned_cmd.split()
                    mode = parts[1].lower() if len(parts) >= 2 else "auto"
                    fmt = parts[2].lower() if len(parts) >= 3 else "csv"
                    fname = parts[3] if len(parts) >= 4 else "scraped_data"
                    if mode not in VALID_SCRAPE_MODES or mode == "selector":
                        self.ui.warn("Usage: /scrape [auto|tables|cards|links] [csv|json|md] [filename]")
                        return "Invalid scrape mode."
                    if fmt not in VALID_EXPORT_FORMATS:
                        self.ui.warn(f"Invalid format {fmt!r}.")
                        return "Invalid export format."
                    scraper = DataScraper()
                    res = scraper.scrape_page(page, mode=mode)  # type: ignore[arg-type]
                    if res["error"] or not res["items"]:
                        msg = res["error"] or f"No items detected (mode={mode})."
                        self.ui.warn(msg)
                        return msg
                    out_path = export_records(
                        res["items"],
                        exports_dir=self.settings.exports_dir,
                        filename=fname,
                        fmt=fmt,  # type: ignore[arg-type]
                    )
                    self.ui.show_connection(f"Scraped {len(res['items'])} items -> {out_path}")
                    self.ui.show_records(f"Scraped Results ({len(res['items'])} items)", res["items"], limit=25)
                    return f"Scraped {len(res['items'])} items."
                return "Unsupported command."

            try:
                msg = self._executor.submit(_exec_browser_cmd).result(timeout=30.0)
                return _finish_slash(msg)
            except Exception as exc:
                self.ui.warn(f"Command failed: {exc}")
                return _finish_slash(str(exc))

        self.ui.warn(f"Unknown slash command: {raw_cmd}. Use the UI controls or type a normal task prompt.")
        return _finish_slash(f"Unknown slash command: {raw_cmd}")

    def start_task(
        self,
        *,
        goal: str,
        abandon_task_id: Optional[int] = None,
        workflow_start_url: str = "",
        workflow_trust_mode: str = "",
    ) -> dict[str, Any]:
        cleaned = goal.strip()
        if not cleaned:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Task goal cannot be empty.")

        if cleaned.startswith("/") and not workflow_start_url and not workflow_trust_mode:
            return self.handle_slash_command(cleaned)

        if self.is_task_running():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An agent task is already running. Cancel or wait for it to finish first.",
            )

        self._ensure_brain_ready()

        if abandon_task_id is not None:
            self.memory.abandon_task(abandon_task_id, reason="Superseded by new web UI task")
            self.broadcast_tasks_updated()

        with self._state_lock:
            conv_id = self._conversation_id
            self._active_task["running"] = True
            self._active_task["goal"] = cleaned
            self._active_task["status"] = "running"
            self._active_task["pending_prompt"] = None
        self.memory.add_conversation_message(conv_id, "user", cleaned)
        self.broadcast_conversations_updated()
        self.ui.reset_for_task(conversation_id=conv_id)

        self._executor.submit(
            self._run_agent_worker,
            goal=cleaned,
            conversation_id=conv_id,
            workflow_start_url=workflow_start_url,
            workflow_trust_mode=workflow_trust_mode,
        )
        return {"started": True}

    def resume_task(self, task_id: Optional[int] = None) -> dict[str, Any]:
        if self.is_task_running():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An agent task is already running.",
            )
        self._ensure_brain_ready()

        target_id = task_id
        if target_id is None:
            latest = self.memory.get_latest_resumable_task()
            if latest is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="No resumable unfinished task found in SQLite memory.",
                )
            target_id = int(latest["id"])
        else:
            existing = self.memory.get_task(target_id)
            if existing is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Task #{target_id} not found.",
                )

        with self._state_lock:
            conv_id = self._conversation_id
            self._active_task["running"] = True
            self._active_task["task_id"] = target_id
            self._active_task["status"] = "running"
            self._active_task["pending_prompt"] = None
        self.memory.add_conversation_message(conv_id, "user", f"Resumed task #{target_id}", task_id=target_id)
        self.broadcast_conversations_updated()
        self.ui.reset_for_task(conversation_id=conv_id)

        self._executor.submit(
            self._run_agent_worker,
            goal="",
            resume_task_id=target_id,
            conversation_id=conv_id,
        )
        return {"started": True, "task_id": target_id}

    def cancel_active_task(self) -> dict[str, Any]:
        self.ui.request_cancel()
        return {"cancelling": True, "task_id": self.active_task_id}

    def reset_chat(self, *, cancel_running: bool = False) -> dict[str, Any]:
        """Start a fresh conversation while preserving workflows, LLM profiles/stats, and SQLite history."""
        if self.is_task_running():
            if not cancel_running:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A task is currently running. Stop it first before starting a new chat.",
                )
            self.ui.request_cancel()

        with self._state_lock:
            existing_msgs = self.memory.get_conversation_messages(self._conversation_id, limit=1)
            if existing_msgs:
                self._conversation_id = self.memory.create_conversation()
            self._active_task = {
                "running": False,
                "task_id": None,
                "goal": "",
                "status": "idle",
                "step_count": 0,
                "understood_goal": "",
                "checklist": [],
                "pending_prompt": None,
            }
            conv_id = self._conversation_id

        convs = self.memory.list_conversations(limit=30, include_empty_id=conv_id)
        payload = {
            "reset": True,
            "conversation_id": conv_id,
            "conversations": convs,
            "messages": [],
            "active_task": self.get_active_task_snapshot(),
        }
        self.ws_manager.broadcast_threadsafe(
            "chat_reset",
            {
                "conversation_id": conv_id,
                "conversations": convs,
                "messages": [],
                "active_task": payload["active_task"],
            },
        )
        return payload

    def select_conversation(self, conversation_id: str) -> dict[str, Any]:
        if self.is_task_running():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot switch conversations while a task is actively running.",
            )
        cid = conversation_id.strip()
        conv = self.memory.get_conversation(cid)
        if conv is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Conversation {cid!r} not found.")
        with self._state_lock:
            self._conversation_id = cid
            self._active_task = {
                "running": False,
                "task_id": None,
                "goal": "",
                "status": "idle",
                "step_count": 0,
                "understood_goal": "",
                "checklist": [],
                "pending_prompt": None,
            }
        msgs = self.memory.get_conversation_messages(cid, limit=100)
        convs = self.memory.list_conversations(limit=30, include_empty_id=cid)
        payload = {
            "conversation_id": cid,
            "conversation": conv,
            "messages": msgs,
            "conversations": convs,
            "active_task": self.get_active_task_snapshot(),
        }
        self.ws_manager.broadcast_threadsafe("conversation_loaded", payload)
        return payload

    def delete_conversation(self, conversation_id: str) -> dict[str, Any]:
        cid = conversation_id.strip()
        if self.is_task_running() and cid == self._conversation_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot delete the active conversation while a task is running.",
            )
        if not self.memory.delete_conversation(cid):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Conversation {cid!r} not found.")

        switched = False
        if cid == self._conversation_id:
            switched = True
            remaining = self.memory.list_conversations(limit=1)
            if remaining:
                self._conversation_id = str(remaining[0]["id"])
            else:
                self._conversation_id = self.memory.create_conversation()

        convs = self.memory.list_conversations(limit=30, include_empty_id=self._conversation_id)
        msgs = self.memory.get_conversation_messages(self._conversation_id, limit=100)
        payload = {
            "deleted": True,
            "conversation_id": self._conversation_id,
            "conversations": convs,
            "messages": msgs,
            "active_task": self.get_active_task_snapshot(),
        }
        if switched:
            self.ws_manager.broadcast_threadsafe("conversation_loaded", payload)
        else:
            self.broadcast_conversations_updated()
        return payload

    # --- Settings & LLM Profile Management ---

    def patch_settings(self, req: SettingsPatchRequest) -> dict[str, Any]:
        if req.trust_mode is not None:
            val = req.trust_mode.strip().lower()
            if val not in VALID_TRUST_MODES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"trust_mode must be one of {VALID_TRUST_MODES}.",
                )
            self.settings.trust_mode = val  # type: ignore[assignment]
        if req.speed_profile is not None:
            val = req.speed_profile.strip().lower()
            if val not in VALID_SPEED_PROFILES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"speed_profile must be one of {VALID_SPEED_PROFILES}.",
                )
            apply_speed_profile(self.settings, val)  # type: ignore[arg-type]
        if req.reasoning_mode is not None:
            self.settings.reasoning_mode = bool(req.reasoning_mode)
        if req.enable_alternative_strategies is not None:
            self.settings.enable_alternative_strategies = bool(req.enable_alternative_strategies)
        if req.default_browser is not None:
            val = req.default_browser.strip().lower()
            if val not in VALID_BROWSERS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"default_browser must be one of {VALID_BROWSERS}.",
                )
            self.settings.default_browser = val  # type: ignore[assignment]
        self.broadcast_settings_updated()
        return {"settings": self.get_settings_snapshot()}

    def reload_settings(self) -> dict[str, Any]:
        try:
            reloaded = load_settings(env_file=self.env_file)
        except ConfigError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        # Preserve runtime UI toggles where appropriate
        reloaded.trust_mode = self.settings.trust_mode
        reloaded.reasoning_mode = self.settings.reasoning_mode
        reloaded.enable_alternative_strategies = self.settings.enable_alternative_strategies
        self.settings = reloaded
        if not self._injected_brain:
            self._init_brain_from_settings()
        self.broadcast_settings_updated()
        self.broadcast_llms_updated()
        return {"settings": self.get_settings_snapshot(), "llms": self.get_llms_snapshot()}

    def add_llm_profile(self, req: LLMAddRequest) -> dict[str, Any]:
        name = req.name.strip().lower()
        provider = req.provider.strip().lower()
        model = req.model.strip()
        base_url = req.base_url.strip()
        api_key = req.api_key.strip()

        if not name:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Profile name is required.")
        if provider not in {"gemini", "groq", "openrouter", "openai", "ollama", "custom"}:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unsupported provider {provider!r}.")
        if not model:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Model name is required.")

        if provider in OPENAI_COMPAT_PRESETS and not base_url:
            base_url = OPENAI_COMPAT_PRESETS[provider][0]
        if provider != "gemini":
            parsed = urlparse(base_url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Base URL must be a valid http:// or https:// URL.",
                )
        if provider != "ollama" and not api_key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="API key is required for this provider.",
            )

        env_var = ""
        if provider != "ollama":
            env_var = "GEMINI_API_KEY" if (provider == "gemini" and name == "gemini-main") else make_profile_env_var(name)

        candidate = LLMProviderConfig(
            provider="gemini" if provider == "gemini" else "openai_compatible",
            model=model,
            api_key=api_key or "ollama",
            base_url=base_url,
            name=name,
            supports_json_mode=True,
        )

        if req.force_save_unverified:
            if env_var and api_key:
                upsert_env_var(self.env_file, env_var, api_key)
                os.environ[env_var] = api_key
                if env_var == "GEMINI_API_KEY":
                    self.settings.gemini_api_key = api_key
            self.memory.upsert_llm_profile(
                name=name,
                provider=provider,
                model=model,
                base_url=base_url,
                env_var=env_var,
                supports_json_mode=True,
                verified=False,
                is_active=False,
            )
            self._refresh_brain_providers()
            self.broadcast_llms_updated()
            return {"ok": True, "saved": True, "smoke_test": None, "llms": self.get_llms_snapshot()}

        # Run 2-step smoke test
        tester = self.brain
        if tester is None:
            temp_settings = Settings(
                gemini_api_key=api_key if provider == "gemini" else "",
                gemini_model=model if provider == "gemini" else DEFAULT_GEMINI_MODEL,
                llm_providers=(candidate,),
            )
            tester = GeminiBrain(temp_settings, usage_callback=self._usage_callback)

        smoke = tester.smoke_test_profile(candidate)
        if not smoke.get("ok"):
            return {"ok": False, "saved": False, "smoke_test": smoke, "llms": None}

        if env_var and api_key:
            upsert_env_var(self.env_file, env_var, api_key)
            os.environ[env_var] = api_key
            if env_var == "GEMINI_API_KEY":
                self.settings.gemini_api_key = api_key

        self.memory.upsert_llm_profile(
            name=name,
            provider=provider,
            model=model,
            base_url=base_url,
            env_var=env_var,
            supports_json_mode=bool(smoke.get("supports_json_mode", True)),
            verified=True,
            is_active=bool(req.set_active),
        )
        self._refresh_brain_providers()
        self.broadcast_llms_updated()
        return {"ok": True, "saved": True, "smoke_test": smoke, "llms": self.get_llms_snapshot()}

    def _refresh_brain_providers(self) -> None:
        resolved = resolve_profile_providers(self.settings, self.memory.list_llm_profiles())
        if self.brain is not None and hasattr(self.brain, "set_providers") and resolved:
            self.brain.set_providers(list(resolved))
        elif self.brain is None and not self._injected_brain:
            self._init_brain_from_settings()

    def use_llm_profile(self, name: str) -> dict[str, Any]:
        cleaned = name.strip().lower()
        if not self.memory.set_active_llm_profile(cleaned):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"LLM profile {cleaned!r} not found.")
        self._refresh_brain_providers()
        self.broadcast_llms_updated()
        return {"llms": self.get_llms_snapshot()}

    def delete_llm_profile(self, name: str) -> dict[str, Any]:
        cleaned = name.strip().lower()
        if not self.memory.delete_llm_profile(cleaned):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"LLM profile {cleaned!r} not found.")
        self._refresh_brain_providers()
        self.broadcast_llms_updated()
        return {"deleted": True, "llms": self.get_llms_snapshot()}

    def shutdown(self) -> None:
        self.ui.request_cancel()
        if self._owns_browser:
            try:
                self._executor.submit(self.browser.close).result(timeout=5.0)
            except Exception:
                pass
        self._executor.shutdown(wait=True, cancel_futures=True)
        if self._owns_memory:
            try:
                self.memory.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# FastAPI Application Factory
# ---------------------------------------------------------------------------


def create_app(
    *,
    settings: Optional[Settings] = None,
    memory: Optional[MemoryStore] = None,
    browser: Optional[Any] = None,
    brain: Optional[Any] = None,
    distiller: Optional[Any] = None,
    google_workspace: Optional[Any] = None,
    session_token: Optional[str] = None,
    env_file: Optional[Path] = None,
    web_port: int = 8000,
    auto_connect_browser: bool = False,
) -> FastAPI:
    """Create the FastAPI app with per-launch session token auth and WebSocket streaming."""
    token = session_token or secrets.token_urlsafe(32)
    runtime = WebAgentRuntime(
        settings=settings,
        memory=memory,
        browser=browser,
        brain=brain,
        distiller=distiller,
        google_workspace=google_workspace,
        env_file=env_file,
        web_port=web_port,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        runtime.ws_manager.set_loop(asyncio.get_running_loop())
        if auto_connect_browser:
            try:
                runtime._executor.submit(runtime._connect_browser_sync, mode="auto")
            except Exception:
                pass
        try:
            yield
        finally:
            runtime.shutdown()

    app = FastAPI(title="Personal Browser AI Agent Web UI", lifespan=lifespan)
    boot_id = uuid.uuid4().hex[:8]
    app.state.session_token = token
    app.state.runtime = runtime

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    def _extract_token(request: Request) -> str:
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        return request.headers.get("x-session-token", "").strip()

    def require_auth(request: Request) -> None:
        supplied = _extract_token(request)
        if not supplied or not secrets.compare_digest(supplied, token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing session token.",
            )

    # --- Static HTML & Assets (no auth headers so ?token=<TOKEN> bootstraps cleanly) ---

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_index():
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            return JSONResponse({"detail": "static/index.html not found."}, status_code=404)
        html = index_path.read_text(encoding="utf-8")
        html = html.replace('href="/static/styles.css"', f'href="/static/styles.css?v={boot_id}"')
        html = html.replace('src="/static/app.js"', f'src="/static/app.js?v={boot_id}"')
        return HTMLResponse(content=html, media_type="text/html; charset=utf-8")

    # --- State & Settings ---

    @app.get("/api/state", dependencies=[Depends(require_auth)])
    async def api_get_state():
        return runtime.get_full_state(refresh_tabs=False)

    @app.patch("/api/settings", dependencies=[Depends(require_auth)])
    async def api_patch_settings(req: SettingsPatchRequest):
        return runtime.patch_settings(req)

    @app.post("/api/settings/reload", dependencies=[Depends(require_auth)])
    async def api_reload_settings():
        return runtime.reload_settings()

    # --- Browser & Tabs ---

    @app.get("/api/tabs", dependencies=[Depends(require_auth)])
    async def api_get_tabs():
        return runtime.get_tabs_payload(refresh=True)

    @app.post("/api/browser/connect", dependencies=[Depends(require_auth)])
    async def api_browser_connect(req: BrowserConnectRequest):
        return runtime.connect_browser(req)

    @app.post("/api/tabs/select", dependencies=[Depends(require_auth)])
    async def api_tabs_select(req: TabSelectRequest):
        return runtime.select_tab(req.index)

    @app.post("/api/tabs/new", dependencies=[Depends(require_auth)])
    async def api_tabs_new(req: TabNewRequest):
        return runtime.open_new_tab(req.url)

    # --- Google Workspace (Gmail, Docs, Drive) ---

    @app.get("/api/google/status", dependencies=[Depends(require_auth)])
    async def api_google_status():
        return runtime.google_workspace.get_status()

    @app.post("/api/google/connect", dependencies=[Depends(require_auth)])
    async def api_google_connect(req: Optional[GoogleAccountRequest] = None):
        acct_name = (req.name if req is not None else "").strip()
        try:
            st = await asyncio.to_thread(
                runtime.google_workspace.connect_oauth,
                account_name=acct_name,
                open_browser=True,
            )
            runtime.ws_manager.broadcast_threadsafe("google_updated", st)
            return st
        except GoogleWorkspaceError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    @app.post("/api/google/use", dependencies=[Depends(require_auth)])
    async def api_google_use(req: GoogleAccountRequest):
        if not req.name.strip():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Account name is required.")
        try:
            st = runtime.google_workspace.set_active_account(req.name.strip())
            runtime.ws_manager.broadcast_threadsafe("google_updated", st)
            return st
        except GoogleWorkspaceError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.post("/api/google/disconnect", dependencies=[Depends(require_auth)])
    async def api_google_disconnect(req: Optional[GoogleAccountRequest] = None):
        acct_name = (req.name if req is not None and req.name.strip() else None)
        try:
            st = runtime.google_workspace.disconnect(account_name=acct_name)
            runtime.ws_manager.broadcast_threadsafe("google_updated", st)
            return st
        except GoogleWorkspaceError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # --- Workflows ---

    @app.get("/api/workflows", dependencies=[Depends(require_auth)])
    async def api_get_workflows():
        return {"workflows": runtime.get_workflows_list()}

    @app.post("/api/workflows", dependencies=[Depends(require_auth)])
    async def api_save_workflow(req: WorkflowSaveRequest):
        name = req.name.strip().lower()
        goal = req.goal.strip()
        start_url = req.start_url.strip()
        trust_mode = req.trust_mode.strip().lower()
        if not name or not goal:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Workflow name and goal are required.")
        if trust_mode and trust_mode not in VALID_TRUST_MODES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"trust_mode must be empty or one of {VALID_TRUST_MODES}.",
            )
        if start_url:
            parsed = urlparse(start_url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="start_url must be empty or start with http:// or https://.",
                )
        runtime.memory.save_workflow(name=name, goal=goal, start_url=start_url, trust_mode=trust_mode)
        saved = runtime.memory.get_workflow(name)
        runtime.broadcast_workflows_updated()
        return {"workflow": saved, "workflows": runtime.get_workflows_list()}

    @app.delete("/api/workflows/{name:path}", dependencies=[Depends(require_auth)])
    async def api_delete_workflow(name: str):
        decoded = unquote(name).strip()
        if not runtime.memory.delete_workflow(decoded):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Workflow {decoded!r} not found.")
        runtime.broadcast_workflows_updated()
        return {"deleted": True, "workflows": runtime.get_workflows_list()}

    @app.post("/api/workflows/{name}/run", dependencies=[Depends(require_auth)])
    async def api_run_workflow(name: str):
        wf = runtime.memory.get_workflow(name)
        if wf is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Workflow {name!r} not found.")
        runtime.start_task(
            goal=str(wf["goal"]),
            workflow_start_url=str(wf.get("start_url") or ""),
            workflow_trust_mode=str(wf.get("trust_mode") or ""),
        )
        return {"started": True, "workflow": wf["name"]}

    # --- Tasks & Interactive Prompts ---

    @app.get("/api/tasks", dependencies=[Depends(require_auth)])
    async def api_get_tasks(limit: int = 15):
        bounded = max(1, min(limit, 100))
        return {"tasks": runtime.get_recent_tasks(limit=bounded)}

    @app.post("/api/tasks/start", dependencies=[Depends(require_auth)])
    async def api_start_task(req: TaskStartRequest):
        return runtime.start_task(goal=req.goal, abandon_task_id=req.abandon_task_id)

    @app.post("/api/tasks/resume", dependencies=[Depends(require_auth)])
    async def api_resume_task(req: Optional[TaskResumeRequest] = None):
        return runtime.resume_task(task_id=req.task_id if req is not None else None)

    @app.post("/api/tasks/cancel", dependencies=[Depends(require_auth)])
    async def api_cancel_task():
        return runtime.cancel_active_task()

    @app.post("/api/chat/reset", dependencies=[Depends(require_auth)])
    async def api_reset_chat(req: Optional[ChatResetRequest] = None):
        return runtime.reset_chat(cancel_running=bool(req.cancel_running) if req is not None else False)

    @app.get("/api/conversations", dependencies=[Depends(require_auth)])
    async def api_list_conversations(limit: int = 30):
        return {
            "conversation_id": runtime._conversation_id,
            "conversations": runtime.memory.list_conversations(
                limit=max(1, min(limit, 100)),
                include_empty_id=runtime._conversation_id,
            ),
        }

    @app.get("/api/conversations/{conversation_id}", dependencies=[Depends(require_auth)])
    async def api_get_conversation(conversation_id: str):
        conv = runtime.memory.get_conversation(conversation_id)
        if conv is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Conversation {conversation_id!r} not found.")
        return {
            "conversation": conv,
            "messages": runtime.memory.get_conversation_messages(conversation_id, limit=100),
        }

    @app.post("/api/conversations/{conversation_id}/select", dependencies=[Depends(require_auth)])
    async def api_select_conversation(conversation_id: str):
        return runtime.select_conversation(conversation_id)

    @app.delete("/api/conversations/{conversation_id}", dependencies=[Depends(require_auth)])
    async def api_delete_conversation(conversation_id: str):
        return runtime.delete_conversation(conversation_id)

    @app.post("/api/tasks/respond", dependencies=[Depends(require_auth)])
    async def api_respond_prompt(req: PromptRespondRequest):
        ok, detail = runtime.ui.resolve_prompt(req.prompt_id, req.action, req.text)
        if not ok:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
        return {"resolved": True, "prompt_id": req.prompt_id}

    # --- LLMs & Stats ---

    @app.get("/api/llms", dependencies=[Depends(require_auth)])
    async def api_get_llms():
        return runtime.get_llms_snapshot()

    @app.get("/api/llms/stats", dependencies=[Depends(require_auth)])
    async def api_get_llm_stats():
        return {"stats": runtime.memory.get_llm_usage_stats()}

    @app.post("/api/llms/add", dependencies=[Depends(require_auth)])
    async def api_add_llm(req: LLMAddRequest):
        return runtime.add_llm_profile(req)

    @app.post("/api/llms/use", dependencies=[Depends(require_auth)])
    async def api_use_llm(req: LLMUseRequest):
        return runtime.use_llm_profile(req.name)

    @app.delete("/api/llms/{name:path}", dependencies=[Depends(require_auth)])
    async def api_delete_llm(name: str):
        return runtime.delete_llm_profile(unquote(name).strip())

    # --- Memory & Scraped Data Utilities ---

    @app.get("/api/memory", dependencies=[Depends(require_auth)])
    async def api_get_memory(query: str = "", limit: int = 25):
        return runtime.memory.search_memory(query=query, limit=max(1, min(limit, 100)))

    @app.get("/api/data", dependencies=[Depends(require_auth)])
    async def api_get_data(task_id: Optional[int] = None, limit: int = 50):
        found_tid, items = runtime.memory.get_latest_scraped_items(
            limit=max(1, min(limit, 200)),
            task_id=task_id,
        )
        return {"task_id": found_tid, "items": items}

    # --- WebSocket Endpoint (/ws) ---

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        origin = ws.headers.get("origin")
        if not _is_allowed_localhost_origin(origin):
            await ws.close(code=1008)
            return

        await ws.accept()

        # Check optional header auth for programmatic clients, else require first-frame auth
        hdr_token = ""
        auth_hdr = ws.headers.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            hdr_token = auth_hdr[7:].strip()
        elif ws.headers.get("x-session-token"):
            hdr_token = ws.headers.get("x-session-token", "").strip()

        authenticated = bool(hdr_token and secrets.compare_digest(hdr_token, token))
        if not authenticated:
            try:
                first_msg = await asyncio.wait_for(ws.receive_json(), timeout=5.0)
            except Exception:
                try:
                    await runtime.ws_manager.send_event(
                        ws, "error", {"code": "unauthorized", "message": "Authentication timed out."}
                    )
                except Exception:
                    pass
                await ws.close(code=4401)
                return

            if (
                not isinstance(first_msg, dict)
                or first_msg.get("type") != "auth"
                or not isinstance(first_msg.get("token"), str)
                or not secrets.compare_digest(first_msg["token"], token)
            ):
                try:
                    await runtime.ws_manager.send_event(
                        ws, "error", {"code": "unauthorized", "message": "Invalid session token."}
                    )
                except Exception:
                    pass
                await ws.close(code=4401)
                return

        await runtime.ws_manager.register(ws)
        try:
            await runtime.ws_manager.send_event(ws, "auth_ok", {})
            await runtime.ws_manager.send_event(ws, "state_snapshot", runtime.get_full_state(refresh_tabs=False))

            while True:
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if msg_type == "ping":
                    await runtime.ws_manager.send_event(ws, "pong", {})
                elif msg_type == "cancel_task":
                    runtime.cancel_active_task()
                elif msg_type == "prompt_response":
                    pid = str(msg.get("prompt_id") or "")
                    action = str(msg.get("action") or "")
                    text = str(msg.get("text") or "")
                    ok, detail = runtime.ui.resolve_prompt(pid, action, text)
                    if not ok:
                        await runtime.ws_manager.send_event(
                            ws, "error", {"code": "prompt_error", "message": detail}
                        )
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            await runtime.ws_manager.unregister(ws)

    return app


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------


def _build_web_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Personal Browser AI Agent — Local Web Chat Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1 — localhost only).")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000).")
    parser.add_argument("--token", default="", help="Optional session token override (default: random per-launch).")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the web UI URL in the browser.")
    parser.add_argument(
        "--auto-connect-browser",
        action="store_true",
        help="Automatically attach/launch the controlled browser on server startup.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    import uvicorn

    args = _build_web_parser().parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        print(
            f"Refusing to bind to non-loopback host {args.host!r} for security. Use 127.0.0.1 or localhost.",
            flush=True,
        )
        return 1

    session_token = args.token.strip() or secrets.token_urlsafe(32)
    app = create_app(
        session_token=session_token,
        web_port=args.port,
        auto_connect_browser=bool(args.auto_connect_browser),
    )
    runtime: WebAgentRuntime = app.state.runtime

    launch_url = f"http://{args.host}:{args.port}/?token={session_token}"
    print("=" * 68, flush=True)
    print("  Personal Browser AI Agent — Web Chat Interface (Unified Browser)", flush=True)
    print(f"  URL   : {launch_url}", flush=True)
    print(f"  Token : {session_token}", flush=True)
    print(f"  CDP   : http://127.0.0.1:{runtime.settings.cdp_port} ({runtime.settings.default_browser})", flush=True)
    print("=" * 68, flush=True)

    if not args.no_browser:
        def _open_and_attach() -> None:
            time.sleep(0.8)
            ok, desc = open_web_ui_in_agent_browser(launch_url, runtime.settings)
            print(f"  Browser: {desc}" if ok else f"  Browser warning: {desc}", flush=True)
            # Wait briefly for CDP to come up, then auto-attach to that same browser window
            for _ in range(25):
                if _is_cdp_http_ready(runtime.settings.cdp_port, timeout=0.5):
                    try:
                        runtime._executor.submit(runtime._connect_browser_sync, mode="attach").result(timeout=15.0)
                    except Exception:
                        pass
                    break
                time.sleep(0.25)

        threading.Thread(target=_open_and_attach, daemon=True).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
