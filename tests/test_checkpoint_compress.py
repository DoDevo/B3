"""Tests for B3 checkpoints, approval policy and context compression.

Stdlib only. Files live in a temporary directory and the summariser is a
mock callable, so no network or API key is needed.
"""

import tempfile
import unittest
from pathlib import Path

from b3_agent.checkpoints import (
    CheckpointStore,
    needs_approval,
    normalise_policy,
    restore_checkpoint,
)
from b3_agent.compress import (
    budget_status,
    compress_messages,
    estimate_tokens,
    extractive_summary,
    make_api_summariser,
    messages_tokens,
)


def make_history():
    return [
        {"role": "system", "content": "You are B3."},
        {"role": "user", "content": "Alpha fact about the project."},
        {"role": "assistant", "content": "Beta decision was recorded."},
        {"role": "user", "content": "Gamma file was edited."},
        {"role": "assistant", "content": "Delta test passed."},
        {"role": "user", "content": "Latest question?"},
        {"role": "assistant", "content": "Latest answer."},
    ]


class CompressTests(unittest.TestCase):
    def test_token_estimates(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertGreater(estimate_tokens("hello world, this is B3"), 0)
        self.assertGreater(messages_tokens(make_history()), 0)

    def test_budget_levels(self):
        self.assertEqual(budget_status(10, 100)["level"], "ok")
        self.assertEqual(budget_status(85, 100)["level"], "warn")
        self.assertEqual(budget_status(100, 100)["level"], "over")
        self.assertIn("/compress", budget_status(85, 100)["message"])
        self.assertEqual(budget_status(50, 100)["percent"], 50)

    def test_mock_summariser_is_used(self):
        seen = []

        def fake_summariser(messages):
            seen.append(messages)
            return "MOCK SUMMARY"

        result, report = compress_messages(
            make_history(), summariser=fake_summariser, keep_recent=2
        )
        self.assertTrue(report["changed"])
        self.assertTrue(seen)
        self.assertIn("Alpha", str(seen[0]))
        self.assertEqual(result[0]["role"], "system")
        self.assertIn("MOCK SUMMARY", result[1]["content"])
        self.assertEqual(result[-1]["content"], "Latest answer.")
        self.assertLess(len(result), len(make_history()))

    def test_api_summariser_with_mock_client(self):
        class FakeClient:
            def chat(self, messages, config):
                return {"content": "API SUMMARY"}

        summariser = make_api_summariser(FakeClient(), config=None)
        result, report = compress_messages(
            make_history(), summariser=summariser, keep_recent=2
        )
        self.assertTrue(report["changed"])
        self.assertIn("API SUMMARY", result[1]["content"])

    def test_extractive_fallback_without_summariser(self):
        result, report = compress_messages(make_history(), keep_recent=2)
        joined = " ".join(m["content"] for m in result)
        self.assertIn("Alpha", joined)
        self.assertEqual(result[-1]["content"], "Latest answer.")

    def test_failing_summariser_falls_back(self):
        def broken(messages):
            raise RuntimeError("no api")

        result, report = compress_messages(
            make_history(), summariser=broken, keep_recent=2
        )
        joined = " ".join(m["content"] for m in result)
        self.assertIn("Alpha", joined)

    def test_short_history_unchanged(self):
        history = [{"role": "user", "content": "hi"}]
        result, report = compress_messages(history, keep_recent=8)
        self.assertEqual(result, history)
        self.assertFalse(report["changed"])

    def test_extractive_summary_direct(self):
        text = extractive_summary(make_history()[1:4])
        self.assertIn("Alpha", text)


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.work = base / "work"
        self.work.mkdir()
        self.store = CheckpointStore(base / "store")

    def test_snapshot_then_undo_restores_content(self):
        target = self.work / "note.txt"
        target.write_text("one", encoding="utf-8")
        entry = self.store.snapshot(target, reason="before edit")
        self.assertIsNotNone(entry)
        target.write_text("two", encoding="utf-8")
        undone = self.store.undo_last()
        self.assertIsNotNone(undone)
        self.assertEqual(target.read_text(encoding="utf-8"), "one")
        self.assertIsNone(self.store.undo_last())

    def test_undo_removes_file_created_after_snapshot(self):
        target = self.work / "new.txt"
        self.store.snapshot(target, reason="before create")
        target.write_text("created", encoding="utf-8")
        self.store.undo_last()
        self.assertFalse(target.exists())

    def test_restore_by_id(self):
        target = self.work / "byid.txt"
        target.write_text("before", encoding="utf-8")
        entry = self.store.snapshot(target, reason="restore check")
        target.write_text("after", encoding="utf-8")
        self.assertIsNone(restore_checkpoint(self.store, "missing-id"))
        restored = restore_checkpoint(self.store, entry["id"])
        self.assertIsNotNone(restored)
        self.assertEqual(target.read_text(encoding="utf-8"), "before")
        self.assertEqual(self.store.list(), [])

    def test_list_and_describe(self):
        self.assertIn("No checkpoints", self.store.describe())
        target = self.work / "listed.txt"
        target.write_text("x", encoding="utf-8")
        self.store.snapshot(target, reason="check listing")
        self.assertEqual(len(self.store.list()), 1)
        self.assertIn("listed.txt", self.store.describe())

    def test_keep_limit_prunes_old_entries(self):
        store = CheckpointStore(Path(self.tmp.name) / "small", keep=2)
        for index in range(3):
            path = self.work / ("f%d.txt" % index)
            path.write_text(str(index), encoding="utf-8")
            store.snapshot(path, reason="prune check")
        self.assertLessEqual(len(store.list()), 2)


class ApprovalTests(unittest.TestCase):
    def test_normalise_policy(self):
        self.assertEqual(normalise_policy("ASK"), "ask")
        self.assertEqual(normalise_policy("trusted"), "trusted")
        self.assertEqual(normalise_policy("nonsense"), "ask-write-run")
        self.assertEqual(normalise_policy(None), "ask-write-run")

    def test_needs_approval_levels(self):
        self.assertFalse(needs_approval("read_file", "ask"))
        self.assertTrue(needs_approval("unknown_tool", "ask"))
        self.assertFalse(needs_approval("read_file", "ask-write-run"))
        self.assertTrue(needs_approval("write_file", "ask-write-run"))
        self.assertTrue(needs_approval("run_command", "ask-write-run"))
        self.assertFalse(needs_approval("write_file", "trusted"))
        self.assertFalse(needs_approval("run_command", "trusted"))


if __name__ == "__main__":
    unittest.main()
