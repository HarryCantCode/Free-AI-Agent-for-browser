"""SQLite persistence for task checkpoints, action logs, and user preferences."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MemoryStore:
    """Local SQLite store for crash recovery, audit logs, and preferences."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._conn.execute("PRAGMA journal_mode = WAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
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

                CREATE TABLE IF NOT EXISTS action_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                    step_num INTEGER NOT NULL,
                    url TEXT NOT NULL,
                    action_json TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    result TEXT NOT NULL CHECK(result IN ('ok','error','rejected','skipped')),
                    error_msg TEXT NOT NULL DEFAULT '',
                    timestamp TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS task_notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                    category TEXT NOT NULL CHECK(category IN ('plan','rule','fact','warning')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(task_id, category, content)
                );

                CREATE TABLE IF NOT EXISTS scraped_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                    source_url TEXT NOT NULL,
                    item_hash TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(task_id, item_hash)
                );

                CREATE INDEX IF NOT EXISTS idx_action_history_task_id
                    ON action_history(task_id);

                CREATE INDEX IF NOT EXISTS idx_task_notes_task_id
                    ON task_notes(task_id);

                CREATE INDEX IF NOT EXISTS idx_scraped_items_task_id
                    ON scraped_items(task_id);
                """
            )

    def create_task(
        self,
        goal: str,
        browser: str,
        trust_mode: str,
        current_url: str = "",
    ) -> int:
        now = _utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO tasks (goal, browser, trust_mode, status, current_url, step_count, progress_summary, created_at, updated_at)
                VALUES (?, ?, ?, 'running', ?, 0, '', ?, ?)
                """,
                (goal, browser, trust_mode, current_url, now, now),
            )
            return int(cur.lastrowid)

    def get_task(self, task_id: int) -> Optional[dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row is not None else None

    def get_latest_resumable_task(self) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            """
            SELECT * FROM tasks
            WHERE status IN ('running', 'paused', 'cancelled')
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        return dict(row) if row is not None else None

    def list_tasks(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM tasks ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_task(
        self,
        task_id: int,
        *,
        status: Optional[str] = None,
        current_url: Optional[str] = None,
        step_count: Optional[int] = None,
        progress_summary: Optional[str] = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []

        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if current_url is not None:
            fields.append("current_url = ?")
            values.append(current_url)
        if step_count is not None:
            fields.append("step_count = ?")
            values.append(step_count)
        if progress_summary is not None:
            fields.append("progress_summary = ?")
            values.append(progress_summary)

        if not fields:
            return

        fields.append("updated_at = ?")
        values.append(_utc_now_iso())
        values.append(task_id)

        with self._conn:
            self._conn.execute(
                f"UPDATE tasks SET {', '.join(fields)} WHERE id = ?",
                values,
            )

    def record_action(
        self,
        task_id: int,
        step_num: int,
        url: str,
        action: dict[str, Any],
        reason: str,
        result: str,
        error_msg: str = "",
    ) -> int:
        now = _utc_now_iso()
        action_json = json.dumps(action, ensure_ascii=False)
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO action_history (task_id, step_num, url, action_json, reason, result, error_msg, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, step_num, url, action_json, reason, result, error_msg, now),
            )
            return int(cur.lastrowid)

    def get_recent_actions(self, task_id: int, limit: int = 5) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM action_history
                WHERE task_id = ?
                ORDER BY id DESC
                LIMIT ?
            ) sub
            ORDER BY id ASC
            """,
            (task_id, limit),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["action"] = json.loads(item["action_json"])
            except json.JSONDecodeError:
                item["action"] = {"raw": item["action_json"]}
            results.append(item)
        return results

    def get_task_summary_stats(self, task_id: int) -> dict[str, Any]:
        counts_rows = self._conn.execute(
            """
            SELECT result, COUNT(*) AS cnt
            FROM action_history
            WHERE task_id = ?
            GROUP BY result
            """,
            (task_id,),
        ).fetchall()
        counts = {"ok": 0, "error": 0, "rejected": 0, "skipped": 0}
        for row in counts_rows:
            counts[row["result"]] = int(row["cnt"])

        issue_rows = self._conn.execute(
            """
            SELECT step_num, url, action_json, result, error_msg
            FROM action_history
            WHERE task_id = ? AND result IN ('error', 'rejected')
            ORDER BY id ASC
            """,
            (task_id,),
        ).fetchall()
        issues = [dict(r) for r in issue_rows]
        total = sum(counts.values())
        return {
            "total": total,
            "ok": counts["ok"],
            "error": counts["error"],
            "rejected": counts["rejected"],
            "skipped": counts["skipped"],
            "issues": issues,
        }

    def set_preference(self, key: str, value: str) -> None:
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO preferences (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key.strip(), value, now),
            )

    def get_preference(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self._conn.execute(
            "SELECT value FROM preferences WHERE key = ?",
            (key.strip(),),
        ).fetchone()
        return str(row["value"]) if row is not None else default

    def get_all_preferences(self) -> dict[str, str]:
        rows = self._conn.execute(
            "SELECT key, value FROM preferences ORDER BY key ASC"
        ).fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}

    def add_task_note(self, task_id: int, category: str, content: str) -> int:
        """Store a persistent working-memory note for a task (deduplicating identical notes)."""
        cleaned = content.strip()
        if not cleaned:
            return 0
        cat = category.strip().lower()
        if cat not in {"plan", "rule", "fact", "warning"}:
            cat = "fact"

        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO task_notes (task_id, category, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (task_id, cat, cleaned, now),
            )
            row = self._conn.execute(
                """
                SELECT id FROM task_notes
                WHERE task_id = ? AND category = ? AND content = ?
                LIMIT 1
                """,
                (task_id, cat, cleaned),
            ).fetchone()
            return int(row["id"]) if row is not None else 0

    def get_task_notes(self, task_id: int, limit: int = 12) -> list[dict[str, Any]]:
        """Return persistent working-memory notes for a task in chronological order."""
        rows = self._conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM task_notes
                WHERE task_id = ?
                ORDER BY id DESC
                LIMIT ?
            ) sub
            ORDER BY id ASC
            """,
            (task_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def add_scraped_items(
        self,
        task_id: int,
        source_url: str,
        items: list[dict[str, Any]],
    ) -> tuple[int, int]:
        """Atomically persist deduplicated scraped records and return (inserted, total)."""
        now = _utc_now_iso()
        inserted = 0
        with self._conn:
            for item in items:
                canonical = json.dumps(item, ensure_ascii=False, sort_keys=True)
                item_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
                cur = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO scraped_items (task_id, source_url, item_hash, data_json, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (task_id, source_url, item_hash, canonical, now),
                )
                if cur.rowcount > 0:
                    inserted += 1
            total_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM scraped_items WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            total = int(total_row["cnt"]) if total_row is not None else 0
        return inserted, total

    def get_scraped_items(self, task_id: int) -> list[dict[str, Any]]:
        """Return all scraped records for a task in insertion order."""
        rows = self._conn.execute(
            """
            SELECT data_json FROM scraped_items
            WHERE task_id = ?
            ORDER BY id ASC
            """,
            (task_id,),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            try:
                parsed = json.loads(r["data_json"])
                if isinstance(parsed, dict):
                    results.append(parsed)
            except json.JSONDecodeError:
                continue
        return results

    def count_scraped_items(self, task_id: int) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM scraped_items WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def get_latest_scraped_items(
        self,
        *,
        limit: int = 50,
        task_id: Optional[int] = None,
    ) -> tuple[Optional[int], list[dict[str, Any]]]:
        """Retrieve scraped items for a specific task or the most recent task with scraped data."""
        bounded = max(1, min(int(limit), 500))
        target_task_id = task_id
        if target_task_id is None:
            row = self._conn.execute(
                """
                SELECT task_id FROM scraped_items
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None, []
            target_task_id = int(row["task_id"])

        rows = self._conn.execute(
            """
            SELECT data_json FROM scraped_items
            WHERE task_id = ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (target_task_id, bounded),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            try:
                parsed = json.loads(r["data_json"])
                if isinstance(parsed, dict):
                    results.append(parsed)
            except json.JSONDecodeError:
                continue
        return target_task_id, results

    def list_scraped_datasets(self, limit: int = 10) -> list[dict[str, Any]]:
        """List tasks that have stored scraped datasets along with row counts."""
        bounded = max(1, min(int(limit), 50))
        rows = self._conn.execute(
            """
            SELECT t.id AS task_id, t.goal, t.status, COUNT(s.id) AS item_count, MAX(s.created_at) AS last_scraped
            FROM scraped_items s
            JOIN tasks t ON t.id = s.task_id
            GROUP BY s.task_id
            ORDER BY MAX(s.id) DESC
            LIMIT ?
            """,
            (bounded,),
        ).fetchall()
        return [dict(r) for r in rows]

    def search_memory(
        self,
        *,
        query: str = "",
        limit: int = 20,
        task_id: Optional[int] = None,
    ) -> dict[str, Any]:
        """Search or recall recent task notes, preferences, tasks, and scraped records."""
        bounded = max(1, min(int(limit), 100))
        q = query.strip()
        like = f"%{q}%"

        if q:
            task_rows = self._conn.execute(
                """
                SELECT id, goal, status, step_count, progress_summary, updated_at
                FROM tasks
                WHERE goal LIKE ? OR progress_summary LIKE ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (like, like, bounded),
            ).fetchall()
            note_rows = self._conn.execute(
                """
                SELECT task_id, category, content, created_at
                FROM task_notes
                WHERE content LIKE ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (like, bounded),
            ).fetchall()
            scraped_rows = self._conn.execute(
                """
                SELECT task_id, source_url, data_json
                FROM scraped_items
                WHERE data_json LIKE ? OR source_url LIKE ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (like, like, bounded),
            ).fetchall()
            scraped_items: list[dict[str, Any]] = []
            found_task_id: Optional[int] = task_id
            for r in scraped_rows:
                if found_task_id is None:
                    found_task_id = int(r["task_id"])
                try:
                    parsed = json.loads(r["data_json"])
                    if isinstance(parsed, dict):
                        scraped_items.append(parsed)
                except json.JSONDecodeError:
                    continue
        else:
            task_rows = self._conn.execute(
                """
                SELECT id, goal, status, step_count, progress_summary, updated_at
                FROM tasks
                ORDER BY id DESC
                LIMIT ?
                """,
                (min(bounded, 8),),
            ).fetchall()
            if task_id is not None:
                note_rows = self._conn.execute(
                    """
                    SELECT task_id, category, content, created_at
                    FROM task_notes
                    WHERE task_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (task_id, bounded),
                ).fetchall()
            else:
                note_rows = self._conn.execute(
                    """
                    SELECT task_id, category, content, created_at
                    FROM task_notes
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (bounded,),
                ).fetchall()
            found_task_id, scraped_items = self.get_latest_scraped_items(
                limit=bounded,
                task_id=task_id,
            )

        return {
            "query": q,
            "tasks": [dict(r) for r in task_rows],
            "notes": [dict(r) for r in note_rows],
            "preferences": self.get_all_preferences(),
            "scraped_task_id": found_task_id,
            "scraped_items": scraped_items,
        }

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
