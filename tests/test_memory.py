"""Tests for memory.py."""

from memory import MemoryStore


def test_task_lifecycle_and_resume(tmp_path):
    db_path = tmp_path / "test_memory.db"
    with MemoryStore(db_path) as store:
        t1 = store.create_task("Quiz part 1", "edge", "balanced", "https://example.com/1")
        t2 = store.create_task("Quiz part 2", "edge", "strict", "https://example.com/2")

        store.update_task(t2, status="done", step_count=5, progress_summary="Finished")
        store.update_task(t1, status="cancelled", step_count=12, progress_summary="Page 12/50")

        latest = store.get_latest_resumable_task()
        assert latest is not None
        assert latest["id"] == t1
        assert latest["status"] == "cancelled"
        assert latest["step_count"] == 12
        assert latest["progress_summary"] == "Page 12/50"

        listed = store.list_tasks(limit=5)
        assert len(listed) == 2
        assert listed[0]["id"] == t2


def test_recent_actions_chronological_and_stats(tmp_path):
    db_path = tmp_path / "test_actions.db"
    with MemoryStore(db_path) as store:
        tid = store.create_task("Fill form", "edge", "balanced")
        for i in range(1, 8):
            res = "error" if i == 4 else ("rejected" if i == 6 else "ok")
            err = "timeout" if i == 4 else ("blocked" if i == 6 else "")
            store.record_action(
                tid,
                step_num=i,
                url=f"https://example.com/{i}",
                action={"tool": "click", "element_id": i},
                reason=f"Step {i}",
                result=res,
                error_msg=err,
            )

        recent = store.get_recent_actions(tid, limit=5)
        assert [a["step_num"] for a in recent] == [3, 4, 5, 6, 7]
        assert recent[0]["action"] == {"tool": "click", "element_id": 3}

        stats = store.get_task_summary_stats(tid)
        assert stats["total"] == 7
        assert stats["ok"] == 5
        assert stats["error"] == 1
        assert stats["rejected"] == 1
        assert len(stats["issues"]) == 2


def test_preferences_crud(tmp_path):
    db_path = tmp_path / "test_prefs.db"
    with MemoryStore(db_path) as store:
        assert store.get_preference("tone", "neutral") == "neutral"
        store.set_preference("tone", "casual")
        store.set_preference("tone", "professional")
        store.set_preference("signoff", "Best, Alex")

        assert store.get_preference("tone") == "professional"
        assert store.get_all_preferences() == {
            "signoff": "Best, Alex",
            "tone": "professional",
        }


def test_task_notes_persist_and_deduplicate(tmp_path):
    db_path = tmp_path / "test_notes.db"
    with MemoryStore(db_path) as store:
        tid = store.create_task("Survey 4/5", "edge", "balanced")
        id1 = store.add_task_note(tid, "rule", "Always pick 4/5, never 5/5")
        id2 = store.add_task_note(tid, "rule", "Always pick 4/5, never 5/5")  # duplicate
        id3 = store.add_task_note(tid, "fact", "Page 2 has 4 questions")

        assert id1 == id2
        assert id3 > id1

        notes = store.get_task_notes(tid)
        assert len(notes) == 2
        assert notes[0]["category"] == "rule"
        assert notes[0]["content"] == "Always pick 4/5, never 5/5"
        assert notes[1]["category"] == "fact"
        assert notes[1]["content"] == "Page 2 has 4 questions"


def test_scraped_items_deduplicate_across_pages(tmp_path):
    db_path = tmp_path / "test_scraped.db"
    with MemoryStore(db_path) as store:
        tid = store.create_task("Scrape catalog", "edge", "readonly")
        ins1, tot1 = store.add_scraped_items(
            tid,
            "https://shop.local/page/1",
            [{"title": "Item 1", "price": "$10"}, {"title": "Item 2", "price": "$20"}],
        )
        assert (ins1, tot1) == (2, 2)

        # Page 2 repeats Item 2 and adds Item 3 -> only 1 new inserted, 3 total
        ins2, tot2 = store.add_scraped_items(
            tid,
            "https://shop.local/page/2",
            [{"title": "Item 2", "price": "$20"}, {"title": "Item 3", "price": "$30"}],
        )
        assert (ins2, tot2) == (1, 3)
        assert store.count_scraped_items(tid) == 3
        items = store.get_scraped_items(tid)
        assert [i["title"] for i in items] == ["Item 1", "Item 2", "Item 3"]

        found_tid, latest_items = store.get_latest_scraped_items(limit=10)
        assert found_tid == tid
        assert len(latest_items) == 3

        datasets = store.list_scraped_datasets()
        assert len(datasets) == 1
        assert datasets[0]["task_id"] == tid
        assert datasets[0]["item_count"] == 3

        store.add_task_note(tid, "fact", "Catalog has 3 items")
        recalled_all = store.search_memory()
        assert recalled_all["scraped_task_id"] == tid
        assert len(recalled_all["scraped_items"]) == 3
        assert len(recalled_all["notes"]) == 1

        recalled_q = store.search_memory(query="Item 2")
        assert len(recalled_q["scraped_items"]) == 1
        assert recalled_q["scraped_items"][0]["title"] == "Item 2"


def test_resume_anchor_stop_reason_abandoned_and_legacy_migration(tmp_path):
    import sqlite3

    db_path = tmp_path / "legacy_memory.db"
    # Create legacy tasks table without stop_reason or 'abandoned' in CHECK constraint
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.executescript(
            """
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                goal TEXT NOT NULL,
                browser TEXT NOT NULL,
                trust_mode TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('running','paused','cancelled','done','failed')),
                current_url TEXT NOT NULL DEFAULT '',
                step_count INTEGER NOT NULL DEFAULT 0,
                progress_summary TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO tasks (goal, browser, trust_mode, status, current_url, step_count, progress_summary, created_at, updated_at)
            VALUES ('Legacy survey', 'edge', 'balanced', 'failed', 'https://lms.local/q3', 6, 'Answered 2/5', '2026-01-01T00:00:00Z', '2026-01-01T00:01:00Z');
            """
        )
    conn.close()

    with MemoryStore(db_path) as store:
        # Migrated failed task is resumable
        latest = store.get_latest_resumable_task()
        assert latest is not None
        assert latest["goal"] == "Legacy survey"
        tid = int(latest["id"])

        store.update_task(tid, status="failed", stop_reason="429 quota exceeded")
        anchor = store.get_resume_anchor(tid)
        assert anchor is not None
        assert anchor["goal"] == "Legacy survey"
        assert anchor["last_url"] == "https://lms.local/q3"
        assert anchor["stop_reason"] == "429 quota exceeded"
        assert anchor["progress_summary"] == "Answered 2/5"

        # Abandoning marks status='abandoned' and excludes from resumable lookup
        store.abandon_task(tid, reason="User started new task")
        abandoned = store.get_task(tid)
        assert abandoned is not None
        assert abandoned["status"] == "abandoned"
        assert abandoned["stop_reason"] == "User started new task"
        assert store.get_latest_resumable_task() is None


def test_llm_profiles_usage_scratchpad_and_workflows(tmp_path):
    with MemoryStore(tmp_path / "full_features.db") as store:
        # 1. Auto-import default Gemini profile & add Groq backup
        assert store.ensure_default_gemini_profile("gemini-3.5-flash-lite", has_key=True) is True
        assert store.ensure_default_gemini_profile("gemini-3.5-flash-lite", has_key=True) is False
        store.upsert_llm_profile(
            name="groq-llama",
            provider="groq",
            model="llama-3.3-70b-versatile",
            base_url="https://api.groq.com/openai/v1",
            env_var="LLM_KEY_GROQ_LLAMA",
            supports_json_mode=True,
            verified=True,
            is_active=False,
        )
        assert store.get_active_llm_profile()["name"] == "gemini-main"
        assert store.set_active_llm_profile("groq-llama") is True
        assert store.get_active_llm_profile()["name"] == "groq-llama"

        # 2. Per-LLM usage stats
        tid = store.create_task("Cross-tab task", "edge", "balanced")
        store.record_llm_usage(
            profile_name="gemini-main", task_id=tid, prompt_tokens=500, output_tokens=120, latency_ms=400, status="ok"
        )
        store.record_llm_usage(
            profile_name="gemini-main", task_id=tid, prompt_tokens=0, output_tokens=0, latency_ms=200, status="rate_limited"
        )
        stats = store.get_llm_usage_stats()
        assert len(stats) == 1
        assert stats[0]["profile_name"] == "gemini-main"
        assert stats[0]["calls"] == 2
        assert stats[0]["ok_calls"] == 1
        assert stats[0]["rate_limited_calls"] == 1
        assert stats[0]["total_prompt_tokens"] == 500
        assert stats[0]["total_output_tokens"] == 120

        # 3. Scratchpad notes
        store.save_scratchpad_note(tid, "tab1_rules", "Use formal tone and 3 paragraphs.")
        assert store.read_scratchpad_note(tid, "tab1_rules") == "Use formal tone and 3 paragraphs."
        assert "tab1_rules" in store.list_scratchpad_notes(tid)

        # 4. Saved workflows
        store.save_workflow(
            name="daily-mail",
            goal="Check Gmail inbox and summarize urgent emails",
            start_url="https://mail.google.com",
            trust_mode="readonly",
        )
        wf = store.get_workflow("DAILY-MAIL")
        assert wf is not None
        assert wf["start_url"] == "https://mail.google.com"
        assert wf["trust_mode"] == "readonly"
        assert len(store.list_workflows()) == 1
        assert store.delete_workflow("daily-mail") is True
        assert store.list_workflows() == []


def test_get_reasoning_context_recalls_past_lessons_scratchpad_and_recent_reasoning(tmp_path):
    with MemoryStore(tmp_path / "reasoning_ctx.db") as store:
        # Earlier completed task on the same domain
        old_tid = store.create_task(
            "Download monthly invoice from portal",
            "edge",
            "balanced",
            "https://billing.example.com/invoices",
        )
        store.update_task(
            old_tid,
            status="done",
            current_url="https://billing.example.com/invoices",
            progress_summary="Used Billing > Statements menu to export PDF.",
        )
        store.add_task_note(old_tid, "fact", "Outcome: Statements tab holds monthly PDFs.")

        # Unrelated task should not match
        other_tid = store.create_task("Watch cat videos", "edge", "balanced", "https://youtube.com")
        store.update_task(
            other_tid,
            status="done",
            current_url="https://youtube.com",
            progress_summary="Watched a video.",
        )

        # Active task on the same domain
        cur_tid = store.create_task(
            "Download March invoice",
            "edge",
            "balanced",
            "https://billing.example.com/dashboard",
        )
        store.save_scratchpad_note(cur_tid, "target_month", "March 2026")
        store.record_action(
            cur_tid, 1, "https://billing.example.com/dashboard", {"tool": "click", "element_id": 4},
            "Opening Billing dropdown to find statements", "ok",
        )

        ctx = store.get_reasoning_context(
            task_id=cur_tid,
            goal="Download March invoice",
            current_url="https://billing.example.com/dashboard",
        )
        assert ctx["scratchpad"] == {"target_month": "March 2026"}
        assert len(ctx["recent_reasoning"]) == 1
        assert "Opening Billing dropdown" in ctx["recent_reasoning"][0]["reason"]
        assert len(ctx["past_lessons"]) == 1
        assert ctx["past_lessons"][0]["task_id"] == old_tid
        assert any("Statements tab" in n for n in ctx["past_lessons"][0]["notes"])


def test_conversation_history_crud_context_and_cascade_delete(tmp_path):
    with MemoryStore(tmp_path / "conv_history.db") as store:
        cid1 = store.create_conversation(title="")
        store.add_conversation_message(cid1, "user", "Play 1 YouTube song by Taylor Swift")
        t1 = store.create_task(
            "Play 1 YouTube song by Taylor Swift", "edge", "balanced", conversation_id=cid1
        )
        store.add_task_note(t1, "fact", "Playing Love Story in Tab 1")
        store.add_conversation_message(cid1, "assistant", "Started Love Story in Tab 1.", task_id=t1)
        store.add_conversation_message(cid1, "user", "Open 4 more like that")

        convs = store.list_conversations()
        assert len(convs) == 1
        assert convs[0]["id"] == cid1
        assert convs[0]["title"].startswith("Play 1 YouTube song")
        assert convs[0]["message_count"] == 3

        ctx = store.get_conversation_context(cid1, max_turns=8)
        assert len(ctx["messages"]) == 3
        assert ctx["messages"][-1]["content"] == "Open 4 more like that"
        assert any("Playing Love Story in Tab 1" in f for f in ctx["session_facts"])

        # Separate conversation is isolated
        cid2 = store.create_conversation()
        # Orphaned 0-message conversation is filtered out unless include_empty_id is specified
        assert [c["id"] for c in store.list_conversations()] == [cid1]
        assert cid2 in [c["id"] for c in store.list_conversations(include_empty_id=cid2)]

        store.add_conversation_message(cid2, "user", "Check Gmail inbox")
        ctx2 = store.get_conversation_context(cid2, max_turns=8)
        assert len(ctx2["messages"]) == 1
        assert ctx2["session_facts"] == []

        assert store.delete_conversation(cid1) is True
        assert store.get_conversation_messages(cid1) == []
        assert [c["id"] for c in store.list_conversations()] == [cid2]


def test_site_playbooks_learn_reinforce_and_fts5_relevance_over_recency(tmp_path):
    with MemoryStore(tmp_path / "playbook_fts.db") as store:
        # 1. Site playbook upsert, reinforcement, and learn_playbook_from_task
        t_fb = store.create_task(
            "Find friend on Messenger",
            "edge",
            "balanced",
            "https://www.facebook.com/messages/",
        )
        store.add_task_note(t_fb, "rule", "Use Search Messenger instead of scrolling virtualized list.")
        store.add_task_note(t_fb, "rule", "Original goal: Find friend on Messenger")  # ignored
        saved = store.learn_playbook_from_task(
            t_fb,
            "https://www.facebook.com/messages/t/123",
            "Found friend quickly via Search Messenger.",
            succeeded=True,
        )
        assert saved == 2

        # Reinforce same tip -> hit_count & success_count increment instead of duplicating
        store.upsert_site_playbook_tip(
            "facebook.com",
            "Use Search Messenger instead of scrolling virtualized list.",
            source_task_id=t_fb,
            success=True,
        )
        pb = store.get_site_playbook("https://www.facebook.com/messages/")
        assert len(pb) == 2
        assert pb[0]["tip"] == "Use Search Messenger instead of scrolling virtualized list."
        assert pb[0]["hit_count"] == 2
        assert pb[0]["success_count"] == 2
        assert store.get_site_playbook("https://unrelated.example.org") == []

        # 2. FTS5 relevance over recency: seed an OLD task, then 30 newer unrelated tasks
        old_tid = store.create_task(
            "Downloading quarterly tax invoices from billing portal",
            "edge",
            "balanced",
            "https://billing.example.com/statements",
        )
        store.update_task(
            old_tid,
            status="done",
            progress_summary="Exported PDF statements from Billing > Quarterly Tax tab.",
        )
        store.add_task_note(old_tid, "fact", "Quarterly tax invoices live under Accounting > PDFs.")

        for i in range(30):
            nt = store.create_task(f"Browse news article #{i}", "edge", "balanced", "https://news.example.com")
            store.update_task(nt, status="done", progress_summary=f"Read article {i}.")

        # Query with stemmed words ("download invoice") finds the OLD task via FTS5 BM25
        cur_tid = store.create_task("Download invoice for Q4", "edge", "balanced", "https://portal.other.com")
        r_ctx = store.get_reasoning_context(
            task_id=cur_tid,
            goal="Download invoice for Q4",
            current_url="https://portal.other.com",
            limit=4,
        )
        assert any(l["task_id"] == old_tid for l in r_ctx["past_lessons"])
        assert any("Quarterly tax invoices" in m["content"] for m in r_ctx["relevant_memories"])

        search_res = store.search_memory(query="download invoice", limit=5)
        assert any(t["id"] == old_tid for t in search_res["tasks"])
