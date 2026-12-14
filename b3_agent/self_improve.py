"""Self-improvement for B3, through memory and skills (original code).

B3 never silently rewrites its own code. Lessons are secret-redacted,
proposals are evaluated and applied only after approval, application is
idempotent, and a failed skill save rolls the memory entry back.
Existing skills are detected so a proposal patches instead of blindly
duplicating (Hermes skill-maintenance behaviour).
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter

from .skills import save_user_skill

_SECRET = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+\S+|"
    r"(?:api[_ -]?key|access[_ -]?token|password|passwd|secret)\s*[:=]\s*\S+)", re.I)
_STOP = {"please", "with", "this", "that", "from", "have", "will", "would",
         "there", "their", "about", "করো", "করে", "হবে", "আমি", "তুমি"}


def redact_secrets(text):
    return _SECRET.sub("[REDACTED]", str(text or ""))


def _entries(memory):
    if memory is None:
        return []
    entries = getattr(memory, "entries", None)
    if entries is None and hasattr(memory, "list"):
        entries = memory.list()
    return list(entries or [])


def record_lesson(memory, text):
    cleaned = redact_secrets(" ".join(str(text or "").split()))
    if not cleaned:
        raise ValueError("lesson text must not be empty")
    return memory.add(cleaned, tags=["lesson"])


def list_lessons(memory, limit=10):
    lessons = [e for e in _entries(memory)
               if "lesson" in (getattr(e, "tags", None) or [])]
    return lessons[-max(0, int(limit)):][::-1] if limit else []


def _messages(session):
    if session is None:
        return []
    raw = session.get("messages") if isinstance(session, dict) else getattr(session, "messages", session)
    result = []
    for message in raw or []:
        if isinstance(message, dict):
            result.append(message)
        elif message is not None:
            result.append({"role": "user", "content": str(message)})
    return result


def _plain(content):
    if isinstance(content, (list, tuple)):
        return "\n".join(str(p.get("text") or "") if isinstance(p, dict) else str(p)
                         for p in content)
    return str(content or "")


def _recent_user_messages(session, limit=8):
    return [redact_secrets(_plain(m.get("content")))
            for m in _messages(session) if m.get("role") == "user"][-limit:]


def _tool_failures(session):
    failures = []
    for message in _messages(session):
        content = redact_secrets(_plain(message.get("content")))
        role = str(message.get("role") or "")
        if "✗" in content or content.startswith("API error") or \
                (role == "tool" and re.search(r"\b(error|failed|exception|traceback)\b", content, re.I)):
            failures.append(" ".join(content.split())[:160])
    return failures[-5:]


def _repeated_pattern(messages):
    words = []
    for message in messages:
        words.extend(w for w in re.findall(r"[^\W_]{4,}", message.casefold(), re.UNICODE)
                     if w not in _STOP)
    if not words:
        return ""
    word, count = Counter(words).most_common(1)[0]
    return word if count >= 3 else ""


def _skill_names(skills):
    names = set()
    for skill in skills or []:
        if isinstance(skill, dict):
            name = skill.get("name") or skill.get("id")
        else:
            name = getattr(skill, "name", None) or str(skill)
        if name:
            names.add(str(name))
    return names


def propose_improvement(session=None, memory=None, skills=None):
    recent = _recent_user_messages(session)
    failures = _tool_failures(session)
    lessons = list_lessons(memory, limit=5) if memory is not None else []
    pattern = _repeated_pattern(recent)
    topic = pattern or "general-work"
    ascii_topic = re.sub(r"[^a-z0-9-]+", "-", topic.lower()).strip("-")
    if not ascii_topic:
        ascii_topic = "topic-" + hashlib.sha256(topic.encode()).hexdigest()[:6]
    skill_name = "learned-" + ascii_topic
    existing = skill_name in _skill_names(skills)
    memory_entry = (
        "Lesson from self-review: recent tasks were about "
        + (" ".join(recent[-1].split())[:120] if recent else "general terminal work")
        + ". Check memory and skills before starting similar work.")
    if failures:
        memory_entry += " Avoid repeating: " + failures[-1]
    body_lines = ["# " + skill_name, "",
                  "## When to Use", "",
                  f"Use when the task is about {topic}.", "",
                  "## Procedure", "",
                  "1. Recall relevant memory before starting.",
                  "2. Work in small steps and show tool activity.",
                  "3. Ask for approval before writing files or running commands.",
                  "4. Verify the result, then record a short lesson with /learn.", "",
                  "## Pitfalls", "",
                  "- Do not repeat recorded failures; check them first.", "",
                  "## Verification", "",
                  "- Confirm the outcome and report evidence."]
    if lessons:
        body_lines += ["", "Lessons so far:"] + \
            ["- " + redact_secrets(lesson.text) for lesson in lessons]
    suggestion = (f'This kind of task keeps repeating ("{pattern}"). '
                  + ("Patching the existing skill will make B3 faster at it."
                     if existing else
                     "Turning it into a skill will make B3 faster at it.")) \
        if pattern else "Saving this as a skill will help similar tasks later."
    proposal = {"summary": suggestion, "memory_entry": redact_secrets(memory_entry),
                "skill_name": skill_name,
                "skill_description": "Learned workflow for " + topic + " tasks",
                "skill_body": redact_secrets("\n".join(body_lines)),
                "failures": failures, "existing_skill": existing,
                "action": "patch" if existing else "create"}
    proposal["fingerprint"] = hashlib.sha256(
        (proposal["skill_name"] + "\n" + proposal["memory_entry"]).encode()).hexdigest()[:12]
    proposal["evaluation"] = evaluate_proposal(proposal)
    return proposal


def evaluate_proposal(proposal):
    problems = []
    if not isinstance(proposal, dict):
        return {"ok": False, "problems": ["proposal is not a mapping"]}
    for key in ("summary", "memory_entry", "skill_name", "skill_body"):
        if not str(proposal.get(key) or "").strip():
            problems.append(f"missing {key}")
    joined = " ".join(str(proposal.get(k) or "") for k in proposal)
    if _SECRET.search(joined):
        problems.append("contains a secret")
    if len(str(proposal.get("skill_body") or "")) > 20000:
        problems.append("skill body too large")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(proposal.get("skill_name") or "")):
        problems.append("invalid skill name")
    return {"ok": not problems, "problems": problems}


def proposal_text(proposal):
    lines = ["Self-review proposal (nothing is saved yet):", proposal["summary"], "",
             "New memory entry:", "  " + proposal["memory_entry"], "",
             f"Draft user skill ({proposal.get('action', 'create')}): " + proposal["skill_name"],
             "  " + proposal["skill_description"]]
    if proposal.get("failures"):
        lines += ["", "Recent failures considered:"] + \
            ["  " + failure for failure in proposal["failures"]]
    return redact_secrets("\n".join(lines))


def stage_improvement(proposal, data_dir):
    """Stage the proposal in the learning approval queue instead of applying."""
    from .learning import stage_write
    return stage_write("skill", proposal["skill_name"], proposal["skill_body"],
                       data_dir=data_dir, evidence=proposal.get("summary", ""),
                       tags=["lesson", "self-review"])


def apply_improvement(proposal, memory, approve_fn, user_skills_dir=None):
    evaluation = evaluate_proposal(proposal)
    if not evaluation["ok"]:
        raise ValueError("unsafe proposal: " + "; ".join(evaluation["problems"]))
    if approve_fn is None or not approve_fn(proposal_text(proposal)):
        return False
    added = None
    already = memory is not None and any(
        getattr(e, "text", "") == proposal["memory_entry"] for e in _entries(memory))
    if memory is not None and not already:
        added = memory.add(proposal["memory_entry"], tags=["lesson", "self-review"])
    try:
        save_user_skill(proposal["skill_name"], proposal["skill_description"],
                        proposal["skill_body"], user_dir=user_skills_dir)
    except BaseException:
        if added is not None and hasattr(memory, "delete"):
            memory.delete(added.id)  # no partial application
        raise
    return True
