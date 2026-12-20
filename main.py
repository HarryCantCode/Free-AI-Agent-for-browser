"""Terminal CLI entry point for the Personal Browser AI Agent."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import uuid
from typing import Literal, Optional
from urllib.parse import urlparse

from agent import BrowserAgent
from brain import GeminiBrain
from browser import BrowserController, CDPAttachError
from config import (
    BASE_DIR,
    ConfigError,
    DEFAULT_GEMINI_MODEL,
    LLMProviderConfig,
    Settings,
    VALID_BROWSERS,
    VALID_SPEED_PROFILES,
    VALID_TRUST_MODES,
    apply_speed_profile,
    find_browser_executable,
    get_llm_providers,
    has_any_llm_provider,
    has_valid_api_key,
    load_settings,
    make_profile_env_var,
    mask_api_key,
    require_llm_provider,
    resolve_profile_providers,
    upsert_env_var,
)
from distiller import PageDistiller
from google_workspace import GoogleWorkspaceClient, GoogleWorkspaceError
from memory import MemoryStore
from safety import SafetyGuard
from scraper import DataScraper, VALID_EXPORT_FORMATS, VALID_SCRAPE_MODES, export_records
from ui import TerminalUI, render_box, render_divider, render_table


def _configure_console_utf8() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Personal Browser AI Agent (Playwright + Gemini Flash + SQLite)"
    )
    parser.add_argument(
        "prompt",
        nargs="*",
        help="Optional prompt to execute immediately and exit (omit to enter interactive prompt mode).",
    )
    parser.add_argument(
        "--browser",
        choices=VALID_BROWSERS,
        default=None,
        help="Chromium browser to use (edge, chrome, chromium). Overrides DEFAULT_BROWSER.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="CDP remote debugging port for local Attach Mode (default: 9222).",
    )
    parser.add_argument(
        "--cdp-url",
        type=str,
        default=None,
        help="Remote Browser Control CDP endpoint URL (http/https/ws/wss, e.g. http://192.168.1.50:9222).",
    )
    parser.add_argument(
        "--trust",
        choices=VALID_TRUST_MODES,
        default=None,
        help="Safety trust mode: strict, balanced, readonly, or turbo.",
    )
    parser.add_argument(
        "--speed",
        choices=VALID_SPEED_PROFILES,
        default=None,
        help="Execution speed profile: fast (default), normal, or careful.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Gemini model name override (default: gemini-3.5-flash-lite).",
    )
    parser.add_argument(
        "--no-alternatives",
        action="store_true",
        help="Disable automatic blocker recovery / alternative strategies when stuck.",
    )
    parser.add_argument(
        "--no-reason",
        action="store_true",
        help="Start with memory-backed reasoning mode OFF (fast/low-token; toggle anytime with /reason).",
    )
    parser.add_argument(
        "--pick-tab",
        action="store_true",
        help="Show a numbered tab menu on startup instead of auto-selecting the active tab.",
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const=-1,
        type=int,
        default=None,
        metavar="TASK_ID",
        help="Resume the latest unfinished task, or pass a specific TASK_ID.",
    )
    parser.add_argument(
        "--distill-only",
        action="store_true",
        help="Milestone 1 mode: connect to browser, pick a tab, and print the distilled snapshot (no API key needed).",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Check Python, Playwright, browser detection, SQLite path, and GEMINI_API_KEY status.",
    )
    parser.add_argument(
        "--tasks",
        action="store_true",
        help="List recent tasks stored in SQLite memory.",
    )
    parser.add_argument(
        "--set-pref",
        metavar="KEY=VALUE",
        default=None,
        help="Save a personal preference in SQLite (e.g. --set-pref default_tone=professional).",
    )
    parser.add_argument(
        "--list-prefs",
        action="store_true",
        help="List all saved personal preferences.",
    )
    parser.add_argument(
        "--show-data",
        nargs="?",
        const=-1,
        type=int,
        default=None,
        metavar="TASK_ID",
        help="Retrieve and print scraped records from SQLite (latest dataset or specific TASK_ID).",
    )
    parser.add_argument(
        "--recall",
        nargs="?",
        const="",
        type=str,
        default=None,
        metavar="QUERY",
        help="Recall saved memory notes, preferences, tasks, and scraped items from SQLite.",
    )
    parser.add_argument(
        "--set-key",
        action="store_true",
        help="Securely prompt for GEMINI_API_KEY (hidden input) and save it to .env.",
    )
    return parser


def _run_check_config(settings: Settings) -> int:
    exe = find_browser_executable(settings.default_browser)
    if settings.default_browser == "chromium":
        browser_path = "Playwright bundled Chromium"
    else:
        browser_path = str(exe) if exe else "NOT FOUND in standard Windows locations"

    try:
        import playwright  # noqa: F401
        pw_status = "✓ installed"
    except ImportError:
        pw_status = "✗ MISSING"

    env_exists = (BASE_DIR / ".env").exists()
    key_ok = has_valid_api_key(settings)
    any_llm_ok = has_any_llm_provider(settings)
    providers = get_llm_providers(settings)
    provider_summary = ", ".join(p.name or p.model for p in providers) if providers else "none"
    key_status = "✓ SET (value hidden)" if key_ok else "✗ NOT SET"

    endpoint_display = settings.cdp_url or f"http://127.0.0.1:{settings.cdp_port}"
    rows = [
        f"Python        : {sys.version.split()[0]}",
        f"Project dir   : {BASE_DIR}",
        f"Browser       : {settings.default_browser}",
        f"Browser path  : {browser_path}",
        f"Playwright    : {pw_status}",
        f"CDP endpoint  : {endpoint_display}",
        f"Capabilities  : Direct JS, CDP Accessibility Tree, Remote CDP",
        f"Trust mode    : {settings.trust_mode}",
        f"Speed profile : {settings.speed_profile} (interval={settings.min_request_interval_sec}s)",
        f"Deep DOM read : {'✓ enabled' if settings.deep_dom_read else 'disabled'} (max {settings.max_snapshot_chars} chars)",
        f"Alternatives  : {'✓ enabled' if settings.enable_alternative_strategies else 'disabled'} (blocker recovery)",
        f"Reasoning mode: {'✓ ON (memory-backed)' if settings.reasoning_mode else 'OFF (fast/low-token)'} (toggle with /reason)",
        f"Gemini model  : {settings.gemini_model}",
        f"SQLite DB     : {settings.db_path}",
        f".env file     : {'✓ present' if env_exists else '✗ not created yet'}",
        f"GEMINI_API_KEY: {key_status}",
        f"LLM failover  : {len(providers)} provider(s) [{provider_summary}]",
    ]
    print()
    print(render_box("⚙ Configuration Check", rows, accent="cyan"))
    if not any_llm_ok:
        print(
            render_box(
                "Next Step — Add Your Own API Key",
                [
                    "1. Get a free key at https://aistudio.google.com/apikey",
                    "2. Copy .env.example to .env:  Copy-Item .env.example .env",
                    "3. Open .env and set GEMINI_API_KEY=<your_key> (or GROQ_API_KEY / OPENROUTER_API_KEY / OPENAI_API_KEY)",
                    "   (Or set $env:GEMINI_API_KEY in PowerShell)",
                ],
                accent="yellow",
            )
        )
    return 0


def _connect_browser(
    browser: BrowserController,
    settings: Settings,
    ui: Optional[TerminalUI] = None,
) -> None:
    """Attach via local/remote CDP if available, otherwise launch a persistent browser automatically."""
    remote_endpoint = settings.cdp_url.strip() or None
    if browser.attach_cdp(settings.cdp_port, endpoint_url=remote_endpoint):
        attached_to = browser.cdp_endpoint or remote_endpoint or f"http://127.0.0.1:{settings.cdp_port}"
        msg = f"Attached via CDP to {attached_to}"
        if ui is not None:
            ui.show_connection(msg)
        else:
            print(msg)
        return
    if remote_endpoint:
        raise CDPAttachError(
            f"Could not reach remote CDP browser endpoint: {remote_endpoint}\n"
            "Verify the remote browser is running with --remote-debugging-port and reachable."
        )
    browser.launch_persistent(settings.default_browser)
    msg = f"Launched {settings.default_browser} with saved profile"
    if ui is not None:
        ui.show_connection(msg)
    else:
        print(msg)


def _auto_select_tab(
    browser: BrowserController,
    ui: Optional[TerminalUI] = None,
) -> None:
    """Automatically attach to the most relevant open tab, or open a new tab if none exist."""
    tabs = browser.list_tabs()
    if not tabs:
        page = browser.open_new_tab()
        if ui is not None:
            ui.show_active_tab(None, "(new tab)", page.url)
        else:
            print(f"Active tab: (new tab) — {page.url}")
        return

    http_tabs = [
        tab
        for tab in tabs
        if str(tab.get("url", "")).startswith(("http://", "https://"))
    ]
    chosen = http_tabs[-1] if http_tabs else tabs[-1]
    browser.select_tab(int(chosen["index"]))
    if ui is not None:
        ui.show_active_tab(int(chosen["index"]), str(chosen["title"]), str(chosen["url"]))
    else:
        print(f"Active tab: [{chosen['index']}] {chosen['title']} — {chosen['url']}")


def _run_llm_add_wizard(
    memory: MemoryStore,
    brain: GeminiBrain,
    settings: Settings,
    ui: TerminalUI,
) -> None:
    """Interactive /llm add wizard with presets, hidden key input, and 2-step smoke test."""
    presets = {
        "1": ("gemini", "", DEFAULT_GEMINI_MODEL, "Google Gemini"),
        "2": ("groq", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile", "Groq"),
        "3": ("openrouter", "https://openrouter.ai/api/v1", "google/gemini-2.5-flash", "OpenRouter"),
        "4": ("ollama", "http://localhost:11434/v1", "qwen2.5:14b", "Local Ollama"),
        "5": ("custom", "", "gpt-4o-mini", "Custom OpenAI-Compatible"),
    }
    print()
    print(
        render_box(
            "⚙ Add LLM Profile",
            [
                "  [1] Google Gemini",
                "  [2] Groq (https://api.groq.com/openai/v1)",
                "  [3] OpenRouter (https://openrouter.ai/api/v1)",
                "  [4] Local Ollama (http://localhost:11434/v1 — no key required)",
                "  [5] Custom OpenAI-Compatible",
                "  [0] Cancel",
            ],
            accent="cyan",
            style=ui.style,
        )
    )
    choice = input("  Select provider [1-5]: ").strip()
    if choice not in presets:
        ui.info("Cancelled adding LLM profile.")
        return

    prov_type, base_url, default_model, label = presets[choice]
    if prov_type == "custom":
        base_url = input("  Base URL (e.g. https://api.deepseek.com/v1): ").strip()
        parsed = urlparse(base_url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            ui.warn("Invalid base URL. Must start with http:// or https://.")
            return
    elif prov_type == "ollama":
        entered_url = input(f"  Ollama URL [{base_url}]: ").strip()
        if entered_url:
            base_url = entered_url

    default_name = f"{prov_type}-1"
    profile_name = input(f"  Profile name [{default_name}]: ").strip() or default_name
    model = input(f"  Model name [{default_model}]: ").strip() or default_model

    env_var = ""
    api_key = ""
    if prov_type != "ollama":
        env_var = "GEMINI_API_KEY" if (prov_type == "gemini" and profile_name == "gemini-main") else make_profile_env_var(profile_name)
        while True:
            api_key = getpass.getpass(f"  API key for {label} (hidden, stored in .env as {env_var}): ").strip()
            if api_key:
                break
            retry = input("  Key cannot be empty. Try again? [y/n]: ").strip().lower()
            if retry not in {"y", "yes"}:
                return
    else:
        api_key = "ollama"

    while True:
        candidate = LLMProviderConfig(
            provider="gemini" if prov_type == "gemini" else "openai_compatible",
            model=model,
            api_key=api_key,
            base_url=base_url,
            name=profile_name,
            supports_json_mode=True,
        )
        ui.status(f"Running 2-step smoke test for {profile_name} ({model})...")
        result = brain.smoke_test_profile(candidate)
        if result["ok"]:
            if env_var:
                upsert_env_var(BASE_DIR / ".env", env_var, api_key)
                os.environ[env_var] = api_key
            memory.upsert_llm_profile(
                name=profile_name,
                provider=prov_type,
                model=model,
                base_url=base_url,
                env_var=env_var,
                supports_json_mode=bool(result["supports_json_mode"]),
                verified=True,
                is_active=True,
            )
            provs = resolve_profile_providers(settings, memory.list_llm_profiles())
            if provs:
                brain.set_providers(list(provs))
            key_disp = mask_api_key(api_key) if env_var else "(none)"
            ui.show_connection(f"{result['message']} Saved as '{profile_name}' (key={key_disp}, active).")
            return

        err_kind = result.get("error_kind", "")
        ui.warn(f"Smoke test failed: {result.get('message', 'Unknown error')}")
        if err_kind == "auth" and prov_type != "ollama":
            retry = input("  Re-enter API key? [y/n]: ").strip().lower()
            if retry in {"y", "yes"}:
                api_key = getpass.getpass("  API key (hidden): ").strip()
                continue
            return
        if err_kind == "not_found" and result.get("suggested_models"):
            ui.info("Suggested models: " + ", ".join(result["suggested_models"]))
        print("  [1] Try another model  │  [2] Save as unverified  │  [3] Cancel")
        next_step = input("  Choice [1-3]: ").strip()
        if next_step == "1":
            model = input(f"  New model name [{model}]: ").strip() or model
            continue
        if next_step == "2":
            if env_var:
                upsert_env_var(BASE_DIR / ".env", env_var, api_key)
                os.environ[env_var] = api_key
            memory.upsert_llm_profile(
                name=profile_name,
                provider=prov_type,
                model=model,
                base_url=base_url,
                env_var=env_var,
                supports_json_mode=bool(result.get("supports_json_mode", True)),
                verified=False,
                is_active=False,
            )
            ui.show_connection(f"Saved '{profile_name}' as unverified.")
            return
        ui.info("Cancelled adding LLM profile.")
        return


def _handle_llm_command(
    user_prompt: str,
    memory: MemoryStore,
    brain: GeminiBrain,
    settings: Settings,
    ui: TerminalUI,
) -> None:
    parts = user_prompt.split()
    sub = parts[1].lower() if len(parts) >= 2 else "list"
    if sub == "add":
        _run_llm_add_wizard(memory, brain, settings, ui)
        return
    if sub == "list":
        profiles = memory.list_llm_profiles()
        if not profiles:
            ui.warn("No LLM profiles stored yet. Run /llm add to add one.")
            return
        rows = []
        for p in profiles:
            ev = str(p.get("env_var") or "")
            raw_k = os.environ.get(ev, "") if ev else ""
            if ev == "GEMINI_API_KEY" and not raw_k:
                raw_k = settings.gemini_api_key
            key_disp = "(local)" if str(p.get("provider")) == "ollama" else mask_api_key(raw_k)
            status_bits = []
            if p.get("is_active"):
                status_bits.append("★ active")
            status_bits.append("verified" if p.get("verified") else "unverified")
            rows.append([
                str(p["name"]),
                str(p["provider"]),
                str(p["model"]),
                key_disp,
                "on" if p.get("supports_json_mode") else "fallback",
                ", ".join(status_bits),
            ])
        print()
        print(render_divider("⚙ LLM Profiles", width=ui.width, style=ui.style))
        print(render_table(["Name", "Provider", "Model", "Key", "JSON", "Status"], rows, style=ui.style))
        return
    if sub == "use" and len(parts) >= 3:
        target = parts[2].strip()
        if not memory.set_active_llm_profile(target):
            ui.warn(f"LLM profile {target!r} not found. Run /llm list.")
            return
        provs = resolve_profile_providers(settings, memory.list_llm_profiles())
        if provs:
            brain.set_providers(list(provs))
            ui.show_connection(f"Active LLM profile set to '{target}' ({brain.active_provider_name}).")
        else:
            ui.warn(f"Profile '{target}' selected, but its API key env var is not set.")
        return
    if sub == "remove" and len(parts) >= 3:
        target = parts[2].strip()
        if memory.delete_llm_profile(target):
            provs = resolve_profile_providers(settings, memory.list_llm_profiles())
            if provs:
                brain.set_providers(list(provs))
            ui.show_connection(f"Removed LLM profile '{target}'.")
        else:
            ui.warn(f"LLM profile {target!r} not found.")
        return
    ui.warn("Usage: /llm <add|list|use <name>|remove <name>>")


def _show_llm_stats(memory: MemoryStore, ui: TerminalUI) -> None:
    stats = memory.get_llm_usage_stats()
    if not stats:
        ui.info("No LLM usage recorded yet in this database.")
        return
    rows = [
        [
            str(s["profile_name"]),
            str(s["calls"]),
            str(s["ok_calls"]),
            str(s["rate_limited_calls"]),
            str(s["error_calls"]),
            str(s["total_prompt_tokens"]),
            str(s["total_output_tokens"]),
            f"{s['avg_latency_ms']}ms",
        ]
        for s in stats
    ]
    print()
    print(render_divider("▤ Per-LLM Usage Stats", width=ui.width, style=ui.style))
    print(
        render_table(
            ["Profile", "Calls", "OK", "429", "Err", "Prompt Tok", "Out Tok", "Avg Lat"],
            rows,
            style=ui.style,
        )
    )


def _handle_workflow_command(
    user_prompt: str,
    memory: MemoryStore,
    ui: TerminalUI,
) -> None:
    parts = user_prompt.split(maxsplit=3)
    sub = parts[1].lower() if len(parts) >= 2 else "list"
    if sub == "list":
        wfs = memory.list_workflows()
        if not wfs:
            ui.info("No saved workflows yet. Save one with: /workflow save <name>")
            return
        rows = [
            [
                str(w["name"]),
                str(w["goal"]),
                str(w["start_url"] or "-"),
                str(w["trust_mode"] or "(default)"),
            ]
            for w in wfs
        ]
        print()
        print(render_divider("⚡ Saved Workflows", width=ui.width, style=ui.style))
        print(render_table(["Name", "Goal", "Start URL", "Trust"], rows, style=ui.style))
        return
    if sub == "save" and len(parts) >= 3:
        wf_name = parts[2].strip().lower()
        goal = parts[3].strip() if len(parts) == 4 else input("  Workflow goal: ").strip()
        if not goal:
            ui.warn("Workflow goal cannot be empty.")
            return
        start_url = input("  Start URL (optional, press Enter to skip): ").strip()
        trust_mode = input("  Trust mode override [strict/balanced/readonly/turbo] (optional): ").strip().lower()
        if trust_mode and trust_mode not in VALID_TRUST_MODES:
            ui.warn(f"Invalid trust mode {trust_mode!r}. Ignoring override.")
            trust_mode = ""
        memory.save_workflow(name=wf_name, goal=goal, start_url=start_url, trust_mode=trust_mode)
        ui.show_connection(f"Saved workflow '{wf_name}'. Run anytime with: /run {wf_name}")
        return
    if sub == "delete" and len(parts) >= 3:
        wf_name = parts[2].strip().lower()
        if memory.delete_workflow(wf_name):
            ui.show_connection(f"Deleted workflow '{wf_name}'.")
        else:
            ui.warn(f"Workflow {wf_name!r} not found.")
        return
    ui.warn("Usage: /workflow <save <name> [goal] | list | delete <name>>")


def _resolve_resumable_task(
    memory: MemoryStore,
    session_task_id: Optional[int],
    explicit_id: Optional[int] = None,
) -> Optional[dict[str, object]]:
    """Locate the target unfinished task for 'continue' / '/resume'."""
    unfinished_statuses = {"running", "paused", "cancelled", "failed"}
    if explicit_id is not None:
        return memory.get_task(explicit_id)
    if session_task_id is not None:
        current = memory.get_task(session_task_id)
        if current is not None and str(current.get("status", "")) in unfinished_statuses:
            return current
    return memory.get_latest_resumable_task()


def _handle_continue_or_new_task(
    user_prompt: str,
    memory: MemoryStore,
    ui: object,
    session_task_id: Optional[int],
) -> tuple[str, Optional[int], str]:
    """Resolve 'continue' / '/resume' vs starting a brand-new task when an unfinished task exists."""
    cleaned = user_prompt.strip()
    lowered = cleaned.lower()
    unfinished_statuses = {"running", "paused", "cancelled", "failed"}

    if lowered == "continue" or lowered == "/resume" or lowered.startswith("/resume "):
        explicit_id: Optional[int] = None
        if lowered.startswith("/resume "):
            raw_id = cleaned.split(maxsplit=1)[1].strip()
            if not raw_id.isdigit():
                ui.warn("Usage: /resume [task_id]  (or simply type 'continue')")  # type: ignore[attr-defined]
                return "noop", None, ""
            explicit_id = int(raw_id)

        target = _resolve_resumable_task(memory, session_task_id, explicit_id=explicit_id)
        if target is None:
            if explicit_id is not None:
                ui.warn(f"Task #{explicit_id} was not found in SQLite memory.")  # type: ignore[attr-defined]
            else:
                ui.warn("No unfinished task found to continue. Type a new prompt to start a task.")  # type: ignore[attr-defined]
            return "noop", None, ""
        return "resume", int(target["id"]), ""

    if session_task_id is not None:
        unfinished = memory.get_task(session_task_id)
        if unfinished is not None and str(unfinished.get("status", "")) in unfinished_statuses:
            tid = int(unfinished["id"])
            kind, answer = ui.ask_user(  # type: ignore[attr-defined]
                f"You have an unfinished task (#{tid}: {unfinished['goal']}). What would you like to do?",
                [
                    f"Start new task (mark #{tid} abandoned)",
                    f"Resume unfinished task #{tid}",
                ],
            )
            if kind == "cancel":
                return "noop", None, ""
            if answer.startswith("Resume unfinished task"):
                return "resume", tid, ""
            memory.abandon_task(tid, reason="Superseded by new user task")

    return "new", None, cleaned


def _handle_reason_command(user_prompt: str, settings: Settings, ui: object) -> None:
    """Handle /reason [on|off] to toggle memory-backed reasoning mode."""
    parts = user_prompt.split(maxsplit=1)
    if len(parts) == 1 or not parts[1].strip():
        settings.reasoning_mode = not settings.reasoning_mode
    else:
        arg = parts[1].strip().lower()
        if arg in {"on", "true"}:
            settings.reasoning_mode = True
        elif arg in {"off", "false"}:
            settings.reasoning_mode = False
        else:
            ui.warn("Usage: /reason [on|off]")  # type: ignore[attr-defined]
            return
    if settings.reasoning_mode:
        ui.show_connection(  # type: ignore[attr-defined]
            "Memory-backed reasoning mode: ON (recalls past lessons & displays reasoning)"
        )
    else:
        ui.show_connection(  # type: ignore[attr-defined]
            "Memory-backed reasoning mode: OFF (fast/low-token mode)"
        )


def _pick_tab_interactive(
    browser: BrowserController,
    ui: Optional[TerminalUI] = None,
) -> bool:
    """Display an interactive tab picker (used for --pick-tab or /tabs)."""
    tabs = browser.list_tabs()
    lines = []
    for tab in tabs:
        marker = " ★" if tab.get("active") else ""
        lines.append(f"[{tab['index']}] {tab['title']}{marker} — {tab['url']}")
    new_tab_choice = len(tabs) + 1
    lines.append(f"[{new_tab_choice}] Open a new tab")
    lines.append("[0] Cancel")

    print()
    print(render_box("▤ Open Browser Tabs", lines, accent="cyan"))

    while True:
        raw = input("  Pick a tab ❯ ").strip()
        if raw in {"0", "cancel", "Cancel"}:
            return False
        if raw.isdigit():
            idx = int(raw)
            if 1 <= idx <= len(tabs):
                browser.select_tab(idx)
                chosen = tabs[idx - 1]
                if ui is not None:
                    ui.show_active_tab(idx, str(chosen["title"]), str(chosen["url"]))
                return True
            if idx == new_tab_choice:
                url = input("  Enter URL (or leave blank) ❯ ").strip() or None
                page = browser.open_new_tab(url)
                if ui is not None:
                    ui.show_active_tab(None, "(new tab)", page.url)
                return True
        print("  ⚠ Please enter a valid tab number.")


def main(argv: Optional[list[str]] = None) -> int:
    _configure_console_utf8()
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    if args.browser:
        settings.default_browser = args.browser
    if args.port is not None:
        settings.cdp_port = args.port
    if args.cdp_url is not None:
        cleaned_cdp_url = args.cdp_url.strip()
        parsed_cdp = urlparse(cleaned_cdp_url)
        if parsed_cdp.scheme.lower() not in {"http", "https", "ws", "wss"} or not parsed_cdp.netloc:
            print(
                f"Configuration error: --cdp-url must be http/https/ws/wss, got {cleaned_cdp_url!r}.",
                file=sys.stderr,
            )
            return 1
        settings.cdp_url = cleaned_cdp_url
    if args.trust:
        settings.trust_mode = args.trust
    if args.speed:
        apply_speed_profile(settings, args.speed)
    if args.model:
        settings.gemini_model = args.model
    if args.no_alternatives:
        settings.enable_alternative_strategies = False
    if args.no_reason:
        settings.reasoning_mode = False

    if args.set_key:
        entered = getpass.getpass("Enter your GEMINI_API_KEY (hidden): ").strip()
        if not entered:
            print("Cancelled: API key cannot be empty.", file=sys.stderr)
            return 1
        upsert_env_var(BASE_DIR / ".env", "GEMINI_API_KEY", entered)
        print(f"Saved GEMINI_API_KEY ({mask_api_key(entered)}) to {BASE_DIR / '.env'}")
        return 0

    if args.check_config:
        return _run_check_config(settings)

    with MemoryStore(settings.db_path) as memory:
        memory.ensure_default_gemini_profile(
            settings.gemini_model,
            has_key=has_valid_api_key(settings),
        )
        if args.set_pref:
            if "=" not in args.set_pref:
                print("--set-pref must use KEY=VALUE format.", file=sys.stderr)
                return 1
            key, value = args.set_pref.split("=", 1)
            memory.set_preference(key, value)
            print(f"Saved preference: {key.strip()} = {value}")
            return 0

        if args.list_prefs:
            prefs = memory.get_all_preferences()
            if not prefs:
                print("No saved preferences yet.")
            else:
                for k, v in prefs.items():
                    print(f"  {k} = {v}")
            return 0

        if args.tasks:
            tasks = memory.list_tasks(limit=15)
            if not tasks:
                print("No tasks recorded yet.")
            else:
                for t in tasks:
                    print(
                        f"  #{t['id']} [{t['status']}] steps={t['step_count']} "
                        f"({t['browser']}/{t['trust_mode']}) — {t['goal']}"
                    )
            return 0

        if args.show_data is not None:
            cli_ui = TerminalUI()
            target_tid = None if args.show_data == -1 else args.show_data
            found_tid, items = memory.get_latest_scraped_items(limit=50, task_id=target_tid)
            if not items:
                cli_ui.warn("No scraped data stored in SQLite yet.")
                return 0
            cli_ui.show_records(f"Scraped Data (Task #{found_tid} — {len(items)} items)", items, limit=50)
            return 0

        if args.recall is not None:
            cli_ui = TerminalUI()
            recalled = memory.search_memory(query=args.recall, limit=25)
            cli_ui.show_memory_recall(recalled)
            return 0

        # Validate LLM provider/key upfront before opening browser when running full agent mode
        if not args.distill_only:
            resolved_initial = resolve_profile_providers(settings, memory.list_llm_profiles())
            if not resolved_initial:
                if sys.stdin.isatty():
                    print("\nNo LLM API key is configured yet.")
                    entered_first = getpass.getpass(
                        "Enter GEMINI_API_KEY now (hidden, or press Enter to cancel): "
                    ).strip()
                    if entered_first:
                        upsert_env_var(BASE_DIR / ".env", "GEMINI_API_KEY", entered_first)
                        os.environ["GEMINI_API_KEY"] = entered_first
                        settings = load_settings()
                        memory.ensure_default_gemini_profile(settings.gemini_model, has_key=True)
                        print(f"Saved GEMINI_API_KEY ({mask_api_key(entered_first)}) to .env")
                        resolved_initial = resolve_profile_providers(settings, memory.list_llm_profiles())
                if not resolved_initial:
                    try:
                        require_llm_provider(settings)
                    except ConfigError as exc:
                        print(f"\n{exc}", file=sys.stderr)
                        return 1

        resume_id: Optional[int] = None
        if args.resume is not None:
            if args.resume == -1:
                latest = memory.get_latest_resumable_task()
                if latest is None:
                    print("No resumable tasks found in SQLite memory.")
                    return 1
                resume_id = int(latest["id"])
            else:
                if memory.get_task(args.resume) is None:
                    print(f"Task #{args.resume} not found in SQLite memory.")
                    return 1
                resume_id = args.resume

        browser = BrowserController(settings)
        distiller = PageDistiller()
        ui = TerminalUI()

        try:
            configured_providers = get_llm_providers(settings)
            banner_model = settings.gemini_model
            if configured_providers:
                primary_name = configured_providers[0].name or configured_providers[0].model
                banner_model = (
                    f"{primary_name} (+{len(configured_providers) - 1} backup)"
                    if len(configured_providers) > 1
                    else primary_name
                )
            ui.show_banner(
                model=banner_model,
                trust_mode=settings.trust_mode,
                speed_profile=settings.speed_profile,
                browser_name=settings.default_browser,
            )
            try:
                _connect_browser(browser, settings, ui=ui)
            except (CDPAttachError, RuntimeError) as exc:
                ui.error(str(exc))
                return 1

            if args.pick_tab:
                if not _pick_tab_interactive(browser, ui=ui):
                    return 0
            else:
                _auto_select_tab(browser, ui=ui)

            if args.distill_only:
                snapshot = distiller.distill(
                    browser.get_active_page(),
                    max_chars=settings.max_snapshot_chars,
                )
                print()
                print(render_divider("Distilled Page Snapshot"))
                print(snapshot.formatted_text)
                print(
                    render_divider(
                        f"{len(snapshot.formatted_text)} chars │ {len(snapshot.elements)} elements │ hash {snapshot.page_hash}"
                    )
                )
                return 0

            brain = GeminiBrain(settings, usage_callback=memory.record_llm_usage)
            resolved_provs = resolve_profile_providers(settings, memory.list_llm_profiles())
            if resolved_provs:
                brain.set_providers(list(resolved_provs))
            safety = SafetyGuard()
            google_workspace = GoogleWorkspaceClient(exports_dir=settings.exports_dir)
            agent = BrowserAgent(
                settings=settings,
                browser=browser,
                distiller=distiller,
                brain=brain,
                safety=safety,
                memory=memory,
                ui=ui,
                google_workspace=google_workspace,
            )

            if resume_id is not None:
                agent.run("", resume_task_id=resume_id)
                return 0

            cli_prompt = " ".join(args.prompt).strip()
            if cli_prompt:
                agent.run(cli_prompt)
                return 0

            ui.show_commands_hint()
            session_task_id: Optional[int] = None
            conversation_id = uuid.uuid4().hex[:12]
            memory.ensure_conversation(conversation_id)
            while True:
                try:
                    user_prompt = ui.prompt_user()
                except (KeyboardInterrupt, EOFError):
                    ui.info("Exiting cleanly. Browser left untouched.")
                    break

                if not user_prompt:
                    continue
                lowered = user_prompt.lower()
                if lowered in {"/quit", "/exit", "quit", "exit"}:
                    ui.info("Exiting cleanly. Browser left untouched.")
                    break
                if lowered in {"/help", "help", "/?"}:
                    ui.show_help()
                    continue
                if lowered in {"/new", "/reset"}:
                    conversation_id = uuid.uuid4().hex[:12]
                    memory.ensure_conversation(conversation_id)
                    session_task_id = None
                    ui.show_connection("Started a new conversation session (fresh context).")
                    continue
                if lowered == "/tabs":
                    _pick_tab_interactive(browser, ui=ui)
                    continue
                if lowered == "/read":
                    dom_text = distiller.read_page(browser.get_active_page(), focus="all")
                    print()
                    print(render_divider("Distilled Page DOM"))
                    print(dom_text)
                    print(render_divider())
                    continue
                if lowered == "/a11y":
                    ax_text = distiller.read_page(browser.get_active_page(), focus="a11y")
                    print()
                    print(render_divider("CDP Accessibility Tree"))
                    print(ax_text)
                    print(render_divider())
                    continue
                if lowered.startswith("/js"):
                    parts = user_prompt.split(maxsplit=1)
                    if len(parts) < 2 or not parts[1].strip():
                        ui.warn("Usage: /js <javascript_expression_or_block>")
                        continue
                    ok_js, js_out = browser.execute_js(parts[1].strip())
                    if ok_js:
                        print()
                        print(render_divider("Direct JS Result"))
                        print(js_out)
                        print(render_divider())
                    else:
                        ui.warn(js_out)
                    continue
                if lowered.startswith("/cdp"):
                    parts = user_prompt.split(maxsplit=2)
                    if len(parts) < 2 or not parts[1].strip():
                        ui.warn("Usage: /cdp <Domain.method> [json_params]")
                        continue
                    cdp_method = parts[1].strip()
                    cdp_params = None
                    if len(parts) == 3 and parts[2].strip():
                        try:
                            cdp_params = json.loads(parts[2].strip())
                        except json.JSONDecodeError as exc:
                            ui.warn(f"Invalid JSON params for /cdp: {exc}")
                            continue
                    try:
                        cdp_res = browser.send_cdp(cdp_method, cdp_params)
                        print()
                        print(render_divider(f"CDP {cdp_method}"))
                        print(json.dumps(cdp_res, indent=2, ensure_ascii=False, default=str)[:4000])
                        print(render_divider())
                    except Exception as exc:
                        ui.warn(f"CDP call failed: {exc}")
                    continue
                if lowered.startswith("/scrape"):
                    parts = user_prompt.split()
                    mode = parts[1].lower() if len(parts) >= 2 else "auto"
                    fmt = parts[2].lower() if len(parts) >= 3 else "csv"
                    fname = parts[3] if len(parts) >= 4 else "scraped_data"
                    if mode not in VALID_SCRAPE_MODES or mode == "selector":
                        ui.warn("Usage: /scrape [auto|tables|cards|links] [csv|json|md] [filename]")
                        continue
                    if fmt not in VALID_EXPORT_FORMATS:
                        ui.warn(f"Invalid format {fmt!r}. Use: {', '.join(VALID_EXPORT_FORMATS)}")
                        continue
                    scraper = DataScraper()
                    res = scraper.scrape_page(browser.get_active_page(), mode=mode)  # type: ignore[arg-type]
                    if res["error"]:
                        ui.warn(res["error"])
                        continue
                    items = res["items"]
                    if not items:
                        ui.warn(f"No items detected on this page (mode={mode}).")
                        continue
                    out_path = export_records(
                        items,
                        exports_dir=settings.exports_dir,
                        filename=fname,
                        fmt=fmt,  # type: ignore[arg-type]
                    )
                    ui.show_connection(
                        f"Scraped {len(items)} items (mode={res['mode']}) -> {out_path}"
                    )
                    ui.show_records(f"Scraped Results ({len(items)} items)", items, limit=20)
                    continue
                if lowered.startswith("/data"):
                    parts = user_prompt.split()
                    req_tid: Optional[int] = None
                    req_limit = 30
                    if len(parts) >= 2 and parts[1].isdigit():
                        req_tid = int(parts[1])
                    if len(parts) >= 3 and parts[2].isdigit():
                        req_limit = max(1, min(int(parts[2]), 200))
                    found_tid, stored = memory.get_latest_scraped_items(
                        limit=req_limit, task_id=req_tid
                    )
                    if not stored:
                        datasets = memory.list_scraped_datasets(limit=5)
                        if datasets:
                            ui.warn("No items found for that task ID. Available datasets:")
                            for ds in datasets:
                                ui.info(f"Task #{ds['task_id']}: {ds['item_count']} items — {ds['goal']}")
                        else:
                            ui.warn("No scraped data stored in SQLite yet.")
                    else:
                        ui.show_records(
                            f"Stored Scraped Data (Task #{found_tid} — {len(stored)} items)",
                            stored,
                            limit=req_limit,
                        )
                    continue
                if lowered.startswith("/memory") or lowered.startswith("/recall"):
                    parts = user_prompt.split(maxsplit=1)
                    q = parts[1].strip() if len(parts) == 2 else ""
                    recalled = memory.search_memory(query=q, limit=25)
                    ui.show_memory_recall(recalled)
                    continue
                if lowered == "/reload":
                    try:
                        reloaded = load_settings()
                        if args.browser:
                            reloaded.default_browser = args.browser
                        if args.port is not None:
                            reloaded.cdp_port = args.port
                        if args.cdp_url is not None:
                            reloaded.cdp_url = args.cdp_url.strip()
                        if args.trust:
                            reloaded.trust_mode = args.trust
                        if args.speed:
                            apply_speed_profile(reloaded, args.speed)
                        if args.model:
                            reloaded.gemini_model = args.model
                        if args.no_alternatives:
                            reloaded.enable_alternative_strategies = False
                        if args.no_reason:
                            reloaded.reasoning_mode = False
                        new_brain = GeminiBrain(reloaded, usage_callback=memory.record_llm_usage)
                        reloaded_provs = resolve_profile_providers(reloaded, memory.list_llm_profiles())
                        if reloaded_provs:
                            new_brain.set_providers(list(reloaded_provs))
                        settings = reloaded
                        agent.settings = reloaded
                        agent.brain = new_brain
                        ui.show_connection(
                            f"Reloaded .env (provider={new_brain.active_provider_name}, "
                            f"backups={max(0, len(get_llm_providers(settings)) - 1)}, "
                            f"trust={settings.trust_mode}, speed={settings.speed_profile})"
                        )
                    except ConfigError as exc:
                        ui.warn(f"Reload failed: {exc}")
                    continue
                if lowered.startswith("/speed"):
                    parts = user_prompt.split(maxsplit=1)
                    if len(parts) == 2 and parts[1].strip().lower() in VALID_SPEED_PROFILES:
                        apply_speed_profile(settings, parts[1].strip().lower())  # type: ignore[arg-type]
                        ui.show_connection(
                            f"Speed profile set to '{settings.speed_profile}' "
                            f"(interval={settings.min_request_interval_sec}s, highlight={settings.highlight_ms}ms)"
                        )
                    else:
                        ui.warn(f"Usage: /speed <{'|'.join(VALID_SPEED_PROFILES)}>")
                    continue
                if lowered.startswith("/trust"):
                    parts = user_prompt.split(maxsplit=1)
                    if len(parts) == 2 and parts[1].strip().lower() in VALID_TRUST_MODES:
                        settings.trust_mode = parts[1].strip().lower()  # type: ignore[assignment]
                        extra = (
                            " (auto-proceeds without confirmations; CAPTCHAs still pause)"
                            if settings.trust_mode == "turbo"
                            else ""
                        )
                        ui.show_connection(f"Trust mode set to '{settings.trust_mode}'{extra}")
                    else:
                        ui.warn(f"Usage: /trust <{'|'.join(VALID_TRUST_MODES)}>")
                    continue
                if lowered.startswith("/alternatives"):
                    parts = user_prompt.split(maxsplit=1)
                    if len(parts) == 2 and parts[1].strip().lower() in {"on", "off", "true", "false"}:
                        enabled = parts[1].strip().lower() in {"on", "true"}
                        settings.enable_alternative_strategies = enabled
                        ui.show_connection(
                            f"Alternative strategies / blocker recovery {'enabled' if enabled else 'disabled'}"
                        )
                    else:
                        ui.warn("Usage: /alternatives <on|off>")
                    continue
                if lowered == "/reason" or lowered.startswith("/reason "):
                    _handle_reason_command(user_prompt, settings, ui)
                    continue
                if lowered == "/google" or lowered.startswith("/google "):
                    parts = user_prompt.split(maxsplit=2)
                    sub = parts[1].strip().lower() if len(parts) > 1 else "status"
                    arg_name = parts[2].strip() if len(parts) > 2 else ""
                    try:
                        if sub == "status":
                            st = google_workspace.get_status()
                            active_acct = st.get("active_account") or ""
                            label = (
                                f"CONNECTED [{active_acct}] ({st['email'] or 'account ready'})"
                                if st["connected"]
                                else (
                                    "NOT CONNECTED (run /google connect [name])"
                                    if st["has_credentials_file"]
                                    else "MISSING google_credentials.json (see docs/google-workspace-setup.md)"
                                )
                            )
                            ui.show_connection(f"Google Workspace: {label}")
                        elif sub == "list":
                            accts = google_workspace.list_accounts()
                            if not accts:
                                ui.info("No saved Google accounts yet. Run /google connect [name].")
                            else:
                                for a in accts:
                                    mark = " (active)" if a["active"] else ""
                                    email_part = f" — {a['email']}" if a["email"] else ""
                                    ui.info(f"  - {a['name']}{email_part}{mark}")
                        elif sub == "connect":
                            ui.info("Opening Google OAuth sign-in in your browser...")
                            st = google_workspace.connect_oauth(account_name=arg_name, open_browser=True)
                            ui.show_connection(
                                f"Google Workspace connected [{st.get('active_account', '')}] ({st['email'] or 'Gmail/Docs/Drive ready'})"
                            )
                        elif sub == "use":
                            if not arg_name:
                                ui.warn("Usage: /google use <account_name>")
                            else:
                                st = google_workspace.set_active_account(arg_name)
                                ui.show_connection(
                                    f"Switched Google account to [{st.get('active_account', '')}] ({st['email'] or 'ready'})"
                                )
                        elif sub == "disconnect":
                            st = google_workspace.disconnect(account_name=arg_name or None)
                            if st["connected"]:
                                ui.show_connection(
                                    f"Removed Google account. Active is now [{st.get('active_account', '')}]."
                                )
                            else:
                                ui.show_connection("Google Workspace disconnected (local token removed).")
                        else:
                            ui.warn("Usage: /google [status|list|connect [name]|use <name>|disconnect [name]]")
                    except GoogleWorkspaceError as exc:
                        ui.warn(str(exc))
                    continue
                if lowered == "/llm" or lowered.startswith("/llm "):
                    _handle_llm_command(user_prompt, memory, brain, settings, ui)
                    continue
                if lowered == "/stats":
                    _show_llm_stats(memory, ui)
                    continue
                if lowered == "/workflow" or lowered.startswith("/workflow "):
                    _handle_workflow_command(user_prompt, memory, ui)
                    continue
                if lowered.startswith("/run"):
                    parts = user_prompt.split(maxsplit=1)
                    if len(parts) < 2 or not parts[1].strip():
                        ui.warn("Usage: /run <workflow_name>")
                        continue
                    wf_name = parts[1].strip().lower()
                    wf = memory.get_workflow(wf_name)
                    if wf is None:
                        ui.warn(f"Workflow {wf_name!r} not found. Run /workflow list.")
                        continue
                    prev_trust = settings.trust_mode
                    if wf.get("trust_mode") in VALID_TRUST_MODES:
                        settings.trust_mode = wf["trust_mode"]  # type: ignore[assignment]
                    if wf.get("start_url"):
                        ok_wf_nav, nav_msg = browser.execute_action({"tool": "goto", "url": wf["start_url"]})
                        if not ok_wf_nav:
                            ui.warn(f"Workflow start_url navigation warning: {nav_msg}")
                    try:
                        memory.add_conversation_message(
                            conversation_id, "user", f"/run {wf_name}: {wf['goal']}"
                        )
                        res = agent.run(str(wf["goal"]), conversation_id=conversation_id)
                        if isinstance(res, dict) and res.get("task_id") is not None:
                            tid_val = int(res["task_id"])
                            session_task_id = None if res.get("status") == "done" else tid_val
                            summary_txt = str(res.get("summary") or "").strip() or f"Task #{tid_val} {res.get('status', 'done')}."
                            memory.add_conversation_message(
                                conversation_id, "assistant", summary_txt, task_id=tid_val
                            )
                    finally:
                        settings.trust_mode = prev_trust
                    continue

                action_mode, target_resume_id, effective_prompt = _handle_continue_or_new_task(
                    user_prompt, memory, ui, session_task_id
                )
                if action_mode == "noop":
                    continue

                try:
                    if action_mode == "resume" and target_resume_id is not None:
                        res = agent.run("", resume_task_id=target_resume_id, conversation_id=conversation_id)
                    else:
                        memory.add_conversation_message(conversation_id, "user", effective_prompt)
                        res = agent.run(effective_prompt, conversation_id=conversation_id)
                    if isinstance(res, dict) and res.get("task_id") is not None:
                        tid_val = int(res["task_id"])
                        session_task_id = None if res.get("status") == "done" else tid_val
                        summary_txt = str(res.get("summary") or "").strip()
                        if summary_txt:
                            memory.add_conversation_message(
                                conversation_id, "assistant", summary_txt, task_id=tid_val
                            )
                except Exception as exc:
                    latest_tasks = memory.list_tasks(limit=1)
                    if latest_tasks and latest_tasks[0].get("status") in {"running", "paused", "cancelled", "failed"}:
                        session_task_id = int(latest_tasks[0]["id"])
                    err_text = str(exc)
                    if "401" in err_text or "UNAUTHENTICATED" in err_text or "API key not valid" in err_text:
                        ui.warn(
                            "Tip: Make sure you saved .env with a valid GEMINI_API_KEY, "
                            "then type /reload (or restart main.py)."
                        )
                    ui.warn(
                        f"Continuing prompt session after error ({type(exc).__name__}). "
                        "Type 'continue' to resume from the last checkpoint."
                    )

            return 0
        except KeyboardInterrupt:
            ui.info("Interrupted cleanly. Browser left untouched.")
            return 0
        finally:
            browser.close()


if __name__ == "__main__":
    raise SystemExit(main())
