"""Self-improvement for B3, through memory and skills.

B3 never silently rewrites its own code. It records lessons in
memory, proposes improvements from recent work, and saves a draft
skill only after the user approves. User skills are versioned
(SKILL.md.bak) so a bad lesson can be rolled back.
"""

from __future__ import annotations

import re
from collections import Counter

from .skills import save_user_skill


def record_lesson(memory, text):
    """Save one lesson: what worked, what failed, what to do next."""
    return memory.add(str(text).strip(), tags=["lesson"])


def list_lessons(memory, limit=10):
    lessons = [entry for entry in memory.list()
               if "lesson" in entry.tags]
    return lessons[:limit]


def _recent_user_messages(session, limit=8):
    if session is None:
        return []
    messages = [str(m.get("content") or "") for m in session.messages
                if m.get("role") == "user"]
    return messages[-limit:]


def _tool_failures(session):
    if session is None:
        return []
    failures = []
    for message in session.messages:
        content = str(message.get("content") or "")
        if "✗" in content or content.startswith("API error"):
            failures.append(content[:160])
    return failures[-5:]


def _repeated_pattern(messages):
    words = []
    for message in messages:
        words.extend(word for word in re.findall(r"[a-z]{4,}", message.lower())
                     if word not in {"please", "with", "this", "that", "from"})
    if not words:
        return ""
    word, count = Counter(words).most_common(1)[0]
    return word if count >= 3 else ""


def propose_improvement(session=None, memory=None, skills=None):
    """Draft an improvement from recent history, failures, lessons."""
    recent = _recent_user_messages(session)
    failures = _tool_failures(session)
    lessons = list_lessons(memory, limit=5) if memory is not None else []
    pattern = _repeated_pattern(recent)
    topic = pattern or "general-work"
    skill_name = "learned-" + re.sub(r"[^a-z0-9-]+", "-", topic).strip("-")
    memory_entry = (
        "Lesson from self-review: recent tasks were about "
        + (recent[-1][:120] if recent else "general terminal work")
        + ". Check memory and skills before starting similar work.")
    if failures:
        memory_entry += " Avoid repeating: " + failures[-1]
    body_lines = [
        "# " + skill_name,
        "",
        "Use when the task is about " + topic + ".",
        "",
        "Steps learned from previous B3 sessions:",
        "1. Recall relevant memory before starting.",
        "2. Work in small steps and show tool activity.",
        "3. Ask for approval before writing files or running commands.",
        "4. Verify the result, then record a short lesson with /learn.",
    ]
    if lessons:
        body_lines.append("")
        body_lines.append("Lessons so far:")
        for lesson in lessons:
            body_lines.append("- " + lesson.text)
    if pattern:
        suggestion = (
            "This kind of task keeps repeating (\"" + pattern
            + "\"). Turning it into a skill will make B3 faster at it.")
    else:
        suggestion = "Saving this as a skill will help similar tasks later."
    return {
        "summary": suggestion,
        "memory_entry": memory_entry,
        "skill_name": skill_name,
        "skill_description": "Learned workflow for " + topic + " tasks",
        "skill_body": "\n".join(body_lines),
        "failures": failures,
    }


def proposal_text(proposal):
    lines = [
        "Self-review proposal (nothing is saved yet):",
        proposal["summary"],
        "",
        "New memory entry:",
        "  " + proposal["memory_entry"],
        "",
        "Draft user skill: " + proposal["skill_name"],
        "  " + proposal["skill_description"],
    ]
    if proposal.get("failures"):
        lines.append("")
        lines.append("Recent failures considered:")
        for failure in proposal["failures"]:
            lines.append("  " + failure)
    return "\n".join(lines)


def apply_improvement(proposal, memory, approve_fn, user_skills_dir=None):
    """Save a proposal ONLY after approval. Returns True if saved."""
    if approve_fn is None or not approve_fn(proposal_text(proposal)):
        return False
    if memory is not None:
        memory.add(proposal["memory_entry"], tags=["lesson", "self-review"])
    save_user_skill(
        proposal["skill_name"], proposal["skill_description"],
        proposal["skill_body"], user_dir=user_skills_dir)
    return True
