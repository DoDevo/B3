"""Single-task delegation for B3: one child agent, one summary back.

Original B3 code. A delegated task runs in a fresh session that shares
nothing with the parent conversation except what the caller puts in
``context``. The child inherits the parent's approval callables (it can
never approve more than the parent could), loses a small set of tools
that make no sense for a child (delegating again, writing long-term
memory), is capped at a number of tool steps, and can be cancelled
through a shared flag. Only a bounded summary returns to the parent.

Integration (owned by cli.py / advanced.py, not this module):
  /delegate <task>  -> delegate(agent, task)["result"]
  /stop             -> set agent.stop_requested = True, or cancel the
                       CancellationToken passed as ``cancel_event``;
                       clear the flag before the next /delegate.
"""

from __future__ import annotations

import inspect
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Optional

DEFAULT_MAX_STEPS = 6
DEFAULT_SUMMARY_LIMIT = 4000
# A child must not spawn its own children or write the user's memory.
BLOCKED_TOOLS = frozenset({"delegate", "delegate_task", "remember", "forget"})


class CancellationToken:
    """Thread-safe stop flag shared between parent, UI and child."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason = ""

    def cancel(self, reason: str = "cancelled") -> None:
        self.reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def clear(self) -> None:
        self.reason = ""
        self._event.clear()


@dataclass
class SubagentResult:
    task: str
    summary: str
    status: str  # completed | cancelled | step_limit | failed | empty
    steps: int = 0
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "completed"

    def as_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "task": self.task, "result": self.summary,
                "status": self.status, "steps": self.steps,
                "truncated": self.truncated}

    def __str__(self) -> str:
        return self.summary


def _flag_set(flag: Any) -> bool:
    if flag is None:
        return False
    if isinstance(flag, CancellationToken):
        return flag.cancelled
    if isinstance(flag, threading.Event):
        return flag.is_set()
    if callable(flag):
        return bool(flag())
    return bool(flag)


def build_task_prompt(task: str, context: str = "",
                      max_steps: int = DEFAULT_MAX_STEPS,
                      blocked: Iterable[str] = BLOCKED_TOOLS) -> str:
    parts = [
        "You are a B3 subagent given exactly one task. You cannot see the "
        "main conversation, ask the user questions, delegate further, or "
        "save long-term memory. Work only on this task, using at most "
        f"{max_steps} tool steps. Blocked tools: "
        + (", ".join(sorted(blocked)) or "none") + ".",
        "Your final reply is the only thing the main agent sees, so make "
        "it a self-contained summary: outcome, evidence or files changed, "
        "and anything still blocked. Do not claim success you did not verify.",
        "Task: " + task.strip(),
    ]
    if context and context.strip():
        parts.append("Context supplied by the main agent:\n" + context.strip())
    return "\n\n".join(parts)


def summarise(text: Any, limit: int = DEFAULT_SUMMARY_LIMIT):
    """Return (summary, truncated): stripped text capped at a word edge."""
    limit = max(50, int(limit))
    clean = str(text or "").strip()
    if len(clean) <= limit:
        return clean, False
    cut = clean[:limit].rsplit(" ", 1)[0].rstrip() or clean[:limit]
    omitted = len(clean) - len(cut)
    return f"{cut}\n[summary truncated: {omitted} characters omitted]", True


def _parent_approve(parent: Any, *names: str):
    for name in names:
        value = getattr(parent, name, None)
        if value is not None:
            return value
    return None


def _make_child(parent: Any, session: Any, approve_action, approve_run):
    """Build a real B3 Agent, tolerating small signature drift."""
    from .agent import Agent
    skills = getattr(parent, "skills", None)
    if isinstance(skills, (list, tuple)):
        skills = list(skills)
    offered = {
        "config": getattr(parent, "config", None),
        "client": getattr(parent, "client", None),
        "session": session,
        "approve_action": approve_action,
        "approve_run": approve_run,
        "approve": approve_action,
        "skills": skills,
        "stream": False,
    }
    try:
        params = inspect.signature(Agent.__init__).parameters
    except (TypeError, ValueError):
        params = {}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        kwargs = {k: v for k, v in offered.items() if k != "approve"}
    else:
        kwargs = {k: v for k, v in offered.items() if k in params}
    return Agent(**kwargs)


def _call_factory(factory: Callable, parent: Any, session: Any,
                  approve_action, approve_run):
    """Injected factories may take keywords, (parent, session) or (parent,)."""
    skills = getattr(parent, "skills", None)
    offered = {
        "parent": parent, "config": getattr(parent, "config", None),
        "client": getattr(parent, "client", None), "session": session,
        "approve_action": approve_action, "approve_run": approve_run,
        "approve": approve_action, "skills": skills,
    }
    try:
        params = inspect.signature(factory).parameters
    except (TypeError, ValueError):
        return factory(parent, session)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return factory(**offered)
    named = {k: v for k, v in offered.items() if k in params}
    required = [p.name for p in params.values()
                if p.default is inspect.Parameter.empty
                and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                               inspect.Parameter.KEYWORD_ONLY)]
    if named and all(name in named for name in required):
        return factory(**named)
    positional = [p for p in params.values() if p.kind in
                  (inspect.Parameter.POSITIONAL_ONLY,
                   inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    if len(positional) >= 2:
        return factory(parent, session)
    if len(positional) == 1:
        return factory(parent)
    return factory()


def run_subagent(parent: Any, task: str, *, context: str = "",
                 max_steps: int = DEFAULT_MAX_STEPS,
                 agent_factory: Optional[Callable] = None,
                 cancel_event: Any = None,
                 blocked_tools: Optional[Iterable[str]] = None,
                 allowed_tools: Optional[Iterable[str]] = None,
                 summary_limit: int = DEFAULT_SUMMARY_LIMIT,
                 on_status: Optional[Callable] = None) -> SubagentResult:
    task = (task or "").strip()
    if not task:
        raise ValueError("delegated task must not be empty")
    max_steps = int(max_steps)
    if max_steps < 1:
        raise ValueError("max_steps must be at least 1")
    blocked = set(BLOCKED_TOOLS)
    if blocked_tools:
        blocked.update(blocked_tools)
    allowed = set(allowed_tools) if allowed_tools is not None else None
    state = {"steps": 0, "limit_hit": False}

    def cancelled() -> bool:
        return (_flag_set(cancel_event)
                or _flag_set(getattr(parent, "stop_requested", None)))

    if cancelled():
        return SubagentResult(task, "Cancelled before the subagent started.",
                              "cancelled", 0, False)

    def guarded(parent_approve):
        # Approvals are inherited, never widened: no parent approver, a
        # cancellation, or an exhausted step budget all mean "no".
        if parent_approve is None:
            return None
        def approve(prompt: Any = "") -> bool:
            if cancelled() or state["limit_hit"]:
                return False
            return bool(parent_approve(prompt))
        return approve

    approve_action = guarded(_parent_approve(parent, "approve_action", "approve"))
    approve_run = guarded(_parent_approve(parent, "approve_run", "approve"))

    try:
        from .session import Session
        session = Session()
    except Exception:
        session = None
    try:
        if agent_factory is None:
            child = _make_child(parent, session, approve_action, approve_run)
        else:
            child = _call_factory(agent_factory, parent, session,
                                  approve_action, approve_run)
    except Exception as exc:
        summary, truncated = summarise(
            f"Subagent could not start: {type(exc).__name__}: {exc}", summary_limit)
        return SubagentResult(task, summary, "failed", 0, truncated)

    # Enforce inheritance even if a factory set its own approvers, and
    # keep the child's own limits in step with this delegation.
    child.approve_action = approve_action
    child.approve_run = approve_run
    child.approve = approve_action
    child.stop_requested = False
    child.max_tool_rounds = max_steps
    child.MAX_TOOL_STEPS = max_steps
    if session is not None and getattr(child, "session", None) is getattr(parent, "session", None):
        child.session = session

    original_execute = getattr(child, "execute_tool", None)
    if callable(original_execute):
        def execute_tool(name: str, args: Any = None, **kwargs: Any):
            if cancelled():
                child.stop_requested = True
                return "Refused: this subagent was cancelled. Return a summary now."
            if name in blocked or (allowed is not None and name not in allowed):
                state["steps"] += 1
                return f"Refused: tool '{name}' is not available to a subagent."
            if state["steps"] >= max_steps:
                state["steps"] += 1
                state["limit_hit"] = True
                child.stop_requested = True
                return ("Refused: subagent step limit reached. "
                        "Return a summary of progress so far now.")
            state["steps"] += 1
            return original_execute(name, args, **kwargs)
        child.execute_tool = execute_tool

    prompt = build_task_prompt(task, context, max_steps, blocked)
    try:
        params = inspect.signature(child.handle).parameters
        accepts_status = ("on_status" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()))
    except (TypeError, ValueError):
        accepts_status = False
    try:
        if accepts_status:
            reply = child.handle(prompt, on_status=on_status or (lambda _line: None))
        else:
            reply = child.handle(prompt)
    except KeyboardInterrupt:
        return SubagentResult(task, "Cancelled.", "cancelled",
                              state["steps"], False)
    except Exception as exc:
        if cancelled():
            return SubagentResult(task, "Cancelled.", "cancelled",
                                  state["steps"], False)
        summary, truncated = summarise(
            f"Subagent failed: {type(exc).__name__}: {exc}", summary_limit)
        return SubagentResult(task, summary, "failed", state["steps"], truncated)

    summary, truncated = summarise(reply, summary_limit)
    if cancelled():
        return SubagentResult(task, summary or "Cancelled.", "cancelled",
                              state["steps"], truncated)
    if state["limit_hit"]:
        return SubagentResult(task, summary or "Step limit reached.",
                              "step_limit", state["steps"], truncated)
    if not summary:
        return SubagentResult(task, "(subagent returned no summary)", "empty",
                              state["steps"], False)
    return SubagentResult(task, summary, "completed", state["steps"], truncated)


def delegate(parent: Any, task: str, max_steps: int = DEFAULT_MAX_STEPS,
             agent_factory: Optional[Callable] = None, **kwargs: Any) -> Dict[str, Any]:
    """Dict-shaped wrapper for /delegate: result holds the summary text."""
    if not (task or "").strip():
        return {"ok": False, "task": "", "result": "Usage: /delegate <task>",
                "status": "empty", "steps": 0, "truncated": False}
    result = run_subagent(parent, task, max_steps=max_steps,
                          agent_factory=agent_factory, **kwargs)
    return result.as_dict()


def subagent_factory(parent: Any, agent_factory: Optional[Callable] = None,
                     **defaults: Any) -> Callable[..., str]:
    """Return a callable(task, ...) -> summary, bound to this parent."""
    def run(task: str, **kwargs: Any) -> str:
        merged = dict(defaults)
        merged.update(kwargs)
        return run_subagent(parent, task, agent_factory=agent_factory,
                            **merged).summary
    return run


__all__ = ["BLOCKED_TOOLS", "CancellationToken", "DEFAULT_MAX_STEPS",
           "DEFAULT_SUMMARY_LIMIT", "SubagentResult", "build_task_prompt",
           "delegate", "delegate_task", "MAX_PARALLEL_TASKS", "run_subagent", "subagent_factory", "summarise"]


# --- Lane 7 parity: B3 delegate_task adapted from Hermes Agent delegate_task --- # MIT License -- Copyright (c) 2025 Nous Research (Hermes Agent). Permission is # granted to use, copy, modify, merge, publish, distribute, sublicense and/or # sell copies, provided this copyright and permission notice are included in # all copies or substantial portions. Provided "AS IS", without warranty.
MAX_PARALLEL_TASKS = 5

def _delegate_result_dict(result, goal):
    if hasattr(result, "as_dict"):
        data = dict(result.as_dict())
    elif isinstance(result, dict):
        data = dict(result)
    else:
        data = {"result": str(result)}
    data.setdefault("goal", goal)
    data["summary"] = data.get("summary") or data.get("result") or ""
    return data

def _run_delegate_job(job):
    parent, goal, context, max_steps = job
    task = goal if not context else goal + "\n\nContext:\n" + str(context)
    try:
      return _delegate_result_dict(delegate(parent, task, max_steps=max_steps), goal)
    except TypeError:
        return _delegate_result_dict(delegate(parent, task), goal)
    except Exception as exc:
        return {"goal": goal, "ok": False, "status": "failed", "summary": "", "error": str(exc)}

def delegate_task(parent, goal=None, tasks=None, context=None, toolsets=None, role="leaf", max_steps=DEFAULT_MAX_STEPS, background=False):
    """Hermes delegate_task equivalent.

    One ``goal`` runs one child; ``tasks=[{goal, context}, ...]`` runs up to
    MAX_PARALLEL_TASKS children in parallel. ``role='orchestrator'`` is
    accepted for Hermes compatibility but children still cannot delegate
    (BLOCKED_TOOLS), matching B3's safety rule. ``background=True`` returns
    a handle dict with a ``join`` callable instead of blocking.
    """
    jobs = []
    if tasks:
        for item in list(tasks)[:MAX_PARALLEL_TASKS]:
            if isinstance(item, dict):
                jobs.append((parent, str(item.get("goal") or item.get("task") or ""), item.get("context") or context, max_steps))
            else:
                jobs.append((parent, str(item), context, max_steps))
    elif goal:
        jobs.append((parent, str(goal), context, max_steps))
    jobs = [job for job in jobs if job[1].strip()]
    if not jobs:
        return {"ok": False, "error": "goal or tasks required", "results": []}
        from concurrent.futures import ThreadPoolExecutor
        if background:
            pool = ThreadPoolExecutor(max_workers=len(jobs))
            futures = [pool.submit(_run_delegate_job, job) for job in jobs]
            return {"ok": True, "background": True, "count": len(jobs), "role": role, "toolsets": list(toolsets or []), "join": lambda: {"ok": True, "results": [f.result() for f in futures]}}
        if len(jobs) == 1:
            results = [_run_delegate_job(jobs[0])]
        else:
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                results = list(pool.map(_run_delegate_job, jobs))
        return {"ok": all(r.get("status", "completed") == "completed" or r.get("ok", True) for r in results), "results": results, "count": len(results), "role": role, "toolsets": list(toolsets or [])}
