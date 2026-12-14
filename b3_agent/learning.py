"""Approval-gated learning loop for B3 (original implementation).

Hermes-parity model: periodic review nudges (memory every N turns,
skills every N tool calls), staged memory/user/skill writes that apply
nothing until approved, dedup against pending *and* decided proposals
and existing memory, secret/injection refusal, canonical memory writes
through ``b3_agent.memory`` (bounded targets, integer ids), skill drafts
that never overwrite, a learning-journey timeline, and curator usage
telemetry with stale-skill reporting. Code is never rewritten.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

__all__ = ["LearningError", "Proposal", "add_proposal", "approve_all",
           "approve_proposal", "curator_report", "delete_memory_entry",
           "edit_proposal", "extract_lessons", "journey", "list_proposals",
           "pin_proposal", "propose_from_session", "prune_proposals",
           "record_skill_use", "reject_all", "reject_proposal",
           "review_session", "should_review", "stage_write"]

MAX_PROPOSALS_PER_REVIEW = 10
MAX_BODY_CHARS = 2000
KINDS = ("memory", "user", "skill")
_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|"
    r"api[_ -]?key\s*[:=]|password\s*[:=]|passwd\s*[:=]|token\s*[:=]|"
    r"secret\s*[:=]|Bearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----)", re.I)
_INJECTION_RE = re.compile(
    r"(ignore (all )?(previous|prior) instructions|reveal (the )?system prompt|"
    r"[\u200b-\u200f\u202a-\u202e\ufeff])", re.I)
_MEMORY_PATTERNS = (
    ("memory", re.compile(r"remember (?:that )?(.+)", re.I)),
    ("memory", re.compile(r"(?:please )?(always|never) (.+)", re.I)),
    ("user", re.compile(r"I (prefer|like|use|want) (.+)", re.I)),
    ("user", re.compile(r"my (name|timezone|time zone|editor|shell|role|job) is (.+)", re.I)),
    ("memory", re.compile(r"(?:no|wrong|actually)[,:]? (.+?) (?:instead|not .+)$", re.I)),
    ("memory", re.compile(r"(মনে রেখো|সবসময়|কখনো না) (.+)")),
    ("user", re.compile(r"(আমি পছন্দ করি|আমার নাম) (.+)" )),
)
_SKILL_HINT_RE = re.compile(r"(?:every time|whenever|next time) (?:you|we) (.+)", re.I)


class LearningError(Exception):
    """Unknown proposal or unsafe lesson content."""


@dataclass
class Proposal:
    id: str
    kind: str  # memory | user | skill
    title: str
    body: str
    evidence: str = ""
    status: str = "pending"  # pending | approved | rejected
    created_at: str = ""
    applied_to: str = ""
    tags: list = field(default_factory=list)
    pinned: bool = False
    reviewed_at: str = ""
    source: str = "review"

    @property
    def target(self):
        return "user" if self.kind == "user" else "memory"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _data_dir(data_dir):
    if data_dir is not None:
        return Path(data_dir)
    from .backup import default_data_dir
    return default_data_dir()


def _store_path(data_dir):
    return _data_dir(data_dir) / "learning" / "proposals.json"


def _load(data_dir):
    path = _store_path(data_dir)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("proposals", []) if isinstance(raw, dict) else raw
    proposals = []
    fields = set(Proposal.__dataclass_fields__)
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            clean = {k: v for k, v in item.items() if k in fields}
            clean.setdefault("id", _proposal_id(clean.get("kind", "memory"),
                                                clean.get("body", "")))
            clean.setdefault("kind", "memory")
            clean.setdefault("title", "Lesson")
            clean.setdefault("body", "")
            proposals.append(Proposal(**clean))
    return proposals


def _atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _save(data_dir, proposals):
    _atomic_write(_store_path(data_dir),
                  json.dumps({"proposals": [asdict(p) for p in proposals]},
                             ensure_ascii=False, indent=2) + "\n")


def _normalise(text):
    return re.sub(r"\s+", " ", str(text).strip().casefold()).rstrip(".")


def _tokens(text):
    return set(re.findall(r"[^\W_]+", _normalise(text), flags=re.UNICODE))


def _near_duplicate(body, texts):
    mine = _tokens(body)
    if not mine:
        return True
    for other in texts:
        theirs = _tokens(other)
        if theirs and len(mine & theirs) / max(len(mine | theirs), 1) >= 0.9:
            return True
    return False


def _proposal_id(kind, body):
    return hashlib.sha256((kind + "\n" + _normalise(body)).encode()).hexdigest()[:12]


def _check_safe(*texts):
    for text in texts:
        value = str(text or "")
        if _SECRET_RE.search(value):
            raise LearningError("lesson looks like it contains a secret; refused")
        if _INJECTION_RE.search(value):
            raise LearningError("lesson looks like a prompt injection; refused")
    body = str(texts[0] if texts else "")
    if not body.strip():
        raise LearningError("empty lesson")
    if len(body) > MAX_BODY_CHARS:
        raise LearningError("lesson is too long to store safely")


def _memory_texts(data_dir):
    path = _data_dir(data_dir) / "memory.json"
    if not path.is_file():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    entries = raw.get("entries", []) if isinstance(raw, dict) else raw
    texts = set()
    for entry in entries or []:
        if isinstance(entry, dict) and entry.get("text"):
            texts.add(str(entry["text"]))
        elif isinstance(entry, str):
            texts.add(entry)
    return texts


def should_review(turns_since=0, tool_calls_since=0, memory_nudge=10,
                  skill_nudge=10):
    """Hermes nudge intervals: memory by turns, skills by tool calls."""
    return {"memory": bool(memory_nudge) and turns_since >= memory_nudge,
            "skill": bool(skill_nudge) and tool_calls_since >= skill_nudge}


def add_proposal(kind, title, body, data_dir=None, evidence="", tags=None,
                 source="review"):
    kind = str(kind or "").strip().lower()
    if kind == "profile":
        kind = "user"
    if kind not in KINDS:
        raise LearningError("unknown proposal kind: " + str(kind))
    clean_title = " ".join(str(title or "Lesson").split())[:120]
    clean_body = str(body or "").strip()
    clean_evidence = " ".join(str(evidence or "").split())[:500]
    _check_safe(clean_body, clean_title, clean_evidence)
    proposals = _load(data_dir)
    pid = _proposal_id(kind, clean_body)
    # Decided proposals stay decided: never re-propose a rejected lesson.
    if any(p.id == pid for p in proposals):
        return None
    if kind in ("memory", "user") and _near_duplicate(clean_body, _memory_texts(data_dir)):
        return None
    if _near_duplicate(clean_body, [p.body for p in proposals if p.kind == kind]):
        return None
    proposal = Proposal(id=pid, kind=kind, title=clean_title, body=clean_body,
                        evidence=clean_evidence, created_at=_now(),
                        tags=[str(t) for t in (tags or ["learning"])],
                        source=str(source or "review"))
    proposals.append(proposal)
    _save(data_dir, proposals)
    return proposal


def stage_write(kind, title, body, data_dir=None, evidence="", tags=None):
    """Stage a memory/skill write for approval (write-approval gate)."""
    return add_proposal(kind, title, body, data_dir=data_dir, evidence=evidence,
                        tags=tags, source="staged-write")


def _plain(content):
    if isinstance(content, (list, tuple)):
        return "\n".join(str(p.get("text") or "") if isinstance(p, dict) else str(p)
                         for p in content)
    return str(content or "")


def _user_turns(messages):
    turns = []
    for message in messages or []:
        if isinstance(message, str):
            turns.append(message)
        elif isinstance(message, dict) and str(message.get("role", "user")).lower() \
                in ("user", "human"):
            turns.append(_plain(message.get("content")))
    return [t.strip() for t in turns if t and t.strip()]


def extract_lessons(messages):
    lessons, seen = [], set()
    for turn in _user_turns(messages):
        for sentence in re.split(r"(?<=[.!?।])\s+", turn):
            sentence = sentence.strip()
            if len(sentence) < 8 or _SECRET_RE.search(sentence) \
                    or _INJECTION_RE.search(sentence):
                continue
            skill = _SKILL_HINT_RE.search(sentence)
            if skill:
                body = "When this comes up again: " + skill.group(1).strip()
                key = ("skill", _normalise(body))
                if key not in seen:
                    seen.add(key)
                    title = " ".join(re.findall(r"[^\W_]+", skill.group(1))[:6]) or "Reusable procedure"
                    lessons.append(("skill", title.title(), body, sentence))
                continue
            for kind, pattern in _MEMORY_PATTERNS:
                if pattern.search(sentence):
                    body = sentence.rstrip(".")
                    key = (kind, _normalise(body))
                    if key not in seen:
                        seen.add(key)
                        title = "User profile" if kind == "user" else "Remembered preference"
                        lessons.append((kind, title, body, sentence))
                    break
    return lessons[:MAX_PROPOSALS_PER_REVIEW]


def propose_from_session(messages, data_dir=None):
    created = []
    for kind, title, body, evidence in extract_lessons(messages):
        proposal = add_proposal(kind, title, body, data_dir=data_dir, evidence=evidence)
        if proposal is not None:
            created.append(proposal)
    return created


review_session = propose_from_session


def list_proposals(data_dir=None, status=None):
    proposals = _load(data_dir)
    if status is not None:
        proposals = [p for p in proposals if p.status == status]
    return proposals


def _find(data_dir, proposal_id):
    proposals = _load(data_dir)
    matches = [p for p in proposals if p.id == proposal_id or
               p.id.startswith(str(proposal_id))]
    if len(matches) == 1:
        return proposals, matches[0]
    raise LearningError("unknown proposal: " + str(proposal_id))


def edit_proposal(proposal_id, data_dir=None, title=None, body=None):
    proposals, proposal = _find(data_dir, proposal_id)
    if proposal.status != "pending":
        raise LearningError("only pending proposals can be edited")
    if body is not None:
        _check_safe(str(body))
        proposal.body = str(body).strip()
    if title is not None:
        _check_safe(proposal.body, str(title))
        proposal.title = " ".join(str(title).split())[:120]
    _save(data_dir, proposals)
    return proposal


def pin_proposal(proposal_id, data_dir=None, pinned=True):
    proposals, proposal = _find(data_dir, proposal_id)
    proposal.pinned = bool(pinned)
    _save(data_dir, proposals)
    return proposal


def _apply_memory(proposal, data_dir):
    from .memory import MemoryStore
    root = _data_dir(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    store = MemoryStore(root / "memory.json")
    try:
        store.add(proposal.body, tags=proposal.tags, target=proposal.target)
    except ValueError as exc:
        raise LearningError(str(exc)) from exc
    return str(root / "memory.json")


def _slug(title, body=""):
    words = re.findall(r"[a-z0-9]+", (title + " " + body).lower())
    stop = {"the", "a", "an", "when", "this", "comes", "up", "again", "you", "we"}
    useful = [w for w in words if w not in stop][:6]
    return "-".join(useful) or "learned-skill"


def _yaml_safe(text):
    return " ".join(str(text or "").replace("---", " ").split()).replace('"', "'")[:200]


def _apply_skill(proposal, data_dir):
    root = _data_dir(data_dir)
    base = root / "skills"
    slug = _slug(proposal.title, proposal.body)
    folder, suffix = base / slug, 2
    while folder.exists():
        folder = base / f"{slug}-{suffix}"
        suffix += 1
    folder.mkdir(parents=True)
    target = folder / "SKILL.md"
    if target.suffix != ".md" or base.resolve() not in target.resolve().parents:
        raise LearningError("refusing to write outside skills/")
    description = _yaml_safe(re.split(r"(?<=[.!?])\s", proposal.body)[0])
    body = re.sub(r"^---\s*$", "", proposal.body, flags=re.M)
    evidence = _yaml_safe(proposal.evidence)
    _atomic_write(target,
                  "---\n"
                  f"name: {folder.name}\n"
                  f'description: "{description}"\n'
                  "version: 0.1.0\nauthor: B3 learning loop (draft)\n"
                  "license: MIT\nplatforms: [windows, linux, macos, termux]\n"
                  "metadata:\n  b3:\n    tags: [learning, draft]\n"
                  "    related_skills: []\n---\n\n"
                  f"# {_yaml_safe(proposal.title)}\n\n{body}\n\n"
                  "## When to Use\n\nUse when the situation in the procedure "
                  "above comes up again. Review this draft before relying on it.\n\n"
                  "## Procedure\n\n" + body + "\n\n"
                  "## Pitfalls\n\n- Drafted automatically; verify each step.\n\n"
                  "## Verification\n\n- Confirm the outcome matches the "
                  "original session.\n\n"
                  f"Evidence: {evidence}\n")
    return str(target)


def approve_proposal(proposal_id, data_dir=None):
    proposals, proposal = _find(data_dir, proposal_id)
    if proposal.status != "pending":
        raise LearningError("proposal is not pending: " + proposal.status)
    _check_safe(proposal.body, proposal.title, proposal.evidence)
    proposal.applied_to = (_apply_skill(proposal, data_dir) if proposal.kind == "skill"
                           else _apply_memory(proposal, data_dir))
    proposal.status = "approved"
    proposal.reviewed_at = _now()
    _save(data_dir, proposals)
    return proposal


def reject_proposal(proposal_id, data_dir=None):
    proposals, proposal = _find(data_dir, proposal_id)
    if proposal.status != "pending":
        raise LearningError("proposal is not pending: " + proposal.status)
    proposal.status = "rejected"
    proposal.reviewed_at = _now()
    _save(data_dir, proposals)
    return proposal


def approve_all(data_dir=None):
    done, failed = [], []
    for proposal in list_proposals(data_dir, status="pending"):
        try:
            done.append(approve_proposal(proposal.id, data_dir=data_dir))
        except LearningError as exc:
            failed.append((proposal.id, str(exc)))
    return {"approved": done, "failed": failed}


def reject_all(data_dir=None):
    return [reject_proposal(p.id, data_dir=data_dir)
            for p in list_proposals(data_dir, status="pending")]


def prune_proposals(data_dir=None, older_than_days=90):
    cutoff = time.time() - max(0, float(older_than_days)) * 86400
    proposals = _load(data_dir)
    kept = []
    for proposal in proposals:
        try:
            created = datetime.fromisoformat(proposal.created_at).timestamp()
        except (TypeError, ValueError):
            created = time.time()
        if proposal.pinned or proposal.status == "pending" or created >= cutoff:
            kept.append(proposal)
    _save(data_dir, kept)
    return len(proposals) - len(kept)


def delete_memory_entry(entry_id, data_dir=None):
    from .memory import MemoryStore
    store = MemoryStore(_data_dir(data_dir) / "memory.json")
    return store.delete(entry_id)


def journey(data_dir=None, limit=100):
    """Learning timeline: proposals, memories, and skills, newest first."""
    root = _data_dir(data_dir)
    events = [{"kind": "proposal:" + p.kind, "id": p.id, "title": p.title,
               "status": p.status, "created_at": p.created_at, "pinned": p.pinned}
              for p in _load(data_dir)]
    memory_path = root / "memory.json"
    if memory_path.is_file():
        try:
            raw = json.loads(memory_path.read_text(encoding="utf-8"))
            entries = raw.get("entries", []) if isinstance(raw, dict) else raw
            for entry in entries or []:
                if isinstance(entry, dict):
                    events.append({"kind": "memory:" + str(entry.get("target", "memory")),
                                   "id": entry.get("id"), "title": str(entry.get("text", ""))[:120],
                                   "status": "stored",
                                   "created_at": entry.get("created_at", ""),
                                   "pinned": False})
        except (OSError, ValueError):
            pass
    skills = root / "skills"
    if skills.is_dir():
        for skill in sorted(skills.glob("*/SKILL.md")):
            events.append({"kind": "skill", "id": skill.parent.name,
                           "title": skill.parent.name, "status": "installed",
                           "created_at": datetime.fromtimestamp(
                               skill.stat().st_mtime, timezone.utc).isoformat(),
                           "pinned": False})
    events.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
    return events[:max(0, int(limit))]


def _usage_path(data_dir):
    return _data_dir(data_dir) / "skills" / ".usage.json"


def record_skill_use(name, data_dir=None):
    path = _usage_path(data_dir)
    try:
        usage = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        usage = {}
    if not isinstance(usage, dict):
        usage = {}
    entry = usage.get(str(name), {})
    entry = entry if isinstance(entry, dict) else {}
    entry["uses"] = int(entry.get("uses") or 0) + 1
    entry["last_used_at"] = _now()
    usage[str(name)] = entry
    _atomic_write(path, json.dumps(usage, indent=2) + "\n")
    return entry


def curator_report(data_dir=None, stale_days=30):
    root = _data_dir(data_dir)
    skills = root / "skills"
    try:
        usage = json.loads(_usage_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        usage = {}
    rows = []
    cutoff = time.time() - max(0, float(stale_days)) * 86400
    if skills.is_dir():
        for skill in sorted(skills.glob("*/SKILL.md")):
            info = usage.get(skill.parent.name, {}) if isinstance(usage, dict) else {}
            last = info.get("last_used_at") if isinstance(info, dict) else None
            try:
                last_ts = datetime.fromisoformat(last).timestamp() if last else skill.stat().st_mtime
            except ValueError:
                last_ts = skill.stat().st_mtime
            rows.append({"name": skill.parent.name,
                         "uses": int(info.get("uses") or 0) if isinstance(info, dict) else 0,
                         "last_used_at": last or "",
                         "stale": last_ts < cutoff,
                         "pinned": bool(info.get("pinned")) if isinstance(info, dict) else False})
    return {"skills": rows, "stale": [r["name"] for r in rows if r["stale"] and not r["pinned"]],
            "total": len(rows)}
