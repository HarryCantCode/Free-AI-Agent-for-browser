"""SQLite persistence for task checkpoints, action logs, and user preferences."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse


_REASONING_STOPWORDS = {
    "this", "that", "with", "from", "into", "then", "page", "open", "click",
    "have", "your", "about", "what", "when", "where", "make", "please", "using",
    "task", "step", "next", "just", "also", "some", "more", "very", "here",
    "there", "they", "them", "will", "should", "could", "would", "need",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MemoryStore:
    """Local SQLite store for crash recovery, audit logs, and preferences."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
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
                    status TEXT NOT NULL CHECK(status IN ('running','paused','cancelled','done','failed','abandoned')),
                    current_url TEXT NOT NULL DEFAULT '',
                    step_count INTEGER NOT NULL DEFAULT 0,
                    progress_summary TEXT NOT NULL DEFAULT '',
                    stop_reason TEXT NOT NULL DEFAULT '',
                    conversation_id TEXT NOT NULL DEFAULT '',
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

                CREATE TABLE IF NOT EXISTS llm_profiles (
                    name TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    base_url TEXT NOT NULL DEFAULT '',
                    env_var TEXT NOT NULL DEFAULT '',
                    supports_json_mode INTEGER NOT NULL DEFAULT 1,
                    verified INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS llm_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    profile_name TEXT NOT NULL,
                    task_id INTEGER,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    latency_ms INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL CHECK(status IN ('ok','rate_limited','error')),
                    timestamp TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scratchpad (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                    note_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(task_id, note_key)
                );

                CREATE TABLE IF NOT EXISTS workflows (
                    name TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    start_url TEXT NOT NULL DEFAULT '',
                    trust_mode TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
                    content TEXT NOT NULL,
                    task_id INTEGER,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS site_playbooks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    domain TEXT NOT NULL,
                    tip TEXT NOT NULL,
                    source_task_id INTEGER,
                    hit_count INTEGER NOT NULL DEFAULT 1,
                    success_count INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(domain, tip)
                );

                CREATE INDEX IF NOT EXISTS idx_action_history_task_id
                    ON action_history(task_id);

                CREATE INDEX IF NOT EXISTS idx_task_notes_task_id
                    ON task_notes(task_id);

                CREATE INDEX IF NOT EXISTS idx_scraped_items_task_id
                    ON scraped_items(task_id);

                CREATE INDEX IF NOT EXISTS idx_llm_usage_profile_name
                    ON llm_usage(profile_name);

                CREATE INDEX IF NOT EXISTS idx_scratchpad_task_id
                    ON scratchpad(task_id);

                CREATE INDEX IF NOT EXISTS idx_conversation_messages_cid
                    ON conversation_messages(conversation_id, id);

                CREATE INDEX IF NOT EXISTS idx_site_playbooks_domain
                    ON site_playbooks(domain, success_count DESC, updated_at DESC);
                """
            )
        self._fts_enabled = False
        self._init_fts()
        self._migrate_tasks_table()

    # ------------------------------------------------------------------
    # SQLite FTS5 Full-Text Relevance Index
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_domain(url_or_domain: str) -> str:
        raw = (url_or_domain or "").strip().lower()
        if not raw:
            return ""
        if "://" in raw:
            parsed = urlparse(raw)
            if parsed.scheme.lower() not in {"http", "https"}:
                return ""
            host = (parsed.netloc or "").split(":")[0].lower()
        else:
            host = raw.split("/")[0].split(":")[0].lower()
        if host.startswith("www."):
            host = host[4:]
        return host if "." in host or host == "localhost" else ""

    @staticmethod
    def _build_fts_query(raw_query: str, *, operator: str = "OR") -> str:
        if operator.upper() == "AND":
            tokens = re.findall(r"[a-zA-Z0-9]+", (raw_query or "").lower())
        else:
            tokens = re.findall(r"[a-zA-Z0-9]{2,}", (raw_query or "").lower())
        if not tokens:
            return ""
        # Keep stopwords for short explicit queries (<= 2 words) or AND searches
        if operator.upper() != "AND" and len(tokens) > 2:
            filtered = [t for t in tokens if t not in _REASONING_STOPWORDS]
            if filtered:
                tokens = filtered
        deduped: list[str] = []
        seen: set[str] = set()
        for t in tokens:
            if t not in seen:
                seen.add(t)
                deduped.append(f'"{t}"')
            if len(deduped) >= 12:
                break
        joiner = " AND " if operator.upper() == "AND" else " OR "
        return joiner.join(deduped)

    def _init_fts(self) -> None:
        """Create the FTS5 virtual index if supported by this SQLite build and backfill once."""
        try:
            with self._conn:
                self._conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                        source_type,
                        source_id UNINDEXED,
                        task_id UNINDEXED,
                        domain,
                        content,
                        tokenize='porter unicode61'
                    )
                    """
                )
            self._fts_enabled = True
            self._backfill_fts_if_empty()
        except sqlite3.OperationalError:
            self._fts_enabled = False

    def _backfill_fts_if_empty(self) -> None:
        if not self._fts_enabled:
            return
        cnt_row = self._conn.execute("SELECT COUNT(*) AS cnt FROM memory_fts").fetchone()
        if cnt_row is not None and int(cnt_row["cnt"]) > 0:
            return
        # Populate existing tasks, notes, conversation messages, and scraped items
        for row in self._conn.execute(
            "SELECT id, goal, progress_summary, stop_reason, current_url FROM tasks ORDER BY id DESC LIMIT 200"
        ).fetchall():
            text = " ".join(
                p for p in (row["goal"], row["progress_summary"], row["stop_reason"]) if p
            ).strip()
            if text:
                self._index_fts("task", str(row["id"]), int(row["id"]), self._extract_domain(row["current_url"]), text)
        for row in self._conn.execute(
            "SELECT id, task_id, content FROM task_notes ORDER BY id DESC LIMIT 500"
        ).fetchall():
            if row["content"]:
                self._index_fts("note", str(row["id"]), int(row["task_id"]), "", str(row["content"]))
        for row in self._conn.execute(
            "SELECT id, task_id, content FROM conversation_messages WHERE role IN ('user','assistant') ORDER BY id DESC LIMIT 500"
        ).fetchall():
            if row["content"]:
                tid = int(row["task_id"]) if row["task_id"] is not None else None
                self._index_fts("message", str(row["id"]), tid, "", str(row["content"]))
        for row in self._conn.execute(
            "SELECT id, task_id, source_url, data_json FROM scraped_items ORDER BY id DESC LIMIT 300"
        ).fetchall():
            if row["data_json"]:
                self._index_fts(
                    "scraped",
                    str(row["id"]),
                    int(row["task_id"]),
                    self._extract_domain(row["source_url"]),
                    str(row["data_json"]),
                )

    def _index_fts(
        self,
        source_type: str,
        source_id: str,
        task_id: Optional[int],
        domain: str,
        content: str,
    ) -> None:
        if not self._fts_enabled:
            return
        cleaned = (content or "").strip()
        if not cleaned:
            return
        try:
            with self._conn:
                self._conn.execute(
                    "DELETE FROM memory_fts WHERE source_type = ? AND source_id = ?",
                    (source_type, str(source_id)),
                )
                self._conn.execute(
                    """
                    INSERT INTO memory_fts (source_type, source_id, task_id, domain, content)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (source_type, str(source_id), task_id, domain, cleaned[:2000]),
                )
        except sqlite3.OperationalError:
            pass

    def search_memory_fts(
        self,
        query: str,
        *,
        source_types: Optional[tuple[str, ...]] = None,
        limit: int = 8,
        operator: str = "OR",
    ) -> list[dict[str, Any]]:
        """Rank stored memories by BM25 relevance using SQLite FTS5."""
        if not self._fts_enabled:
            return []
        fts_query = self._build_fts_query(query, operator=operator)
        if not fts_query:
            return []
        params: list[Any] = [fts_query]
        type_clause = ""
        if source_types:
            placeholders = ",".join("?" for _ in source_types)
            type_clause = f"AND source_type IN ({placeholders})"
            params.extend(source_types)
        params.append(max(1, min(int(limit), 100)))
        try:
            rows = self._conn.execute(
                f"""
                SELECT source_type, source_id, task_id, domain, content, bm25(memory_fts) AS rank
                FROM memory_fts
                WHERE memory_fts MATCH ? {type_clause}
                ORDER BY rank ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            return [
                {
                    "source_type": str(r["source_type"]),
                    "source_id": str(r["source_id"]),
                    "task_id": int(r["task_id"]) if r["task_id"] is not None else None,
                    "domain": str(r["domain"] or ""),
                    "content": str(r["content"] or ""),
                    "score": float(r["rank"]) if r["rank"] is not None else 0.0,
                }
                for r in rows
            ]
        except sqlite3.OperationalError:
            return []

    # ------------------------------------------------------------------
    # Site-Specific Playbooks (Learned From Past Tasks)
    # ------------------------------------------------------------------

    def upsert_site_playbook_tip(
        self,
        domain: str,
        tip: str,
        *,
        source_task_id: Optional[int] = None,
        success: bool = True,
    ) -> int:
        """Save or reinforce a concise reusable tip for a specific website domain."""
        norm_domain = self._extract_domain(domain)
        cleaned_tip = " ".join((tip or "").split()).strip()[:220]
        if not norm_domain or len(cleaned_tip) < 8:
            return 0
        now = _utc_now_iso()
        inc_success = 1 if success else 0
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO site_playbooks (
                    domain, tip, source_task_id, hit_count, success_count, created_at, updated_at
                )
                VALUES (?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(domain, tip) DO UPDATE SET
                    hit_count = site_playbooks.hit_count + 1,
                    success_count = site_playbooks.success_count + ?,
                    source_task_id = COALESCE(excluded.source_task_id, site_playbooks.source_task_id),
                    updated_at = excluded.updated_at
                """,
                (norm_domain, cleaned_tip, source_task_id, inc_success, now, now, inc_success),
            )
            row = self._conn.execute(
                "SELECT id FROM site_playbooks WHERE domain = ? AND tip = ? LIMIT 1",
                (norm_domain, cleaned_tip),
            ).fetchone()
            return int(row["id"]) if row is not None else 0

    def get_site_playbook(self, url_or_domain: str, limit: int = 5) -> list[dict[str, Any]]:
        """Return top learned playbook tips for the given URL or domain."""
        norm_domain = self._extract_domain(url_or_domain)
        if not norm_domain:
            return []
        rows = self._conn.execute(
            """
            SELECT id, domain, tip, source_task_id, hit_count, success_count, updated_at
            FROM site_playbooks
            WHERE domain = ?
            ORDER BY success_count DESC, hit_count DESC, updated_at DESC
            LIMIT ?
            """,
            (norm_domain, max(1, min(int(limit), 20))),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_site_playbooks(self, domain: str = "", limit: int = 30) -> list[dict[str, Any]]:
        """List saved site playbooks (optionally filtered by domain)."""
        norm_domain = self._extract_domain(domain) if domain.strip() else ""
        if norm_domain:
            return self.get_site_playbook(norm_domain, limit=limit)
        rows = self._conn.execute(
            """
            SELECT id, domain, tip, source_task_id, hit_count, success_count, updated_at
            FROM site_playbooks
            ORDER BY success_count DESC, updated_at DESC
            LIMIT ?
            """,
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        return [dict(r) for r in rows]

    def learn_playbook_from_task(
        self,
        task_id: int,
        url: str,
        summary: str,
        *,
        succeeded: bool = True,
    ) -> int:
        """Extract concise reusable tips from a finished task and reinforce the domain's playbook."""
        norm_domain = self._extract_domain(url)
        if not norm_domain:
            return 0
        saved_count = 0
        cleaned_summary = " ".join((summary or "").split()).strip()
        if cleaned_summary and len(cleaned_summary) >= 12:
            if self.upsert_site_playbook_tip(
                norm_domain,
                cleaned_summary[:220],
                source_task_id=task_id,
                success=succeeded,
            ):
                saved_count += 1

        notes = self.get_task_notes(task_id, limit=12)
        for note in notes:
            cat = str(note.get("category") or "").lower()
            content = str(note.get("content") or "").strip()
            if cat not in {"rule", "warning", "fact"}:
                continue
            if content.startswith(("Original goal:", "Completed step ", "Outcome:")):
                continue
            if self.upsert_site_playbook_tip(
                norm_domain,
                content[:220],
                source_task_id=task_id,
                success=succeeded,
            ):
                saved_count += 1
        return saved_count

    def _migrate_tasks_table(self) -> None:
        """Safely migrate legacy tasks tables to include stop_reason, conversation_id, and 'abandoned' status."""
        row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'"
        ).fetchone()
        if row is None:
            return
        ddl = str(row["sql"] or "")
        cols = {
            r["name"]
            for r in self._conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
        needs_stop_reason = "stop_reason" not in cols
        needs_abandoned = "'abandoned'" not in ddl
        needs_conv_id = "conversation_id" not in cols

        if not needs_stop_reason and not needs_abandoned:
            if needs_conv_id:
                with self._conn:
                    self._conn.execute(
                        "ALTER TABLE tasks ADD COLUMN conversation_id TEXT NOT NULL DEFAULT ''"
                    )
            return

        stop_expr = "COALESCE(stop_reason, '')" if "stop_reason" in cols else "''"
        conv_expr = "COALESCE(conversation_id, '')" if "conversation_id" in cols else "''"
        self._conn.execute("PRAGMA foreign_keys = OFF;")
        try:
            with self._conn:
                self._conn.executescript(
                    f"""
                    CREATE TABLE tasks_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        goal TEXT NOT NULL,
                        browser TEXT NOT NULL,
                        trust_mode TEXT NOT NULL,
                        status TEXT NOT NULL CHECK(status IN ('running','paused','cancelled','done','failed','abandoned')),
                        current_url TEXT NOT NULL DEFAULT '',
                        step_count INTEGER NOT NULL DEFAULT 0,
                        progress_summary TEXT NOT NULL DEFAULT '',
                        stop_reason TEXT NOT NULL DEFAULT '',
                        conversation_id TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    INSERT INTO tasks_new (
                        id, goal, browser, trust_mode, status, current_url,
                        step_count, progress_summary, stop_reason, conversation_id, created_at, updated_at
                    )
                    SELECT
                        id, goal, browser, trust_mode, status, current_url,
                        step_count, progress_summary, {stop_expr}, {conv_expr}, created_at, updated_at
                    FROM tasks;

                    DROP TABLE tasks;
                    ALTER TABLE tasks_new RENAME TO tasks;
                    """
                )
        finally:
            self._conn.execute("PRAGMA foreign_keys = ON;")

    def create_task(
        self,
        goal: str,
        browser: str,
        trust_mode: str,
        current_url: str = "",
        conversation_id: str = "",
    ) -> int:
        now = _utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO tasks (goal, browser, trust_mode, status, current_url, step_count, progress_summary, conversation_id, created_at, updated_at)
                VALUES (?, ?, ?, 'running', ?, 0, '', ?, ?, ?)
                """,
                (goal, browser, trust_mode, current_url, conversation_id, now, now),
            )
            tid = int(cur.lastrowid)
        self._index_fts("task", str(tid), tid, self._extract_domain(current_url), goal)
        return tid

    def get_task(self, task_id: int) -> Optional[dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row is not None else None

    def get_latest_resumable_task(self, min_task_id: Optional[int] = None) -> Optional[dict[str, Any]]:
        if min_task_id is not None:
            row = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE status IN ('running', 'paused', 'cancelled', 'failed')
                  AND id >= ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (min_task_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE status IN ('running', 'paused', 'cancelled', 'failed')
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
        return dict(row) if row is not None else None

    def abandon_task(self, task_id: int, reason: str = "Superseded by a new task") -> None:
        """Mark an unfinished task as abandoned so its context never bleeds into new tasks."""
        self.update_task(task_id, status="abandoned", stop_reason=reason)

    def get_resume_anchor(self, task_id: int) -> Optional[dict[str, Any]]:
        """Return the complete Resume Anchor snapshot for a task."""
        row = self.get_task(task_id)
        if row is None:
            return None
        return {
            "task_id": int(row["id"]),
            "goal": str(row["goal"]),
            "status": str(row["status"]),
            "step_count": int(row["step_count"]),
            "progress_summary": str(row.get("progress_summary") or ""),
            "last_url": str(row.get("current_url") or ""),
            "stop_reason": str(row.get("stop_reason") or ""),
            "updated_at": str(row.get("updated_at") or ""),
        }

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
        stop_reason: Optional[str] = None,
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
        if stop_reason is not None:
            fields.append("stop_reason = ?")
            values.append(stop_reason)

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
        if progress_summary is not None or stop_reason is not None or current_url is not None:
            row = self._conn.execute(
                "SELECT goal, progress_summary, stop_reason, current_url FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if row is not None:
                text = " ".join(
                    p for p in (row["goal"], row["progress_summary"], row["stop_reason"]) if p
                ).strip()
                self._index_fts(
                    "task",
                    str(task_id),
                    task_id,
                    self._extract_domain(row["current_url"]),
                    text,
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
            note_id = int(row["id"]) if row is not None else 0
        if note_id:
            self._index_fts("note", str(note_id), task_id, "", cleaned)
        return note_id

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
        new_fts_entries: list[tuple[int, str]] = []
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
                    new_fts_entries.append((int(cur.lastrowid), canonical))
            total_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM scraped_items WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            total = int(total_row["cnt"]) if total_row is not None else 0
        domain = self._extract_domain(source_url)
        for row_id, fts_text in new_fts_entries:
            self._index_fts("scraped", str(row_id), task_id, domain, fts_text)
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
            # Prefer BM25 relevance ranking via SQLite FTS5 (AND for precise explicit search), falling back to LIKE
            fts_task_hits = self.search_memory_fts(q, source_types=("task",), limit=bounded, operator="AND")
            if fts_task_hits:
                ordered_ids = [int(h["source_id"]) for h in fts_task_hits if h["source_id"].isdigit()]
                task_map: dict[int, sqlite3.Row] = {}
                if ordered_ids:
                    ph = ",".join("?" for _ in ordered_ids)
                    for r in self._conn.execute(
                        f"SELECT id, goal, status, step_count, progress_summary, updated_at FROM tasks WHERE id IN ({ph})",
                        tuple(ordered_ids),
                    ).fetchall():
                        task_map[int(r["id"])] = r
                task_rows = [task_map[i] for i in ordered_ids if i in task_map]
            else:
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

            fts_note_hits = self.search_memory_fts(q, source_types=("note",), limit=bounded, operator="AND")
            if fts_note_hits:
                note_ids = [int(h["source_id"]) for h in fts_note_hits if h["source_id"].isdigit()]
                note_map: dict[int, sqlite3.Row] = {}
                if note_ids:
                    ph = ",".join("?" for _ in note_ids)
                    for r in self._conn.execute(
                        f"SELECT id, task_id, category, content, created_at FROM task_notes WHERE id IN ({ph})",
                        tuple(note_ids),
                    ).fetchall():
                        note_map[int(r["id"])] = r
                note_rows = [note_map[i] for i in note_ids if i in note_map]
            else:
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

            fts_scraped_hits = self.search_memory_fts(q, source_types=("scraped",), limit=bounded, operator="AND")
            if fts_scraped_hits:
                sc_ids = [int(h["source_id"]) for h in fts_scraped_hits if h["source_id"].isdigit()]
                sc_map: dict[int, sqlite3.Row] = {}
                if sc_ids:
                    ph = ",".join("?" for _ in sc_ids)
                    for r in self._conn.execute(
                        f"SELECT id, task_id, source_url, data_json FROM scraped_items WHERE id IN ({ph})",
                        tuple(sc_ids),
                    ).fetchall():
                        sc_map[int(r["id"])] = r
                scraped_rows = [sc_map[i] for i in sc_ids if i in sc_map]
            else:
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

    # ------------------------------------------------------------------
    # Multi-LLM Profiles & Usage Stats (env_var pointer only; never raw keys)
    # ------------------------------------------------------------------

    def upsert_llm_profile(
        self,
        *,
        name: str,
        provider: str,
        model: str,
        base_url: str = "",
        env_var: str = "",
        supports_json_mode: bool = True,
        verified: bool = False,
        is_active: bool = False,
    ) -> None:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("LLM profile name cannot be empty.")
        now = _utc_now_iso()
        with self._conn:
            if is_active:
                self._conn.execute("UPDATE llm_profiles SET is_active = 0")
            self._conn.execute(
                """
                INSERT INTO llm_profiles (
                    name, provider, model, base_url, env_var,
                    supports_json_mode, verified, is_active, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    provider = excluded.provider,
                    model = excluded.model,
                    base_url = excluded.base_url,
                    env_var = excluded.env_var,
                    supports_json_mode = excluded.supports_json_mode,
                    verified = excluded.verified,
                    is_active = excluded.is_active
                """,
                (
                    cleaned_name,
                    provider.strip(),
                    model.strip(),
                    base_url.strip(),
                    env_var.strip(),
                    1 if supports_json_mode else 0,
                    1 if verified else 0,
                    1 if is_active else 0,
                    now,
                ),
            )

    def ensure_default_gemini_profile(self, model: str, *, has_key: bool) -> bool:
        """Auto-import GEMINI_API_KEY as 'gemini-main' (active) when llm_profiles is empty."""
        count = int(self._conn.execute("SELECT COUNT(*) FROM llm_profiles").fetchone()[0])
        if count > 0 or not has_key:
            return False
        self.upsert_llm_profile(
            name="gemini-main",
            provider="gemini",
            model=model,
            base_url="",
            env_var="GEMINI_API_KEY",
            supports_json_mode=True,
            verified=True,
            is_active=True,
        )
        return True

    def list_llm_profiles(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM llm_profiles
            ORDER BY is_active DESC, verified DESC, name ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def get_llm_profile(self, name: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM llm_profiles WHERE name = ?",
            (name.strip(),),
        ).fetchone()
        return dict(row) if row is not None else None

    def get_active_llm_profile(self) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM llm_profiles WHERE is_active = 1 LIMIT 1"
        ).fetchone()
        return dict(row) if row is not None else None

    def set_active_llm_profile(self, name: str) -> bool:
        existing = self.get_llm_profile(name)
        if existing is None:
            return False
        with self._conn:
            self._conn.execute("UPDATE llm_profiles SET is_active = 0")
            self._conn.execute(
                "UPDATE llm_profiles SET is_active = 1 WHERE name = ?",
                (name.strip(),),
            )
        return True

    def delete_llm_profile(self, name: str) -> bool:
        cleaned = name.strip()
        with self._conn:
            cur = self._conn.execute("DELETE FROM llm_profiles WHERE name = ?", (cleaned,))
            deleted = cur.rowcount > 0
            if deleted:
                active = self._conn.execute(
                    "SELECT name FROM llm_profiles WHERE is_active = 1 LIMIT 1"
                ).fetchone()
                if active is None:
                    nxt = self._conn.execute(
                        "SELECT name FROM llm_profiles ORDER BY verified DESC, name ASC LIMIT 1"
                    ).fetchone()
                    if nxt is not None:
                        self._conn.execute(
                            "UPDATE llm_profiles SET is_active = 1 WHERE name = ?",
                            (nxt["name"],),
                        )
        return deleted

    def record_llm_usage(
        self,
        *,
        profile_name: str,
        task_id: Optional[int],
        prompt_tokens: int,
        output_tokens: int,
        latency_ms: int,
        status: str,
    ) -> int:
        safe_status = status if status in {"ok", "rate_limited", "error"} else "error"
        now = _utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO llm_usage (
                    profile_name, task_id, prompt_tokens, output_tokens, latency_ms, status, timestamp
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_name.strip() or "default",
                    task_id,
                    max(0, int(prompt_tokens)),
                    max(0, int(output_tokens)),
                    max(0, int(latency_ms)),
                    safe_status,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def get_llm_usage_stats(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT
                profile_name,
                COUNT(*) AS calls,
                SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok_calls,
                SUM(CASE WHEN status = 'rate_limited' THEN 1 ELSE 0 END) AS rate_limited_calls,
                SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error_calls,
                COALESCE(SUM(prompt_tokens), 0) AS total_prompt_tokens,
                COALESCE(SUM(output_tokens), 0) AS total_output_tokens,
                CAST(ROUND(AVG(latency_ms)) AS INTEGER) AS avg_latency_ms
            FROM llm_usage
            GROUP BY profile_name
            ORDER BY calls DESC, profile_name ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Task Scratchpad (save_note / read_note across tabs)
    # ------------------------------------------------------------------

    def save_scratchpad_note(self, task_id: int, key: str, content: str) -> None:
        cleaned_key = key.strip()
        if not cleaned_key:
            raise ValueError("Scratchpad note key cannot be empty.")
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO scratchpad (task_id, note_key, content, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(task_id, note_key) DO UPDATE SET
                    content = excluded.content,
                    updated_at = excluded.updated_at
                """,
                (task_id, cleaned_key, content, now),
            )

    def read_scratchpad_note(self, task_id: int, key: str) -> Optional[str]:
        row = self._conn.execute(
            "SELECT content FROM scratchpad WHERE task_id = ? AND note_key = ?",
            (task_id, key.strip()),
        ).fetchone()
        return str(row["content"]) if row is not None else None

    def list_scratchpad_notes(self, task_id: int) -> dict[str, str]:
        rows = self._conn.execute(
            "SELECT note_key, content FROM scratchpad WHERE task_id = ? ORDER BY updated_at ASC",
            (task_id,),
        ).fetchall()
        return {str(r["note_key"]): str(r["content"]) for r in rows}

    # ------------------------------------------------------------------
    # Memory-Backed Reasoning Context (/reason)
    # ------------------------------------------------------------------

    def get_reasoning_context(
        self,
        *,
        task_id: int,
        goal: str,
        current_url: str = "",
        limit: int = 4,
    ) -> dict[str, Any]:
        """Retrieve concise memory-backed reasoning context for the active step.

        Combines:
        - Recent distinct step reasoning & outcomes from `action_history`
        - Current task `scratchpad` notes
        - Relevant past task summaries & notes matched by domain or goal keywords
        """
        # 1. Recent distinct reasoning from current task's action_history
        raw_rows = self._conn.execute(
            """
            SELECT step_num, reason, result, error_msg
            FROM action_history
            WHERE task_id = ? AND TRIM(COALESCE(reason, '')) != ''
            ORDER BY id DESC
            LIMIT ?
            """,
            (task_id, max(limit * 3, 12)),
        ).fetchall()
        recent_reasoning: list[dict[str, Any]] = []
        seen_reasons: set[str] = set()
        for row in raw_rows:
            reason_text = str(row["reason"] or "").strip()
            if not reason_text or reason_text in seen_reasons:
                continue
            seen_reasons.add(reason_text)
            recent_reasoning.append(
                {
                    "step_num": int(row["step_num"]),
                    "reason": reason_text[:180],
                    "result": str(row["result"] or "ok"),
                    "error_msg": str(row["error_msg"] or "")[:120],
                }
            )
            if len(recent_reasoning) >= limit:
                break
        recent_reasoning.reverse()

        # 2. Current task scratchpad notes (compact)
        raw_scratchpad = self.list_scratchpad_notes(task_id)
        scratchpad: dict[str, str] = {}
        for k, v in list(raw_scratchpad.items())[:6]:
            scratchpad[k] = v.strip()[:200]

        # 3. Site-Specific Playbook for the active domain
        domain = self._extract_domain(current_url)
        site_playbook = self.get_site_playbook(domain, limit=5) if domain else []

        # 4. Relevant past task summaries & lessons (BM25 FTS5 relevance over recency + domain boost)
        keywords = {
            tok
            for tok in re.findall(r"[a-z0-9]{4,}", (goal or "").lower())
            if tok not in _REASONING_STOPWORDS
        }

        fts_hits = self.search_memory_fts(
            goal,
            source_types=("task", "note", "message"),
            limit=max(limit * 3, 10),
        )
        fts_task_boost: dict[int, float] = {}
        relevant_memories: list[dict[str, Any]] = []
        for idx_rank, hit in enumerate(fts_hits):
            htid = hit.get("task_id")
            if htid is not None and htid != task_id:
                boost = max(1.0, 8.0 - idx_rank * 0.75)
                fts_task_boost[htid] = max(fts_task_boost.get(htid, 0.0), boost)
            if (
                hit["source_type"] in {"note", "message"}
                and htid != task_id
                and len(relevant_memories) < 3
                and not hit["content"].startswith(("Original goal:", "Completed step "))
            ):
                relevant_memories.append(
                    {
                        "source_type": hit["source_type"],
                        "task_id": htid,
                        "content": hit["content"][:180],
                    }
                )

        candidate_ids = list(fts_task_boost.keys())
        if candidate_ids:
            ph = ",".join("?" for _ in candidate_ids)
            past_rows = self._conn.execute(
                f"""
                SELECT id, goal, status, current_url, progress_summary, stop_reason
                FROM tasks
                WHERE id != ?
                  AND status IN ('done', 'failed', 'paused')
                  AND (TRIM(COALESCE(progress_summary, '')) != '' OR TRIM(COALESCE(stop_reason, '')) != '')
                  AND (id IN ({ph}) OR id IN (
                      SELECT id FROM tasks
                      WHERE id != ? AND status IN ('done', 'failed', 'paused')
                      ORDER BY id DESC LIMIT 25
                  ))
                """,
                (task_id, *candidate_ids, task_id),
            ).fetchall()
        else:
            past_rows = self._conn.execute(
                """
                SELECT id, goal, status, current_url, progress_summary, stop_reason
                FROM tasks
                WHERE id != ?
                  AND status IN ('done', 'failed', 'paused')
                  AND (TRIM(COALESCE(progress_summary, '')) != '' OR TRIM(COALESCE(stop_reason, '')) != '')
                ORDER BY id DESC
                LIMIT 25
                """,
                (task_id,),
            ).fetchall()

        scored_lessons: list[tuple[float, int, dict[str, Any]]] = []
        for row in past_rows:
            past_tid = int(row["id"])
            score = float(fts_task_boost.get(past_tid, 0.0))
            row_url = str(row["current_url"] or "").lower()
            if domain and domain in row_url:
                score += 4.0
            haystack = " ".join(
                [
                    str(row["goal"] or ""),
                    str(row["progress_summary"] or ""),
                    str(row["stop_reason"] or ""),
                ]
            ).lower()
            if keywords:
                overlap = sum(1 for kw in keywords if kw in haystack)
                score += overlap * 2.0
            if score <= 0:
                continue

            note_rows = self._conn.execute(
                """
                SELECT category, content
                FROM task_notes
                WHERE task_id = ?
                ORDER BY id DESC
                LIMIT 2
                """,
                (past_tid,),
            ).fetchall()
            notes = [f"[{n['category']}] {str(n['content'])[:160]}" for n in note_rows]
            scored_lessons.append(
                (
                    score,
                    past_tid,
                    {
                        "task_id": past_tid,
                        "status": str(row["status"] or ""),
                        "goal": str(row["goal"] or "")[:140],
                        "last_url": str(row["current_url"] or "")[:140],
                        "summary": str(row["progress_summary"] or "")[:200],
                        "stop_reason": str(row["stop_reason"] or "")[:140],
                        "notes": notes,
                    },
                )
            )

        scored_lessons.sort(key=lambda item: (item[0], item[1]), reverse=True)
        past_lessons = [item[2] for item in scored_lessons[: min(limit, 3)]]

        return {
            "site_playbook": site_playbook,
            "recent_reasoning": recent_reasoning,
            "scratchpad": scratchpad,
            "past_lessons": past_lessons,
            "relevant_memories": relevant_memories,
        }

    # ------------------------------------------------------------------
    # Saved Workflows / Shortcuts (/workflow & /run)
    # ------------------------------------------------------------------

    def save_workflow(
        self,
        *,
        name: str,
        goal: str,
        start_url: str = "",
        trust_mode: str = "",
    ) -> None:
        cleaned_name = name.strip().lower()
        if not cleaned_name:
            raise ValueError("Workflow name cannot be empty.")
        if not goal.strip():
            raise ValueError("Workflow goal cannot be empty.")
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO workflows (name, goal, start_url, trust_mode, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    goal = excluded.goal,
                    start_url = excluded.start_url,
                    trust_mode = excluded.trust_mode
                """,
                (cleaned_name, goal.strip(), start_url.strip(), trust_mode.strip().lower(), now),
            )

    def get_workflow(self, name: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM workflows WHERE name = ?",
            (name.strip().lower(),),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_workflows(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM workflows ORDER BY name ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_workflow(self, name: str) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM workflows WHERE name = ?",
                (name.strip().lower(),),
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Persistent Conversations ("1 Chat Session = 1 Continuous Brain")
    # ------------------------------------------------------------------

    def create_conversation(
        self,
        conversation_id: Optional[str] = None,
        title: str = "",
    ) -> str:
        cid = (conversation_id or "").strip() or uuid.uuid4().hex[:12]
        now = _utc_now_iso()
        cleaned_title = title.strip()[:120]
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO conversations (id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (cid, cleaned_title, now, now),
            )
        return cid

    def ensure_conversation(self, conversation_id: str, title: str = "") -> str:
        cid = conversation_id.strip() or uuid.uuid4().hex[:12]
        now = _utc_now_iso()
        cleaned_title = title.strip()[:120]
        with self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO conversations (id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (cid, cleaned_title, now, now),
            )
        return cid

    def get_conversation(self, conversation_id: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM conversations WHERE id = ?",
            (conversation_id.strip(),),
        ).fetchone()
        return dict(row) if row is not None else None

    def add_conversation_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        task_id: Optional[int] = None,
    ) -> int:
        cid = self.ensure_conversation(conversation_id)
        cleaned_role = role.strip().lower()
        if cleaned_role not in {"user", "assistant", "system"}:
            cleaned_role = "system"
        cleaned_content = (content or "").strip()
        if not cleaned_content:
            return 0
        now = _utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO conversation_messages (conversation_id, role, content, task_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cid, cleaned_role, cleaned_content, task_id, now),
            )
            if cleaned_role == "user":
                conv_row = self._conn.execute(
                    "SELECT title FROM conversations WHERE id = ?",
                    (cid,),
                ).fetchone()
                if conv_row is not None and not str(conv_row["title"] or "").strip():
                    auto_title = " ".join(cleaned_content.split())[:80]
                    self._conn.execute(
                        "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                        (auto_title, now, cid),
                    )
                else:
                    self._conn.execute(
                        "UPDATE conversations SET updated_at = ? WHERE id = ?",
                        (now, cid),
                    )
            else:
                self._conn.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (now, cid),
                )
            msg_id = int(cur.lastrowid)
        if cleaned_role in {"user", "assistant"}:
            self._index_fts("message", str(msg_id), task_id, "", cleaned_content)
        return msg_id

    def list_conversations(
        self,
        limit: int = 30,
        *,
        include_empty_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        having_clause = (
            "HAVING COUNT(m.id) > 0 OR c.id = ?"
            if include_empty_id
            else "HAVING COUNT(m.id) > 0"
        )
        params: tuple[Any, ...] = (include_empty_id.strip(), limit) if include_empty_id else (limit,)
        rows = self._conn.execute(
            f"""
            SELECT
                c.id,
                c.title,
                c.created_at,
                c.updated_at,
                COUNT(m.id) AS message_count,
                COALESCE(
                    (
                        SELECT content
                        FROM conversation_messages cm
                        WHERE cm.conversation_id = c.id
                        ORDER BY cm.id DESC
                        LIMIT 1
                    ),
                    ''
                ) AS preview
            FROM conversations c
            LEFT JOIN conversation_messages m ON m.conversation_id = c.id
            GROUP BY c.id
            {having_clause}
            ORDER BY c.updated_at DESC, c.created_at DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["title"] = str(item.get("title") or "").strip() or "New Conversation"
            item["preview"] = " ".join(str(item.get("preview") or "").split())[:100]
            item["message_count"] = int(item.get("message_count") or 0)
            results.append(item)
        return results

    def get_conversation_messages(
        self,
        conversation_id: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM (
                SELECT id, conversation_id, role, content, task_id, created_at
                FROM conversation_messages
                WHERE conversation_id = ?
                ORDER BY id DESC
                LIMIT ?
            ) sub
            ORDER BY id ASC
            """,
            (conversation_id.strip(), limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation_context(
        self,
        conversation_id: str,
        max_turns: int = 8,
    ) -> dict[str, Any]:
        """Return compact recent user/assistant turns + session facts for one continuous chat brain."""
        cid = (conversation_id or "").strip()
        if not cid:
            return {"messages": [], "session_facts": []}

        msg_rows = self._conn.execute(
            """
            SELECT * FROM (
                SELECT id, role, content, task_id, created_at
                FROM conversation_messages
                WHERE conversation_id = ? AND role IN ('user', 'assistant')
                ORDER BY id DESC
                LIMIT ?
            ) sub
            ORDER BY id ASC
            """,
            (cid, max(1, max_turns)),
        ).fetchall()
        messages = [
            {
                "role": str(r["role"]),
                "content": str(r["content"] or "")[:400],
                "task_id": r["task_id"],
            }
            for r in msg_rows
        ]

        fact_rows = self._conn.execute(
            """
            SELECT DISTINCT tn.category, tn.content
            FROM task_notes tn
            JOIN tasks t ON t.id = tn.task_id
            WHERE t.conversation_id = ?
              AND tn.category IN ('fact', 'rule')
              AND tn.content NOT LIKE 'Original goal:%'
            ORDER BY tn.id DESC
            LIMIT 8
            """,
            (cid,),
        ).fetchall()
        session_facts = [
            f"[{r['category']}] {str(r['content'] or '')[:180]}"
            for r in reversed(fact_rows)
            if str(r["content"] or "").strip()
        ]
        return {
            "messages": messages,
            "session_facts": session_facts,
        }

    def delete_conversation(self, conversation_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM conversations WHERE id = ?",
                (conversation_id.strip(),),
            )
            return cur.rowcount > 0

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
