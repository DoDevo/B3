"""Session and memory search for B3 using stdlib sqlite.

Original B3 implementation by MD BIPLOB HOSSAIN. Saved sessions and memory
facts are indexed in a small sqlite database in the user data directory.
FTS5 is used where the local sqlite build provides it, with a LIKE fallback
so search works on every Windows, Linux and Termux Python build.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .platform_detect import data_dir


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS docs (kind TEXT, ref TEXT, title TEXT, "
        "body TEXT, created REAL, source TEXT)"
    )
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts "
            "USING fts5(kind, ref, title, body)"
        )
        conn.execute("SELECT 1 FROM docs_fts LIMIT 1")
    except sqlite3.Error:
        pass
    return conn


def _has_fts(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE name='docs_fts'"
    ).fetchone()
    return row is not None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _session_body(data: Any) -> str:
    messages = data.get("messages", []) if isinstance(data, dict) else []
    if not isinstance(messages, list):
        return ""
    parts = []
    for message in messages:
        if isinstance(message, dict):
            parts.append(str(message.get("content", "")))
    return "\n".join(parts)


class SearchIndex:
    """A small sqlite index over B3 sessions and memory facts."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.db_path = self.root / "search.db"

    def _insert(self, conn, kind, ref, title, body, created, source):
        conn.execute(
            "INSERT INTO docs VALUES (?, ?, ?, ?, ?, ?)",
            (kind, ref, title, body, float(created or 0), source),
        )
        if _has_fts(conn):
            conn.execute(
                "INSERT INTO docs_fts VALUES (?, ?, ?, ?)",
                (kind, ref, title, body),
            )

    def rebuild(self, sessions_dir=None, memory_path=None) -> Dict[str, int]:
        sessions_dir = Path(sessions_dir) if sessions_dir else self.root / "sessions"
        memory_path = Path(memory_path) if memory_path else self.root / "memory.json"
        conn = _connect(self.db_path)
        try:
            conn.execute("DELETE FROM docs")
            if _has_fts(conn):
                conn.execute("DELETE FROM docs_fts")
            counts = {"sessions": 0, "memory": 0}
            single = self.root / "session.json"
            if single.is_file():
                data = _read_json(single)
                if data is not None:
                    self._insert(
                        conn, "session", "current", "Current session",
                        _session_body(data), single.stat().st_mtime, str(single),
                    )
                    counts["sessions"] += 1
            if sessions_dir.is_dir():
                for path in sorted(sessions_dir.glob("*.json")):
                    data = _read_json(path)
                    if data is None:
                        continue
                    title = path.stem
                    if isinstance(data, dict) and data.get("title"):
                        title = str(data["title"])
                    self._insert(
                        conn, "session", path.stem, title,
                        _session_body(data), path.stat().st_mtime, str(path),
                    )
                    counts["sessions"] += 1
            if memory_path.is_file():
                data = _read_json(memory_path)
                entries: List[Any] = []
                if isinstance(data, dict):
                    for key in ("entries", "facts", "memories"):
                        if isinstance(data.get(key), list):
                            entries = data[key]
                            break
                elif isinstance(data, list):
                    entries = data
                for index, entry in enumerate(entries):
                    if isinstance(entry, dict):
                        text = str(entry.get("text") or entry.get("fact") or "")
                        ref = str(entry.get("id") or index)
                        created = entry.get("created_at") or entry.get("created") or 0
                        tags = entry.get("tags") or []
                        source = str(entry.get("source") or ", ".join(map(str, tags)))
                    else:
                        text, ref, created, source = str(entry), str(index), 0, ""
                    if not text:
                        continue
                    try:
                        created_value = float(created)
                    except (TypeError, ValueError):
                        created_value = 0.0
                    self._insert(
                        conn, "memory", ref, text[:80], text,
                        created_value, source or str(memory_path),
                    )
                    counts["memory"] += 1
            conn.commit()
            return counts
        finally:
            conn.close()

    def search(self, query: str, kind: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return []
        if not self.db_path.is_file():
            self.rebuild()
        conn = _connect(self.db_path)
        try:
            rows = []
            if _has_fts(conn):
                sql = (
                    "SELECT kind, ref, title, snippet(docs_fts, 3, '[', ']', '...', 12) "
                    "FROM docs_fts WHERE docs_fts MATCH ?"
                )
                params: List[Any] = [query]
                if kind:
                    sql += " AND kind = ?"
                    params.append(kind)
                sql += " LIMIT ?"
                params.append(int(limit))
                try:
                    rows = conn.execute(sql, params).fetchall()
                except sqlite3.Error:
                    rows = []
            if not rows:
                sql = "SELECT kind, ref, title, body FROM docs WHERE body LIKE ?"
                params = ["%" + query + "%"]
                if kind:
                    sql += " AND kind = ?"
                    params.append(kind)
                sql += " ORDER BY created DESC LIMIT ?"
                params.append(int(limit))
                found = conn.execute(sql, params).fetchall()
                rows = [
                    (row[0], row[1], row[2], _snippet(row[3], query))
                    for row in found
                ]
            return [
                {"kind": row[0], "ref": row[1], "title": row[2], "snippet": row[3]}
                for row in rows
            ]
        finally:
            conn.close()


def _snippet(body: str, query: str, width: int = 160) -> str:
    body = " ".join(str(body or "").split())
    position = body.lower().find(query.lower())
    if position < 0:
        return body[:width]
    start = max(0, position - width // 3)
    return body[start:start + width]


def format_results(results: List[Dict[str, Any]], query: str = "") -> str:
    if not results:
        return "No matches for '" + query + "'." if query else "No matches."
    lines = ["Search results" + (" for '" + query + "'" if query else "") + ":"]
    for result in results:
        lines.append(
            "- [" + str(result.get("kind", "")) + "] "
            + str(result.get("title", "")) + " (" + str(result.get("ref", "")) + ")"
        )
        snippet = str(result.get("snippet", "")).strip()
        if snippet:
            lines.append("  " + snippet)
    return "\n".join(lines)


def export_session(session: Any, fmt: str = "md") -> str:
    messages = getattr(session, "messages", None)
    if messages is None and isinstance(session, dict):
        messages = session.get("messages", [])
    messages = list(messages or [])
    if fmt == "json":
        return json.dumps(
            {"exported_at": int(time.time()), "messages": messages},
            indent=2, ensure_ascii=False,
        )
    lines = ["# B3 session export", ""]
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role", "message")).title()
        lines.append("## " + role)
        lines.append("")
        lines.append(str(message.get("content", "")))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
