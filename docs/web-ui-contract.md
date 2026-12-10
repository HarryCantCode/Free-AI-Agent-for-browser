# Personal Browser AI Agent — Web UI & Backend API Contract

This document defines the exact REST, WebSocket, authentication, and static-serving contract between the vanilla HTML/CSS/JS frontend (`static/index.html`, `static/styles.css`, `static/app.js`) and the FastAPI + WebSocket backend (`web_server.py`) for the Browser AI Agent in `d:\Coding projects\Projects\AI Agent`.

---

## 1. Server Binding, Static Routes & Security Rules

- **Bind Address:** Strictly `127.0.0.1:8000` by default (configurable via `--host` / `--port`; never bind `0.0.0.0` by default).
- **HTML & Static Assets:**
  - `GET /` → serves `static/index.html` (`Content-Type: text/html; charset=utf-8`).
  - `GET /static/{path}` → serves `static/styles.css`, `static/app.js`, etc.
  - Note: `GET /` and `GET /static/*` MUST NOT require `Authorization` or `X-Session-Token` headers so a freshly opened browser tab at `http://127.0.0.1:8000/?token=<SESSION_TOKEN>` can load the UI shell.
- **Security Headers & CORS/Origin Validation:**
  - Recommended response headers on HTML/API responses:
    - `X-Content-Type-Options: nosniff`
    - `X-Frame-Options: DENY`
    - `Referrer-Policy: no-referrer`
    - `Content-Security-Policy`: allow `'self'` scripts/styles (note: `static/index.html` uses one tiny inline FOUC-prevention script for `color-scheme`, or the server may inject a nonce / `'sha256-...'` hash if strict CSP is enabled; zero inline event handlers `onclick=...` exist anywhere in HTML).
  - Do **NOT** enable wildcard CORS (`Access-Control-Allow-Origin: *`).
  - On WebSocket `/ws` handshake, validate the `Origin` header when present: allow only `http://127.0.0.1:<port>` and `http://localhost:<port>` (reject unexpected origins with `403`).

---

## 2. Per-Launch Session Token Authentication

1. At server startup (`web_server.py`), generate a cryptographically random per-launch token:
   ```python
   session_token = secrets.token_urlsafe(32)
   ```
2. Launch URL opened by `launch_web_app.sh` / `web_server.py`:
   - `http://127.0.0.1:8000/?token=<session_token>` (or `#token=<session_token>`).
3. **Frontend Token Bootstrap:**
   - Reads `token` from URL query (`?token=...`), URL hash (`#token=...`), or `sessionStorage.getItem("agent_session_token")`.
   - Stores it in `sessionStorage.setItem("agent_session_token", token)`.
   - Immediately strips `token` from the visible browser URL bar via `history.replaceState(null, "", cleanUrl)`.
   - If no token is present (or backend returns HTTP `401`), displays a modal dialog prompting the user to paste the token printed in the terminal.
4. **REST API Authentication (`/api/*`):**
   - Every `/api/*` route MUST validate the token using constant-time comparison (`secrets.compare_digest`) from either:
     - `Authorization: Bearer <token>`
     - `X-Session-Token: <token>`
   - Frontend sends **both** headers on every `fetch("/api/...")` request.
   - Invalid/missing token returns HTTP `401` `{ "detail": "Invalid or missing session token." }`.
5. **WebSocket Authentication (`/ws`):**
   - To avoid leaking credentials in WebSocket URL query strings/logs, the frontend connects to `ws://127.0.0.1:8000/ws` (or `wss://` if HTTPS) and **immediately sends a first-frame auth message** on `ws.onopen`:
     ```json
     { "type": "auth", "token": "<session_token>" }
     ```
   - Backend accepts the WebSocket (after checking `Origin`), waits up to ~5 seconds for `{ "type": "auth", "token": "..." }` (or also optionally accepts `X-Session-Token` header for non-browser `TestClient` tests), validates with `secrets.compare_digest`, and:
     - On success: sends `{ "type": "auth_ok", "timestamp": "...", "data": {} }` followed immediately by `{ "type": "state_snapshot", "timestamp": "...", "data": <GET /api/state payload> }`.
     - On failure/timeout: sends `{ "type": "error", "data": { "code": "unauthorized", "message": "Invalid session token." } }` and closes with WebSocket close code `4401` (or `1008`).

---

## 3. Shared Data Shapes

### 3.1 `SettingsSnapshot`
Maps directly to `config.Settings`:
```json
{
  "default_browser": "edge",
  "cdp_port": 9222,
  "cdp_url": "",
  "trust_mode": "balanced",
  "speed_profile": "fast",
  "reasoning_mode": true,
  "enable_alternative_strategies": true,
  "deep_dom_read": true,
  "max_steps": 150
}
```
Valid values:
- `default_browser`: `"edge" | "chrome" | "chromium"`
- `trust_mode`: `"strict" | "balanced" | "readonly" | "turbo"`
- `speed_profile`: `"fast" | "normal" | "careful"`

### 3.2 `BrowserSnapshot` & `TabItem`
Maps to `browser.BrowserController`:
```json
{
  "connected": true,
  "mode": "attach",
  "browser_type": "edge",
  "cdp_endpoint": "http://127.0.0.1:9222",
  "error": ""
}
```
- `mode`: `"attach" | "launch" | null`
- `tabs`: list from `browser.list_tabs()`:
```json
[
  {
    "index": 1,
    "title": "Inbox - Gmail",
    "url": "https://mail.google.com/mail/u/0/#inbox",
    "active": true
  }
]
```
- `active_tab_index`: `int | null` (the `index` of the tab where `active == true`, or `null`).

### 3.3 `LLMProfileItem`, `LLMUsageStatItem`, & `LLMsSnapshot`
Maps to `memory.list_llm_profiles()`, `config.mask_api_key()`, `brain.active_provider_name`, and `memory.get_llm_usage_stats()`:
```json
{
  "active_profile": "gemini-main",
  "active_provider_label": "gemini-main",
  "profiles": [
    {
      "name": "gemini-main",
      "provider": "gemini",
      "model": "gemini-3.5-flash-lite",
      "base_url": "",
      "env_var": "GEMINI_API_KEY",
      "masked_key": "AIza•••x9Q2",
      "supports_json_mode": true,
      "verified": true,
      "is_active": true,
      "created_at": "2026-12-07T09:00:00+00:00"
    }
  ],
  "stats": [
    {
      "profile_name": "gemini-main",
      "calls": 14,
      "ok_calls": 13,
      "rate_limited_calls": 1,
      "error_calls": 0,
      "total_prompt_tokens": 22100,
      "total_output_tokens": 1840,
      "avg_latency_ms": 820
    }
  ]
}
```
Note:
- For `provider == "ollama"`, `masked_key` should be `"(local)"`.
- For profiles with an `env_var`, compute `masked_key` from `os.environ.get(env_var, "")` (falling back to `settings.gemini_api_key` when `env_var == "GEMINI_API_KEY"`) via `config.mask_api_key(...)`. Never return raw API keys!

### 3.4 `WorkflowItem`
Maps to `memory.list_workflows()`:
```json
{
  "name": "gmail-triage",
  "goal": "Read unread emails and summarize urgent ones",
  "start_url": "https://mail.google.com",
  "trust_mode": "readonly",
  "created_at": "2026-12-07T08:00:00+00:00"
}
```

### 3.5 `TaskItem`
Maps to `memory.list_tasks()`:
```json
{
  "id": 42,
  "goal": "Find cheapest roundtrip flight to Tokyo",
  "browser": "edge",
  "trust_mode": "balanced",
  "status": "paused",
  "current_url": "https://www.google.com/travel/flights",
  "step_count": 7,
  "progress_summary": "Entered origin and destination",
  "stop_reason": "Cancelled by user",
  "resumable": true,
  "created_at": "2026-12-07T08:30:00+00:00",
  "updated_at": "2026-12-07T08:32:10+00:00"
}
```
- `resumable`: `true` when `status in {"running", "paused", "cancelled", "failed"}` (matching `memory.get_latest_resumable_task`).

### 3.6 `ActiveTaskSnapshot`
Tracks the in-flight execution state so page reloads restore cleanly:
```json
{
  "running": false,
  "task_id": null,
  "goal": "",
  "status": "idle",
  "step_count": 0,
  "understood_goal": "",
  "checklist": [
    { "index": 1, "text": "Open flights search", "done": true }
  ],
  "pending_prompt": null
}
```
When waiting for user interaction, `pending_prompt` is one of:
- `{ "prompt_id": "uuid", "kind": "confirm", "task_id": 42, "prompt": "..." }`
- `{ "prompt_id": "uuid", "kind": "ask_user", "task_id": 42, "question": "...", "options": ["..."] }`
- `{ "prompt_id": "uuid", "kind": "manual_pause", "task_id": 42, "message": "..." }`

---

## 4. REST Endpoints (`/api/*`)

All endpoints return JSON and require valid session token headers. Standard error envelope: `{ "detail": "<human readable error>" }`.

### 4.1 State & Settings
- **`GET /api/state`**
  - Returns full initial state:
    `{ conversation_id, conversations, messages, settings, browser, tabs, active_tab_index, llms, workflows, recent_tasks, active_task }`
- **`PATCH /api/settings`**
  - Request body (all fields optional):
    ```json
    {
      "trust_mode": "strict",
      "speed_profile": "fast",
      "reasoning_mode": true,
      "enable_alternative_strategies": true,
      "default_browser": "edge"
    }
    ```
  - Applies updates in-memory on live `settings` (calling `apply_speed_profile` if `speed_profile` changed).
  - Broadcasts `settings_updated` over `/ws` and returns `{ "settings": <SettingsSnapshot> }`.
- **`POST /api/settings/reload`**
  - Equivalent to `/reload`: reloads `.env` via `load_settings()`, preserves active UI overrides if desired or refreshes `brain.set_providers(...)`, broadcasts `settings_updated` + `llms_updated`, returns `{ "settings": ..., "llms": ... }`.

### 4.2 Browser & Tabs
- **`GET /api/tabs`**
  - Calls `browser.list_tabs()` safely (inside Playwright/browser worker lock/thread).
  - Returns `{ "browser": <BrowserSnapshot>, "tabs": [...], "active_tab_index": int | null }`.
- **`POST /api/browser/connect`**
  - Request body (all fields optional):
    ```json
    {
      "browser_type": "edge",
      "mode": "auto",
      "cdp_port": 9222,
      "cdp_url": ""
    }
    ```
    - `mode`: `"auto"` (try CDP attach then launch persistent), `"attach"` (CDP only), or `"launch"` (launch persistent browser).
  - Connects/reconnects browser and auto-selects active tab if none selected.
  - Broadcasts `browser_updated` and returns `{ "browser": <BrowserSnapshot>, "tabs": [...], "active_tab_index": int | null }`.
  - On connection failure, returns HTTP `502` or `400` with `{ "detail": "<helpful message>" }`.
- **`POST /api/tabs/select`**
  - Request body: `{ "index": 1 }` (1-based tab index).
  - Calls `browser.select_tab(index)`, broadcasts `browser_updated`, returns `{ "browser": ..., "tabs": [...], "active_tab_index": 1 }`.
- **`POST /api/tabs/new`**
  - Request body: `{ "url": "https://example.com" }` (`url` optional / empty opens blank tab).
  - Validates scheme (`http://` or `https://`) if `url` is non-empty; calls `browser.open_new_tab(url or None)`, broadcasts `browser_updated`, returns `{ "browser": ..., "tabs": [...], "active_tab_index": int | null }`.

### 4.3 Workflows (`/workflow` & `/run`)
- **`GET /api/workflows`**
  - Returns `{ "workflows": [<WorkflowItem>, ...] }`.
- **`POST /api/workflows`**
  - Request body:
    ```json
    {
      "name": "daily-inbox",
      "goal": "Summarize unread emails",
      "start_url": "https://mail.google.com",
      "trust_mode": "readonly"
    }
    ```
  - Validates non-empty `name` and `goal`; validates `trust_mode` is empty or in `VALID_TRUST_MODES`; validates `start_url` is empty or `http`/`https`.
  - Calls `memory.save_workflow(...)`, broadcasts `workflows_updated`, returns `{ "workflow": <WorkflowItem>, "workflows": [...] }`.
- **`DELETE /api/workflows/{name}`**
  - Calls `memory.delete_workflow(name)`. Returns `404` if not found; otherwise broadcasts `workflows_updated` and returns `{ "deleted": true, "workflows": [...] }`.
- **`POST /api/workflows/{name}/run`**
  - Looks up workflow (`404` if missing; `409` if a task is currently running).
  - Applies workflow `trust_mode` override temporarily for the duration of the run (restored in `finally`), navigates to `start_url` if set, and starts `agent.run(goal)` in the worker thread.
  - Returns `{ "started": true, "workflow": name }`.

### 4.4 Tasks & Interactive Prompts
- **`GET /api/tasks?limit=15`**
  - Returns `{ "tasks": [<TaskItem>, ...] }`.
- **`POST /api/tasks/start`**
  - Request body:
    ```json
    {
      "goal": "Check my unread emails in Tab 1",
      "abandon_task_id": null
    }
    ```
  - Also supports optional CLI-style slash commands if the user explicitly types one (e.g., `/recall`, `/data`, `/read`, `/a11y`, `/js ...`, `/cdp ...`, `/scrape ...`, `/reload`) or starts a normal browser task:
    - If `goal` starts with `/`: backend may execute the utility command directly and emit `agent_step` / `scraped_records` / `memory_recall` events cleanly, returning `{ "started": false, "command_handled": true, "message": "..." }`.
  - For normal tasks:
    - Returns `409` if an agent task is already actively running (`active_task.running == true`).
    - If `abandon_task_id` is provided, calls `memory.abandon_task(abandon_task_id, "Superseded by new web UI task")`.
    - Ensures at least one LLM provider is configured (`400` if none configured, prompting user to add one in the Right Panel) and browser is connected (auto-connects or returns `400` if unavailable).
    - Starts `agent.run(goal)` asynchronously in the backend worker thread.
    - Returns `{ "started": true }`.
- **`POST /api/tasks/resume`**
  - Request body (optional): `{ "task_id": null }` (when `null`, resumes `memory.get_latest_resumable_task()`).
  - Returns `409` if a task is actively running; `404` if no resumable task found.
  - Starts `agent.run("", resume_task_id=target_id)` asynchronously and returns `{ "started": true, "task_id": target_id }`.
- **`POST /api/tasks/cancel`**
  - Signals cancellation on the active task (`UserCancelRequested` / interrupt flag) and immediately unblocks any pending `confirm`/`ask_user`/`manual_pause` prompt with `"cancel"`.
  - Returns `{ "cancelling": true, "task_id": int | null }`.
- **`POST /api/chat/reset`**
  - Request body (optional): `{ "cancel_running": false }`.
  - Creates a brand-new `conversation_id` with an empty session brain while keeping the previous conversation saved in Chat History (and preserving saved workflows, LLM profiles & usage stats, user preferences, and SQLite task history). Returns `409` if a task is running and `cancel_running` is `false`.
- **`GET /api/conversations` / `GET /api/conversations/{conversation_id}` / `POST /api/conversations/{conversation_id}/select` / `DELETE /api/conversations/{conversation_id}`**
  - List, inspect, switch active chat session (broadcasts `conversation_loaded`), or delete a saved conversation and its messages.
- **`POST /api/tasks/respond`**
  - Resolves a pending interactive prompt (`confirm`, `ask_user`, or `manual_pause`):
    ```json
    {
      "prompt_id": "abc-123",
      "action": "approve",
      "text": ""
    }
    ```
  - Mapping to `AgentUI` return values:
    - For `confirm`:
      - `"approve"` → `("approve", "")`
      - `"reject"` → `("reject", "")`
      - `"override"` → `("override", text)` (requires non-empty `text`)
      - `"cancel"` → `("cancel", "")`
    - For `ask_user`:
      - `"answer"` → `("answer", text)` (requires non-empty `text`)
      - `"cancel"` → `("cancel", "")`
    - For `manual_pause`:
      - `"continue"` → `"continue"`
      - `"cancel"` → `"cancel"`
  - Returns `{ "resolved": true, "prompt_id": "abc-123" }` (`404` or `409` if `prompt_id` is stale/already resolved).

### 4.5 LLM Profiles & Usage Stats (`/llm`, `/stats`)
- **`GET /api/llms`**
  - Returns `<LLMsSnapshot>` (`{ active_profile, active_provider_label, profiles, stats }`).
- **`GET /api/llms/stats`**
  - Returns `{ "stats": [<LLMUsageStatItem>, ...] }`.
- **`POST /api/llms/add`**
  - Request body:
    ```json
    {
      "name": "groq-llama",
      "provider": "groq",
      "model": "llama-3.3-70b-versatile",
      "base_url": "https://api.groq.com/openai/v1",
      "api_key": "gsk_...",
      "force_save_unverified": false,
      "set_active": true
    }
    ```
  - `provider` presets supported: `"gemini"`, `"groq"`, `"openrouter"`, `"ollama"`, `"custom"` (plus `"openai"`).
  - Backend logic (mirrors `_run_llm_add_wizard` in `main.py`):
    - Validates `name`, `model`, and for `custom`/`ollama` validates `base_url` is `http://` or `https://`.
    - For `provider != "ollama"`, requires non-empty `api_key` (or when `force_save_unverified` with existing edit, validates non-empty key).
    - Computes `env_var` (`"GEMINI_API_KEY"` if `provider == "gemini" and name == "gemini-main"` else `make_profile_env_var(name)`).
    - If `force_save_unverified == false`:
      - Runs `brain.smoke_test_profile(candidate)` (2-step connection + `AgentDecision` JSON schema check).
      - If `result["ok"] == true`:
        - Persists key to `.env` via `upsert_env_var(...)` + `os.environ[env_var] = api_key` (skipped for `ollama`).
        - Upserts profile in SQLite (`verified=True`, `is_active=set_active`, `supports_json_mode=bool(result["supports_json_mode"])`).
        - Refreshes `brain.set_providers(list(resolve_profile_providers(...)))`.
        - Broadcasts `llms_updated`.
        - Returns HTTP `200`:
          ```json
          {
            "ok": true,
            "saved": true,
            "smoke_test": {
              "ok": true,
              "supports_json_mode": true,
              "error_kind": "",
              "message": "Verified groq-llama (json_mode=on).",
              "suggested_models": []
            },
            "llms": <LLMsSnapshot>
          }
          ```
      - If `result["ok"] == false`:
        - Does **NOT** save yet.
        - Returns HTTP `200`:
          ```json
          {
            "ok": false,
            "saved": false,
            "smoke_test": {
              "ok": false,
              "supports_json_mode": true,
              "error_kind": "auth | not_found | schema | network",
              "message": "Model 'xyz' was not found (404).",
              "suggested_models": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]
            },
            "llms": null
          }
          ```
    - If `force_save_unverified == true`:
      - Saves key to `.env` (if `env_var`), upserts profile in SQLite with `verified=False`, `is_active=False`, broadcasts `llms_updated`, and returns `{ "ok": true, "saved": true, "smoke_test": null, "llms": <LLMsSnapshot> }`.
- **`POST /api/llms/use`**
  - Request body: `{ "name": "groq-llama" }`.
  - Calls `memory.set_active_llm_profile(name)` + `resolve_profile_providers` + `brain.set_providers(...)`.
  - Broadcasts `llms_updated`, returns `{ "llms": <LLMsSnapshot> }`.
- **`DELETE /api/llms/{name}`**
  - Calls `memory.delete_llm_profile(name)` + refreshes `brain.set_providers(...)`.
  - Broadcasts `llms_updated`, returns `{ "deleted": true, "llms": <LLMsSnapshot> }`.

### 4.6 Memory & Scraped Data Utilities (Optional / Slash Support)
- **`GET /api/memory?query=&limit=25`** → returns `memory.search_memory(query=query, limit=limit)`.
- **`GET /api/data?task_id=&limit=50`** → returns `{ "task_id": found_tid, "items": items }`.

---

## 5. WebSocket Event Contract (`/ws`)

All server-to-client frames are JSON objects:
```json
{
  "type": "<event_type>",
  "timestamp": "2026-12-07T18:05:12+00:00",
  "data": {}
}
```

### 5.1 Server → Client Events
| Event `type` | `data` Payload | Frontend Behavior |
|---|---|---|
| `auth_ok` | `{}` | Marks socket authenticated |
| `pong` | `{}` | Heartbeat response |
| `state_snapshot` | Full `GET /api/state` JSON | Hydrates all 3 panels + restores active task/pending prompt |
| `settings_updated` | `{ "settings": <SettingsSnapshot> }` | Syncs Trust Mode, Speed, Reasoning & Alternatives switches |
| `browser_updated` | `{ "browser": <BrowserSnapshot>, "tabs": [...], "active_tab_index": int \| null }` | Updates connection badge & Browser/Tab selector dropdown |
| `llms_updated` | `<LLMsSnapshot>` | Updates Active LLM dropdown & Live Model Stats cards (push after every LLM call/step!) |
| `workflows_updated` | `{ "workflows": [<WorkflowItem>, ...] }` | Refreshes Saved Workflows list |
| `tasks_updated` | `{ "recent_tasks": [<TaskItem>, ...] }` | Refreshes Recent / Resumable Tasks list |
| `task_started` | `{ "task_id": int, "goal": str, "trust_mode": str, "speed_profile": str, "resumed": bool, "step_count": int, "progress_summary": str }` | Renders Task Started header pill/card & enables Stop/Cancel |
| `task_status` | `{ "task_id": int \| null, "message": str }` | Updates live subtle status indicator bar (e.g. planning, rate-limit backoff) |
| `task_checklist` | `{ "task_id": int, "understood_goal": str, "checklist": [{"index": int, "text": str, "done": bool}] }` | Renders interactive checklist card in chat feed & progress bar |
| `checklist_progress` | `{ "task_id": int, "completed_index": int, "text": str, "checklist": [...] }` | Checks off completed checklist step in live UI |
| `agent_reasoning` | `{ "task_id": int \| null, "step_num": int \| null, "reason": str }` | Emits collapsible `[AI]` Reasoning `<details>` bubble (respects Reasoning toggle) |
| `agent_step` | `{ "task_id": int \| null, "level": "info \| warn \| error \| connection", "message": str, "step_num": int \| null }` | Appends step progress, browser dialog, error, or recovery notice to chat feed |
| `scraped_records` | `{ "task_id": int \| null, "title": str, "items": [ {...} ], "total_count": int }` | Renders structured accessible HTML `<table>` card in chat feed |
| `memory_recall` | `memory.search_memory(...)` dict | Renders structured memory recall card in chat feed |
| `prompt_confirm` | `{ "prompt_id": str, "task_id": int, "prompt": str }` | Renders inline card with `[Approve]`, `[Reject]`, override text input + `[Send Override]`, and `[Cancel Task]` |
| `prompt_ask_user` | `{ "prompt_id": str, "task_id": int, "question": str, "options": [str] }` | Renders inline card with numbered clickable option chips, custom text input + `[Send Reply]`, and `[Cancel Task]` |
| `prompt_manual_pause` | `{ "prompt_id": str, "task_id": int, "message": str }` | Renders inline card with `[Handle Manually & Resume]` and `[Cancel Task]` |
| `prompt_resolved` | `{ "prompt_id": str, "task_id": int \| null, "resolution": str }` | Locks/collapses the interactive card showing chosen resolution |
| `task_finished` | `{ "task_id": int, "status": "done \| cancelled \| paused \| failed", "elapsed_sec": float, "stats": { "total": int, "ok": int, "error": int, "rejected": int, "skipped": int, "issues": [...] }, "summary_text": str }` | Renders final Task Summary card (safely parsing Markdown tables into DOM `<table>`), refreshes `recent_tasks` and `llms_updated`, disables Stop button |
| `chat_reset` | `{ "conversation_id": str, "active_task": <ActiveTaskSnapshot> }` | Clears chat feed, restores welcome state, and resets active task UI while preserving workflows & LLM stats |
| `error` | `{ "code": str, "message": str }` | Displays plain-language error banner in chat feed |

> **Important Backend Note on Live Stats Updates:**
> Whenever `GeminiBrain` invokes `usage_callback` (i.e. after every LLM API call, including retries/429s/errors), the backend should emit an `llms_updated` event (or after each step) so the Right Panel's **Live Model Statistics** update in real time after every step!

### 5.2 Client → Server Messages
| Message `type` | Payload | Behavior |
|---|---|---|
| `auth` | `{ "type": "auth", "token": "<session_token>" }` | Must be sent immediately upon opening `/ws` |
| `ping` | `{ "type": "ping" }` | Server replies `{ "type": "pong", "timestamp": "...", "data": {} }` |
| `prompt_response` | `{ "type": "prompt_response", "prompt_id": str, "action": "approve \| reject \| override \| answer \| continue \| cancel", "text": str }` | Unblocks the waiting `WebUI` prompt method in the agent thread |
| `cancel_task` | `{ "type": "cancel_task" }` | Equivalent to `POST /api/tasks/cancel` |

---

## 6. Agent Worker Threading & Playwright Safety

- Playwright's synchronous API (`BrowserController`, `sync_playwright`) is bound to the thread that created it.
- `web_server.py` MUST run browser operations (`connect`, `list_tabs`, `select_tab`, `open_new_tab`, and `agent.run`) on a **single dedicated browser worker thread** (or single-thread executor / serialized command queue), while FastAPI's asyncio event loop bridges events from the `WebUI` implementation to connected WebSocket clients via `loop.call_soon_threadsafe(...)` and blocks `confirm` / `ask_user` / `manual_pause` on `threading.Event` until resolved by `POST /api/tasks/respond` or WebSocket `prompt_response`.
- When `list_tabs` is called while a task is actively running in the worker thread, either serialize gently or return the cached tab list cleanly without violating Playwright's single-thread affinity.
