"""One isolated-context subagent for B3 (/delegate).

Original B3 implementation by MD BIPLOB HOSSAIN. The subagent uses the same
configured API, tools and approval rules as the main agent, but starts with
an empty conversation and its own step limit. Only its final summary returns
to the main session, keeping the main context clean.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

DEFAULT_MAX_STEPS = 6


def delegate(parent: Any, task: str, max_steps: int = DEFAULT_MAX_STEPS,
             agent_factory: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    task = (task or "").strip()
    if not task:
        return {"ok": False, "task": task, "result": "Usage: /delegate <task>"}
    if agent_factory is None:
        from .agent import Agent
        from .session import Session
        child = Agent(config=parent.config, client=parent.client,
                      session=Session(), approve=getattr(parent, "approve", None),
                      stream=bool(getattr(parent, "stream", False)))
    else:
        child = agent_factory(parent)
    child.max_tool_rounds = max(1, int(max_steps))
    child.stop_requested = False
    prompt = ("You are a B3 subagent working on one delegated task. Complete it "
              "with the available tools, then reply with a concise summary of "
              "what you did, what you found, and any files changed.\n\nTask: " + task)
    try:
        result = child.handle(prompt)
        ok = True
    except Exception as exc:
        result = f"Subagent failed: {type(exc).__name__}: {exc}"
        ok = False
    summary = f"Delegated task: {task}\n\n{result}"
    session = getattr(parent, "session", None)
    if session is not None and hasattr(session, "add"):
        session.add("user", f"/delegate {task}")
        session.add("assistant", summary)
        if hasattr(session, "save"):
            session.save()
    return {"ok": ok, "task": task, "result": summary, "max_steps": max_steps}
