"""Terminal CLI entry point for the Personal Browser AI Agent."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Literal, Optional
from urllib.parse import urlparse

from agent import BrowserAgent
from brain import GeminiBrain
from browser import BrowserController, CDPAttachError
from config import (
    BASE_DIR,
    ConfigError,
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
    require_llm_provider,
)
from distiller import PageDistiller
from memory import MemoryStore
from safety import SafetyGuard
from scraper import DataScraper, VALID_EXPORT_FORMATS, VALID_SCRAPE_MODES, export_records
from ui import TerminalUI, render_box, render_divider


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

    if args.check_config:
        return _run_check_config(settings)

    with MemoryStore(settings.db_path) as memory:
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

            brain = GeminiBrain(settings)
            safety = SafetyGuard()
            agent = BrowserAgent(
                settings=settings,
                browser=browser,
                distiller=distiller,
                brain=brain,
                safety=safety,
                memory=memory,
                ui=ui,
            )

            if resume_id is not None:
                agent.run("", resume_task_id=resume_id)
                return 0

            cli_prompt = " ".join(args.prompt).strip()
            if cli_prompt:
                agent.run(cli_prompt)
                return 0

            ui.show_commands_hint()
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
                        new_brain = GeminiBrain(reloaded)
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

                try:
                    agent.run(user_prompt)
                except Exception as exc:
                    err_text = str(exc)
                    if "401" in err_text or "UNAUTHENTICATED" in err_text or "API key not valid" in err_text:
                        ui.warn(
                            "Tip: Make sure you saved .env with a valid GEMINI_API_KEY, "
                            "then type /reload (or restart main.py)."
                        )
                    ui.warn(f"Continuing prompt session after error ({type(exc).__name__}).")

            return 0
        except KeyboardInterrupt:
            ui.info("Interrupted cleanly. Browser left untouched.")
            return 0
        finally:
            browser.close()


if __name__ == "__main__":
    raise SystemExit(main())
