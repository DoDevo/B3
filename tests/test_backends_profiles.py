"""Tests for b3_agent.backends and b3_agent.profiles (stdlib only)."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from b3_agent.backends import (
    BackendDisabled,
    BackendError,
    BackendUnavailable,
    DockerBackend,
    LocalBackend,
    SSHBackend,
    SingularityBackend,
    backend_from_env,
    make_backend,
)
from b3_agent.profiles import BUILTIN_PERSONAS, ProfileStore, validate_name


def fake_run(returncode=0, stdout="ok\n", stderr=""):
    return mock.Mock(return_value=subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr))


class LocalBackendTests(unittest.TestCase):
    def test_local_is_default_and_runs(self):
        backend = make_backend()
        self.assertIsInstance(backend, LocalBackend)
        with mock.patch("b3_agent.backends.subprocess.run", fake_run()) as run:
            result = backend.run("echo hi")
        self.assertTrue(result.ok)
        self.assertEqual(result.stdout, "ok\n")
        self.assertTrue(run.call_args.kwargs["shell"])
        self.assertEqual(run.call_args.kwargs["timeout"], backend.timeout)

    def test_approval_refusal_never_executes(self):
        backend = LocalBackend(approval=lambda name, cmd: False)
        with mock.patch("b3_agent.backends.subprocess.run") as run:
            result = backend.run("rm -rf /")
        run.assert_not_called()
        self.assertEqual(result.exit_code, 126)
        self.assertFalse(result.approved)

    def test_timeout_and_missing_binary(self):
        backend = LocalBackend()
        with mock.patch("b3_agent.backends.subprocess.run",
                        side_effect=subprocess.TimeoutExpired("x", 5)):
            result = backend.run("sleep 99", timeout=5)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.exit_code, 124)
        with mock.patch("b3_agent.backends.subprocess.run",
                        side_effect=FileNotFoundError("nope")):
            self.assertEqual(backend.run("nope").exit_code, 127)

    def test_invalid_command_and_timeout(self):
        backend = LocalBackend()
        with self.assertRaises(BackendError):
            backend.run("  ")
        with self.assertRaises(BackendError):
            backend.run("echo hi", timeout=0)

    def test_cd_is_remembered(self):
        backend = LocalBackend()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("b3_agent.backends.subprocess.run", fake_run()):
                backend.run("cd " + tmp)
            self.assertEqual(backend.cwd, tmp)


class DockerBackendTests(unittest.TestCase):
    def test_disabled_until_explicitly_enabled(self):
        backend = DockerBackend(image="python:3.12")
        with self.assertRaises(BackendDisabled):
            backend.run("echo hi")

    def test_argv_is_hardened_and_env_by_name(self):
        backend = DockerBackend(image="python:3.12", enabled=True,
                                mounts=[("/host", "/workspace")])
        with mock.patch("b3_agent.backends.subprocess.run", fake_run()) as run:
            result = backend.run("echo hi", env={"TOKEN": "s3cret"})
        self.assertTrue(result.ok)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:3], ["docker", "run", "--rm"])
        self.assertIn("none", argv)               # network off by default
        self.assertIn("ALL", argv)                # capabilities dropped
        self.assertIn("/host:/workspace", argv)
        self.assertIn("TOKEN", argv)              # name only...
        self.assertNotIn("s3cret", " ".join(argv))  # ...never the value
        self.assertEqual(argv[-3:], ["python:3.12", "sh", "-lc"][:0] + argv[-3:])
        self.assertEqual(argv[-4:], ["python:3.12", "sh", "-lc", "echo hi"])

    def test_enabled_without_image_fails_clearly(self):
        with self.assertRaises(BackendDisabled):
            DockerBackend(enabled=True).run("echo hi")

    def test_docker_cd_updates_workdir(self):
        backend = DockerBackend(image="img", enabled=True)
        with mock.patch("b3_agent.backends.subprocess.run", fake_run()):
            backend.run("cd sub")
        self.assertEqual(backend.cwd, "/workspace/sub")


class SSHBackendTests(unittest.TestCase):
    def test_disabled_until_explicitly_enabled(self):
        with self.assertRaises(BackendDisabled):
            SSHBackend(host="example.com").run("echo hi")

    def test_argv_batch_mode_and_quoting(self):
        backend = SSHBackend(host="example.com", user="dev", port=2222,
                             identity_file="~/.ssh/id", remote_cwd="/srv/app",
                             enabled=True)
        with mock.patch("b3_agent.backends.subprocess.run", fake_run()) as run:
            backend.run("echo hi", env={"MODE": "a b"})
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "ssh")
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("2222", argv)
        self.assertIn("dev@example.com", argv)
        remote = argv[-1]
        self.assertIn("cd /srv/app", remote)
        self.assertIn("export MODE='a b'", remote)

    def test_host_and_port_validation(self):
        with self.assertRaises(BackendError):
            SSHBackend(host="-oProxyCommand=evil")
        with self.assertRaises(BackendError):
            SSHBackend(host="example.com", port=70000)


class FactoryTests(unittest.TestCase):
    def test_singularity_disabled_by_default(self):
        backend = make_backend({"kind": "singularity", "image": "img.sif"})
        self.assertIsInstance(backend, SingularityBackend)
        with self.assertRaises(BackendDisabled):
            backend.run("echo hi")

    def test_cloud_sandboxes_report_unavailable(self):
        for kind in ("modal", "daytona", "vercel"):
            with self.assertRaises(BackendUnavailable):
                make_backend({"kind": kind})
        with self.assertRaises(BackendError):
            make_backend({"kind": "carrier-pigeon"})

    def test_from_env_requires_explicit_enable(self):
        env = {"B3_BACKEND": "docker", "B3_DOCKER_IMAGE": "python:3.12"}
        self.assertFalse(backend_from_env(env).enabled)
        env["B3_BACKEND_ENABLED"] = "1"
        self.assertTrue(backend_from_env(env).enabled)
        self.assertIsInstance(backend_from_env({}), LocalBackend)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ProfileStore(Path(self.tmp.name))

    def test_create_isolates_dirs_and_persona(self):
        slug = self.store.create("Work", {"model": "m1", "api_key": "nope"},
                                 persona="concise")
        self.assertEqual(slug, "work")
        profile = self.store.get_profile("work")
        for folder in (profile.memory_dir, profile.skills_dir, profile.sessions_dir):
            self.assertTrue(folder.is_dir())
        self.assertEqual(profile.persona, BUILTIN_PERSONAS["concise"])
        self.assertEqual(profile.persona_path.read_text(encoding="utf-8"),
                         BUILTIN_PERSONAS["concise"])
        self.assertNotIn("api_key", profile.config)
        other = self.store.create_profile("play")
        self.assertNotEqual(profile.memory_dir, other.memory_dir)
        self.assertEqual(self.store.list_profiles(), ["play", "work"])

    def test_switch_persists_and_applies(self):
        self.store.create("work", {"model": "m1"}, persona="Be terse.")
        config = SimpleNamespace(model="old", system_prompt="Base prompt.")
        entry = self.store.switch("work", config)
        self.assertIsNotNone(entry)
        self.assertEqual(self.store.active(), "work")
        self.assertEqual(config.model, "m1")
        self.assertTrue(config.system_prompt.startswith("Be terse."))
        self.assertIn("Base prompt.", config.system_prompt)
        self.assertEqual(ProfileStore(Path(self.tmp.name)).active(), "work")
        self.assertIsNone(self.store.switch("missing"))

    def test_persona_file_edits_are_read_fresh(self):
        profile = self.store.create_profile("work", persona="Old.")
        profile.persona_path.write_text("New voice.", encoding="utf-8")
        self.assertEqual(self.store.get_persona("work"), "New voice.")
        self.assertEqual(self.store.compose_system_prompt("Base.", "work"),
                         "New voice.\n\nBase.")

    def test_named_personas_and_profile_persona(self):
        self.assertEqual(self.store.set_persona("pirate", "Talk like a pirate."), "pirate")
        self.assertEqual(self.store.persona_text("pirate"), "Talk like a pirate.")
        self.store.create("work", persona="pirate")
        self.assertEqual(self.store.get_persona("work"), "Talk like a pirate.")
        self.store.set_profile_persona("work", "teacher")
        self.assertEqual(self.store.get_persona("work"), BUILTIN_PERSONAS["teacher"])

    def test_clone_starts_with_empty_memory(self):
        source = self.store.create_profile("work", {"model": "m1"}, "Be terse.")
        (source.memory_dir / "note.txt").write_text("secret", encoding="utf-8")
        self.store.clone("work", "work2")
        clone = self.store.get_profile("work2")
        self.assertEqual(clone.config["model"], "m1")
        self.assertEqual(list(clone.memory_dir.iterdir()), [])

    def test_delete_removes_only_that_profile(self):
        self.store.create("work")
        self.store.create("play")
        self.store.switch("work")
        self.store.delete("work")
        self.assertEqual(self.store.list_profiles(), ["play"])
        self.assertFalse((Path(self.tmp.name) / "profiles" / "work").exists())
        self.assertTrue((Path(self.tmp.name) / "profiles" / "play").exists())

    def test_name_validation_and_env(self):
        self.assertEqual(validate_name("My Profile!"), "my-profile")
        self.store.create("work")
        env = self.store.profile_env("work")
        self.assertEqual(env["B3_PROFILE"], "work")
        self.assertTrue(env["B3_MEMORY_DIR"].endswith("work/memory") or
                        env["B3_MEMORY_DIR"].endswith("work\\memory"))
        self.assertIn("work", self.store.describe())

    def test_ensure_default_and_corrupt_index(self):
        profile = self.store.ensure_default()
        self.assertEqual(profile.name, "default")
        self.store.path.write_text("not json", encoding="utf-8")
        self.assertEqual(self.store.list_profiles(), [])
        self.assertEqual(self.store.active(), "default")


if __name__ == "__main__":
    unittest.main()
