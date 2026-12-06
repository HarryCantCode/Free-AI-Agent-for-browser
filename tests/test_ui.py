"""Tests for box-drawn CLI UI rendering in ui.py."""

from ui import TerminalUI, render_box, render_divider, render_table, split_text_and_tables


def test_render_box_wraps_and_aligns():
    out = render_box("Test Title", ["Short line", "A very long line " * 8], width=50)
    lines = out.splitlines()
    assert lines[0].startswith("╭─ Test Title ")
    assert lines[0].endswith("╮")
    assert lines[-1].startswith("╰")
    assert lines[-1].endswith("╯")
    assert all(len(line) == 50 for line in lines)


def test_render_divider():
    div = render_divider("Section", width=40)
    assert "Section" in div
    assert "─" in div


def test_terminal_ui_banner_and_summary(capsys):
    ui = TerminalUI(color=False, width=64)
    ui.show_banner(
        model="gemini-3.5-flash-lite",
        trust_mode="balanced",
        speed_profile="fast",
        browser_name="edge",
    )
    ui.info("[AI] Navigating to YouTube")
    ui.show_task_summary(
        task_id=1,
        status="done",
        elapsed_sec=4.2,
        stats={"total": 3, "ok": 3, "error": 0, "rejected": 0, "issues": []},
        summary_text="Completed cleanly",
    )
    captured = capsys.readouterr().out
    assert "Personal Browser AI Agent" in captured
    assert "▸ AI: Navigating to YouTube" in captured
    assert "✓ Task #1 Summary" in captured
    assert "Completed cleanly" in captured


def test_terminal_ui_show_records_and_memory_recall(capsys):
    ui = TerminalUI(color=False, width=64)
    ui.show_records("Scraped Products", [{"title": "Keyboard", "price": "$89"}])
    ui.show_memory_recall(
        {
            "query": "",
            "preferences": {"tone": "concise"},
            "notes": [{"task_id": 1, "category": "rule", "content": "Always 4/5"}],
            "tasks": [{"id": 1, "status": "done", "goal": "Survey"}],
            "scraped_task_id": 1,
            "scraped_items": [{"title": "Keyboard", "price": "$89"}],
        }
    )
    out = capsys.readouterr().out
    assert "Scraped Products" in out
    assert "Keyboard" in out
    assert "Memory Recall" in out
    assert "Always 4/5" in out


def test_terminal_ui_show_checklist(capsys):
    ui = TerminalUI(color=False, width=64)
    ui.show_checklist(
        "Read Tab 1 instructions once, then write summary in Tab 2",
        [
            {"index": 1, "text": "Read Tab 1 instructions", "done": False},
            {"index": 2, "text": "Write output in Word Online", "done": True},
        ],
    )
    out = capsys.readouterr().out
    assert "Verified Prompt & Execution Checklist" in out
    assert "Verified : Read Tab 1 instructions" in out
    assert "☐ 1. Read Tab 1 instructions" in out
    assert "☑ 2. Write output in Word Online" in out


def test_render_box_preserves_embedded_newlines():
    out = render_box("Multiline", ["Line 1\nLine 2\nLine 3"], width=44)
    lines = out.splitlines()
    assert len(lines) == 5  # top + 3 content lines + bottom
    assert all(len(line) == 44 for line in lines)
    assert "Line 1" in lines[1]
    assert "Line 2" in lines[2]
    assert "Line 3" in lines[3]


def test_render_table_and_task_summary_with_markdown_table(capsys):
    md_summary = (
        "Here are the extracted items:\n\n"
        "| Product | Price | Notes |\n"
        "| --- | ---: | --- |\n"
        "| Mechanical Keyboard | $89 | Tactile switches with long description text |\n"
        "| Wireless Mouse | $49 | Ergonomic |\n"
    )
    blocks = split_text_and_tables(md_summary)
    assert blocks[0][0] == "text"
    assert blocks[1][0] == "table"

    tbl = render_table(
        ["Product", "Price", "Notes"],
        [
            ["Mechanical Keyboard", "$89", "Tactile switches with long description text"],
            ["Wireless Mouse", "$49", "Ergonomic"],
        ],
        max_width=64,
    )
    tbl_lines = tbl.splitlines()
    # Every line in the table must have identical aligned width <= max_width
    assert tbl_lines[0].startswith("┌") and tbl_lines[0].endswith("┐")
    assert tbl_lines[-1].startswith("└") and tbl_lines[-1].endswith("┘")
    assert len({len(line) for line in tbl_lines}) == 1
    assert len(tbl_lines[0]) <= 64

    ui = TerminalUI(color=False, width=68)
    ui.show_task_summary(
        task_id=42,
        status="done",
        elapsed_sec=2.5,
        stats={"total": 2, "ok": 2, "error": 0, "rejected": 0, "issues": []},
        summary_text=md_summary,
    )
    out = capsys.readouterr().out
    assert "Task #42 Summary" in out
    assert "Here are the extracted items:" in out
    assert "┌" in out and "└" in out
    assert "Mechanical" in out and "$89" in out
    assert "Wireless Mouse" in out and "$49" in out


def test_terminal_ui_show_help(capsys):
    ui = TerminalUI(color=False, width=68)
    ui.show_help()
    out = capsys.readouterr().out
    assert "Interactive Command Reference" in out
    assert "/help" in out
    assert "/llm add|list|use|remove" in out
    assert "/stats" in out
    assert "/workflow save|list|delete" in out
    assert "/run <name>" in out
    assert "/trust <mode>" in out
    assert "/reason [on|off]" in out
    assert "continue | /resume [id]" in out
