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
