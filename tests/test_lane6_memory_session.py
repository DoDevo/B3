"""Lane 6 parity tests: memory/session/learning (original)."""
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from b3_agent import backup, checkpoints, compress, context_files, importer
from b3_agent import learning, search, self_improve
from b3_agent.memory import MemoryStore
from b3_agent.persistence import StateDB
from b3_agent.session import Session, unique_title


class Lane6Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_memory_targets_limits_batch_and_legacy_repair(self):
        path = self.root / "memory.json"
        path.write_text(json.dumps([{"id": "abc123", "text": "Legacy fact"}]),
                        encoding="utf-8")
        store = MemoryStore(path)
        self.assertEqual(store.entries[0].id, 1)
        store.add("User likes tea", target="user")
        self.assertEqual(store.add("User likes tea", target="user").text,
                         "User likes tea")
        self.assertEqual(len(store.list(limit=1)), 1)
        store.batch([{"action": "add", "target": "memory", "content": "Batch fact"},
                     {"action": "replace", "target": "memory",
                      "old_text": "Legacy", "content": "Repaired fact"}])
        self.assertIn("Repaired fact", store.format_for_prompt())
        with self.assertRaises(ValueError):
            store.add("x" * 3000)
        with self.assertRaises(ValueError):
            store.add("api_key = sk-1234567890abcdef")
        frozen = store.format_for_prompt(frozen=True)
        store.add("Later fact")
        self.assertNotIn("Later fact", frozen)

    def test_session_export_undo_recap_and_custom_save_is_local(self):
        session = Session()
        session.add("user", "Fix the parser please")
        session.add("assistant", "Done, parser fixed")
        self.assertTrue(session.id)
        self.assertEqual(unique_title("Fix", ["Fix"]), "Fix #2")
        self.assertIn("Fix the parser", session.recap())
        self.assertIn("parser", session.export("json"))
        self.assertNotIn("sk-1234567890abcdef",
                         Session(messages=[{"role": "user",
                                            "content": "key sk-1234567890abcdef"}])
                         .export("trace"))
        removed = session.undo_last_turn()
        self.assertEqual(len(removed), 2)
        session.redo()
        self.assertEqual(len(session.messages), 2)
        target = self.root / "s.json"
        session.save(target)
        self.assertEqual(Session.load(target).title, session.title)

    def test_persistence_fts_fork_prune_and_save_session(self):
        db = StateDB(self.root / "state.db")
        db.save_session({"id": "s1", "title": "Parser work", "source": "cli",
                         "messages": [{"role": "user", "content": "ঢাকা parser bug"},
                                      {"role": "assistant", "content": "fixed"}]})
        self.assertEqual(db.load_session("s1")["messages"][0]["role"], "user")
        hits = db.search_messages("ঢাকা")
        self.assertEqual(hits[0]["session_id"], "s1")
        child = db.fork_session("s1")
        self.assertEqual(db.get_session(child)["parent_id"], "s1")
        self.assertEqual(db.session_search(session_id="s1", around_seq=0)["mode"],
                         "scroll")
        db.set_pinned("s1", True)
        self.assertEqual(db.prune_sessions(older_than_days=-1), [child])
        db.close()

    def test_search_session_memory_container_and_usage(self):
        store = MemoryStore(self.root / "memory-container.json")
        self.assertEqual(len(store), 0)
        self.assertFalse(store)
        entry = store.add("B3 remembers tea")
        self.assertEqual(len(store), 1)
        self.assertTrue(store)
        self.assertEqual([item.id for item in store], [entry.id])
        self.assertTrue(store.forget(entry.id))
        self.assertEqual(len(store), 0)
        session = Session(prompt_tokens=3, completion_tokens=4, total_tokens=1)
        self.assertEqual(session.total_tokens, 7)
        self.assertIn("total=7", session.usage_text())
        session.add("user", "hello search")
        self.assertEqual(len(session), 1)
        self.assertEqual([m["content"] for m in session], ["hello search"])
        index = search.SearchIndex(self.root)
        self.assertEqual(index.search("tea", limit=None), [])
        self.assertEqual(index.search("tea", limit="bad"), [])

    def test_search_freshness_unicode_and_phrase(self):
        (self.root / "session.json").write_text(json.dumps({
            "id": "a1", "title": "Dhaka", "messages": [
                {"role": "user", "content": "ঢাকা শহরে বৃষ্টি হচ্ছে"}]}),
            encoding="utf-8")
        index = search.SearchIndex(self.root)
        self.assertEqual(index.search("ঢাকা")[0]["ref"], "a1")
        (self.root / "session.json").write_text(json.dumps({
            "id": "a2", "title": "New", "messages": [
                {"role": "user", "content": "fresh banana bread"}]}),
            encoding="utf-8")
        self.assertEqual(index.search('"banana bread"')[0]["ref"], "a2")
        self.assertEqual(index.search("banana NOT bread"), [])
        self.assertEqual(index.session_search()["mode"], "browse")

    def test_compress_never_splits_tool_pairs(self):
        messages = [{"role": "system", "content": "sys"}]
        for i in range(8):
            messages.append({"role": "user", "content": f"task {i} " + "word " * 20})
            messages.append({"role": "assistant", "content": "",
                             "tool_calls": [{"id": f"c{i}", "function": {"name": "read"}}]})
            messages.append({"role": "tool", "tool_call_id": f"c{i}",
                             "content": "result " + "x" * 500})
            messages.append({"role": "assistant", "content": f"done {i}"})
        result, info = compress.compress_messages(messages, keep_recent=3)
        self.assertTrue(info["changed"])
        roles = [m["role"] for m in result]
        self.assertNotEqual(roles[roles.index("system", 1) + 1], "tool")
        cleaned = compress.sanitize_tool_pairs(
            [{"role": "tool", "content": "orphan"},
             {"role": "assistant", "content": "", "tool_calls": [{"id": "x"}]}])
        self.assertEqual(cleaned[-1]["role"], "tool")
        self.assertTrue(compress.should_compress(600, 1000))

    def test_checkpoint_redo_diff_and_missing_payload_is_safe(self):
        store = checkpoints.CheckpointStore(self.root / "ck")
        target = self.root / "file.txt"
        target.write_text("one\n", encoding="utf-8")
        item = store.snapshot(target)
        target.write_text("two\n", encoding="utf-8")
        self.assertIn("two", store.diff(item["id"]))
        store.restore(item["id"])
        self.assertEqual(target.read_text(encoding="utf-8"), "one\n")
        store.redo_last()
        self.assertEqual(target.read_text(encoding="utf-8"), "two\n")
        broken = store.snapshot(target)
        (store.root / broken["stored"]).unlink()
        with self.assertRaises(FileNotFoundError):
            store.restore(broken["id"])
        self.assertEqual(target.read_text(encoding="utf-8"), "two\n")

    def test_context_priority_soul_global_and_refs(self):
        data, project = self.root / "data", self.root / "proj"
        data.mkdir(); project.mkdir()
        (data / "SOUL.md").write_text("Be kind", encoding="utf-8")
        (project / "SOUL.md").write_text("Project soul must not load", encoding="utf-8")
        (project / "AGENTS.md").write_text("Agents rules", encoding="utf-8")
        (project / "CLAUDE.md").write_text("Claude rules", encoding="utf-8")
        bundle = context_files.load_context(data, cwd=project)
        self.assertEqual(bundle.soul, "Be kind")
        self.assertIn("Agents rules", bundle.project_text)
        self.assertNotIn("Claude rules", bundle.project_text)
        (project / "note.txt").write_text("hello ref", encoding="utf-8")
        expanded, warnings = context_files.expand_context_refs(
            "see @file:note.txt and @file:.env", cwd=project)
        self.assertIn("hello ref", expanded)
        self.assertIn("refused", expanded)
        self.assertTrue(context_files.ensure_context_files(self.root / "new"))

    def test_learning_canonical_memory_and_no_reproposal(self):
        proposal = learning.add_proposal("user", "Profile", "User prefers tea",
                                         data_dir=self.root)
        learning.approve_proposal(proposal.id, data_dir=self.root)
        raw = json.loads((self.root / "memory.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["entries"][0]["target"], "user")
        self.assertIsInstance(raw["entries"][0]["id"], int)
        rejected = learning.add_proposal("memory", "No", "Never do this thing",
                                         data_dir=self.root)
        learning.reject_proposal(rejected.id, data_dir=self.root)
        self.assertIsNone(learning.add_proposal(
            "memory", "No", "Never do this thing", data_dir=self.root))
        self.assertTrue(learning.journey(data_dir=self.root))
        self.assertTrue(learning.should_review(turns_since=10)["memory"])

    def test_self_improve_redacts_and_is_idempotent(self):
        store = MemoryStore(self.root / "memory.json")
        session = Session(messages=[
            {"role": "user", "content": "deploy deploy deploy sk-1234567890abcdef"}])
        proposal = self_improve.propose_improvement(session, store, [])
        self.assertNotIn("sk-1234567890abcdef", json.dumps(proposal))
        self.assertTrue(self_improve.apply_improvement(
            proposal, store, lambda text: True,
            user_skills_dir=self.root / "skills"))
        count = len(store.entries)
        self_improve.apply_improvement(proposal, store, lambda text: True,
                                       user_skills_dir=self.root / "skills")
        self.assertEqual(len(store.entries), count)

    def test_backup_verify_prevalidation_and_redaction(self):
        data = self.root / "data"
        data.mkdir()
        (data / "config.toml").write_text('api_key = "sk-1234567890abcdef"\n',
                                          encoding="utf-8")
        (data / "memory.json").write_text('{"entries": []}', encoding="utf-8")
        archive = backup.export_backup(data, self.root / "b.zip")
        with zipfile.ZipFile(archive) as zipped:
            self.assertNotIn("sk-1234567890abcdef",
                             zipped.read("config.toml").decode())
        self.assertTrue(backup.verify_backup(archive)["ok"])
        restored = self.root / "restored"
        self.assertIn("memory.json", backup.import_backup(archive, restored))
        self.assertTrue(backup.quick_snapshot(data, self.root / "q.zip").is_file())

    def test_importer_state_db_and_section_memory(self):
        hermes, dest = self.root / "hermes", self.root / "dest"
        (hermes / "memories").mkdir(parents=True)
        (hermes / "memories" / "MEMORY.md").write_text(
            "First imported fact\n§\nSecond imported fact\n", encoding="utf-8")
        (hermes / "USER.md").write_text("User lives in Dhaka\n", encoding="utf-8")
        (hermes / "config.yaml").write_text(
            "model: test-model\napi_key: sk-1234567890abcdef\n", encoding="utf-8")
        conn = sqlite3.connect(hermes / "state.db")
        conn.execute("CREATE TABLE sessions (id TEXT, title TEXT, source TEXT, "
                     "model TEXT, parent_id TEXT, created_at TEXT)")
        conn.execute("CREATE TABLE messages (session_id TEXT, seq INTEGER, "
                     "role TEXT, content TEXT)")
        conn.execute("INSERT INTO sessions VALUES ('h1','Old chat','cli','m','','')")
        conn.execute("INSERT INTO messages VALUES ('h1',0,'user','hello hermes')")
        conn.commit(); conn.close()
        report = importer.run_import(hermes, dest, backup=False)
        self.assertEqual(report["sessions_imported"], 1)
        self.assertGreaterEqual(report["memory_entries_added"], 3)
        raw = json.loads((dest / "memory.json").read_text(encoding="utf-8"))
        targets = {entry["target"] for entry in raw["entries"]}
        self.assertEqual(targets, {"memory", "user"})
        copied = (dest / "config" / "hermes-config.yaml").read_text(encoding="utf-8")
        self.assertNotIn("sk-1234567890abcdef", copied)
        self.assertTrue((dest / "sessions" / "imported-hermes" / "h1.json").is_file())


if __name__ == "__main__":
    unittest.main()
