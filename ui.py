"""Clean, box-drawn terminal CLI UI helpers and interactive prompts."""

from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap
from typing import Any, Literal, Optional


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if not hasattr(sys.stdout, "isatty") or not sys.stdout.isatty():
        return False
    if os.name == "nt":
        # Enable VT100 ANSI escape handling on Windows 10/11 terminals
        os.system("")
    return True


class _Style:
    """Minimal ANSI color palette that degrades cleanly when not a TTY."""

    def __init__(self, enabled: Optional[bool] = None) -> None:
        self.enabled = _supports_color() if enabled is None else enabled

    def wrap(self, text: str, code: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self.wrap(text, "1")

    def dim(self, text: str) -> str:
        return self.wrap(text, "2")

    def cyan(self, text: str) -> str:
        return self.wrap(text, "36")

    def green(self, text: str) -> str:
        return self.wrap(text, "32")

    def yellow(self, text: str) -> str:
        return self.wrap(text, "33")

    def red(self, text: str) -> str:
        return self.wrap(text, "31")

    def blue(self, text: str) -> str:
        return self.wrap(text, "34")


def render_box(
    title: str,
    lines: list[str],
    *,
    width: int = 68,
    accent: str = "cyan",
    style: Optional[_Style] = None,
) -> str:
    """Render a rounded Unicode box with wrapped inner lines."""
    st = style or _Style()
    color_fn = getattr(st, accent, st.cyan)

    inner_width = max(36, width - 4)
    title_str = f" {title} " if title else ""
    top_fill = max(1, width - 3 - len(title_str))
    top_border = color_fn(f"╭─{title_str}" + "─" * top_fill + "╮")
    bottom_border = color_fn("╰" + "─" * (width - 2) + "╯")
    vbar = color_fn("│")

    body: list[str] = []
    for raw_line in lines:
        if not raw_line:
            body.append(f"{vbar} {' ' * inner_width} {vbar}")
            continue
        sublines = raw_line.splitlines() or [""]
        for sub in sublines:
            if not sub:
                body.append(f"{vbar} {' ' * inner_width} {vbar}")
                continue
            wrapped = textwrap.wrap(
                sub,
                width=inner_width,
                break_long_words=True,
                break_on_hyphens=False,
            ) or [""]
            for chunk in wrapped:
                padded = chunk.ljust(inner_width)
                body.append(f"{vbar} {padded} {vbar}")

    return "\n".join([top_border, *body, bottom_border])


_MD_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")


def _parse_markdown_table_row(line: str) -> list[str]:
    """Split a Markdown pipe-table row into cleaned cell strings (respecting escaped \\|)."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    placeholder = "\x00PIPE\x00"
    safe = stripped.replace("\\|", placeholder)
    return [cell.replace(placeholder, "|").strip() for cell in safe.split("|")]


def _is_md_separator_row(line: str) -> bool:
    """Return True if a line is a Markdown table separator (e.g. | --- | :---: |)."""
    if "|" not in line:
        return False
    cells = _parse_markdown_table_row(line)
    if not cells:
        return False
    non_empty = [c for c in cells if c]
    return bool(non_empty) and all(bool(_MD_SEP_CELL_RE.match(c)) for c in non_empty)


def split_text_and_tables(text: str) -> list[tuple[str, Any]]:
    """Split mixed prose and Markdown pipe tables into ordered ('text', str) / ('table', (headers, rows)) blocks."""
    raw_lines = (text or "").splitlines()
    blocks: list[tuple[str, Any]] = []
    text_buf: list[str] = []
    idx = 0
    total = len(raw_lines)

    def _flush_text() -> None:
        if text_buf:
            joined = "\n".join(text_buf).strip("\n")
            if joined.strip():
                blocks.append(("text", joined))
            text_buf.clear()

    while idx < total:
        line = raw_lines[idx]
        if (
            "|" in line
            and idx + 1 < total
            and _is_md_separator_row(raw_lines[idx + 1])
        ):
            headers = _parse_markdown_table_row(line)
            if len(headers) >= 2 or (len(headers) == 1 and headers[0]):
                _flush_text()
                idx += 2
                rows: list[list[str]] = []
                while idx < total and "|" in raw_lines[idx] and raw_lines[idx].strip():
                    if _is_md_separator_row(raw_lines[idx]):
                        idx += 1
                        continue
                    rows.append(_parse_markdown_table_row(raw_lines[idx]))
                    idx += 1
                blocks.append(("table", (headers, rows)))
                continue
        text_buf.append(line)
        idx += 1

    _flush_text()
    return blocks


def render_table(
    headers: list[str],
    rows: list[list[str]],
    *,
    max_width: Optional[int] = None,
    accent: str = "cyan",
    style: Optional[_Style] = None,
) -> str:
    """Render an aligned, cell-wrapping Unicode box-drawn table that fits terminal width."""
    st = style or _Style()
    color_fn = getattr(st, accent, st.cyan)

    clean_headers = [str(h or "").strip() for h in headers]
    ncols = len(clean_headers)
    if ncols == 0:
        return ""

    norm_rows: list[list[str]] = []
    for r in rows:
        vals = [str(c if c is not None else "").strip() for c in r]
        if len(vals) < ncols:
            vals.extend([""] * (ncols - len(vals)))
        elif len(vals) > ncols:
            vals = vals[: ncols - 1] + [" | ".join(vals[ncols - 1 :])]
        norm_rows.append(vals)

    if max_width is None:
        term_cols = shutil.get_terminal_size((100, 24)).columns
        max_width = max(68, min(120, term_cols - 2))

    # Compute natural column widths
    col_widths = [max(3, len(h)) for h in clean_headers]
    for r in norm_rows:
        for i, cell in enumerate(r):
            col_widths[i] = max(col_widths[i], len(cell))

    # Border overhead: "│ " + " │ "*(ncols-1) + " │" = 3*ncols + 1
    overhead = 3 * ncols + 1
    avail_content = max(ncols * 4, max_width - overhead)
    min_col = max(4, min(8, avail_content // ncols))

    while sum(col_widths) > avail_content:
        widest_idx = max(range(ncols), key=lambda i: col_widths[i])
        if col_widths[widest_idx] <= min_col:
            break
        col_widths[widest_idx] -= 1

    def _hline(left: str, mid: str, right: str) -> str:
        segs = ["─" * (w + 2) for w in col_widths]
        return color_fn(left + mid.join(segs) + right)

    vbar = color_fn("│")

    def _format_row(cells: list[str], *, bold: bool = False) -> list[str]:
        wrapped_cols: list[list[str]] = []
        for i, cell in enumerate(cells):
            w = col_widths[i]
            if not cell:
                wrapped_cols.append([""])
            else:
                lines_out: list[str] = []
                for sub in cell.splitlines() or [""]:
                    lines_out.extend(
                        textwrap.wrap(
                            sub,
                            width=w,
                            break_long_words=True,
                            break_on_hyphens=False,
                        )
                        or [""]
                    )
                wrapped_cols.append(lines_out or [""])
        height = max(len(col) for col in wrapped_cols)
        rendered: list[str] = []
        for row_idx in range(height):
            parts = []
            for col_idx in range(ncols):
                chunk = wrapped_cols[col_idx][row_idx] if row_idx < len(wrapped_cols[col_idx]) else ""
                padded = chunk.ljust(col_widths[col_idx])
                parts.append(st.bold(padded) if bold else padded)
            rendered.append(f"{vbar} " + f" {vbar} ".join(parts) + f" {vbar}")
        return rendered

    out_lines = [_hline("┌", "┬", "┐")]
    out_lines.extend(_format_row(clean_headers, bold=True))
    out_lines.append(_hline("├", "┼", "┤"))
    for r in norm_rows:
        out_lines.extend(_format_row(r, bold=False))
    out_lines.append(_hline("└", "┴", "┘"))
    return "\n".join(out_lines)


def render_divider(label: str = "", *, width: int = 68, style: Optional[_Style] = None) -> str:
    st = style or _Style()
    if not label:
        return st.dim("─" * width)
    prefix = f"── {label} "
    fill = max(2, width - len(prefix))
    return st.dim(prefix + "─" * fill)


class TerminalUI:
    """Structured CLI UI with rounded boxes, status icons, and clean prompts."""

    def __init__(self, *, color: Optional[bool] = None, width: int = 68) -> None:
        self.style = _Style(enabled=color)
        self.width = width

    def show_banner(
        self,
        *,
        model: str,
        trust_mode: str,
        speed_profile: str,
        browser_name: str,
    ) -> None:
        lines = [
            f"Model: {model}   │   Browser: {browser_name}",
            f"Trust: {trust_mode:<10}       │   Speed  : {speed_profile}",
        ]
        print()
        print(
            render_box(
                "⚡ Personal Browser AI Agent",
                lines,
                width=self.width,
                accent="cyan",
                style=self.style,
            )
        )

    def show_connection(self, message: str) -> None:
        print(f"  {self.style.green('✓')} {message}")

    def show_active_tab(self, index: Optional[int], title: str, url: str) -> None:
        tag = f"[{index}] " if index is not None else ""
        short_url = url if len(url) <= 58 else (url[:55] + "...")
        print(f"  {self.style.cyan('◆')} Active tab: {tag}{title} {self.style.dim('— ' + short_url)}")

    def show_commands_hint(self) -> None:
        print()
        print(
            "  "
            + self.style.dim(
                "Commands: /help  /new  /google  continue  /resume  /llm  /stats  /workflow  /run  /tabs  /read  /a11y  /js  /cdp  /scrape  /data  /memory  /trust  /speed  /reason  /reload  /quit"
            )
        )
        print(
            "  " + self.style.dim("Type /help for descriptions of every command. Press ESC (asks [y/n]) or Ctrl+C to stop a task.")
        )

    def show_help(self) -> None:
        """Render a clean table describing every interactive CLI command and what it is for."""
        rows = [
            ["/help", "Show this list of commands and what each one is for."],
            ["/new | /reset", "Start a fresh conversation session (clears current chat brain; keeps SQLite history)."],
            ["/google status|list|connect|use|disconnect", "Manage one or more Google Workspace accounts (Gmail, Docs, Drive)."],
            ["continue | /resume [id]", "Resume the latest unfinished/failed task (or a specific task ID) from its saved checkpoint."],
            ["/llm add|list|use|remove", "Manage LLM API profiles (Gemini, Groq, OpenRouter, Ollama, Custom) with smoke tests."],
            ["/stats", "Show per-LLM token usage, call counts, 429 rate limits, and average latency."],
            ["/workflow save|list|delete", "Save, list, or delete reusable task shortcuts in SQLite."],
            ["/run <name>", "Run a saved workflow shortcut immediately."],
            ["/tabs", "List all open browser tabs and pick which tab to control."],
            ["/read", "Print the current page's deep DOM snapshot (text + numbered controls)."],
            ["/a11y", "Print the live Chrome DevTools Protocol (CDP) Accessibility Tree."],
            ["/js <script>", "Execute JavaScript directly in the active tab and print the JSON result."],
            ["/cdp <Method> [json]", "Send a raw Chrome DevTools Protocol (CDP) command to the active tab."],
            ["/scrape [mode] [fmt] [file]", "Scrape tables/cards/links from the page and export CSV/JSON/MD to exports/."],
            ["/data [task_id] [limit]", "Retrieve and view previously scraped records stored in SQLite."],
            ["/memory [query] | /recall", "Search or recall saved notes, preferences, recent tasks, and scraped data."],
            ["/trust <mode>", "Switch safety trust mode: strict, balanced, readonly, or turbo."],
            ["/speed <profile>", "Switch execution pacing profile: fast, normal, or careful."],
            ["/alternatives <on|off>", "Toggle automatic blocker recovery & alternative strategies when stuck."],
            ["/reason [on|off]", "Toggle memory-backed reasoning mode (recalls past lessons & shows reasoning; off = fast/low-token)."],
            ["/reload", "Reload .env settings and refresh active LLM keys/providers without restarting."],
            ["/quit | /exit", "Exit the CLI cleanly while leaving your browser window open."],
        ]
        print()
        print(render_divider("? Interactive Command Reference", width=self.width, style=self.style))
        print(render_table(["Command", "What it is for"], rows, accent="cyan", style=self.style))
        print(
            "  "
            + self.style.dim("Tip: Type any normal sentence to run a browser task. Press ESC (asks [y/n]) or Ctrl+C to cancel.")
        )

    def prompt_user(self) -> str:
        print()
        print(self.style.cyan("╭─ Prompt " + "─" * (self.width - 10)))
        return input(self.style.cyan("╰─❯ ")).strip()

    def show_task_start(self, task_id: int, goal: str, trust_mode: str, speed_profile: str) -> None:
        print()
        print(
            render_box(
                f"▸ Task #{task_id}",
                [
                    f"Goal : {goal}",
                    f"Mode : {trust_mode}  │  Speed: {speed_profile}",
                ],
                width=self.width,
                accent="blue",
                style=self.style,
            )
        )

    def show_checklist(
        self,
        understood_goal: str,
        checklist: list[dict[str, Any]],
        *,
        title: str = "✓ Verified Prompt & Execution Checklist",
    ) -> None:
        """Render the verified task goal and step-by-step checklist in a clean CLI box."""
        lines: list[str] = []
        if understood_goal.strip():
            lines.append(f"Verified : {understood_goal.strip()}")
            lines.append("")
        if checklist:
            for item in checklist:
                mark = "☑" if item.get("done") else "☐"
                idx = item.get("index", "")
                text = str(item.get("text", "")).strip()
                lines.append(f"  {mark} {idx}. {text}")
        else:
            lines.append("  (No checklist steps generated)")
        print()
        print(
            render_box(
                title,
                lines,
                width=self.width,
                accent="cyan",
                style=self.style,
            )
        )

    def show_task_summary(
        self,
        *,
        task_id: int,
        status: str,
        elapsed_sec: float,
        stats: dict[str, Any],
        summary_text: str,
    ) -> None:
        icon = "✓" if status == "done" else ("⊘" if status == "cancelled" else "⚠")
        accent = "green" if status == "done" else ("yellow" if status in {"cancelled", "paused"} else "red")
        blocks = split_text_and_tables(summary_text or "")
        has_table = any(kind == "table" for kind, _ in blocks)

        lines = [
            f"Status   : {status}",
            f"Duration : {elapsed_sec:.1f}s",
            f"Actions  : {stats['total']} total  (✓ {stats['ok']} ok │ ✗ {stats['error']} err │ ⊘ {stats['rejected']} rej)",
        ]
        if has_table:
            lines.append("Summary  : (formatted table shown below)")
        else:
            lines.append(f"Summary  : {summary_text or '(none)'}")

        if stats.get("issues"):
            lines.append("")
            lines.append("Review items / retries:")
            for issue in stats["issues"][:5]:
                detail = issue["error_msg"] or issue["action_json"]
                lines.append(f"  • Step {issue['step_num']} ({issue['result']}): {detail}")
        print()
        print(
            render_box(
                f"{icon} Task #{task_id} Summary",
                lines,
                width=self.width,
                accent=accent,
                style=self.style,
            )
        )
        if has_table:
            for kind, payload in blocks:
                print()
                if kind == "table":
                    headers, rows = payload
                    print(render_table(headers, rows, accent=accent, style=self.style))
                else:
                    for txt_line in str(payload).splitlines():
                        print(f"  {txt_line}")

    def show_records(
        self,
        title: str,
        items: list[dict[str, Any]],
        *,
        limit: int = 30,
    ) -> None:
        """Render scraped records as an aligned Unicode CLI table."""
        if not items:
            self.warn("No scraped items found in database.")
            return
        shown = items[:limit]
        columns: list[str] = []
        seen: set[str] = set()
        for row in shown:
            for k in row.keys():
                if k not in seen:
                    seen.add(k)
                    columns.append(str(k))

        print()
        print(render_divider(f"▤ {title}", width=self.width, style=self.style))
        if columns and len(columns) <= 6:
            headers = ["#", *columns]
            table_rows = [
                [str(idx), *[str(row.get(col, "") or "") for col in columns]]
                for idx, row in enumerate(shown, start=1)
            ]
            print(render_table(headers, table_rows, accent="cyan", style=self.style))
        else:
            lines: list[str] = []
            for idx, row in enumerate(shown, start=1):
                parts = [f"{k}: {v}" for k, v in row.items() if str(v).strip()]
                entry = "  │  ".join(parts) if parts else str(row)
                lines.append(f"[{idx}] {entry}")
            print(
                render_box(
                    f"▤ {title}",
                    lines,
                    width=self.width,
                    accent="cyan",
                    style=self.style,
                )
            )
        if len(items) > limit:
            print(
                f"  {self.style.dim(f'... showing {limit} of {len(items)} items (use /data <task_id> <limit> to see more)')}"
            )

    def show_memory_recall(self, data: dict[str, Any]) -> None:
        """Render recalled notes, preferences, past tasks, and scraped items."""
        query = data.get("query") or ""
        title = f"◈ Memory Recall ({query})" if query else "◈ Memory Recall (Latest)"
        lines: list[str] = []

        prefs = data.get("preferences") or {}
        if prefs:
            lines.append("Preferences:")
            for k, v in prefs.items():
                lines.append(f"  • {k} = {v}")
            lines.append("")

        notes = data.get("notes") or []
        if notes:
            lines.append(f"Saved Notes ({len(notes)}):")
            for n in notes[:10]:
                lines.append(f"  • [Task #{n['task_id']} {n['category']}] {n['content']}")
            lines.append("")

        tasks = data.get("tasks") or []
        if tasks:
            lines.append(f"Recent Tasks ({len(tasks)}):")
            for t in tasks[:6]:
                lines.append(f"  • #{t['id']} [{t['status']}] {t['goal']}")
            lines.append("")

        scraped = data.get("scraped_items") or []
        scraped_tid = data.get("scraped_task_id")
        if scraped:
            lines.append(f"Stored Scraped Items (Task #{scraped_tid} — {len(scraped)} shown):")
            for idx, row in enumerate(scraped[:10], start=1):
                parts = [f"{k}: {v}" for k, v in row.items() if str(v).strip()]
                lines.append(f"  [{idx}] " + (" │ ".join(parts) if parts else str(row)))
            if len(scraped) > 10:
                lines.append(f"  ... ({len(scraped) - 10} more — run /data {scraped_tid} to view all)")

        if not lines:
            lines = ["No matching records found in SQLite memory."]

        print()
        print(render_box(title, lines, width=self.width, accent="cyan", style=self.style))

    def info(self, message: str) -> None:
        if message.startswith("[AI] "):
            print(f"  {self.style.cyan('▸')} {self.style.bold('AI:')} {message[5:]}")
        else:
            print(f"  {self.style.dim('•')} {message}")

    def status(self, message: str) -> None:
        print(f"  {self.style.dim('⟳ ' + message)}")

    def warn(self, message: str) -> None:
        for line in message.splitlines():
            print(f"  {self.style.yellow('⚠')} {line}")

    def error(self, message: str) -> None:
        for line in message.splitlines():
            print(f"  {self.style.red('✗')} {line}", file=sys.stderr)

    def confirm(
        self, prompt: str
    ) -> tuple[Literal["approve", "reject", "cancel", "override"], str]:
        print()
        print(
            render_box(
                "⚠ Confirmation Required",
                prompt.splitlines(),
                width=self.width,
                accent="yellow",
                style=self.style,
            )
        )
        print(
            "  "
            + self.style.dim("[y] Yes  │  [n] No  │  [0] Cancel  │  or type an override")
        )
        raw = input(f"  {self.style.yellow('❯')} ").strip()
        lowered = raw.lower()
        if lowered in {"y", "yes"}:
            return "approve", ""
        if lowered in {"n", "no", ""}:
            return "reject", ""
        if lowered in {"0", "cancel", "quit", "exit"}:
            return "cancel", ""
        return "override", raw

    def ask_user(
        self, question: str, options: Optional[list[str]] = None
    ) -> tuple[Literal["answer", "cancel"], str]:
        opts = [opt.strip() for opt in (options or []) if opt and opt.strip()]
        box_lines = list(question.splitlines())
        if opts:
            box_lines.append("")
            for idx, opt in enumerate(opts, start=1):
                box_lines.append(f"  [{idx}] {opt}")
            other_idx = len(opts) + 1
            box_lines.append(f"  [{other_idx}] Other (type your own)")
            box_lines.append("  [0] Cancel task")
        else:
            box_lines.append("")
            box_lines.append("  (Type your answer, or 'cancel' to stop)")

        print()
        print(
            render_box(
                "? Agent Question",
                box_lines,
                width=self.width,
                accent="cyan",
                style=self.style,
            )
        )

        if opts:
            other_idx = len(opts) + 1
            while True:
                raw = input(f"  {self.style.cyan('❯')} ").strip()
                if raw in {"0", "cancel", "Cancel"}:
                    return "cancel", ""
                if raw.isdigit():
                    num = int(raw)
                    if 1 <= num <= len(opts):
                        return "answer", opts[num - 1]
                    if num == other_idx:
                        custom = input(f"  {self.style.cyan('✎')} ").strip()
                        if custom.lower() in {"cancel", "0"}:
                            return "cancel", ""
                        if custom:
                            return "answer", custom
                        continue
                if raw:
                    return "answer", raw
        else:
            while True:
                raw = input(f"  {self.style.cyan('❯')} ").strip()
                if raw.lower() in {"cancel", "0"}:
                    return "cancel", ""
                if raw:
                    return "answer", raw

    def manual_pause(self, message: str) -> Literal["continue", "cancel"]:
        print()
        print(
            render_box(
                "✋ Manual Action Required",
                message.splitlines(),
                width=self.width,
                accent="yellow",
                style=self.style,
            )
        )
        raw = input(
            f"  Press Enter when done (or 'cancel') {self.style.yellow('❯')} "
        ).strip()
        if raw.lower() in {"cancel", "0"}:
            return "cancel"
        return "continue"

    def consume_esc_pressed(self) -> bool:
        """Non-blocking check for a standalone ESC keypress in the Windows terminal."""
        if os.name != "nt" or not hasattr(sys.stdin, "isatty") or not sys.stdin.isatty():
            return False
        try:
            import msvcrt
        except ImportError:
            return False

        esc_hit = False
        while msvcrt.kbhit():
            ch = msvcrt.getch()
            if ch in (b"\x00", b"\xe0"):
                # Function/arrow key prefix — consume second scan-code byte
                if msvcrt.kbhit():
                    msvcrt.getch()
                continue
            if ch == b"\x1b":
                esc_hit = True
        return esc_hit

    def confirm_esc_cancel(self) -> bool:
        """Ask the user [y/n] whether to cancel after pressing ESC."""
        print()
        print(
            render_box(
                "⚠ ESC Pressed",
                ["Do you want to cancel the current task and save progress?"],
                width=self.width,
                accent="yellow",
                style=self.style,
            )
        )
        raw = input(f"  Cancel task? [y] Yes / [n] No {self.style.yellow('❯')} ").strip().lower()
        return raw in {"y", "yes"}
