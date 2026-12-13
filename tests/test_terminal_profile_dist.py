"""Tests for terminal sessions and profile distributions (stdlib)."""

import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from b3_agent.backends import BackendDisabled
from b3_agent.profile_dist import (
    DistributionError,
    export_profile,
    import_profile,
    inspect_distribution,
    scrub_secrets,
)
from b3_agent.profiles import ProfileStore
from b3_agent.terminal_session import (
    ContainerSession,
    SSHSession,
    SessionManager,
    ShellSession,
)


def completed(stdout="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, "")


class ShellSessionTests(unittest.TestCase):
    def test_state_persists_between_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            with ShellSession(cwd=tmp, timeout=20) as session:
                self.assertTrue(session.run("echo hello").ok)
                if os.name == "nt":
                    session.run("set B3_MARK=kept")
                    out = session.run("echo %B3_MARK%").stdout
                    session.run("mkdir sub")
                    session.run("cd sub")
                    where = session.run("cd").stdout
                else:
                    session.run("export B3_MARK=kept")
                    out = session.run("echo $B3_MARK").stdout
                    session.run("mkdir -p sub")
                    session.run("cd sub")
                    where = session.run("pwd").stdout
                self.assertIn("kept", out)
                self.assertIn("sub", where)
                self.assertTrue(session.alive)

    def test_exit_code_and_approval(self):
        with ShellSession(timeout=20) as session:
            result = session.run("exit 3" if os.name == "nt" else "false")
            if os.name != "nt":
                self.assertEqual(result.exit_code, 1)
        denied = ShellSession(approval=lambda name, cmd: False)
        result = denied.run("echo hi")
        self.assertEqual(result.exit_code, 126)
        self.assertFalse(result.approved)
        self.assertFalse(denied.alive)

    @unittest.skipIf(os.name == "nt", "sleep/interrupt semantics differ on Windows")
    def test_timeout_interrupts_and_session_recovers(self):
        with ShellSession(timeout=20) as session:
            result = session.run("sleep 30", timeout=1)
            self.assertTrue(result.timed_out)
            self.assertEqual(result.exit_code, 124)
            self.assertIn("back", session.run("echo back").stdout)

    def test_manager_reuses_named_sessions(self):
        manager = SessionManager(timeout=20)
        try:
            first = manager.get("work")
            self.assertIs(first, manager.get("work"))
            self.assertEqual(manager.names(), ["work"])
        finally:
            manager.close_all()


class ContainerSessionTests(unittest.TestCase):
    def test_disabled_until_enabled(self):
        with self.assertRaises(BackendDisabled):
            ContainerSession(image="python:3.12").run("echo hi")

    def test_reuse_exec_snapshot_restore(self):
        session = ContainerSession(image="python:3.12", session="work", enabled=True)
        calls = []

        def fake(argv, **kwargs):
            calls.append(argv)
            if argv[1] == "inspect":
                return completed("running\n")
            if argv[1] == "images":
                return completed("b3-snapshot:v1\n")
            return completed("ok\n")

        with mock.patch("b3_agent.terminal_session.subprocess.run", side_effect=fake):
            self.assertEqual(session.ensure_container(), "b3-work")
            self.assertTrue(session.run("echo hi").ok)
            self.assertEqual(session.snapshot("v1"), "b3-snapshot:v1")
            self.assertEqual(session.list_snapshots(), ["b3-snapshot:v1"])
            session.restore("v1")
        flat = [" ".join(c) for c in calls]
        self.assertTrue(any("exec" in c and "b3-work" in c for c in flat))
        self.assertTrue(any("commit" in c and "b3-snapshot:v1" in c for c in flat))
        self.assertTrue(any(c.startswith("docker rm -f b3-work") for c in flat))
        # Restore recreates from the snapshot image (inspect said running,
        # so ensure_container reuses; image pointer still switched).
        self.assertEqual(session.image, "b3-snapshot:v1")

    def test_creates_labelled_container_when_absent(self):
        session = ContainerSession(image="python:3.12", enabled=True)
        calls = []

        def fake(argv, **kwargs):
            calls.append(argv)
            return completed("", 1) if argv[1] == "inspect" else completed("id\n")

        with mock.patch("b3_agent.terminal_session.subprocess.run", side_effect=fake):
            session.ensure_container()
        create = [c for c in calls if c[1] == "run"][0]
        self.assertIn("b3.session=default", create)
        self.assertIn("none", create)
        self.assertEqual(create[-2:], ["sleep", "infinity"])


class SSHSessionTests(unittest.TestCase):
    def test_disabled_until_enabled(self):
        with self.assertRaises(BackendDisabled):
            SSHSession(host="example.com").run("echo hi")

    def test_multiplex_options_and_tracked_state(self):
        session = SSHSession(host="example.com", user="dev", enabled=True)
        calls = []

        def fake(argv, **kwargs):
            calls.append(argv)
            return completed("ok\n")

        with mock.patch("b3_agent.terminal_session.subprocess.run", side_effect=fake):
            session.run("cd /srv/app")
            session.run("export MODE=prod")
            session.run("echo hi")
        if os.name != "nt":
            self.assertIn("ControlMaster=auto", calls[0])
            self.assertTrue(any(o.startswith("ControlPath=") for o in calls[0]))
            self.assertIn("ControlPersist=600", calls[0])
        self.assertIn("cd /srv/app", calls[-1][-1])
        self.assertIn("export MODE=prod", calls[-1][-1])

    def test_sync_uses_rsync_then_scp_fallback(self):
        session = SSHSession(host="example.com", user="dev", enabled=True)
        with mock.patch("b3_agent.terminal_session.subprocess.run",
                        return_value=completed()) as run, \
                mock.patch("b3_agent.terminal_session.shutil.which",
                           return_value="/usr/bin/rsync"):
            session.sync("./src/", "/srv/app/", direction="up", delete=True)
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "rsync")
        self.assertIn("--delete", argv)
        self.assertEqual(argv[-1], "dev@example.com:/srv/app/")
        with mock.patch("b3_agent.terminal_session.subprocess.run",
                        return_value=completed()) as run, \
                mock.patch("b3_agent.terminal_session.shutil.which",
                           return_value=None):
            session.sync("./src", "/srv/app", direction="down")
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "scp")
        self.assertEqual(argv[-2], "dev@example.com:/srv/app")


class ProfileDistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = ProfileStore(self.root / "data")
        profile = self.store.create_profile(
            "work", {"model": "m1", "api_key": "should-not-travel"}, "Be terse.")
        skill = profile.skills_dir / "demo"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("demo skill", encoding="utf-8")
        (skill / ".env").write_text("SECRET=1", encoding="utf-8")
        (profile.memory_dir / "note.txt").write_text("private", encoding="utf-8")

    def test_zip_roundtrip_without_secrets_or_memory(self):
        bundle = self.root / "work.zip"
        manifest = export_profile(self.store, "work", bundle)
        self.assertEqual(manifest["format"], "b3-profile/1")
        with zipfile.ZipFile(bundle) as archive:
            names = archive.namelist()
            config = json.loads(archive.read("config.json"))
        self.assertIn("skills/demo/SKILL.md", names)
        self.assertNotIn("skills/demo/.env", names)
        self.assertFalse(any(n.startswith("memory/") for n in names))
        self.assertNotIn("api_key", config)
        other = ProfileStore(self.root / "other")
        self.assertEqual(import_profile(other, bundle), "work")
        imported = other.get_profile("work")
        self.assertEqual(imported.config["model"], "m1")
        self.assertEqual(imported.persona, "Be terse.")
        self.assertTrue((imported.skills_dir / "demo" / "SKILL.md").exists())
        with self.assertRaises(DistributionError):
            import_profile(other, bundle)  # exists, no overwrite
        self.assertEqual(import_profile(other, bundle, overwrite=True), "work")

    def test_directory_bundle_and_inspect(self):
        bundle = self.root / "bundle"
        export_profile(self.store, "work", bundle, include_memory=True)
        self.assertTrue((bundle / "memory" / "note.txt").exists())
        self.assertEqual(inspect_distribution(bundle)["name"], "work")
        other = ProfileStore(self.root / "other2")
        import_profile(other, bundle, name="copy")
        self.assertTrue((other.get_profile("copy").memory_dir / "note.txt").exists())

    def test_traversal_and_checksum_rejected(self):
        evil = self.root / "evil.zip"
        with zipfile.ZipFile(evil, "w") as archive:
            archive.writestr("distribution.json", json.dumps(
                {"format": "b3-profile/1", "name": "evil", "files": {}}))
            archive.writestr("../escape.txt", "nope")
        with self.assertRaises(DistributionError):
            import_profile(ProfileStore(self.root / "x"), evil)
        bundle = self.root / "work.zip"
        export_profile(self.store, "work", bundle)
        tampered = self.root / "tampered.zip"
        with zipfile.ZipFile(bundle) as src, zipfile.ZipFile(tampered, "w") as dst:
            for item in src.namelist():
                data = src.read(item)
                dst.writestr(item, b"tampered" if item == "persona.md" else data)
        with self.assertRaises(DistributionError):
            import_profile(ProfileStore(self.root / "y"), tampered)

    def test_scrub_secrets_recursive(self):
        cleaned = scrub_secrets({"model": "m", "nested": {"auth_token": "x", "keep": 1}})
        self.assertEqual(cleaned, {"model": "m", "nested": {"keep": 1}})


if __name__ == "__main__":
    unittest.main()
