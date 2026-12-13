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
    conn.execute("CREATE TABLE IF NOT EXISTS docs (kind TEXT, ref TEXT, title TEXT, "
                 "body TEXT, created REAL, source TEXT)")
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(kind, ref, title, body)")
        conn.execute("SELECT 1 FROM docs_fts LIMIT 1")
    except sqlite3.Error:
        pass
    return conn


def _has_fts(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT name FROM sqlite_master WHERE name='docs_fts'").fetchone()
    return row is not None


class SearchIndex:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.db_path = self.root / "search.db"

    def rebuild(self, sessions_dir: Optional[Path] = None,
                memory_path: Optional[Path] = None) -> Dict[str, int]:
        sessions_dir = Path(sessions_dir) if sessions_dir else self.root / "sessions"
        memory_path = Path(memory_path) if memory_path else self.root / "memory.json"
        conn = _connect(self.db_path)
        try:
            conn.execute("DELETE FROM docs")
            if _has_fts(conn):
                conn.execute("DELETE FROM docs_fts")
            counts = {"sessions": 0, "memory": 0}
            single = self.root / "session.json"             if single.is_file():                 try:                     data = json.loads(single.read_text(encoding="utf-8"))                     messages = data.get("messages", []) if isinstance(data, dict) else []                     body = "
".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))                     self._insert(conn, "session", "current", "Current session", body, single.stat().st_mtime, str(single))                     counts["sessions"] += 1                 except (OSError, ValueError):                     pass             if sessions_dir.is_dir():
                for path in sorted(sessions_dir.glob("*.json")):
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    messages = data.get("messages", []) if isinstance(data, dict) else []
                    body = "\n".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
                    title = str(data.get("title") or path.stem) if isinstance(data, dict) else path.stem
                    created = float(data.get("updated") or path.stat().st_mtime) if isinstance(data, dict) else path.stat().st_mtime
                    self._insert(conn, "session", path.stem, title, body, created, str(path))
                    counts["sessions"] += 1
            if memory_path.is_file():
                try:
                    data = json.loads(memory_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                facts = (data.get("entries") or data.get("facts") or []) if isinstance(data, dict) else data
                for index, fact in enumerate(facts):
                    if isinstance(fact, dict):
                        text = str(fact.get("text", ""))
                        created = float(fact.get("created_at") or fact.get("created") or fact.get("time") or 0)
                        source = str(fact.get("source") or ",".join(fact.get("tags") or []) or "memory")
                    else:
                        text, created, source = str(fact), 0.0, "memory"
                    if text:
                        self._insert(conn, "memory", str(index + 1), text[:80], text, created, source)
                        counts["memory"] += 1
            conn.commit()
            return counts
        finally:
            conn.close()

    @staticmethod
    def _insert(conn: sqlite3.Connection, kind: str, ref: str, title: str, body: str,
                created: float, source: str) -> None:
        conn.execute("INSERT INTO docs VALUES (?,?,?,?,?,?)", (kind, ref, title, body, created, source))
        if _has_fts(conn):
            conn.execute("INSERT INTO docs_fts VALUES (?,?,?,?)", (kind, ref, title, body))

    def search(self, query: str, kind: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return []
        if not self.db_path.exists():
            self.rebuild()
        conn = _connect(self.db_path)
        try:
            rows: List[Any] = []
            if _has_fts(conn):
                match = " ".join('"' + word.replace('"', "") + '"' for word in query.split())
                try:
                    sql = ("SELECT d.kind,d.ref,d.title,d.body,d.created,d.source FROM docs_fts f "
                           "JOIN docs d ON d.kind=f.kind AND d.ref=f.ref WHERE docs_fts MATCH ?")
                    params: List[Any] = [match]
                    if kind:
                        sql += " AND d.kind=?"
                        params.append(kind)
                    sql += " LIMIT ?"
                    params.append(limit)
                    rows = conn.execute(sql, params).fetchall()
                except sqlite3.Error:
                    rows = []
            if not rows:
                like = "%" + query.replace("%", "") + "%"
                sql = ("SELECT kind,ref,title,body,created,source FROM docs "
                       "WHERE (title LIKE ? OR body LIKE ?)")
                params = [like, like]
                if kind:
                    sql += " AND kind=?"
                    params.append(kind)
                sql += " ORDER BY created DESC LIMIT ?"
                params.append(limit)
                rows = conn.execute(sql, params).fetchall()
            results = []
            for row in rows:
                body = row[3] or ""
                pos = body.lower().find(query.lower().split()[0]) if query.split() else -1
                snippet = body[max(0, pos - 60):pos + 160].replace("\n", " ") if pos >= 0 else body[:180].replace("\n", " ")
                results.append({"kind": row[0], "ref": row[1], "title": row[2],
                                "snippet": snippet.strip(), "created": row[4], "source": row[5]})
            return results
        finally:
            conn.close()


def format_results(results: List[Dict[str, Any]], query: str) -> str:
    if not results:
        return f"No matches for: {query}"
    lines = [f"Matches for: {query}"]
    for item in results:
        when = time.strftime("%Y-%m-%d", time.localtime(item["created"])) if item.get("created") else "unknown date"
        lines.append(f"- [{item['kind']} {item['ref']}] {item['title']} ({when}, from {item['source']})")
        if item.get("snippet"):
            lines.append(f"  {item['snippet']}")
    return "\n".join(lines)


def export_session(session: Dict[str, Any], fmt: str = "md") -> str:
    messages = session.get("messages", []) if isinstance(session, dict) else []
    if fmt == "json":
        return json.dumps(session, indent=2, ensure_ascii=False)
    title = session.get("title") or "B3 session" if isinstance(session, dict) else "B3 session"
    lines = [f"# {title}", ""]
    for message in messages:
        if isinstance(message, dict):
            lines.append(f"## {message.get('role', 'user')}")
            lines.append(str(message.get("content", "")))
            lines.append("")
    return "\n".join(lines).strip() + "\n"
