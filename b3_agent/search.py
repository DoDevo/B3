"""Session and memory search for B3 (adapted from Hermes, renamed for B3; stdlib only).

Indexes ``session.json``, ``sessions/*.json``, sessions in ``state.db``
and ``memory.json``/profile notes into SQLite FTS5 (escaped LIKE
fallback). The index rebuilds automatically when sources change.
Queries support Unicode terms, "quoted phrases", OR, and NOT/-term.
Hermes search shapes (discovery/scroll/browse) and session export to
markdown/json/jsonl/html/trace/prompts are provided.

Adapted from NousResearch/hermes-agent tools/session_search_tool.py;
Hermes names renamed to B3.

MIT License. Copyright (c) 2025 Nous Research. Permission is hereby
granted, free of charge, to use, copy, modify, merge, publish,
distribute, sublicense and/or sell copies of the Software, subject to
including the copyright and permission notices in all copies or
substantial portions; the Software is provided "AS IS", without
warranty of any kind. Full text: hermes-agent LICENSE.
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import os
import re
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|"
                     r"Bearer\s+\S+|(?:api[_ -]?key|password|secret)\s*[:=]\s*\S+)", re.I)


class SearchError(Exception):
    """Raised when a requested session cannot be found."""


def _default_data_dir():
    try:
        from .platform_detect import data_dir
        return Path(data_dir())
    except Exception:
        return Path.home() / ".b3"


def _timestamp(value, fallback=0.0):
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


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else ""


def _now_iso():
    return datetime.fromtimestamp(time.time(), timezone.utc).isoformat()


def _plain_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            if isinstance(item, dict):
                if "text" in item or item.get("type") in ("text", "input_text"):
                    parts.append(_plain_text(item.get("text") or ""))
                elif item.get("type") in ("image", "image_url", "input_image"):
                    parts.append("[image]")
                else:
                    parts.append(_plain_text(item.get("content") or ""))
            else:
                parts.append(_plain_text(item))
        return "\n".join(part for part in parts if part)
    return "" if value is None else str(value)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _mtime(path):
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return 0.0


def _normalise_messages(raw):
    messages = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                content = _plain_text(item.get("content"))
                if item.get("tool_calls"):
                    names = ", ".join(str((c.get("function") or {}).get("name") or "tool")
                                       if isinstance(c, dict) else "tool"
                                       for c in item["tool_calls"])
                    content = (content + f"\n[tool calls: {names}]").strip()
                if content:
                    messages.append({"role": str(item.get("role") or "message"),
                                     "content": content,
                                     "raw": item})
            elif isinstance(item, str) and item:
                messages.append({"role": "message", "content": item, "raw": item})
    return messages


def _session_dict(meta, raw, source, fallback_time):
    messages = _normalise_messages(raw)
    ref = str(meta.get("id") or meta.get("session_id") or Path(source).stem)
    title = str(meta.get("title") or "").strip()
    if not title:
        first = next((m["content"] for m in messages if m["role"] == "user"), "")
        title = " ".join(first.split())[:80] or ref
    created = _timestamp(meta.get("created_at") or meta.get("created") or
                         meta.get("started_at") or meta.get("timestamp"), fallback_time)
    return {"ref": ref, "title": title, "created": created, "source": str(source),
            "source_kind": str(meta.get("source") or ""),
            "model": str(meta.get("model") or ""),
            "archived": bool(meta.get("archived")), "messages": messages}


def _load_session(path):
    data = _read_json(path)
    if isinstance(data, list):
        return _session_dict({}, data, path, _mtime(path))
    if isinstance(data, dict):
        return _session_dict(data, data.get("messages") or data.get("history") or [],
                             path, _mtime(path))
    return None


def _db_sessions(root):
    db_path = root / "state.db"
    if not db_path.is_file():
        return []
    sessions = []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM sessions").fetchall()
            for row in rows:
                meta = dict(row)
                raw = []
                for msg in conn.execute(
                        "SELECT role, content, metadata FROM messages "
                        "WHERE session_id=? ORDER BY seq", (meta["id"],)):
                    item = {"role": msg["role"], "content": msg["content"]}
                    try:
                        extra = json.loads(msg["metadata"] or "{}")
                        if isinstance(extra, dict):
                            item.update({k: v for k, v in extra.items()
                                         if k != "raw_content"})
                            if "raw_content" in extra:
                                item["content"] = extra["raw_content"]
                    except ValueError:
                        pass
                    raw.append(item)
                sessions.append(_session_dict(meta, raw, db_path,
                                              float(meta.get("created_at") or 0)))
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return sessions


def _all_sessions(root, sessions_dir=None):
    paths = []
    if (root / "session.json").is_file():
        paths.append(root / "session.json")
    folder = Path(sessions_dir) if sessions_dir else root / "sessions"
    if folder.is_dir():
        paths.extend(sorted(folder.glob("*.json")))
    by_ref = {}
    candidates = [_load_session(p) for p in paths] + _db_sessions(root)
    for session in candidates:
        if session is None:
            continue
        old = by_ref.get(session["ref"])
        if old is None or len(session["messages"]) >= len(old["messages"]):
            by_ref[session["ref"]] = session
    return sorted(by_ref.values(), key=lambda s: s["created"], reverse=True)


def list_sessions(data_dir=None, limit=50, include_archived=True):
    root = Path(data_dir) if data_dir else _default_data_dir()
    sessions = _all_sessions(root)
    if not include_archived:
        sessions = [s for s in sessions if not s["archived"]]
    return [{"ref": s["ref"], "title": s["title"], "created": s["created"],
             "created_iso": _iso(s["created"]),
             "message_count": len(s["messages"]), "source": s["source"],
             "source_kind": s["source_kind"], "model": s["model"],
             "archived": s["archived"]}
            for s in sessions[:max(0, int(limit))]]


def _memory_documents(root, memory_path=None):
    docs = []
    path = Path(memory_path) if memory_path else root / "memory.json"
    data = _read_json(path) if path.is_file() else None
    entries = []
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        for key in ("entries", "facts", "memories", "items"):
            if isinstance(data.get(key), list):
                entries = data[key]
                break
    for index, entry in enumerate(entries):
        if isinstance(entry, dict):
            text = _plain_text(entry.get("text") or entry.get("fact") or
                               entry.get("content") or "")
            tags = entry.get("tags") or []
            if isinstance(tags, list) and tags:
                text += "\nTags: " + ", ".join(str(t) for t in tags)
            ref = str(entry.get("id") or index + 1)
            created = _timestamp(entry.get("created_at") or entry.get("created"),
                                 _mtime(path))
        else:
            text, ref, created = _plain_text(entry), str(index + 1), _mtime(path)
        if text.strip():
            docs.append({"kind": "memory", "ref": ref,
                         "title": " ".join(text.split())[:80], "body": text,
                         "created": created, "source": str(path), "role": "",
                         "source_kind": "memory"})
    seen = set()
    for name in ("USER.md", "user.md", "MEMORY.md", "memory.md", "profile.md"):
        note = root / name
        key = name.casefold()
        if key in seen or not note.is_file():
            continue
        seen.add(key)
        try:
            text = note.read_text(encoding="utf-8")
        except OSError:
            continue
        if text.strip():
            docs.append({"kind": "memory", "ref": name, "title": "User profile",
                         "body": text, "created": _mtime(note),
                         "source": str(note), "role": "", "source_kind": "memory"})
    return docs


def collect_documents(data_dir=None, sessions_dir=None, memory_path=None):
    root = Path(data_dir) if data_dir else _default_data_dir()
    docs = []
    for session in _all_sessions(root, sessions_dir):
        body = "\n".join(f"{m['role']}: {m['content']}" for m in session["messages"])
        if body.strip():
            docs.append({"kind": "session", "ref": session["ref"],
                         "title": session["title"], "body": body,
                         "created": session["created"], "source": session["source"],
                         "role": "", "source_kind": session["source_kind"]})
    docs.extend(_memory_documents(root, memory_path))
    return docs


def _parse_query(query):
    """Return (positive phrases/terms, negative terms, use_or)."""
    text = str(query or "")
    phrases = re.findall(r'"([^"]+)"', text)
    remainder = re.sub(r'"[^"]+"', " ", text)
    use_or = bool(re.search(r"\bOR\b", remainder))
    negative, positive = [], list(phrases)
    tokens = remainder.split()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.upper() in ("OR", "AND"):
            index += 1
            continue
        if token.upper() == "NOT" and index + 1 < len(tokens):
            negative.extend(_WORD.findall(tokens[index + 1]))
            index += 2
            continue
        if token.startswith("-") and len(token) > 1:
            negative.extend(_WORD.findall(token[1:]))
        else:
            positive.extend(_WORD.findall(token))
        index += 1
    return [p for p in positive if p], negative, use_or


def _snippet(body, words, width=200):
    flat = " ".join(str(body).split())
    lowered = flat.casefold()
    found = [pos for pos in (lowered.find(w.casefold()) for w in words) if pos >= 0]
    start = max(0, min(found) - 60) if found else 0
    piece = flat[start:start + width]
    return ("..." if start else "") + piece + \
        ("..." if start + width < len(flat) else "")


def _fingerprint(root):
    digest = hashlib.sha256()
    candidates = [root / "session.json", root / "memory.json", root / "state.db",
                  root / "USER.md", root / "MEMORY.md"]
    folder = root / "sessions"
    if folder.is_dir():
        candidates.extend(sorted(folder.glob("*.json")))
    for path in candidates:
        try:
            stat = path.stat()
            digest.update(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size};".encode())
        except OSError:
            digest.update(f"{path.name}:missing;".encode())
    return digest.hexdigest()


class SearchIndex:
    def __init__(self, data_dir=None, db_path=None, use_fts=True):
        self.data_dir = Path(data_dir) if data_dir else _default_data_dir()
        self.root = self.data_dir
        self.db_path = Path(db_path) if db_path else self.data_dir / "search.db"
        self.use_fts = use_fts
        self.fts = False

    def _connect(self, path=None):
        target = Path(path) if path else self.db_path
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def build(self, sessions_dir=None, memory_path=None):
        docs = collect_documents(self.data_dir, sessions_dir, memory_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.db_path.parent), suffix=".db.tmp")
        os.close(fd)
        try:
            conn = self._connect(tmp)
            try:
                conn.execute("CREATE TABLE docs (id INTEGER PRIMARY KEY, kind TEXT, "
                             "ref TEXT, title TEXT, body TEXT, created REAL, "
                             "source TEXT, role TEXT, source_kind TEXT)")
                conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
                self.fts = False
                if self.use_fts:
                    try:
                        conn.execute("CREATE VIRTUAL TABLE docs_fts USING fts5"
                                     "(title, body, doc_id UNINDEXED)")
                        self.fts = True
                    except sqlite3.Error:
                        self.fts = False
                for doc in docs:
                    cursor = conn.execute(
                        "INSERT INTO docs(kind,ref,title,body,created,source,role,"
                        "source_kind) VALUES(?,?,?,?,?,?,?,?)",
                        (doc["kind"], doc["ref"], doc["title"], doc["body"],
                         doc["created"], doc["source"], doc.get("role", ""),
                         doc.get("source_kind", "")))
                    if self.fts:
                        conn.execute("INSERT INTO docs_fts(title,body,doc_id) "
                                     "VALUES(?,?,?)",
                                     (doc["title"], doc["body"], cursor.lastrowid))
                conn.execute("INSERT INTO meta VALUES('fingerprint',?)",
                             (_fingerprint(self.data_dir),))
                conn.commit()
            finally:
                conn.close()
            os.replace(tmp, self.db_path)  # atomic: readers never see a half index
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        memories = sum(1 for d in docs if d["kind"] == "memory")
        return {"documents": len(docs),
                "sessions": sum(1 for d in docs if d["kind"] == "session"),
                "memories": memories, "memory": memories, "fts": self.fts,
                "db_path": str(self.db_path)}

    def rebuild(self, sessions_dir=None, memory_path=None):
        return self.build(sessions_dir, memory_path)

    def _ensure_fresh(self):
        if not self.db_path.is_file():
            self.build()
            return
        try:
            conn = self._connect()
            try:
                row = conn.execute("SELECT value FROM meta WHERE key='fingerprint'").fetchone()
            finally:
                conn.close()
            if row is None or row[0] != _fingerprint(self.data_dir):
                self.build()
        except sqlite3.Error:
            self.build()

    def stats(self):
        self._ensure_fresh()
        conn = self._connect()
        try:
            rows = conn.execute("SELECT kind, COUNT(*) AS n FROM docs GROUP BY kind").fetchall()
            self.fts = conn.execute("SELECT 1 FROM sqlite_master WHERE name='docs_fts'").fetchone() is not None
        except sqlite3.Error:
            return self.build()
        finally:
            conn.close()
        counts = {row["kind"]: row["n"] for row in rows}
        return {"documents": sum(counts.values()), "sessions": counts.get("session", 0),
                "memories": counts.get("memory", 0), "memory": counts.get("memory", 0),
                "fts": self.fts, "db_path": str(self.db_path)}

    def search(self, query, kind="", limit=20, role=None, source=None,
               since=None, until=None):
        if isinstance(kind, int):
            limit, kind = kind, ""
        positive, negative, use_or = _parse_query(query)
        try:
            limit = max(0, min(1000, int(limit)))
        except (TypeError, ValueError):
            limit = 20
        if not positive or limit == 0:
            return []
        self._ensure_fresh()
        filters, params = [], []
        if kind:
            filters.append("docs.kind=?")
            params.append(kind)
        if source:
            filters.append("docs.source_kind=?")
            params.append(str(source))
        if since is not None:
            filters.append("docs.created>=?")
            params.append(_timestamp(since))
        if until is not None:
            filters.append("docs.created<=?")
            params.append(_timestamp(until))
        if role:
            filters.append("docs.body LIKE ?")
            params.append(f"{role}:%")
        extra = (" AND " + " AND ".join(filters)) if filters else ""
        conn = self._connect()
        rows = []
        try:
            has_fts = self.use_fts and conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='docs_fts'").fetchone() is not None
            self.fts = bool(has_fts)
            if has_fts:
                joiner = " OR " if use_or else " AND "
                match = joiner.join('"' + p.replace('"', '""') + '"' for p in positive)
                if negative:
                    match += " NOT " + " NOT ".join(
                        '"' + n.replace('"', '""') + '"' for n in negative)
                try:
                    rows = conn.execute(
                        "SELECT docs.* FROM docs_fts JOIN docs "
                        "ON docs.id=docs_fts.doc_id WHERE docs_fts MATCH ?" + extra +
                        " ORDER BY bm25(docs_fts), docs.created DESC LIMIT ?",
                        [match, *params, limit]).fetchall()
                except sqlite3.Error:
                    rows = []
            if not rows:
                joiner = " OR " if use_or else " AND "
                clauses, like_params = [], []
                for phrase in positive:
                    escaped = phrase.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    clauses.append("(docs.title LIKE ? ESCAPE '\\' OR docs.body LIKE ? ESCAPE '\\')")
                    like_params.extend([f"%{escaped}%", f"%{escaped}%"])
                sql = "SELECT docs.* FROM docs WHERE (" + joiner.join(clauses) + ")" + extra
                for term in negative:
                    sql += " AND docs.body NOT LIKE ? ESCAPE '\\'"
                    like_params.append("%" + term.replace("%", "\\%") + "%")
                rows = conn.execute(sql + " ORDER BY docs.created DESC LIMIT ?",
                                    [*like_params, *params, limit]).fetchall()
        finally:
            conn.close()
        words = [w for phrase in positive for w in _WORD.findall(phrase)] or positive
        return [{"kind": row["kind"], "ref": row["ref"], "title": row["title"],
                 "snippet": _snippet(row["body"], words), "created": row["created"],
                 "created_iso": _iso(row["created"]), "source": row["source"]}
                for row in rows]

    def session_search(self, query=None, session_id=None, around_seq=None,
                       window=5, limit=10):
        """Hermes shapes: discovery (query), scroll (session+seq), browse."""
        if session_id is not None and around_seq is not None:
            session = _find_session(self.data_dir, str(session_id))
            center, span = int(around_seq), max(0, min(50, int(window)))
            messages = [dict(seq=i, role=m["role"], content=m["content"])
                        for i, m in enumerate(session["messages"])
                        if center - span <= i <= center + span]
            return {"mode": "scroll", "session_id": session["ref"],
                    "title": session["title"], "messages": messages,
                    "messages_before": max(0, center - span),
                    "messages_after": max(0, len(session["messages"]) - center - span - 1)}
        if query:
            return {"mode": "discovery",
                    "results": self.search(query, kind="session", limit=limit)}
        return {"mode": "browse", "results": list_sessions(self.data_dir, limit=limit)}


def build_index(data_dir=None):
    return SearchIndex(data_dir).build()


def index_stats(data_dir=None):
    return SearchIndex(data_dir).stats()


def search_documents(query, data_dir=None, limit=20, kind=""):
    return SearchIndex(data_dir).search(query, kind=kind, limit=limit)


def format_results(results, query=""):
    if not results:
        return f"No matches for {query!r}." if query else "No matches."
    lines = []
    for result in results:
        lines.append(f"- [{result.get('kind', '?')}] {result.get('title') or '(untitled)'} "
                     f"({result.get('created_iso') or 'unknown date'}, "
                     f"ref {result.get('ref', '?')})")
        if result.get("snippet"):
            lines.append("  " + result["snippet"])
    return "\n".join(lines)


def _find_session(root, ref):
    sessions = _all_sessions(root)
    for session in sessions:
        if session["ref"] == ref:
            return session
    matches = [s for s in sessions if s["ref"].startswith(ref)
               or ref.casefold() in s["title"].casefold()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        refs = ", ".join(s["ref"] for s in matches[:10])
        raise SearchError(f"Ambiguous session {ref!r}; matches: {refs}")
    raise SearchError(f"No session matches {ref!r}.")


def _redact(text, enabled):
    return _SECRET.sub("[REDACTED]", text) if enabled else text


def _session_markdown(session):
    lines = [f"# {session['title']}", "", f"- Session: {session['ref']}",
             f"- Created: {_iso(session['created']) or 'unknown'}",
             f"- Source: {session['source']}", f"- Exported: {_now_iso()}", ""]
    for message in session["messages"]:
        lines.extend([f"## {message['role']}", "", message["content"], ""])
    return "\n".join(lines).rstrip() + "\n"


def _render_session(session, fmt, redact=False, only_user_prompts=False):
    fmt = {"md": "markdown", "qmd": "markdown"}.get(fmt, fmt)
    messages = session["messages"]
    if only_user_prompts:
        prompts = [{"session_id": session["ref"], "index": i,
                    "text": m["content"]} for i, m in enumerate(messages)
                   if m["role"] == "user"]
        out = ("\n\n".join(p["text"] for p in prompts) if fmt == "markdown"
               else "\n".join(json.dumps(p, ensure_ascii=False) for p in prompts))
        return _redact(out, redact)
    if fmt == "json":
        out = json.dumps({"id": session["ref"], "title": session["title"],
                          "created": _iso(session["created"]),
                          "source": session["source"], "exported_at": _now_iso(),
                          "messages": [m.get("raw", {"role": m["role"],
                                                       "content": m["content"]})
                                       for m in messages]},
                         ensure_ascii=False, indent=2)
    elif fmt == "jsonl":
        out = json.dumps({"id": session["ref"], "title": session["title"],
                          "messages": [{"role": m["role"], "content": m["content"]}
                                       for m in messages]}, ensure_ascii=False)
    elif fmt == "html":
        rows = "".join(f"<section><h2>{_html.escape(m['role'])}</h2>"
                       f"<pre>{_html.escape(m['content'])}</pre></section>"
                       for m in messages)
        out = ("<!doctype html><meta charset='utf-8'>"
               f"<title>{_html.escape(session['title'])}</title>"
               f"<h1>{_html.escape(session['title'])}</h1>{rows}")
    elif fmt == "trace":
        out = "\n".join(json.dumps(
            {"type": m["role"], "session_id": session["ref"],
             "message": {"role": m["role"], "content": m["content"]}},
            ensure_ascii=False) for m in messages)
        redact = True
    elif fmt == "markdown":
        out = _session_markdown(session)
    else:
        raise SearchError(f"unsupported export format {fmt!r}")
    return _redact(out, redact)


def _coerce_session(value):
    raw = getattr(value, "messages", None)
    if raw is None and isinstance(value, dict) and "messages" in value:
        raw = value.get("messages")
    if raw is None:
        return None
    def field(name, default=""):
        return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)
    meta = {name: field(name) for name in
            ("id", "session_id", "ref", "title", "created_at", "created",
             "started_at", "source", "model", "archived")}
    meta["id"] = meta.get("id") or meta.get("ref")
    return _session_dict(meta, raw, field("source") or field("path") or "",
                         _timestamp(field("created_at") or field("created")))


def export_session(session_or_dir, ref_or_fmt=None, fmt="markdown",
                   redact=False, only_user_prompts=False):
    formats = ("md", "markdown", "json", "jsonl", "html", "trace", "qmd")
    if isinstance(ref_or_fmt, str) and ref_or_fmt in formats:
        fmt, ref_or_fmt = ref_or_fmt, None
    session = _coerce_session(session_or_dir)
    if session is not None:
        return _render_session(session, fmt, redact, only_user_prompts)
    if ref_or_fmt is None:
        root, ref = _default_data_dir(), str(session_or_dir)
    else:
        root, ref = Path(session_or_dir), str(ref_or_fmt)
    return _render_session(_find_session(root, ref), fmt, redact, only_user_prompts)


def export_all(data_dir=None, fmt="markdown", redact=False, only_user_prompts=False):
    formats = ("md", "markdown", "json", "jsonl", "html", "trace", "qmd")
    if isinstance(data_dir, str) and data_dir in formats:
        fmt, data_dir = data_dir, None
    root = Path(data_dir) if data_dir else _default_data_dir()
    sessions = _all_sessions(root)
    if fmt in ("json", "jsonl") and not only_user_prompts:
        payload = [{"id": s["ref"], "title": s["title"],
                    "created": _iso(s["created"]), "source": s["source"],
                    "messages": [{"role": m["role"], "content": m["content"]}
                                 for m in s["messages"]]} for s in sessions]
        out = (json.dumps(payload, ensure_ascii=False, indent=2) if fmt == "json"
               else "\n".join(json.dumps(p, ensure_ascii=False) for p in payload))
        return _redact(out, redact)
    if not sessions:
        return "# B3 sessions\n\nNo saved sessions.\n"
    return "\n---\n\n".join(_render_session(s, fmt, redact, only_user_prompts)
                              for s in sessions)


def export_results(results, query="", fmt="markdown"):
    if fmt == "md":
        fmt = "markdown"
    if fmt == "json":
        return json.dumps({"query": query, "exported_at": _now_iso(),
                           "results": results}, ensure_ascii=False, indent=2)
    lines = ["# B3 search results", ""]
    if query:
        lines.append(f"- Query: {query}")
    lines.extend([f"- Exported: {_now_iso()}", ""])
    for result in results:
        lines.extend([f"## [{result.get('kind', '?')}] {result.get('title') or '(untitled)'}",
                      "", f"- Reference: {result.get('ref', '?')}",
                      f"- Created: {result.get('created_iso') or 'unknown'}",
                      f"- Source: {result.get('source', '')}", "",
                      result.get("snippet", ""), ""])
    if not results:
        lines.append("No matches.")
    return "\n".join(lines).rstrip() + "\n"


def write_export(path, text):
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


__all__ = ["SearchError", "SearchIndex", "build_index", "collect_documents",
           "export_all", "export_results", "export_session", "format_results",
           "index_stats", "list_sessions", "search_documents", "write_export"]


# -- prune / reload (split 3/5; adapted from Hermes session search,
# renamed for B3; MIT, see the header of this file) -----------------------
def _search_reload(self):
    """Reload the index from its sources (alias for rebuild)."""
    return self.rebuild()


def _search_prune_sessions(self, older_than_days=90, keep=0,
                           dry_run=False, db=None, **kw):
    """Prune old sessions, then reload so search never returns them.

    Delegates to b3_agent.session.prune_sessions (test_lane6 semantics:
    pinned and the newest ``keep``/``keep_recent`` survive). Returns the
    pruned session ids; a dry run changes neither store nor index.
    """
        from .session import prune_sessions as _prune
        ids = _prune(db, older_than_days=older_than_days, keep=keep,
                     dry_run=dry_run, **kw)
        if ids and not dry_run:
            self.rebuild()
        return ids


SearchIndex.reload = _search_reload
SearchIndex.prune_sessions = _search_prune_sessions
