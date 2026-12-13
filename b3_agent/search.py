"""Session and memory search for B3 (original, stdlib only).

Indexes ``session.json``, ``sessions/*.json`` and ``memory.json`` from
the B3 data directory into SQLite, using FTS5 when available and an
escaped ``LIKE`` fallback otherwise. Results carry provenance (kind,
reference, creation time, source file). Sessions and results export
to Markdown or JSON.
"""
from __future__ import annotations
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
_WORD = re.compile(r"[A-Za-z0-9_]+")
class SearchError(Exception):
    """Raised when a requested session cannot be found."""
def _default_data_dir() -> Path:
    try:
        from .platform_detect import data_dir
        return Path(data_dir())
    except Exception:
        return Path.home() / ".b3"
def _timestamp(value: Any, fallback: float = 0.0) -> float:
    """Epoch seconds from a number, numeric string or ISO string."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        return number / 1000.0 if number > 1e12 else number
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            return _timestamp(float(text), fallback)
        except ValueError:
            pass
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return fallback
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    return fallback
def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else ""
def _now_iso() -> str:
    return datetime.fromtimestamp(time.time(), timezone.utc).isoformat()
def _plain_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict):
                parts.append(_plain_text(item.get("text") or item.get("content") or ""))
            else:
                parts.append(_plain_text(item))
        return "\n".join(part for part in parts if part)
    return "" if value is None else str(value)
def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0
def _normalise_messages(raw: Any) -> List[Dict[str, str]]:
    messages = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                content = _plain_text(item.get("content"))
                if content:
                    messages.append({"role": str(item.get("role") or "message"), "content": content})
            elif isinstance(item, str) and item:
                messages.append({"role": "message", "content": item})
    return messages
def _load_session(path: Path) -> Optional[Dict[str, Any]]:
    data = _read_json(path)
    if isinstance(data, list):
        meta, raw = {}, data
    elif isinstance(data, dict):
        meta, raw = data, data.get("messages") or data.get("history") or []
    else:
        return None
    messages = _normalise_messages(raw)
    ref = str(meta.get("id") or meta.get("session_id") or path.stem)
    title = str(meta.get("title") or "").strip()
    if not title:
        first = next((m["content"] for m in messages if m["role"] == "user"), "")
        title = " ".join(first.split())[:80] or ref
    created = _timestamp(meta.get("created_at") or meta.get("created") or meta.get("started_at") or meta.get("timestamp"), _mtime(path))
    return {"ref": ref, "title": title, "created": created, "source": str(path), "messages": messages}
def _all_sessions(root: Path, sessions_dir: Any = None) -> List[Dict[str, Any]]:
    paths = []
    if (root / "session.json").is_file():
        paths.append(root / "session.json")
    folder = Path(sessions_dir) if sessions_dir else root / "sessions"
    if folder.is_dir():
        paths.extend(sorted(folder.glob("*.json")))
    by_ref: Dict[str, Dict[str, Any]] = {}
    for path in paths:
        session = _load_session(path)
        if session is None:
            continue
        old = by_ref.get(session["ref"])
        if old is None or len(session["messages"]) >= len(old["messages"]):
            by_ref[session["ref"]] = session
    return sorted(by_ref.values(), key=lambda s: s["created"], reverse=True)
def list_sessions(data_dir: Any = None, limit: int = 50) -> List[Dict[str, Any]]:
    """Recent sessions for a ``/sessions`` listing, newest first."""
    root = Path(data_dir) if data_dir else _default_data_dir()
    return [{"ref": s["ref"], "title": s["title"], "created": s["created"], "created_iso": _iso(s["created"]), "message_count": len(s["messages"]), "source": s["source"]} for s in _all_sessions(root)[:max(0, limit)]]
def _memory_documents(root: Path, memory_path: Any = None) -> List[Dict[str, Any]]:
    docs: List[Dict[str, Any]] = []
    path = Path(memory_path) if memory_path else root / "memory.json"
    data = _read_json(path) if path.is_file() else None
    entries: List[Any] = []
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        for key in ("entries", "facts", "memories", "items"):
            if isinstance(data.get(key), list):
                entries = data[key]
                break
    for index, entry in enumerate(entries):
        if isinstance(entry, dict):
            text = _plain_text(entry.get("text") or entry.get("fact") or entry.get("content") or "")
            tags = entry.get("tags") or []
            if isinstance(tags, list) and tags:
                text += "\nTags: " + ", ".join(str(t) for t in tags)
            ref = str(entry.get("id") or index + 1)
            created = _timestamp(entry.get("created_at") or entry.get("created"), _mtime(path))
        else:
            text, ref, created = _plain_text(entry), str(index + 1), _mtime(path)
        if text.strip():
            docs.append({"kind": "memory", "ref": ref, "title": " ".join(text.split())[:80], "body": text, "created": created, "source": str(path)})
    for name in ("user.md", "USER.md", "profile.md"):
        note = root / name
        if note.is_file():
            try:
                text = note.read_text(encoding="utf-8")
            except OSError:
                continue
            if text.strip():
                docs.append({"kind": "memory", "ref": name, "title": "User profile", "body": text, "created": _mtime(note), "source": str(note)})
    return docs
def collect_documents(data_dir: Any = None, sessions_dir: Any = None, memory_path: Any = None) -> List[Dict[str, Any]]:
    root = Path(data_dir) if data_dir else _default_data_dir()
    docs = []
    for session in _all_sessions(root, sessions_dir):
        body = "\n".join("%s: %s" % (m["role"], m["content"]) for m in session["messages"])
        if body.strip():
            docs.append({"kind": "session", "ref": session["ref"], "title": session["title"], "body": body, "created": session["created"], "source": session["source"]})
    docs.extend(_memory_documents(root, memory_path))
    return docs
def _snippet(body: str, words: List[str], width: int = 200) -> str:
    flat = " ".join(body.split())
    lowered = flat.lower()
    found = [pos for pos in (lowered.find(w.lower()) for w in words) if pos >= 0]
    start = max(0, min(found) - 60) if found else 0
    piece = flat[start:start + width]
    if start:
        piece = "..." + piece
    if start + width < len(flat):
        piece += "..."
    return piece
class SearchIndex:
    """Keyword index over B3 sessions and memories in one data directory."""
    def __init__(self, data_dir: Any = None, db_path: Any = None, use_fts: bool = True) -> None:
        self.data_dir = Path(data_dir) if data_dir else _default_data_dir()
        self.root = self.data_dir
        self.db_path = Path(db_path) if db_path else self.data_dir / "search.db"
        self.use_fts = use_fts
        self.fts = False
    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn
    def build(self, sessions_dir: Any = None, memory_path: Any = None) -> Dict[str, Any]:
        """Rebuild the index from disk; returns document counts."""
        docs = collect_documents(self.data_dir, sessions_dir, memory_path)
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(str(self.db_path) + suffix).unlink()
            except OSError:
                pass
        conn = self._connect()
        try:
            conn.execute("CREATE TABLE docs (id INTEGER PRIMARY KEY, kind TEXT, ref TEXT, title TEXT, body TEXT, created REAL, source TEXT)")
            self.fts = False
            if self.use_fts:
                try:
                    conn.execute("CREATE VIRTUAL TABLE docs_fts USING fts5(title, body, doc_id UNINDEXED)")
                    self.fts = True
                except sqlite3.Error:
                    self.fts = False
            for doc in docs:
                cursor = conn.execute("INSERT INTO docs (kind, ref, title, body, created, source) VALUES (?, ?, ?, ?, ?, ?)", (doc["kind"], doc["ref"], doc["title"], doc["body"], doc["created"], doc["source"]))
                if self.fts:
                    conn.execute("INSERT INTO docs_fts (title, body, doc_id) VALUES (?, ?, ?)", (doc["title"], doc["body"], cursor.lastrowid))
            conn.commit()
        finally:
            conn.close()
        memories = sum(1 for d in docs if d["kind"] == "memory")
        return {"documents": len(docs), "sessions": sum(1 for d in docs if d["kind"] == "session"), "memories": memories, "memory": memories, "fts": self.fts, "db_path": str(self.db_path)}
    def rebuild(self, sessions_dir: Any = None, memory_path: Any = None) -> Dict[str, Any]:
        return self.build(sessions_dir, memory_path)
    def stats(self) -> Dict[str, Any]:
        if not self.db_path.is_file():
            return self.build()
        conn = self._connect()
        try:
            rows = conn.execute("SELECT kind, COUNT(*) AS n FROM docs GROUP BY kind").fetchall()
            self.fts = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'docs_fts'").fetchone() is not None
        except sqlite3.Error:
            return self.build()
        finally:
            conn.close()
        counts = {row["kind"]: row["n"] for row in rows}
        return {"documents": sum(counts.values()), "sessions": counts.get("session", 0), "memories": counts.get("memory", 0), "memory": counts.get("memory", 0), "fts": self.fts, "db_path": str(self.db_path)}
    def search(self, query: str, kind: Any = "", limit: int = 20) -> List[Dict[str, Any]]:
        """Search sessions/memories; ``kind`` may be '', 'session' or 'memory'."""
        if isinstance(kind, int):
            limit, kind = kind, ""
        words = _WORD.findall(query or "")
        if not words or limit <= 0:
            return []
        if not self.db_path.is_file():
            self.build()
        conn = self._connect()
        rows: List[sqlite3.Row] = []
        try:
            has_fts = self.use_fts and conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'docs_fts'").fetchone() is not None
            self.fts = bool(has_fts)
            if has_fts:
                match = " AND ".join('"%s"*' % word for word in words)
                sql = "SELECT docs.* FROM docs_fts JOIN docs ON docs.id = docs_fts.doc_id WHERE docs_fts MATCH ?"
                params: List[Any] = [match]
                if kind:
                    sql += " AND docs.kind = ?"
                    params.append(kind)
                sql += " ORDER BY bm25(docs_fts), docs.created DESC LIMIT ?"
                params.append(limit)
                try:
                    rows = conn.execute(sql, params).fetchall()
                except sqlite3.Error:
                    rows = []
            if not rows:
                clauses, params = [], []
                for word in words:
                    escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    clauses.append("(title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')")
                    params.extend(["%" + escaped + "%", "%" + escaped + "%"])
                sql = "SELECT * FROM docs WHERE " + " AND ".join(clauses)
                if kind:
                    sql += " AND kind = ?"
                    params.append(kind)
                sql += " ORDER BY created DESC LIMIT ?"
                params.append(limit)
                rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        return [{"kind": row["kind"], "ref": row["ref"], "title": row["title"], "snippet": _snippet(row["body"], words), "created": row["created"], "created_iso": _iso(row["created"]), "source": row["source"]} for row in rows]
def build_index(data_dir: Any = None) -> Dict[str, Any]:
    return SearchIndex(data_dir).build()
def index_stats(data_dir: Any = None) -> Dict[str, Any]:
    return SearchIndex(data_dir).stats()
def search_documents(query: str, data_dir: Any = None, limit: int = 20, kind: str = "") -> List[Dict[str, Any]]:
    index = SearchIndex(data_dir)
    index.build()
    return index.search(query, kind=kind, limit=limit)
def format_results(results: List[Dict[str, Any]], query: str = "") -> str:
    if not results:
        return "No matches for %r." % query if query else "No matches."
    lines = []
    for result in results:
        lines.append("- [%s] %s (%s, ref %s)" % (result.get("kind", "?"), result.get("title") or "(untitled)", result.get("created_iso") or "unknown date", result.get("ref", "?")))
        if result.get("snippet"):
            lines.append("  " + result["snippet"])
    return "\n".join(lines)
def _find_session(root: Path, ref: str) -> Dict[str, Any]:
    sessions = _all_sessions(root)
    for session in sessions:
        if session["ref"] == ref:
            return session
    matches = [s for s in sessions if s["ref"].startswith(ref) or ref.lower() in s["title"].lower()]
    if len(matches) == 1:
        return matches[0]
    raise SearchError("No session matches %r." % ref)
def _session_markdown(session: Dict[str, Any]) -> str:
    lines = ["# " + session["title"], "", "- Session: %s" % session["ref"], "- Created: %s" % (_iso(session["created"]) or "unknown"), "- Source: %s" % session["source"], "- Exported: %s" % _now_iso(), ""]
    for message in session["messages"]:
        lines.extend(["## " + message["role"], "", message["content"], ""])
    return "\n".join(lines).rstrip() + "\n"
def _render_session(session: Dict[str, Any], fmt: str) -> str:
    if fmt == "json":
        return json.dumps({"id": session["ref"], "title": session["title"], "created": _iso(session["created"]), "source": session["source"], "exported_at": _now_iso(), "messages": session["messages"]}, ensure_ascii=False, indent=2)
    return _session_markdown(session)
def _coerce_session(value: Any) -> Optional[Dict[str, Any]]:
    raw = getattr(value, "messages", None)
    if raw is None and isinstance(value, dict) and "messages" in value:
        raw = value.get("messages")
    if raw is None:
        return None
    def field(name: str, default: Any = "") -> Any:
        if isinstance(value, dict):
            return value.get(name, default)
        return getattr(value, name, default)
    messages = _normalise_messages(raw)
    ref = str(field("id") or field("session_id") or field("ref") or "session")
    title = str(field("title") or "").strip()
    if not title:
        first = next((m["content"] for m in messages if m["role"] == "user"), "")
        title = " ".join(first.split())[:80] or ref
    created = _timestamp(field("created_at") or field("created") or field("started_at"))
    return {"ref": ref, "title": title, "created": created, "source": str(field("source") or field("path") or ""), "messages": messages}
def export_session(session_or_dir: Any, ref_or_fmt: Any = None, fmt: str = "markdown") -> str:
    """Export a session object/dict, or one found by ref in a data dir."""
    if isinstance(ref_or_fmt, str) and ref_or_fmt in ("md", "markdown", "json"):
        fmt, ref_or_fmt = ref_or_fmt, None
    if fmt == "md":
        fmt = "markdown"
    session = _coerce_session(session_or_dir)
    if session is not None:
        return _render_session(session, fmt)
    if ref_or_fmt is None:
        root, ref = _default_data_dir(), str(session_or_dir)
    else:
        root, ref = Path(session_or_dir), str(ref_or_fmt)
    return _render_session(_find_session(root, ref), fmt)
def export_all(data_dir: Any = None, fmt: str = "markdown") -> str:
    if isinstance(data_dir, str) and data_dir in ("md", "markdown", "json"):
        fmt, data_dir = data_dir, None
    if fmt == "md":
        fmt = "markdown"
    root = Path(data_dir) if data_dir else _default_data_dir()
    sessions = _all_sessions(root)
    if fmt == "json":
        return json.dumps([{"id": s["ref"], "title": s["title"], "created": _iso(s["created"]), "source": s["source"], "messages": s["messages"]} for s in sessions], ensure_ascii=False, indent=2)
    if not sessions:
        return "# B3 sessions\n\nNo saved sessions.\n"
    return "\n---\n\n".join(_session_markdown(s) for s in sessions)
def export_results(results: List[Dict[str, Any]], query: str = "", fmt: str = "markdown") -> str:
    if fmt == "md":
        fmt = "markdown"
    if fmt == "json":
        return json.dumps({"query": query, "exported_at": _now_iso(), "results": results}, ensure_ascii=False, indent=2)
    lines = ["# B3 search results", ""]
    if query:
        lines.append("- Query: %s" % query)
    lines.extend(["- Exported: %s" % _now_iso(), ""])
    for result in results:
        lines.extend(["## [%s] %s" % (result.get("kind", "?"), result.get("title") or "(untitled)"), "", "- Reference: %s" % result.get("ref", "?"), "- Created: %s" % (result.get("created_iso") or "unknown"), "- Source: %s" % result.get("source", ""), "", result.get("snippet", ""), ""])
    if not results:
        lines.append("No matches.")
    return "\n".join(lines).rstrip() + "\n"
def write_export(path: Any, text: str) -> Path:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target
__all__ = ["SearchError", "SearchIndex", "build_index", "collect_documents", "export_all", "export_results", "export_session", "format_results", "index_stats", "list_sessions", "search_documents", "write_export"]
