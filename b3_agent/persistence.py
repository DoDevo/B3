"""SQLite state store for B3 sessions, lineage and rules.

Original, standard-library-only implementation.  One local database
(default $B3_HOME/state.db or ~/.b3/state.db) holds:

* sessions   -- id, parent_id (lineage), title, model, metadata
* messages   -- ordered per session, role + content + metadata
* session_rules -- global (session_id NULL) or per-session rules,
  resolved in priority order; disabled rules are kept but skipped

Forking copies a session (optionally up to a message sequence) under a
new id whose parent is the source, so lineage stays queryable.
Imported ids containing control characters are refused.

Integration note: session.py/cli.py lanes should adopt StateDB behind
their existing APIs; this module intentionally does not edit them.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  parent_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
  title TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  created_at REAL NOT NULL,
  metadata TEXT NOT NULL DEFAULT '{}',
  UNIQUE(session_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);
CREATE TABLE IF NOT EXISTS session_rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  rule TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 0,
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  UNIQUE(session_id, name)
);
CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at REAL NOT NULL
);
"""

ROLES = {"system", "user", "assistant", "tool"}


def default_db_path() -> Path:
    home = os.environ.get("B3_HOME")
    return (Path(home) if home else Path.home() / ".b3") / "state.db"


def validate_session_id(session_id: str) -> str:
    sid = str(session_id).strip()
    if not sid or len(sid) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in sid):
        raise ValueError("invalid session id")
    return sid


def _loads(raw: str) -> dict:
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class StateDB:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_db_path()
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.path))
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass
        self._db.executescript(SCHEMA)
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "StateDB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- sessions -----------------------------------------------------
    def create_session(self, session_id: str | None = None, title: str = "",
                       model: str = "", parent_id: str | None = None,
                       metadata: dict | None = None) -> dict:
        sid = validate_session_id(session_id or uuid.uuid4().hex[:16])
        if parent_id is not None:
            parent_id = validate_session_id(parent_id)
            if parent_id == sid:
                raise ValueError("a session cannot be its own parent")
            if self.get_session(parent_id) is None:
                raise KeyError(f"parent session not found: {parent_id}")
        now = time.time()
        self._db.execute(
            "INSERT INTO sessions(id,parent_id,title,model,created_at,updated_at,metadata)"
            " VALUES(?,?,?,?,?,?,?)",
            (sid, parent_id, title, model, now, now, json.dumps(metadata or {})))
        self._db.commit()
        return self.get_session(sid)  # type: ignore[return-value]

    def get_session(self, session_id: str) -> dict | None:
        row = self._db.execute("SELECT * FROM sessions WHERE id=?",
                               (validate_session_id(session_id),)).fetchone()
        return self._session_dict(row) if row else None

    @staticmethod
    def _session_dict(row: sqlite3.Row) -> dict:
        data = dict(row)
        data["metadata"] = _loads(data["metadata"])
        return data

    def list_sessions(self, limit: int = 50, parent_id: str | None = None) -> list[dict]:
        if parent_id is None:
            rows = self._db.execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (int(limit),))
        else:
            rows = self._db.execute(
                "SELECT * FROM sessions WHERE parent_id=? ORDER BY updated_at DESC LIMIT ?",
                (validate_session_id(parent_id), int(limit)))
        return [self._session_dict(r) for r in rows]

    def rename_session(self, session_id: str, title: str) -> None:
        cur = self._db.execute("UPDATE sessions SET title=?, updated_at=? WHERE id=?",
                               (title, time.time(), validate_session_id(session_id)))
        self._db.commit()
        if cur.rowcount == 0:
            raise KeyError(session_id)

    def delete_session(self, session_id: str) -> bool:
        sid = validate_session_id(session_id)
        self._db.execute("UPDATE sessions SET parent_id=NULL WHERE parent_id=?", (sid,))
        cur = self._db.execute("DELETE FROM sessions WHERE id=?", (sid,))
        self._db.commit()
        return cur.rowcount > 0

    def ancestors(self, session_id: str) -> list[dict]:
        """Lineage from root down to (excluding) this session; cycle-safe."""
        chain, seen, current = [], set(), self.get_session(session_id)
        if current is None:
            raise KeyError(session_id)
        parent = current["parent_id"]
        while parent and parent not in seen:
            seen.add(parent)
            row = self.get_session(parent)
            if row is None:
                break
            chain.append(row)
            parent = row["parent_id"]
        return list(reversed(chain))

    def descendants(self, session_id: str) -> list[dict]:
        root = validate_session_id(session_id)
        rows = self._db.execute(
            "WITH RECURSIVE tree(id) AS (SELECT id FROM sessions WHERE parent_id=? "
            "UNION ALL SELECT s.id FROM sessions s JOIN tree t ON s.parent_id=t.id) "
            "SELECT s.* FROM sessions s JOIN tree ON s.id=tree.id ORDER BY s.created_at",
            (root,))
        return [self._session_dict(r) for r in rows]

    def fork_session(self, session_id: str, new_id: str | None = None,
                     up_to_seq: int | None = None, title: str | None = None) -> dict:
        source = self.get_session(session_id)
        if source is None:
            raise KeyError(session_id)
        fork = self.create_session(new_id, title if title is not None else source["title"],
                                   source["model"], parent_id=source["id"],
                                   metadata={**source["metadata"], "forked_from": source["id"]})
        for msg in self.get_messages(session_id):
            if up_to_seq is not None and msg["seq"] > up_to_seq:
                break
            self.add_message(fork["id"], msg["role"], msg["content"], msg["metadata"])
        return fork

    # -- messages -----------------------------------------------------
    def add_message(self, session_id: str, role: str, content: str,
                    metadata: dict | None = None) -> int:
        sid = validate_session_id(session_id)
        if role not in ROLES:
            raise ValueError(f"unknown role: {role}")
        if self.get_session(sid) is None:
            raise KeyError(sid)
        row = self._db.execute("SELECT COALESCE(MAX(seq),0)+1 AS nxt FROM messages "
                               "WHERE session_id=?", (sid,)).fetchone()
        seq = int(row["nxt"])
        now = time.time()
        self._db.execute(
            "INSERT INTO messages(session_id,seq,role,content,created_at,metadata)"
            " VALUES(?,?,?,?,?,?)",
            (sid, seq, role, str(content), now, json.dumps(metadata or {})))
        self._db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
        self._db.commit()
        return seq

    def get_messages(self, session_id: str, limit: int | None = None) -> list[dict]:
        sid = validate_session_id(session_id)
        sql = "SELECT * FROM messages WHERE session_id=? ORDER BY seq"
        params: list[Any] = [sid]
        if limit is not None:
            sql = ("SELECT * FROM (SELECT * FROM messages WHERE session_id=? "
                   "ORDER BY seq DESC LIMIT ?) ORDER BY seq")
            params.append(int(limit))
        out = []
        for row in self._db.execute(sql, params):
            data = dict(row)
            data["metadata"] = _loads(data["metadata"])
            out.append(data)
        return out

    def search_messages(self, query: str, limit: int = 20) -> list[dict]:
        rows = self._db.execute(
            "SELECT * FROM messages WHERE content LIKE ? ESCAPE '\\' "
            "ORDER BY created_at DESC LIMIT ?",
            ("%" + query.replace("\\", "\\\\").replace("%", "\\%") + "%", int(limit)))
        return [dict(r) for r in rows]

    # -- session rules --------------------------------------------------
    def set_rule(self, name: str, rule: str, session_id: str | None = None,
                 priority: int = 0, enabled: bool = True) -> None:
        sid = validate_session_id(session_id) if session_id else None
        if sid and self.get_session(sid) is None:
            raise KeyError(sid)
        if not name.strip() or not rule.strip():
            raise ValueError("rule name and text are required")
        # SQLite UNIQUE treats NULLs as distinct, so replace manually.
        self._db.execute("DELETE FROM session_rules WHERE name=? AND session_id IS ?",
                         (name, sid))
        self._db.execute(
            "INSERT INTO session_rules(session_id,name,rule,priority,enabled,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (sid, name, rule, int(priority), 1 if enabled else 0, time.time()))
        self._db.commit()

    def resolve_rules(self, session_id: str | None = None) -> list[dict]:
        """Enabled global + session rules, priority order; session wins ties
        and overrides a global rule of the same name."""
        sid = validate_session_id(session_id) if session_id else None
        rows = self._db.execute(
            "SELECT * FROM session_rules WHERE enabled=1 AND "
            "(session_id IS NULL OR session_id=?) ORDER BY priority, id", (sid,))
        by_name: dict[str, dict] = {}
        for row in rows:
            data = dict(row)
            existing = by_name.get(data["name"])
            if existing is None or data["session_id"] is not None:
                by_name[data["name"]] = data
        return sorted(by_name.values(), key=lambda r: (r["priority"], r["id"]))

    def delete_rule(self, name: str, session_id: str | None = None) -> bool:
        sid = validate_session_id(session_id) if session_id else None
        cur = self._db.execute("DELETE FROM session_rules WHERE name=? AND session_id IS ?",
                               (name, sid))
        self._db.commit()
        return cur.rowcount > 0

    # -- export / import / kv ------------------------------------------
    def export_session(self, session_id: str) -> dict:
        session = self.get_session(session_id)
        if session is None:
            raise KeyError(session_id)
        return {"session": session, "messages": self.get_messages(session_id),
                "rules": [r for r in self.resolve_rules(session_id) if r["session_id"]]}

    def import_session(self, payload: dict, new_id: str | None = None) -> dict:
        raw = payload.get("session") or {}
        sid = validate_session_id(new_id or raw.get("id") or uuid.uuid4().hex[:16])
        if self.get_session(sid) is not None:
            raise ValueError(f"session already exists: {sid}")
        parent = raw.get("parent_id")
        if parent and self.get_session(parent) is None:
            parent = None  # lineage to a missing parent is dropped, not faked
        session = self.create_session(sid, raw.get("title", ""), raw.get("model", ""),
                                      parent_id=parent, metadata=raw.get("metadata") or {})
        for msg in payload.get("messages") or []:
            if msg.get("role") in ROLES:
                self.add_message(sid, msg["role"], str(msg.get("content", "")),
                                 msg.get("metadata") or {})
        for rule in payload.get("rules") or []:
            self.set_rule(str(rule["name"]), str(rule["rule"]), session_id=sid,
                          priority=int(rule.get("priority", 0)))
        return session

    def kv_set(self, key: str, value: Any) -> None:
        self._db.execute("INSERT INTO kv(key,value,updated_at) VALUES(?,?,?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                         "updated_at=excluded.updated_at",
                         (key, json.dumps(value), time.time()))
        self._db.commit()

    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default


# -- audit additions: integrity, backup, stats, truncate, metadata --
def db_integrity(db: StateDB) -> str:
    row = db._db.execute("PRAGMA integrity_check").fetchone()
    return row[0] if row else "unknown"


def db_stats(db: StateDB) -> dict:
    counts = {}
    for table in ("sessions", "messages", "session_rules", "kv"):
        counts[table] = db._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    counts["roots"] = db._db.execute("SELECT COUNT(*) FROM sessions WHERE parent_id IS NULL").fetchone()[0]
    counts["integrity"] = db_integrity(db)
    return counts


def backup_db(db: StateDB, dest) -> Path:
    out = Path(dest)
    out.parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(str(out))
    try:
        db._db.backup(target)
    finally:
        target.close()
    return out


def truncate_messages(db: StateDB, session_id: str, keep_last: int) -> int:
    sid = validate_session_id(session_id)
    keep = max(0, int(keep_last))
    cur = db._db.execute("DELETE FROM messages WHERE session_id=? AND seq NOT IN (SELECT seq FROM messages WHERE session_id=? ORDER BY seq DESC LIMIT ?)", (sid, sid, keep))
    db._db.commit()
    return cur.rowcount


def update_session_metadata(db: StateDB, session_id: str, patch: dict) -> dict:
    session = db.get_session(session_id)
    if session is None:
        raise KeyError(session_id)
    merged = {**session["metadata"], **(patch or {})}
    db._db.execute("UPDATE sessions SET metadata=?, updated_at=? WHERE id=?", (json.dumps(merged), time.time(), session["id"]))
    db._db.commit()
    return merged


def vacuum_db(db: StateDB) -> None:
    db._db.commit()
    db._db.execute("VACUUM")
