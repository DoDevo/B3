"""Tests for b3_agent.subagent using a mock agent factory (no network)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from b3_agent.subagent import (CancellationToken, delegate, run_subagent,
                               subagent_factory, summarise)


class FakeSession:
    def __init__(self, messages=None):
        self.messages = list(messages or [])


class FakeChild:
    """Stand-in for Agent: script(child, prompt) decides the reply."""

    def __init__(self, script, session=None):
        self.script = script
        self.session = session
        self.executed = []
        self.prompt = ""
        self.approve_action = None
        self.approve_run = None

    def execute_tool(self, name, args=None):
        self.executed.append(name)
        return f"ran {name}"

    def handle(self, prompt, on_status=None):
        self.prompt = prompt
        return self.script(self, prompt)


class FakeParent:
    def __init__(self, approve=None):
        self.config = object()
        self.client = object()
        self.session = FakeSession(["parent-only secret"])
        self.skills = []
        self.stop_requested = False
        self.approvals = []
        if approve is None:
            self.approve_action = None
            self.approve_run = None
        else:
            def record(prompt):
                self.approvals.append(prompt)
                return approve(prompt)
            self.approve_action = record
            self.approve_run = record


def make_factory(child, calls):
    def factory(**kwargs):
        calls.append(kwargs)
        child.session = kwargs.get("session")
        return child
    return factory


class SubagentTests(unittest.TestCase):
    def run_child(self, script, parent=None, **kwargs):
        parent = parent or FakeParent(approve=lambda _p: True)
        child = FakeChild(script)
        calls = []
        result = run_subagent(parent, kwargs.pop("task", "do the thing"),
                              agent_factory=make_factory(child, calls), **kwargs)
        return parent, child, calls, result

    def test_isolated_context_and_summary_only(self):
        def script(child, _prompt):
            child.execute_tool("read", {"path": "x"})
            return "found it"
        parent, child, calls, result = self.run_child(
            script, context="file x matters")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.summary, "found it")
        self.assertEqual(result.steps, 1)
        self.assertIsNot(calls[0]["session"], parent.session)
        self.assertIn("do the thing", child.prompt)
        self.assertIn("file x matters", child.prompt)
        self.assertNotIn("parent-only secret", child.prompt)
        self.assertIs(calls[0]["config"], parent.config)
        self.assertIs(calls[0]["client"], parent.client)

    def test_approval_rules_are_inherited(self):
        parent = FakeParent(approve=lambda prompt: "danger" not in prompt)
        def script(child, _prompt):
            return str((child.approve_action("safe write"),
                        child.approve_action("danger write"),
                        child.approve_run("danger command")))
        _p, _c, _calls, result = self.run_child(script, parent=parent)
        self.assertEqual(result.summary, "(True, False, False)")
        self.assertEqual(len(parent.approvals), 3)

    def test_no_parent_approver_means_child_cannot_approve(self):
        parent = FakeParent()  # approvers are None
        child = FakeChild(lambda c, _p: "done")
        child.approve_action = lambda _prompt: True  # factory tries to widen
        calls = []
        result = run_subagent(parent, "task",
                              agent_factory=make_factory(child, calls))
        self.assertEqual(result.status, "completed")
        self.assertIsNone(child.approve_action)
        self.assertIsNone(child.approve_run)

    def test_blocked_tools_are_refused_not_executed(self):
        def script(child, _prompt):
            return " | ".join(child.execute_tool(name, {})
                               for name in ("remember", "delegate", "read"))
        _p, child, _calls, result = self.run_child(script)
        self.assertEqual(child.executed, ["read"])
        self.assertIn("Refused: tool 'remember'", result.summary)
        self.assertIn("Refused: tool 'delegate'", result.summary)
        self.assertIn("ran read", result.summary)

    def test_allowed_tools_restricts_everything_else(self):
        def script(child, _prompt):
            return child.execute_tool("write", {})
        _p, child, _calls, result = self.run_child(
            script, allowed_tools=["read"])
        self.assertEqual(child.executed, [])
        self.assertIn("Refused", result.summary)

    def test_step_limit_stops_further_tools(self):
        def script(child, _prompt):
            outputs = [child.execute_tool("read", {}) for _ in range(3)]
            return "partial: " + outputs[-1]
        _p, child, _calls, result = self.run_child(script, max_steps=2)
        self.assertEqual(result.status, "step_limit")
        self.assertEqual(child.executed, ["read", "read"])
        self.assertIn("step limit", result.summary)
        self.assertEqual(child.max_tool_rounds, 2)

    def test_pre_cancelled_never_starts_child(self):
        token = CancellationToken()
        token.cancel("/stop")
        parent, _child, calls, result = self.run_child(
            lambda c, _p: "should not run", cancel_event=token)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(calls, [])

    def test_parent_stop_flag_cancels(self):
        parent = FakeParent(approve=lambda _p: True)
        parent.stop_requested = True
        _p, _c, calls, result = self.run_child(
            lambda c, _p: "nope", parent=parent)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(calls, [])

    def test_cancel_during_run_blocks_tools_and_approvals(self):
        token = CancellationToken()
        def script(child, _prompt):
            child.execute_tool("read", {})
            token.cancel("/stop")
            refused = child.execute_tool("read", {})
            return f"{refused} approve={child.approve_action('write')}"
        _p, child, _calls, result = self.run_child(script, cancel_event=token)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(child.executed, ["read"])
        self.assertIn("approve=False", result.summary)
        self.assertTrue(child.stop_requested)

    def test_long_reply_is_truncated_summary(self):
        _p, _c, _calls, result = self.run_child(
            lambda c, _p: "word " * 100, summary_limit=60)
        self.assertTrue(result.truncated)
        self.assertIn("summary truncated", result.summary)
        self.assertLess(len(result.summary), 130)

    def test_failure_and_empty_reply_are_reported_not_raised(self):
        def boom(_child, _prompt):
            raise RuntimeError("boom")
        _p, _c, _calls, failed = self.run_child(boom)
        self.assertEqual(failed.status, "failed")
        self.assertIn("boom", failed.summary)
        _p, _c, _calls, empty = self.run_child(lambda c, _p: "  ")
        self.assertEqual(empty.status, "empty")

    def test_empty_task_and_delegate_dict_shape(self):
        parent = FakeParent(approve=lambda _p: True)
        with self.assertRaises(ValueError):
            run_subagent(parent, "   ")
        self.assertEqual(delegate(parent, "")["result"], "Usage: /delegate <task>")
        child = FakeChild(lambda c, _p: "summary text")
        out = delegate(parent, "task", agent_factory=make_factory(child, []))
        self.assertEqual(out["result"], "summary text")
        self.assertEqual(out["status"], "completed")
        self.assertTrue(out["ok"])

    def test_positional_factory_and_bound_callable(self):
        parent = FakeParent(approve=lambda _p: True)
        seen = []
        def positional_factory(parent_arg, session):
            seen.append((parent_arg, session))
            return FakeChild(lambda c, _p: "positional ok", session=session)
        run = subagent_factory(parent, agent_factory=positional_factory)
        self.assertEqual(run("task"), "positional ok")
        self.assertIs(seen[0][0], parent)
        self.assertIsNot(seen[0][1], parent.session)

    def test_summarise_caps_at_word_boundary(self):
        summary, truncated = summarise("alpha beta gamma delta", limit=50)
        self.assertEqual((summary, truncated), ("alpha beta gamma delta", False))
        summary, truncated = summarise("alpha " * 30, limit=50)
        self.assertTrue(truncated)
        self.assertIn("omitted", summary)


if __name__ == "__main__":
    unittest.main()
