"""Approval-gated learning loop.

After a session, B3 can review what happened and *propose* lessons:
a fact worth remembering, a preference worth keeping, or a reusable
procedure worth turning into a skill draft.  Proposals are the
whole point of this module, and their rules are strict:

- Nothing is applied silently.  A proposal sits in
  ``<data_dir>/learning/proposals.json`` with status ``pending``
  until a person approves or rejects it by id.
- Approving a memory proposal appends one entry to ``memory.json``
  (the same shape ``b3_agent.memory`` writes).  Approving a skill
  proposal writes one ``SKILL.md`` draft under ``skills/`` and
  never overwrites an existing skill.
- Code is never rewritten.  This module writes only JSON state and
  Markdown skill drafts inside the data directory; there is no
  path by which a lesson edits B3 itself.
- Secret-looking text (API keys, tokens, passwords) is refused as
  a lesson, so credentials cannot be laundered into memory.
- Duplicates are dropped, against both existing memory and
  already-pending proposals.

Extraction here is deliberately small and deterministic (patterns
over user turns: "remember that ...", "always/never ...", "I
prefer ...", corrections, and repeated successful procedures).
A model-based reviewer can feed the same proposal store through
``add_proposal``; the approval gate is what matters, not the
source of the suggestion.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

__all__ = [
    "LearningError",
    "Proposal",
    "add_proposal",
    "approve_proposal",
    "extract_lessons",
    "list_proposals",
    "propose_from_session",
    "reject_proposal",
    "review_session",
]

MAX_PROPOSALS_PER_REVIEW = 10
MAX_BODY_CHARS = 2000

_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|api[_ ]?key\s*[:=]|password\s*[:=]|"
    r"token\s*[:=]|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
    re.IGNORECASE,
)
_MEMORY_PATTERNS = (
    re.compile(r"remember (?:that )?(.+)", re.IGNORECASE),
    re.compile(r"(?:please )?(always|never) (.+)", re.IGNORECASE),
    re.compile(r"I (prefer|like|use|want) (.+)", re.IGNORECASE),
    re.compile(r"my (name|timezone|time zone|editor|shell) is (.+)",
               re.IGNORECASE),
    re.compile(r"(?:no|wrong|actually)[,:]? (.+?) (?:instead|not .+)$",
               re.IGNORECASE),
)
_SKILL_HINT_RE = re.compile(
    r"(?:every time|whenever|next time) (?:you|we) (.+)", re.IGNORECASE
)


class LearningError(Exception):
    """Raised for unknown proposals or unsafe lesson content."""


@dataclass
class Proposal:
    id: str
    kind: str  # "memory" or "skill"
    title: str
    body: str
    evidence: str = ""
    status: str = "pending"  # pending | approved | rejected
    created_at: str = ""
    applied_to: str = ""
    tags: list = field(default_factory=list)


def _now():
    return datetime.now(timezone.utc).isoformat()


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
    return [Proposal(**item) for item in items if isinstance(item, dict)]


def _save(data_dir, proposals):
    path = _store_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"proposals": [asdict(p) for p in proposals]}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _normalise(text):
    return re.sub(r"\s+", " ", str(text).strip().lower()).rstrip(".")


def _proposal_id(kind, body):
    digest = hashlib.sha256((kind + "\n" + _normalise(body)).encode())
    return digest.hexdigest()[:12]


def _check_safe(body):
    if not str(body).strip():
        raise LearningError("empty lesson")
    if len(body) > MAX_BODY_CHARS:
        raise LearningError("lesson is too long to store safely")
    if _SECRET_RE.search(body):
        raise LearningError("lesson looks like it contains a secret; refused")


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
            texts.add(_normalise(entry["text"]))
        elif isinstance(entry, str):
            texts.add(_normalise(entry))
    return texts


def add_proposal(kind, title, body, data_dir=None, evidence="", tags=None):
    """Store one pending proposal; return it, or None if a duplicate."""
    if kind not in ("memory", "skill"):
        raise LearningError("unknown proposal kind: " + str(kind))
    _check_safe(body)
    proposals = _load(data_dir)
    pid = _proposal_id(kind, body)
    if any(p.id == pid and p.status == "pending" for p in proposals):
        return None
    if kind == "memory" and _normalise(body) in _memory_texts(data_dir):
        return None
    proposal = Proposal(
        id=pid, kind=kind, title=str(title).strip()[:120],
        body=str(body).strip(), evidence=str(evidence)[:500],
        created_at=_now(), tags=list(tags or ["learning"]),
    )
    proposals.append(proposal)
    _save(data_dir, proposals)
    return proposal


def _user_turns(messages):
    turns = []
    for message in messages or []:
        if isinstance(message, str):
            turns.append(message)
        elif isinstance(message, dict):
            role = str(message.get("role", "user")).lower()
            if role in ("user", "human"):
                turns.append(str(message.get("content", "")))
    return [t.strip() for t in turns if t and t.strip()]


def extract_lessons(messages):
    """Deterministically extract (kind, title, body, evidence) lessons."""
    lessons = []
    seen = set()
    for turn in _user_turns(messages):
        for sentence in re.split(r"(?<=[.!?])\s+", turn):
            sentence = sentence.strip()
            if len(sentence) < 8 or _SECRET_RE.search(sentence):
                continue
            skill = _SKILL_HINT_RE.search(sentence)
            if skill:
                body = "When this comes up again: " + skill.group(1).strip()
                key = ("skill", _normalise(body))
                if key not in seen:
                    seen.add(key)
                    lessons.append(("skill", "Reusable procedure", body,
                                    sentence))
                continue
            for pattern in _MEMORY_PATTERNS:
                match = pattern.search(sentence)
                if not match:
                    continue
                body = sentence.rstrip(".")
                key = ("memory", _normalise(body))
                if key not in seen:
                    seen.add(key)
                    lessons.append(("memory", "Remembered preference",
                                    body, sentence))
                break
    return lessons[:MAX_PROPOSALS_PER_REVIEW]


def propose_from_session(messages, data_dir=None):
    """Review a session and store pending proposals; apply nothing."""
    created = []
    for kind, title, body, evidence in extract_lessons(messages):
        proposal = add_proposal(kind, title, body, data_dir=data_dir,
                                evidence=evidence)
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
    for proposal in proposals:
        if proposal.id == proposal_id:
            return proposals, proposal
    raise LearningError("unknown proposal: " + str(proposal_id))


def _apply_memory(proposal, data_dir):
    root = _data_dir(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / "memory.json"
    entries = []
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            entries = raw.get("entries", []) if isinstance(raw, dict) else raw
        except (OSError, ValueError):
            entries = []
    if _normalise(proposal.body) not in _memory_texts(data_dir):
        entries.append({
            "id": proposal.id,
            "text": proposal.body,
            "tags": proposal.tags,
            "created_at": _now(),
        })
        path.write_text(json.dumps(entries, indent=2) + "\n",
                        encoding="utf-8")
    return str(path)


def _slug(title):
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug or "learned-skill"


def _apply_skill(proposal, data_dir):
    root = _data_dir(data_dir)
    base = root / "skills"
    folder = base / _slug(proposal.title)
    suffix = 2
    while folder.exists():
        folder = base / (_slug(proposal.title) + "-" + str(suffix))
        suffix += 1
    folder.mkdir(parents=True)
    target = folder / "SKILL.md"
    # Hard guard: learning may only ever write a Markdown skill draft.
    if target.suffix != ".md" or base.resolve() not in target.resolve().parents:
        raise LearningError("refusing to write outside skills/")
    target.write_text(
        "---\nname: " + folder.name + "\n"
        "description: Draft proposed by the B3 learning loop; "
        "review before use.\n---\n\n"
        "# " + proposal.title + "\n\n" + proposal.body + "\n\n"
        "Evidence from the session that proposed this:\n\n> "
        + proposal.evidence.replace("\n", " ") + "\n",
        encoding="utf-8",
    )
    return str(target)


def approve_proposal(proposal_id, data_dir=None):
    """Apply one pending proposal after explicit human approval."""
    proposals, proposal = _find(data_dir, proposal_id)
    if proposal.status != "pending":
        raise LearningError("proposal is not pending: " + proposal.status)
    _check_safe(proposal.body)
    if proposal.kind == "memory":
        proposal.applied_to = _apply_memory(proposal, data_dir)
    else:
        proposal.applied_to = _apply_skill(proposal, data_dir)
    proposal.status = "approved"
    _save(data_dir, proposals)
    return proposal


def reject_proposal(proposal_id, data_dir=None):
    """Mark one pending proposal rejected; apply nothing."""
    proposals, proposal = _find(data_dir, proposal_id)
    if proposal.status != "pending":
        raise LearningError("proposal is not pending: " + proposal.status)
    proposal.status = "rejected"
    _save(data_dir, proposals)
    return proposal
