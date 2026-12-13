"""Tests for evals, batch, monitoring and persistence (stdlib only)."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from b3_agent.batch import BatchItem, load_items, run_batch
from b3_agent.evals import EvalCase, MockResponder, load_cases, run_evals, score_response
from b3_agent.monitoring import Price, UsageStore, estimate_cost
from b3_agent.persistence import StateDB, validate_session_id


class EvalTests(unittest.TestCase):
    def test_scoring_checks(self):
        case = EvalCase(id="a", prompt="p", contains=["Hello"], not_contains=["bye"],
                        regex=[r"w.rld"], max_chars=50)
        score, checks = score_response(case, "hello world")
        self.assertEqual(score, 1.0)
        self.assertTrue(all(c["passed"] for c in checks))
        score, _ = score_response(case, "bye")
        self.assertLess(score, 0.5)

    def test_json_keys_and_exact(self):
        case = EvalCase(id="j", prompt="p", json_keys=["answer"])
        self.assertEqual(score_response(case, '{"answer": 1}')[0], 1.0)
        self.assertEqual(score_response(case, "nope")[0], 0.0)

    def test_run_with_mock_and_error_isolation(self):
        cases = [EvalCase(id="ok", prompt="hi", contains=["mock"]),
                 EvalCase(id="bad", prompt="boom", contains=["x"])]

        def responder(prompt):
            if prompt == "boom":
                raise RuntimeError("down")
            return MockResponder()(prompt)

        report = run_evals(cases, responder)
        self.assertEqual(report["summary"]["passed"], 1)
        self.assertEqual(report["summary"]["failed"], 1)
        self.assertIn("down", report["results"][1]["error"])

    def test_load_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "evals.jsonl"
            path.write_text('{"id": "1", "prompt": "a"}\n{"prompt": "b"}\n', encoding="utf-8")
            cases = load_cases(path)
            self.assertEqual([c.id for c in cases], ["1", "case-2"])


class BatchTests(unittest.TestCase):
    def test_resume_skips_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.jsonl"
            items = [BatchItem("1", "one"), BatchItem("2", "two"), BatchItem("3", "three")]
            mock = MockResponder(default="done")
            first = run_batch(items, mock, out, limit=2)
            self.assertEqual((first["ok"], first["remaining"]), (2, 1))
            second = run_batch(items, mock, out)
            self.assertEqual((second["skipped"], second["ok"]), (2, 1))
            self.assertEqual(mock.calls, ["one", "two", "three"])
            rows = [json.loads(line) for line in out.read_text().splitlines()]
            self.assertEqual([r["id"] for r in rows], ["1", "2", "3"])

    def test_failed_not_retried_unless_asked_and_fingerprint_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.jsonl"
            items = [BatchItem("1", "x")]

            def flaky(_prompt):
                raise ValueError("nope")

            self.assertEqual(run_batch(items, flaky, out)["failed"], 1)
            self.assertEqual(run_batch(items, MockResponder(), out)["skipped"], 1)
            self.assertEqual(run_batch(items, MockResponder(), out, retry_failed=True)["ok"], 1)
            with self.assertRaises(ValueError):
                run_batch([BatchItem("1", "different")], MockResponder(), out)

    def test_load_plain_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "in.txt"
            path.write_text("hello\n\nworld\n", encoding="utf-8")
            self.assertEqual([i.prompt for i in load_items(path)], ["hello", "world"])


class MonitoringTests(unittest.TestCase):
    def test_cost_and_summary_local_only(self):
        prices = {"m1": Price(1.0, 2.0, 0.1)}
        self.assertAlmostEqual(estimate_cost("m1", 1_000_000, 500_000, 0, prices), 2.0)
        self.assertIsNone(estimate_cost("unknown", 10, 10, 0, prices))
        with tempfile.TemporaryDirectory() as tmp:
            with UsageStore(Path(tmp) / "usage.db", prices) as store:
                store.record(model="m1", usage={"prompt_tokens": 1000, "completion_tokens": 500},
                             latency_ms=120)
                store.record(model="other", prompt_tokens=10, completion_tokens=5,
                             latency_ms=300, ok=False, error="boom")
                store.record(model="m1", prompt_tokens=1, completion_tokens=1,
                             ts=time.time() - 90 * 86400)
                summary = store.summary(days=30)
            self.assertEqual(summary["calls"], 2)
            self.assertEqual(summary["errors"], 1)
            self.assertEqual(summary["unpriced_models"], ["other"])
            self.assertFalse(summary["telemetry_upload"])
            self.assertEqual(summary["latency_ms"]["p95"], 300.0)


class PersistenceTests(unittest.TestCase):
    def test_sessions_lineage_fork_and_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            with StateDB(Path(tmp) / "state.db") as db:
                db.create_session("root", title="Root", model="m")
                db.add_message("root", "user", "hello persistence")
                db.add_message("root", "assistant", "hi")
                fork = db.fork_session("root", "child", up_to_seq=1)
                self.assertEqual(fork["parent_id"], "root")
                self.assertEqual(len(db.get_messages("child")), 1)
                self.assertEqual([s["id"] for s in db.ancestors("child")], ["root"])
                self.assertEqual([s["id"] for s in db.descendants("root")], ["child"])
                self.assertEqual(len(db.search_messages("persistence")), 2)  # root + fork copy
                db.set_rule("tone", "be brief", priority=10)
                db.set_rule("tone", "be warm", session_id="child", priority=1)
                db.set_rule("off", "never", enabled=False)
                rules = db.resolve_rules("child")
                self.assertEqual([(r["name"], r["rule"]) for r in rules], [("tone", "be warm")])
                exported = db.export_session("root")
                db.import_session(exported, new_id="copy")
                self.assertEqual(len(db.get_messages("copy")), 2)
                db.kv_set("k", {"v": 1})
                self.assertEqual(db.kv_get("k"), {"v": 1})
                self.assertTrue(db.delete_session("child"))

    def test_invalid_ids_refused(self):
        with self.assertRaises(ValueError):
            validate_session_id("bad\x01id")
        with tempfile.TemporaryDirectory() as tmp:
            with StateDB(Path(tmp) / "s.db") as db:
                with self.assertRaises(KeyError):
                    db.add_message("missing", "user", "x")
                db.create_session("a")
                with self.assertRaises(ValueError):
                    db.add_message("a", "narrator", "x")


if __name__ == "__main__":
    unittest.main()
