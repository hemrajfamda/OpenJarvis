"""Persistent SQLite context memory for JARVIS // OS.

Stores conversation sessions, ordered message history (including tool-call
summaries), and user preferences so context survives server restarts.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "jarvis_memory.db"


def resolve_db_path() -> Path:
    """Resolve the SQLite database path from env or default data directory."""
    env_path = os.environ.get("JARVIS_DB_PATH", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return DEFAULT_DB_PATH


class MemoryStore:
    """Thread-safe SQLite store for sessions, messages, and preferences."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path).expanduser().resolve() if db_path else resolve_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT 'New Session',
                    summary TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('user', 'model', 'system')),
                    content TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_messages_session_id
                    ON messages(session_id, id);

                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )

    def ensure_session(self, session_id: str, title: str | None = None) -> dict[str, Any]:
        sid = (session_id or "default").strip()[:100] or "default"
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT session_id, title, summary, created_at, updated_at FROM sessions WHERE session_id = ?",
                (sid,),
            ).fetchone()
            if row:
                return dict(row)
            clean_title = (title or "Jarvis Session").strip()[:80]
            conn.execute(
                "INSERT INTO sessions(session_id, title, summary, created_at, updated_at) VALUES (?, ?, '', ?, ?)",
                (sid, clean_title, now, now),
            )
            return {
                "session_id": sid,
                "title": clean_title,
                "summary": "",
                "created_at": now,
                "updated_at": now,
            }

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        sid = (session_id or "default").strip()[:100] or "default"
        clean_role = "model" if role in ("assistant", "model", "jarvis") else role
        if clean_role not in ("user", "model", "system"):
            clean_role = "user"
        now = time.time()
        meta_str = json.dumps(metadata or {}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT title FROM sessions WHERE session_id = ?", (sid,)
            ).fetchone()
            if not row:
                auto_title = (content.strip()[:48] or "Jarvis Session") if clean_role == "user" else "Jarvis Session"
                conn.execute(
                    "INSERT INTO sessions(session_id, title, summary, created_at, updated_at) VALUES (?, ?, '', ?, ?)",
                    (sid, auto_title, now, now),
                )
            else:
                if row["title"] in ("Jarvis Session", "New Session") and clean_role == "user":
                    conn.execute(
                        "UPDATE sessions SET title = ?, updated_at = ? WHERE session_id = ?",
                        (content.strip()[:48] or row["title"], now, sid),
                    )
                else:
                    conn.execute(
                        "UPDATE sessions SET updated_at = ? WHERE session_id = ?",
                        (now, sid),
                    )
            cur = conn.execute(
                "INSERT INTO messages(session_id, role, content, metadata_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (sid, clean_role, content, meta_str, now),
            )
            return int(cur.lastrowid)

    def get_messages(self, session_id: str, limit: int = 24) -> list[dict[str, Any]]:
        sid = (session_id or "default").strip()[:100] or "default"
        lim = max(1, min(200, int(limit)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, session_id, role, content, metadata_json, created_at
                FROM (
                    SELECT * FROM messages WHERE session_id = ? ORDER BY id DESC LIMIT ?
                )
                ORDER BY id ASC
                """,
                (sid, lim),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                meta = json.loads(r["metadata_json"] or "{}")
            except Exception:
                meta = {}
            out.append(
                {
                    "id": r["id"],
                    "session_id": r["session_id"],
                    "role": r["role"],
                    "content": r["content"],
                    "metadata": meta,
                    "created_at": r["created_at"],
                }
            )
        return out

    def clear_session(self, session_id: str) -> int:
        sid = (session_id or "default").strip()[:100] or "default"
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
            conn.execute(
                "UPDATE sessions SET summary = '', updated_at = ? WHERE session_id = ?",
                (time.time(), sid),
            )
            return int(cur.rowcount)

    def list_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.session_id, s.title, s.updated_at, COUNT(m.id) AS message_count
                FROM sessions s
                LEFT JOIN messages m ON m.session_id = s.session_id
                GROUP BY s.session_id
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_preference(self, key: str, value: str) -> None:
        clean_key = (key or "").strip()[:80]
        if not clean_key:
            raise ValueError("Preference key cannot be empty.")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO preferences(key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (clean_key, str(value)[:2000], time.time()),
            )

    def get_preferences(self) -> dict[str, str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM preferences ORDER BY key ASC").fetchall()
        return {r["key"]: r["value"] for r in rows}

    def delete_preference(self, key: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM preferences WHERE key = ?", ((key or "").strip(),))
            return cur.rowcount > 0

    def build_gemini_history(self, session_id: str, limit: int = 16) -> list[dict[str, Any]]:
        """Format recent SQLite messages as Gemini API `contents` entries."""
        msgs = self.get_messages(session_id, limit=limit)
        history: list[dict[str, Any]] = []
        for m in msgs:
            role = m["role"]
            if role not in ("user", "model"):
                continue
            text = (m["content"] or "").strip()
            if not text:
                continue
            # Collapse consecutive same-role turns so Gemini never rejects history ordering.
            if history and history[-1]["role"] == role:
                history[-1]["parts"][0]["text"] += f"\n\n{text}"
            else:
                history.append({"role": role, "parts": [{"text": text}]})
        # Gemini expects history to start with a user message.
        while history and history[0]["role"] != "user":
            history.pop(0)
        return history

    def format_preferences_block(self) -> str:
        prefs = self.get_preferences()
        if not prefs:
            return ""
        lines = [f"- {k}: {v}" for k, v in prefs.items()]
        return "Saved User Preferences (Persistent Memory):\n" + "\n".join(lines)
