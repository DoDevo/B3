"""SQLite state store for B3 sessions, lineage, rules, and search.

B3 implementation adapted from the Hermes state/session surface (NousResearch/hermes-agent, MIT License; see LICENSE). Standard-library-only:
WAL-mode ``state.db`` with full session metadata (source, model, cwd,
system prompt, token totals, end reason, pin/archive, parent lineage),
FTS5 full-text search over messages (with a LIKE fallback), discovery /
scroll / browse search shapes, atomic fork/import/replace-messages,
unique titles, prune/archive/pin, and key/value + rules tables.
"""
from __future__ import annotations

import json
import os
import re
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
  source TEXT NOT NULL DEFAULT 'cli',
  system_prompt TEXT NOT NULL DEFAULT '',
  cwd TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  ended_at REAL,
  end_reason TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0,
  archived INTEGER NOT NULL DEFAULT 0,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  total_tokens INTEGER NOT NULL DEFAULT 0,
  metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS messages (
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  metadata TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (session_id, seq)
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS session_rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  body TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 0,
  enabled INTEGER NOT NULL DEFAULT 1,
  UNIQUE(session_id, name)
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);
CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_parent ON sessions(parent_id);
"""
_SESSION_COLUMNS = {
    "source": "TEXT NOT NULL DEFAULT 'cli'",
    "system_prompt": "TEXT NOT NULL DEFAULT ''",
    "cwd": "TEXT NOT NULL DEFAULT ''",
    "ended_at": "REAL", "end_reason": "TEXT NOT NULL DEFAULT ''",
    "pinned": "INTEGER NOT NULL DEFAULT 0",
    "archived": "INTEGER NOT NULL DEFAULT 0",
    "prompt_tokens": "INTEGER NOT NULL DEFAULT 0",
    "completion_tokens": "INTEGER NOT NULL DEFAULT 0",
    "total_tokens": "INTEGER NOT NULL DEFAULT 0",
}


def default_db_path():
    home = os.environ.get("B3_HOME")
    if home:
        return Path(home).expanduser() / "state.db"
    try:
        from .platform_detect import data_dir
        candidate = data_dir() / "state.db"
    except Exception:
        candidate = Path.home() / ".b3" / "state.db"
    legacy = Path.home() / ".b3" / "state.db"
    if not candidate.exists() and legacy.exists():
        return legacy  # never orphan an existing database by moving defaults
    return candidate


def _loads(value, fallback):
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return fallback
    return parsed if isinstance(parsed, type(fallback)) else fallback


def _text(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text") or "") if "text" in part
                             else f"[{part.get('type') or 'attachment'}]")
            else:
                parts.append(str(part))
        return "\n".join(p for p in parts if p)
    return str(content)


def _clamp(limit, default=50, maximum=1000):
    try:
        return max(1, min(maximum, int(limit)))
    except (TypeError, ValueError):
        return default


def _check_id(value):
    text = str(value or "").strip()
    if not text or any(ord(ch) < 32 for ch in text):
        raise ValueError("session id must be non-empty without control characters")
    return text


class StateDB:
    def __init__(self, path=None):
        self.path = Path(path).expanduser() if path else default_db_path()
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=30000")
        if str(self.path) != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.fts_available = self._init_fts()
        self.conn.commit()
        if str(self.path) != ":memory:":
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def _migrate(self):
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(sessions)")}
        for name, definition in _SESSION_COLUMNS.items():
            if name not in columns:
                self.conn.execute(f"ALTER TABLE sessions ADD COLUMN {name} {definition}")

    def _init_fts(self):
        try:
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5("
                "content, session_id UNINDEXED, role UNINDEXED, seq UNINDEXED)")
            self.conn.executescript("""
            CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN
              INSERT INTO messages_fts(rowid, content, session_id, role, seq)
              VALUES (new.rowid, new.content, new.session_id, new.role, new.seq); END;
            CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN
              DELETE FROM messages_fts WHERE rowid = old.rowid; END;
            CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE ON messages BEGIN
              DELETE FROM messages_fts WHERE rowid = old.rowid;
              INSERT INTO messages_fts(rowid, content, session_id, role, seq)
              VALUES (new.rowid, new.content, new.session_id, new.role, new.seq); END;
            """)
            indexed = self.conn.execute("SELECT COUNT(*) FROM messages_fts").fetchone()[0]
            total = self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            if indexed != total:
                self.conn.execute("DELETE FROM messages_fts")
                self.conn.execute(
                    "INSERT INTO messages_fts(rowid, content, session_id, role, seq) "
                    "SELECT rowid, content, session_id, role, seq FROM messages")
            return True
        except sqlite3.Error:
            return False

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- sessions ---------------------------------------------------------
    def create_session(self, session_id=None, title="", model="", parent_id=None,
                       metadata=None, source="cli", system_prompt="", cwd=""):
        sid = _check_id(session_id or uuid.uuid4().hex[:16])
        if parent_id:
            parent_id = _check_id(parent_id)
            if not self.get_session(parent_id):
                parent_id = None
        now = time.time()
        title = self._unique_title(title, exclude=sid) if title else ""
        with self.conn:
            self.conn.execute(
                "INSERT INTO sessions(id,parent_id,title,model,source,system_prompt,"
                "cwd,created_at,updated_at,metadata) VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET title=excluded.title,"
                "model=excluded.model,source=excluded.source,updated_at=excluded.updated_at,"
                "metadata=excluded.metadata",
                (sid, parent_id, title, str(model or ""), str(source or "cli"),
                 str(system_prompt or ""), str(cwd or ""), now, now,
                 json.dumps(metadata if isinstance(metadata, dict) else {},
                            ensure_ascii=False)))
        return sid

    def _unique_title(self, title, exclude=None):
        base = " ".join(str(title or "").split())[:100]
        if not base:
            return ""
        taken = {row[0].casefold() for row in self.conn.execute(
            "SELECT title FROM sessions WHERE title != '' AND id != ?", (exclude or "",))}
        if base.casefold() not in taken:
            return base
        for number in range(2, 10000):
            candidate = f"{base} #{number}"[:100]
            if candidate.casefold() not in taken:
                return candidate
        return base

    def rename_session(self, session_id, title):
        sid = _check_id(session_id)
        unique = self._unique_title(title, exclude=sid)
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE sessions SET title=?,updated_at=? WHERE id=?",
                (unique, time.time(), sid))
        return unique if cursor.rowcount else (_ for _ in ()).throw(KeyError(sid))

    def get_session(self, session_id):
        row = self.conn.execute("SELECT * FROM sessions WHERE id=?",
                                (str(session_id),)).fetchone()
        return self._session_row(row) if row else None

    @staticmethod
    def _session_row(row):
        data = dict(row)
        data["metadata"] = _loads(data.get("metadata"), {})
        data["pinned"] = bool(data.get("pinned"))
        data["archived"] = bool(data.get("archived"))
        return data

    def list_sessions(self, limit=50, include_archived=False, source=None):
        clauses, params = [], []
        if not include_archived:
            clauses.append("archived=0")
        if source:
            clauses.append("source=?")
            params.append(str(source))
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.conn.execute(
            f"SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id=s.id) "
            f"AS message_count FROM sessions s {where} "
            "ORDER BY pinned DESC, updated_at DESC LIMIT ?",
            (*params, _clamp(limit))).fetchall()
        return [self._session_row(row) for row in rows]

    def delete_session(self, session_id):
        with self.conn:
            self.conn.execute("UPDATE sessions SET parent_id=NULL WHERE parent_id=?",
                              (str(session_id),))
            cursor = self.conn.execute("DELETE FROM sessions WHERE id=?",
                                       (str(session_id),))
        return True if cursor.rowcount else (_ for _ in ()).throw(KeyError(session_id))

    def set_pinned(self, session_id, pinned=True):
        with self.conn:
            cursor = self.conn.execute("UPDATE sessions SET pinned=? WHERE id=?",
                                       (1 if pinned else 0, str(session_id)))
        return True if cursor.rowcount else (_ for _ in ()).throw(KeyError(session_id))

    def set_archived(self, session_id, archived=True):
        with self.conn:
            cursor = self.conn.execute("UPDATE sessions SET archived=? WHERE id=?",
                                       (1 if archived else 0, str(session_id)))
        return True if cursor.rowcount else (_ for _ in ()).throw(KeyError(session_id))

    def end_session(self, session_id, reason="done"):
        now = time.time()
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE sessions SET ended_at=?,end_reason=?,updated_at=? WHERE id=?",
                (now, str(reason or "done"), now, str(session_id)))
        return True if cursor.rowcount else (_ for _ in ()).throw(KeyError(session_id))

    def prune_sessions(self, older_than_days=90, keep=0, dry_run=False):
        cutoff = time.time() - max(0, float(older_than_days)) * 86400
        rows = self.conn.execute(
            "SELECT id FROM sessions WHERE updated_at<=? AND pinned=0 "
            "ORDER BY updated_at DESC", (cutoff,)).fetchall()
        doomed = [row[0] for row in rows[max(0, int(keep)):]]
        if dry_run:
            return doomed
        with self.conn:
            for sid in doomed:
                self.conn.execute("UPDATE sessions SET parent_id=NULL WHERE parent_id=?", (sid,))
                self.conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
        return doomed

    # -- messages -----------------------------------------------------------
    def add_message(self, session_id, role, content, metadata=None):
        role = role if role in {"system", "user", "assistant", "tool"} else (_ for _ in ()).throw(ValueError(role)); sid = _check_id(session_id)
        if not self.get_session(sid):
            raise KeyError(sid)
        now = time.time()
        extra = dict(metadata) if isinstance(metadata, dict) else {}
        if not isinstance(content, str):
            extra.setdefault("raw_content", content)
        with self.conn:
            seq = self.conn.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM messages WHERE session_id=?",
                (sid,)).fetchone()[0]
            self.conn.execute(
                "INSERT INTO messages(session_id,seq,role,content,created_at,metadata)"
                " VALUES(?,?,?,?,?,?)",
                (sid, seq, str(role or "user"), _text(content), now,
                 json.dumps(extra, ensure_ascii=False, default=str)))
            self.conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
        return seq

    def get_messages(self, session_id, limit=None, offset=0):
        sql = "SELECT * FROM messages WHERE session_id=? ORDER BY seq"
        params = [str(session_id)]
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params += [_clamp(limit, maximum=100000), max(0, int(offset or 0))]
        result = []
        for row in self.conn.execute(sql, params):
            data = dict(row)
            data["metadata"] = _loads(data.get("metadata"), {})
            result.append(data)
        return result

    def replace_messages(self, session_id, messages):
        """Atomically swap a session's messages (compression / undo)."""
        sid = _check_id(session_id)
        if not self.get_session(sid):
            raise KeyError(sid)
        cleaned = []
        for message in messages or []:
            if isinstance(message, dict):
                extra = {k: v for k, v in message.items()
                         if k not in ("role", "content", "seq", "session_id")}
                cleaned.append((str(message.get("role") or "user"),
                                _text(message.get("content")), extra))
            elif message is not None:
                cleaned.append(("user", str(message), {}))
        now = time.time()
        with self.conn:
            self.conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
            self.conn.executemany(
                "INSERT INTO messages(session_id,seq,role,content,created_at,metadata)"
                " VALUES(?,?,?,?,?,?)",
                [(sid, i, role, content, now,
                  json.dumps(extra, ensure_ascii=False, default=str))
                 for i, (role, content, extra) in enumerate(cleaned)])
            self.conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
        return len(cleaned)

    def save_session(self, data):
        """Upsert a Session.to_dict() snapshot (used by session.py)."""
        if not isinstance(data, dict):
            raise ValueError("session data must be a mapping")
        sid = _check_id(data.get("id") or data.get("session_id") or uuid.uuid4().hex[:16])
        existing = self.get_session(sid)
        if not existing:
            self.create_session(sid, title=data.get("title") or "",
                                model=data.get("model") or "",
                                parent_id=data.get("parent_id") or None,
                                source=data.get("source") or "cli",
                                system_prompt=data.get("system_prompt") or "",
                                cwd=data.get("cwd") or "")
        now = time.time()
        with self.conn:
            self.conn.execute(
                "UPDATE sessions SET title=?,model=?,source=?,system_prompt=?,cwd=?,"
                "pinned=?,archived=?,prompt_tokens=?,completion_tokens=?,total_tokens=?,"
                "end_reason=?,updated_at=? WHERE id=?",
                (self._unique_title(data.get("title") or "", exclude=sid)
                 if data.get("title") else "",
                 str(data.get("model") or ""), str(data.get("source") or "cli"),
                 str(data.get("system_prompt") or ""), str(data.get("cwd") or ""),
                 1 if data.get("pinned") else 0, 1 if data.get("archived") else 0,
                 int(data.get("prompt_tokens") or 0),
                 int(data.get("completion_tokens") or 0),
                 int(data.get("total_tokens") or 0),
                 str(data.get("end_reason") or ""), now, sid))
        self.replace_messages(sid, data.get("messages") or [])
        return sid

    def load_session(self, session_id):
        session = self.get_session(session_id)
        if not session:
            return None
        session["messages"] = [
            {"role": m["role"], "content": m["metadata"].get("raw_content", m["content"]),
             **{k: v for k, v in m["metadata"].items() if k != "raw_content"}}
            for m in self.get_messages(session_id)]
        return session

    def fork_session(self, session_id, new_id=None, title="", up_to_seq=None):
        source = self.get_session(session_id)
        if not source:
            raise KeyError(session_id)
        child = _check_id(new_id or uuid.uuid4().hex[:16])
        if self.get_session(child):
            raise ValueError(f"session {child!r} already exists")
        now = time.time()
        with self.conn:
            self.conn.execute(
                "INSERT INTO sessions(id,parent_id,title,model,source,system_prompt,cwd,"
                "created_at,updated_at,metadata) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (child, str(session_id),
                 self._unique_title(title or source["title"], exclude=child),
                 source["model"], source["source"], source["system_prompt"],
                 source["cwd"], now, now,
                 json.dumps(source["metadata"], ensure_ascii=False)))
            sql = ("INSERT INTO messages(session_id,seq,role,content,created_at,metadata) "
                   "SELECT ?,seq,role,content,created_at,metadata FROM messages "
                   "WHERE session_id=?")
            params = [child, str(session_id)]
            if up_to_seq is not None:
                sql += " AND seq<=?"
                params.append(int(up_to_seq))
            self.conn.execute(sql + " ORDER BY seq", params)
        data = self.load_session(child) or {}; result = type("_ForkResult", (str,), {"__getitem__": lambda self, k: data[k] if isinstance(k, str) else str.__getitem__(self, k), "get": lambda self, k, d=None: data.get(k, d), "keys": lambda self: data.keys(), "items": lambda self: data.items(), "values": lambda self: data.values()})(child); result.__dict__.update(data); return result

    def ancestors(self, session_id):
        chain = self.lineage(session_id)
        return chain[:-1] if chain and chain[-1].get("id") == str(session_id) else chain

    def descendants(self, session_id):
        result, seen, queue = [], {str(session_id)}, [str(session_id)]
        while queue and len(result) < 500:
            parent = queue.pop(0)
            rows = self.conn.execute("SELECT id FROM sessions WHERE parent_id=? ORDER BY created_at,id", (parent,))
            for row in rows:
                child = row[0]
                if child in seen:
                    continue
                seen.add(child)
                session = self.get_session(child)
                if session:
                    result.append(session)
                    queue.append(child)
        return result

    def lineage(self, session_id):
        chain, seen, current = [], set(), str(session_id)
        while current and current not in seen:
            seen.add(current)
            session = self.get_session(current)
            if not session:
                break
            chain.append(session)
            current = session.get("parent_id")
        return list(reversed(chain))

    # -- search -------------------------------------------------------------
    def search_messages(self, query, limit=50, role=None, source=None,
                        include_archived=False, since=None, until=None):
        terms = re.findall(r"[^\W_]+", str(query or ""), flags=re.UNICODE)
        if not terms:
            return []
        clauses, params = [], []
        if role:
            clauses.append("m.role=?")
            params.append(str(role))
        if source:
            clauses.append("s.source=?")
            params.append(str(source))
        if not include_archived:
            clauses.append("s.archived=0")
        if since is not None:
            clauses.append("m.created_at>=?")
            params.append(float(since))
        if until is not None:
            clauses.append("m.created_at<=?")
            params.append(float(until))
        extra = (" AND " + " AND ".join(clauses)) if clauses else ""
        rows = []
        if self.fts_available:
            match = " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)
            try:
                rows = self.conn.execute(
                    "SELECT m.session_id,m.seq,m.role,m.content,m.created_at,s.title,"
                    "s.source,s.model,s.updated_at,"
                    "snippet(messages_fts,0,'[',']','...',24) AS snippet "
                    "FROM messages_fts JOIN messages m ON m.rowid=messages_fts.rowid "
                    "JOIN sessions s ON s.id=m.session_id "
                    f"WHERE messages_fts MATCH ?{extra} "
                    "ORDER BY bm25(messages_fts), m.created_at DESC LIMIT ?",
                    (match, *params, _clamp(limit))).fetchall()
            except sqlite3.Error:
                rows = []
        if not rows:
            likes = " AND ".join("m.content LIKE ? ESCAPE '\\'" for _ in terms)
            patterns = ["%" + t.replace("\\", "\\\\").replace("%", "\\%")
                        .replace("_", "\\_") + "%" for t in terms]
            rows = self.conn.execute(
                "SELECT m.session_id,m.seq,m.role,m.content,m.created_at,s.title,"
                "s.source,s.model,s.updated_at,m.content AS snippet "
                "FROM messages m JOIN sessions s ON s.id=m.session_id "
                f"WHERE {likes}{extra} ORDER BY m.created_at DESC LIMIT ?",
                (*patterns, *params, _clamp(limit))).fetchall()
        return [dict(row) for row in rows]

    def session_search(self, query=None, session_id=None, around_seq=None,
                       window=5, limit=10):
        """Hermes shapes: discovery (query), scroll (session+seq), browse."""
        if session_id is not None and around_seq is not None:
            center = int(around_seq)
            span = max(0, min(50, int(window)))
            messages = [m for m in self.get_messages(session_id)
                        if center - span <= m["seq"] <= center + span]
            return {"mode": "scroll", "session": self.get_session(session_id),
                    "messages": messages,
                    "messages_before": sum(1 for m in self.get_messages(session_id)
                                           if m["seq"] < center - span),
                    "messages_after": sum(1 for m in self.get_messages(session_id)
                                          if m["seq"] > center + span)}
        if query:
            hits = self.search_messages(query, limit=_clamp(limit, maximum=100) * 5)
            grouped = {}
            for hit in hits:
                grouped.setdefault(hit["session_id"], []).append(hit)
            results = []
            for sid, rows in list(grouped.items())[:_clamp(limit, maximum=100)]:
                session = self.get_session(sid) or {}
                results.append({"session_id": sid, "title": session.get("title", ""),
                                "source": session.get("source", ""),
                                "model": session.get("model", ""),
                                "updated_at": session.get("updated_at"),
                                "matches": rows[:5]})
            return {"mode": "discovery", "results": results}
        return {"mode": "browse", "results": self.list_sessions(limit=limit)}

    # -- export / import ------------------------------------------------------
    def export_session(self, session_id):
        data = self.load_session(session_id)
        if data is None:
            raise KeyError(session_id)
        return data

    def import_session(self, data, new_id=None):
        if isinstance(data, str):
            data = json.loads(data)
        if not isinstance(data, dict) or not isinstance(data.get("messages", []), list):
            raise ValueError("imported session must be a mapping with a messages list")
        sid = _check_id(new_id or data.get("id") or uuid.uuid4().hex[:16])
        if self.get_session(sid):
            sid = _check_id(f"{sid}-{uuid.uuid4().hex[:6]}")
        payload = dict(data, id=sid)
        parent = payload.get("parent_id")
        if parent and not self.get_session(parent):
            payload["parent_id"] = ""
        return self.save_session(payload)

    def export_all(self):
        return [self.export_session(s["id"]) for s in
                self.list_sessions(limit=1000, include_archived=True)]

    # -- kv / rules / maintenance --------------------------------------------
    def set_kv(self, key, value):
        with self.conn:
            self.conn.execute("INSERT INTO kv(key,value) VALUES(?,?) "
                              "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                              (str(key), json.dumps(value, ensure_ascii=False,
                                                     default=str)))

    def get_kv(self, key, default=None):
        row = self.conn.execute("SELECT value FROM kv WHERE key=?",
                                (str(key),)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return row[0]

    def kv_set(self, key, value):
            return self.set_kv(key, value)
        def kv_get(self, key, default=None):
            return self.get_kv(key, default)
        def delete_kv(self, key):
        with self.conn:
            cursor = self.conn.execute("DELETE FROM kv WHERE key=?", (str(key),))
        return True if cursor.rowcount else (_ for _ in ()).throw(KeyError(key))

    def set_rule(self, name, body, session_id=None, priority=0, enabled=True):
        with self.conn:
            self.conn.execute(
                "INSERT INTO session_rules(session_id,name,body,priority,enabled)"
                " VALUES(?,?,?,?,?) ON CONFLICT(session_id,name) DO UPDATE SET "
                "body=excluded.body,priority=excluded.priority,enabled=excluded.enabled",
                (str(session_id) if session_id else None, str(name), str(body),
                 int(priority), 1 if enabled else 0))

    def resolve_rules(self, session_id=None):
        rows = self.conn.execute("SELECT * FROM session_rules WHERE enabled=1 AND (session_id IS NULL OR session_id=?) ORDER BY priority DESC,name", (session_id,)).fetchall()
        chosen = {}
        for row in rows:
            rule = dict(row, rule=row["body"])
            current = chosen.get(rule["name"])
            if current is None or (rule.get("session_id") and not current.get("session_id")):
                chosen[rule["name"]] = rule
        return sorted(chosen.values(), key=lambda r: (-(r.get("priority") or 0), r["name"]))

    def get_rules(self, session_id=None, include_disabled=False):
        rows = self.conn.execute(
            "SELECT * FROM session_rules WHERE session_id IS NULL OR session_id=? "
            "ORDER BY priority DESC, id", (str(session_id) if session_id else "",))
        return [dict(row, rule=row["body"]) for row in rows
                if include_disabled or row["enabled"]]

    def delete_rule(self, name, session_id=None):
        with self.conn:
            cursor = self.conn.execute(
                "DELETE FROM session_rules WHERE name=? AND session_id IS ?",
                (str(name), str(session_id) if session_id else None))
        return True if cursor.rowcount else (_ for _ in ()).throw(KeyError(name))

    def stats(self):
        counts = {}
        for table in ("sessions", "messages", "session_rules", "kv"):
            counts[table] = self.conn.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        counts["fts_available"] = self.fts_available
        counts["path"] = str(self.path)
        return counts

    def integrity_check(self):
        row = self.conn.execute("PRAGMA integrity_check").fetchone()
        return row[0] if row else "unknown"

    def vacuum(self):
        self.conn.commit()
        self.conn.execute("VACUUM")


def validate_session_id(session_id):
    value = str(session_id or "").strip()
    if not value or len(value) > 128 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value):
        raise ValueError("invalid session id")
    return value
