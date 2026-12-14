"""Long-term memory for B3 (adapted from Hermes, renamed for B3).

Hermes-parity model: two bounded targets injected at session start --
``memory`` (agent notes, 2,200 chars) and ``user`` (profile, 1,375 chars).
Writes are deduplicated, security-scanned, and saved atomically as JSON in
the per-platform data directory. Legacy bare-list files and entries written
by older importers (including non-integer ids) are repaired on load.

Adapted from NousResearch/hermes-agent tools/memory_tool.py and
tools/memory_tool_store.py; Hermes names renamed to B3.

MIT License. Copyright (c) 2025 Nous Research. Permission is hereby
granted, free of charge, to use, copy, modify, merge, publish,
distribute, sublicense and/or sell copies of the Software, subject to
including the copyright and permission notices in all copies or
substantial portions; the Software is provided "AS IS", without
warranty of any kind. Full text: hermes-agent LICENSE.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .platform_detect import data_dir

TARGET_LIMITS = {"memory": 2200, "user": 1375}
_TARGET_ALIASES = {"profile": "user", "user_profile": "user", "user-profile": "user", "user profile": "user", "me": "user", "about me": "user", "notes": "memory", "note": "memory", "agent": "memory", "agent notes": "memory", "memories": "memory"}
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_UNSAFE = [
    re.compile(p, re.I) for p in (
        r"ignore (all )?(previous|prior|above) instructions",
        r"disregard (the )?(system|developer) (prompt|instructions)",
        r"you are now (a|an|the)\b.*(unrestricted|jailbroken|developer mode)",
        r"(reveal|print|show|leak) (the )?(system prompt|api[_ -]?key|password|secret)",
        r"curl\b[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD)",
        r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----",
        r"\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b",
        r"\b(api[_ -]?key|access[_ -]?token|password|passwd|secret)\s*[:=]\s*\S{6,}",
    )
]


def default_memory_path():
    return data_dir() / "memory.json"


def normalize_target(target):
    key = " ".join(str(target or "memory").strip().lower().replace("_", " ").replace("-", " ").split())
    key = _TARGET_ALIASES.get(key, key)
    if key not in TARGET_LIMITS:
        raise ValueError(f"unknown memory target {target!r}; use 'memory' or 'user'")
    return key


def scan_memory_text(text):
    """Return a rejection reason, or '' when the text is safe to persist."""
    value = str(text or "")
    if _INVISIBLE.search(value):
        return "contains invisible or bidirectional-control characters"
    for pattern in _UNSAFE:
        if pattern.search(value):
            return "matches a prompt-injection or credential pattern"
    return ""


def _clean_text(text):
    return " ".join(str(text or "").split()).strip()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class MemoryEntry:
    id: int
    text: str
    tags: list = field(default_factory=list)
    created_at: str = ""
    target: str = "memory"
    updated_at: str = ""

    def to_dict(self):
        return {"id": self.id, "text": self.text, "tags": list(self.tags),
                "created_at": self.created_at, "target": self.target,
                "updated_at": self.updated_at or self.created_at}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            data = {"text": data}
        try:
            entry_id = int(data.get("id") or 0)
        except (TypeError, ValueError):
            entry_id = 0  # repaired by MemoryStore._load
        tags = data.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in re.split(r"[,;]", tags) if t.strip()]
        elif not isinstance(tags, (list, tuple)):
            tags = [str(tags)]
        try:
            target = normalize_target(data.get("target") or data.get("kind"))
        except ValueError:
            target = "memory"
        return cls(id=entry_id, text=_clean_text(data.get("text") or data.get("content")),
                   tags=[str(t) for t in tags],
                   created_at=str(data.get("created_at") or ""), target=target,
                   updated_at=str(data.get("updated_at") or ""))

    def describe(self):
        tags = " [" + ", ".join(self.tags) + "]" if self.tags else ""
        return f"#{self.id} ({self.target}) {self.text}{tags}"


class MemoryStore:
    """Persistent facts, preferences, project context, and lessons."""

    def __init__(self, path=None, limits=None):
        self.path = Path(path) if path else default_memory_path()
        self.limits = dict(TARGET_LIMITS)
        for key, value in (limits or {}).items():
            self.limits[normalize_target(key)] = max(0, int(value))
        self.load_error = ""
        self.entries = self._load()
        self._snapshot = None
        self.refresh_snapshot()

    def __len__(self):
        return len(self.entries)

    def __bool__(self):
        return bool(self.entries)

    def __iter__(self):
        return iter(list(self.entries))

    # -- persistence -----------------------------------------------------
    def _load(self):
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            self.load_error = str(exc)
            return []
        try:
            data = json.loads(raw)
        except ValueError as exc:
            self.load_error = f"corrupt memory file: {exc}"
            return []
        if isinstance(data, dict):
            data = data.get("entries") or []
        if not isinstance(data, list):
            self.load_error = "corrupt memory file: entries is not a list"
            return []
        entries, seen, seen_ids = [], set(), set()
        for item in data:
            entry = MemoryEntry.from_dict(item)
            if not entry.text:
                continue
            key = (entry.target, entry.text.casefold())
            if key in seen:
                continue
            seen.add(key)
            if entry.id <= 0 or entry.id in seen_ids:
                entry.id = 0
            seen_ids.add(entry.id)
            entries.append(entry)
        next_id = max([e.id for e in entries], default=0) + 1
        for entry in entries:
            if entry.id == 0:
                entry.id, next_id = next_id, next_id + 1
        return entries

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.load_error and self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".corrupt.bak")
            if not backup.exists():
                backup.write_bytes(self.path.read_bytes())
            self.load_error = ""
        payload = json.dumps({"entries": [e.to_dict() for e in self.entries]},
                             ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _next_id(self):
        return max([e.id for e in self.entries], default=0) + 1

    # -- queries ----------------------------------------------------------
    def usage(self, target=None):
        targets = [normalize_target(target)] if target else list(TARGET_LIMITS)
        return {t: {"chars": sum(len(e.text) for e in self.entries if e.target == t),
                    "limit": self.limits[t],
                    "entries": sum(1 for e in self.entries if e.target == t)}
                for t in targets}

    def get(self, entry_id):
        try:
            wanted = int(entry_id)
        except (TypeError, ValueError):
            return None
        return next((e for e in self.entries if e.id == wanted), None)

    def search(self, query, limit=20, target=None, tag=None):
        terms = re.findall(r"[^\W_]+", str(query or "").casefold(), flags=re.UNICODE)
        wanted_target = normalize_target(target) if target else None
        scored = []
        for entry in self.entries:
            if wanted_target and entry.target != wanted_target:
                continue
            if tag and str(tag).casefold() not in [t.casefold() for t in entry.tags]:
                continue
            haystack = (entry.text + " " + " ".join(entry.tags)).casefold()
            if terms and not all(term in haystack for term in terms):
                continue
            scored.append((sum(haystack.count(t) for t in terms), entry.id, entry))
        scored.sort(key=lambda row: (-row[0], row[1]))
        return [row[2] for row in scored[:max(0, int(limit))]]

    # -- writes -----------------------------------------------------------
    def _validate(self, text, target, replacing=None):
        cleaned = _clean_text(text)
        if not cleaned:
            raise ValueError("memory text must not be empty")
        reason = scan_memory_text(cleaned)
        if reason:
            raise ValueError(f"refusing to store memory: {reason}")
        used = sum(len(e.text) for e in self.entries
                   if e.target == target and e is not replacing)
        if used + len(cleaned) > self.limits[target]:
            raise ValueError(
                f"{target} memory is full ({used}/{self.limits[target]} chars); "
                "consolidate or remove entries before adding more")
        return cleaned

    def add(self, text, tags=None, target="memory", enforce_limit=True):
        target = normalize_target(target)
        cleaned = _clean_text(text)
        for entry in self.entries:
            if entry.target == target and entry.text.casefold() == cleaned.casefold():
                return entry  # exact duplicates are a no-op, as in Hermes
        if enforce_limit:
            cleaned = self._validate(cleaned, target)
        elif not cleaned or scan_memory_text(cleaned):
            raise ValueError("refusing to store empty or unsafe memory")
        entry = MemoryEntry(id=self._next_id(), text=cleaned,
                            tags=[str(t) for t in (tags or [])],
                            created_at=_now(), target=target, updated_at=_now())
        self.entries.append(entry)
        try:
            self._save()
        except BaseException:
            self.entries.remove(entry)
            raise
        return entry

    def update(self, entry_id, text, tags=None):
        entry = self.get(entry_id)
        if entry is None:
            return None
        cleaned = self._validate(text, entry.target, replacing=entry)
        old = (entry.text, list(entry.tags), entry.updated_at)
        entry.text, entry.updated_at = cleaned, _now()
        if tags is not None:
            entry.tags = [str(t) for t in tags]
        try:
            self._save()
        except BaseException:
            entry.text, entry.tags, entry.updated_at = old
            raise
        return entry

    patch = update

    def delete(self, entry_id):
        entry = self.get(entry_id)
        if entry is None:
            return False
        self.entries.remove(entry)
        try:
            self._save()
        except BaseException:
            self.entries.append(entry)
            raise
        return True

    def _find_unique(self, needle, target):
        needle = _clean_text(needle).casefold()
        if not needle:
            raise ValueError("a non-empty substring is required")
        matches = [e for e in self.entries if e.target == target
                   and needle in e.text.casefold()]
        if not matches:
            raise ValueError(f"no {target} entry matches {needle!r}")
        if len(matches) > 1:
            raise ValueError(f"substring matches {len(matches)} entries; be more specific")
        return matches[0]

    def replace(self, old_text, new_text, target="memory"):
        """Hermes-style replace by unique substring (no ids needed)."""
        entry = self._find_unique(old_text, normalize_target(target))
        return self.update(entry.id, new_text)

    def remove(self, old_text, target="memory"):
        entry = self._find_unique(old_text, normalize_target(target))
        self.delete(entry.id)
        return entry

    def batch(self, operations):
        """Apply add/replace/remove operations all-or-nothing."""
        backup = [MemoryEntry.from_dict(e.to_dict()) for e in self.entries]
        results = []
        try:
            for op in operations or []:
                if not isinstance(op, dict):
                    raise ValueError("each batch operation must be a mapping")
                action = str(op.get("action") or "add").lower()
                target = normalize_target(op.get("target"))
                if action == "add":
                    cleaned = self._validate(op.get("content") or op.get("text"), target)
                    if any(e.target == target and e.text.casefold() == cleaned.casefold()
                           for e in self.entries):
                        continue
                    entry = MemoryEntry(self._next_id(), cleaned,
                                        [str(t) for t in (op.get("tags") or [])],
                                        _now(), target, _now())
                    self.entries.append(entry)
                    results.append(entry)
                elif action in ("replace", "patch"):
                    entry = self._find_unique(op.get("old_text") or op.get("old"), target)
                    entry.text = self._validate(
                        op.get("content") or op.get("text"), target, replacing=entry)
                    entry.updated_at = _now()
                    results.append(entry)
                elif action in ("remove", "delete"):
                    entry = self._find_unique(op.get("old_text") or op.get("old"), target)
                    self.entries.remove(entry)
                    results.append(entry)
                else:
                    raise ValueError(f"unknown memory operation {action!r}")
            self._save()
        except BaseException:
            self.entries = backup
            raise
        return results

    def clear(self, target=None):
        wanted = normalize_target(target) if target else None
        removed = [e for e in self.entries if wanted is None or e.target == wanted]
        self.entries = [e for e in self.entries if e not in removed]
        self._save()
        return len(removed)

    # -- prompt / interchange --------------------------------------------
    def refresh_snapshot(self):
        """Freeze the prompt view; mid-session writes apply next session."""
        self._snapshot = self._render()
        return self._snapshot

    def _render(self):
        sections = []
        for target, title in (("user", "USER PROFILE"), ("memory", "MEMORY")):
            rows = [e for e in self.entries if e.target == target]
            if not rows:
                continue
            used = sum(len(e.text) for e in rows)
            lines = [f"{title} [{used}/{self.limits[target]} chars]"]
            for entry in rows:
                if scan_memory_text(entry.text):
                    lines.append("[BLOCKED: unsafe memory entry omitted]")
                else:
                    lines.append(entry.text)
            sections.append("\n".join(lines))
        return "\n\n".join(sections)

    def format_for_prompt(self, frozen=False):
        if frozen and self._snapshot is not None:
            return self._snapshot
        return self._render()

    def export_markdown(self, target="memory"):
        target = normalize_target(target)
        return "\n§\n".join(e.text for e in self.entries if e.target == target)

    def import_markdown(self, text, target="memory"):
        """Import Hermes-style §-delimited (or bulleted) memory text."""
        target = normalize_target(target)
        chunks = re.split(r"^\s*§\s*$", str(text or ""), flags=re.M)
        if len(chunks) == 1:
            chunks = [re.sub(r"^\s*[-*]\s+", "", line)
                      for line in str(text or "").splitlines() if line.strip()]
        added = []
        for chunk in chunks:
            if chunk.strip():
                added.append(self.add(chunk, target=target, enforce_limit=False))
        return added


MemoryStore.list = lambda self, limit=None, target=None: ([e for e in self.entries if not target or e.target == normalize_target(target)][-max(0, int(limit)):] if limit else [e for e in self.entries if not target or e.target == normalize_target(target)])


# Hermes agent/memory_manager.py parity (renamed for B3; see NOTICE.md):
# forget by id/text and render query-relevant memory for the prompt.
def _memory_forget(self, key):
    wanted = str(key or "")
    before = len(self.entries)
    self.entries = [e for e in self.entries if str(e.id) != wanted and wanted.lower() not in e.text.lower()]
    if len(self.entries) != before:
        self._save()
        return True
    return False


def _memory_context_text(self, query="", limit=10):
    rows = self.search(query, limit=limit) if query else list(self.entries)[-int(limit or 10):]
    if not rows:
        return self.format_for_prompt()
    return "\n".join(e.text for e in rows if not scan_memory_text(e.text))


MemoryStore.forget = _memory_forget
MemoryStore.context_text = _memory_context_text


# --- Easier /memory + approval-gated self-improvement proposals ---------
# Bug fixes below override the tail helpers: an empty forget key used to
# match every entry ("" is in every text) and deletions were not saved;
# list(limit=0) and negative limits returned everything via [-0:];
# context_text crashed on non-numeric limits.

def _safe_limit(limit, default=10, maximum=500):
    """Coerce a user-supplied limit; never raise, never go negative."""
    if limit is None or isinstance(limit, bool):
        return default
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return default
    return max(0, min(value, maximum))


def _slice_tail(rows, limit, default=10, maximum=500):
    value = _safe_limit(limit, default, maximum)
    return list(rows)[-value:] if value else []


def _memory_forget_safe(self, key):
    wanted = str(key or "").strip()
    if not wanted:
        return False
    before = list(self.entries)
    self.entries = [e for e in self.entries
                    if str(getattr(e, "id", "")) != wanted
                    and wanted.lower() not in str(getattr(e, "text", "")).lower()]
    if len(self.entries) == len(before):
        return False
    try:
        self._save()
    except BaseException:
        self.entries = before
        raise
    return True


def _memory_clear_safe(self, target=None):
    wanted = normalize_target(target) if target else None
    before = list(self.entries)
    removed = [e for e in self.entries if wanted is None or e.target == wanted]
    if not removed:
        return 0
    gone = {id(e) for e in removed}
    self.entries = [e for e in self.entries if id(e) not in gone]
    try:
        self._save()
    except BaseException:
        self.entries = before
        raise
    return len(removed)


def _memory_context_text_safe(self, query="", limit=10):
    value = _safe_limit(limit, 10)
    if value == 0:
        return ""
    if str(query or "").strip():
        rows = self.search(query, limit=value)
    else:
        rows = list(self.entries)[-value:]
    if not rows:
        return self.format_for_prompt()
    return "\n".join(e.text for e in rows if not scan_memory_text(e.text))


MemoryStore.forget = _memory_forget_safe
MemoryStore.clear = _memory_clear_safe
MemoryStore.context_text = _memory_context_text_safe
MemoryStore.list = lambda self, limit=None, target=None: (
    [e for e in self.entries if not target or e.target == normalize_target(target)]
    if limit is None else _slice_tail(
        [e for e in self.entries if not target or e.target == normalize_target(target)],
        limit, 20))

MEMORY_HELP = """Memory commands (aliases in brackets):
  /memory                     list recent entries
  /memory list [N] [user|memory]
  /memory search <words>      [find, recall]
  /memory add <text>          [remember, note]  prefix user: for profile facts
  /memory forget <id|words>   [delete, remove]  empty forget deletes nothing
  /memory stats               [usage]
  /memory export [user|memory]
  /memory clear [user|memory] asks for confirmation first
  /memory improve             show self-improvement proposals (approval-gated)
  /memory help                this text"""

_MEMORY_VERBS = {
    "help": "help", "?": "help", "list": "list", "show": "list",
    "recent": "list", "search": "search", "find": "search",
    "recall": "search", "add": "add", "remember": "add", "note": "add",
    "save": "add", "forget": "forget", "delete": "forget",
    "remove": "forget", "stats": "stats", "usage": "stats",
    "export": "export", "clear": "clear", "improve": "improve",
    "propose": "improve", "proposals": "improve",
}


def parse_memory_command(text):
    """Parse a /memory command into a dict; never raises on bad input.

    Returns action/text/query/target/limit/needs_confirmation/error/
    suggestions so any UI layer can render friendly feedback instead of
    guessing. Destructive or self-improving actions only *describe* what
    would happen; applying them stays approval-gated by the caller.
    """
    result = {"action": "list", "text": "", "query": "", "target": None,
              "limit": None, "needs_confirmation": False, "error": None,
              "suggestions": []}
    raw = str(text or "").strip()
    if raw.lower().startswith("/memory"):
        raw = raw[len("/memory"):].strip()
    if not raw:
        return result
    head, _, rest = raw.partition(" ")
    verb = head.strip().lower().rstrip(":")
    rest = rest.strip()
    if verb not in _MEMORY_VERBS:
        # Bare text is most often a search; a near-verb gets a suggestion.
        near = sorted({v for v in _MEMORY_VERBS
                       if v.startswith(verb[:2]) or verb.startswith(v)})
        if near and len(verb) <= 12 and " " not in raw:
            result.update(action="unknown", error=f"Unknown memory command: {verb}",
                          suggestions=[f"/memory {v}" for v in near[:3]])
            return result
        result.update(action="search", query=raw)
        return result
    action = _MEMORY_VERBS[verb]
    result["action"] = action
    # Optional target prefix: "add user: likes tea" / "list me".
    lowered = rest.lower()
    for alias in ("user", "me", "profile", "memory", "notes", "agent"):
        if lowered == alias or lowered.startswith(alias + ":") or (action in ("list", "export", "clear") and lowered.startswith(alias + " ")):
            if action in ("add", "list", "export", "clear", "search"):
                result["target"] = normalize_target(alias)
                rest = rest[len(alias):].lstrip(": ").strip()
            break
    if action == "list" and rest.isdigit():
        result["limit"] = _safe_limit(rest, 20)
        rest = ""
    if action in ("add", "forget"):
        result["text"] = rest
        if not rest:
            result["error"] = ("Nothing to remember yet: /memory add <text>"
                               if action == "add" else
                               "Nothing forgotten: give an id or words, e.g. /memory forget tea")
    elif action == "search":
        result["query"] = rest
        if not rest:
            result["error"] = "Search for what? e.g. /memory search tea"
    elif action == "clear":
        result["needs_confirmation"] = True
    elif action == "improve":
        result["needs_confirmation"] = True
    return result


def _entry_field(entry, name, default=""):
    if isinstance(entry, dict):
        return entry.get(name, default)
    return getattr(entry, name, default)


def propose_memory_improvements(store_or_entries, max_proposals=20):
    """Advanced self-improvement proposals; read-only and approval-gated.

    Finds exact duplicates, near-duplicates, empty/unsafe entries and
    overlong entries that would read better split. Nothing is changed:
    every proposal has requires_approval=True and status='pending'.
    """
    entries = list(getattr(store_or_entries, "entries", store_or_entries) or [])
    proposals = []

    def add(kind, reason, ids, auto=False, **extra):
        if len(proposals) < max(0, int(max_proposals or 0)):
            proposals.append({"id": f"mem-{len(proposals) + 1}", "kind": kind,
                              "reason": reason, "entry_ids": list(ids),
                              "requires_approval": True, "status": "pending",
                              "auto_applicable": auto, **extra})

    groups = {}
    for entry in entries:
        key = (str(_entry_field(entry, "target", "memory")),
               " ".join(str(_entry_field(entry, "text")).lower().split()))
        groups.setdefault(key, []).append(entry)
    for (target, text), group in groups.items():
        if not text:
            add("remove_empty", "Empty memory entries waste prompt space.",
                [_entry_field(e, "id") for e in group], auto=True)
        elif len(group) > 1:
            add("remove_duplicates",
                f"{len(group)} identical {target} entries; keep the first.",
                [_entry_field(e, "id") for e in group], auto=True,
                keep_id=_entry_field(group[0], "id"))
    token_sets = [(e, set(re.findall(r"[a-z0-9]+",
                    str(_entry_field(e, "text")).lower()))) for e in entries]
    for i, (left, ltokens) in enumerate(token_sets):
        for right, rtokens in token_sets[i + 1:]:
            if not ltokens or not rtokens or ltokens == rtokens:
                continue
            overlap = len(ltokens & rtokens) / len(ltokens | rtokens)
            if overlap >= 0.85:
                add("merge_review",
                    f"Near-duplicate entries ({overlap:.0%} word overlap); "
                    "merge manually so no detail is lost.",
                    [_entry_field(left, "id"), _entry_field(right, "id")])
    for entry in entries:
        text = str(_entry_field(entry, "text"))
        if scan_memory_text(text):
            add("review_unsafe", "Entry matches the unsafe-memory scan; "
                "review before it reaches a prompt.", [_entry_field(entry, "id")])
        elif len(text) > 280:
            add("split_review", f"Entry is {len(text)} chars; shorter "
                "single-fact entries recall more precisely.",
                [_entry_field(entry, "id")])
    return proposals


def apply_memory_proposal(store, proposal, approved=False):
    """Apply one proposal only after explicit approval.

    Without approved=True this is a no-op. Even approved, only exact-
    duplicate/empty removal is automatic; merges, splits and unsafe
    reviews return for manual editing.
    """
    proposal = dict(proposal or {})
    if not approved:
        return {"applied": False, "status": "pending",
                "reason": "Approval required; proposal left unchanged."}
    kind = proposal.get("kind")
    if kind not in ("remove_duplicates", "remove_empty"):
        return {"applied": False, "status": "approved_manual_review",
                "reason": f"{kind or 'proposal'} needs manual editing; nothing changed."}
    remove_ids = {str(i) for i in proposal.get("entry_ids") or []}
    remove_ids.discard(str(proposal.get("keep_id")))
    before = list(store.entries)
    store.entries = [e for e in store.entries
                     if str(_entry_field(e, "id")) not in remove_ids]
    removed = len(before) - len(store.entries)
    if removed:
        try:
            store._save()
        except BaseException:
            store.entries = before
            raise
    return {"applied": bool(removed), "status": "applied" if removed else "no_change",
            "removed": removed}
