"""Tests for b3_agent.search using temporary data directories."""
import json
import tempfile
import unittest
from pathlib import Path
from b3_agent.search import (SearchError, SearchIndex, export_all,
                             export_results, export_session, format_results,
                             list_sessions, write_export)
class SearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "sessions").mkdir()
        self._write("session.json", {"id": "current", "title": "Current chat", "created_at": "2026-12-13T10:00:00+00:00", "messages": [{"role": "user", "content": "How do I bake sourdough bread?"}, {"role": "assistant", "content": "Feed the starter first."}]})
        self._write("sessions/old.json", {"id": "old-1", "title": "Garden plan", "created_at": "2026-12-01T09:30:00+00:00", "messages": [{"role": "user", "content": "Plant tomatoes after the frost."}, {"role": "assistant", "content": "Tomatoes need full sun and 100% patience."}]})
        self._write("memory.json", {"entries": [{"id": "m1", "text": "User prefers sourdough recipes with metric weights", "tags": ["cooking"], "created_at": "2026-11-20T08:00:00+00:00"}, {"id": "m2", "text": "User lives in Dhaka", "tags": [], "created_at": "2026-11-21T08:00:00+00:00"}]})
    def tearDown(self):
        self.tmp.cleanup()
    def _write(self, name, data):
        (self.root / name).write_text(json.dumps(data), encoding="utf-8")
    def test_index_and_search_with_provenance(self):
        index = SearchIndex(self.root)
        stats = index.rebuild()
        self.assertEqual(stats["sessions"], 2)
        self.assertEqual(stats["memory"], 2)
        self.assertIsInstance(stats["fts"], bool)
        results = index.search("sourdough")
        kinds = {row["kind"] for row in results}
        self.assertEqual(kinds, {"session", "memory"})
        for row in results:
            self.assertTrue(row["created_iso"].startswith("2026-"))
            self.assertTrue(row["source"].endswith(".json"))
            self.assertIn("sourdough", row["snippet"].lower())
        only_memory = index.search("sourdough", kind="memory")
        self.assertEqual([row["ref"] for row in only_memory], ["m1"])
        self.assertIn("2026-", format_results(results, "sourdough"))
    def test_like_fallback_and_wildcards(self):
        index = SearchIndex(self.root, use_fts=False)
        stats = index.build()
        self.assertFalse(stats["fts"])
        self.assertEqual([r["ref"] for r in index.search("tomatoes")], ["old-1"])
        self.assertEqual(index.search("100%"), index.search("100"))
        self.assertEqual(index.search(""), [])
        self.assertEqual(index.search("nonexistentword"), [])
    def test_list_sessions_newest_first(self):
        rows = list_sessions(self.root)
        self.assertEqual([row["ref"] for row in rows], ["current", "old-1"])
        self.assertEqual(rows[0]["message_count"], 2)
        self.assertTrue(rows[1]["created_iso"].startswith("2026-12-01"))
    def test_export_session_markdown_and_json(self):
        markdown = export_session(self.root, "old-1")
        self.assertIn("# Garden plan", markdown)
        self.assertIn("- Created: 2026-12-01", markdown)
        self.assertIn("## user", markdown)
        self.assertIn("Plant tomatoes", markdown)
        payload = json.loads(export_session(self.root, "old", fmt="json"))
        self.assertEqual(payload["id"], "old-1")
        self.assertEqual(len(payload["messages"]), 2)
        direct = export_session({"id": "x", "messages": [{"role": "user", "content": "hello"}]}, "md")
        self.assertIn("hello", direct)
        with self.assertRaises(SearchError):
            export_session(self.root, "missing-session")
    def test_export_all_results_and_file(self):
        everything = export_all(self.root)
        self.assertIn("Current chat", everything)
        self.assertIn("Garden plan", everything)
        index = SearchIndex(self.root)
        index.build()
        text = export_results(index.search("sourdough"), query="sourdough")
        self.assertIn("# B3 search results", text)
        self.assertIn("- Query: sourdough", text)
        self.assertIn("- Created: 2026-", text)
        target = write_export(self.root / "out" / "results.md", text)
        self.assertEqual(target.read_text(encoding="utf-8"), text)
    def test_empty_data_dir(self):
        with tempfile.TemporaryDirectory() as empty:
            index = SearchIndex(empty)
            self.assertEqual(index.build()["documents"], 0)
            self.assertEqual(index.search("anything"), [])
            self.assertEqual(list_sessions(empty), [])
            self.assertIn("No saved sessions", export_all(empty))
if __name__ == "__main__":
    unittest.main()
