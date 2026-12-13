"""Tests for b3_agent.backup (standard library only)."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from b3_agent import backup


def make_data_dir(root):
    root = Path(root)
    (root / "skills" / "demo").mkdir(parents=True)
    (root / "sessions").mkdir()
    (root / "config.json").write_text(
        json.dumps({"model": "demo", "api_key": "sk-secret-value"}),
        encoding="utf-8",
    )
    (root / ".env").write_text("B3_API_KEY=sk-secret-value\n", encoding="utf-8")
    (root / "memory.json").write_text(
        json.dumps([{"note": "likes tea"}]), encoding="utf-8"
    )
    (root / "skills" / "demo" / "SKILL.md").write_text(
        "# Demo skill\n", encoding="utf-8"
    )
    (root / "sessions" / "last.json").write_text(
        json.dumps({"turns": 3}), encoding="utf-8"
    )
    (root / "debug.log").write_text("noise\n", encoding="utf-8")
    return root


class BackupTests(unittest.TestCase):
    def test_round_trip_restores_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_data_dir(Path(tmp) / "source")
            archive = backup.export_backup(source, Path(tmp) / "b.zip")
            target = Path(tmp) / "target"
            restored = backup.import_backup(archive, target)
            self.assertIn("memory.json", restored)
            self.assertIn("skills/demo/SKILL.md", restored)
            self.assertIn("sessions/last.json", restored)
            self.assertEqual(
                (target / "skills" / "demo" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
                "# Demo skill\n",
            )

    def test_secrets_excluded_and_redacted_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_data_dir(Path(tmp) / "source")
            archive = backup.export_backup(source, Path(tmp) / "b.zip")
            with zipfile.ZipFile(archive) as bundle:
                names = bundle.namelist()
                config = bundle.read("config.json").decode("utf-8")
            self.assertNotIn(".env", names)
            self.assertNotIn("debug.log", names)
            self.assertNotIn("sk-secret-value", config)
            self.assertIn(backup.REDACTED, config)
            manifest = backup.inspect_backup(archive)
            self.assertFalse(manifest["includes_secrets"])
            categories = {entry["category"] for entry in manifest["files"]}
            self.assertTrue(
                {"config", "memory", "skills", "sessions"} <= categories
            )

    def test_include_secrets_is_explicit_and_warned(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_data_dir(Path(tmp) / "source")
            archive = backup.export_backup(
                source, Path(tmp) / "b.zip", include_secrets=True
            )
            with zipfile.ZipFile(archive) as bundle:
                self.assertIn(".env", bundle.namelist())
            manifest = backup.inspect_backup(archive)
            self.assertTrue(manifest["includes_secrets"])
            self.assertIn("WARNING", manifest["warning"])

    def test_default_destination_is_inside_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_data_dir(Path(tmp) / "source")
            archive = backup.export_backup(source)
            self.assertEqual(archive.parent, source / "backups")
            self.assertTrue(archive.name.startswith("b3-backup-"))
            self.assertTrue(archive.name.endswith(".zip"))
            # A second backup must not swallow the first one.
            again = backup.export_backup(source, Path(tmp) / "again.zip")
            with zipfile.ZipFile(again) as bundle:
                self.assertFalse(
                    any(name.startswith("backups/")
                        for name in bundle.namelist())
                )

    def test_restore_never_clobbers_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_data_dir(Path(tmp) / "source")
            archive = backup.export_backup(source, Path(tmp) / "b.zip")
            target = Path(tmp) / "target"
            target.mkdir()
            (target / "memory.json").write_text("newer", encoding="utf-8")
            restored = backup.import_backup(archive, target)
            self.assertNotIn("memory.json", restored)
            self.assertEqual(
                (target / "memory.json").read_text(encoding="utf-8"), "newer"
            )
            backup.import_backup(archive, target, overwrite=True)
            self.assertIn(
                "likes tea",
                (target / "memory.json").read_text(encoding="utf-8"),
            )

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_data_dir(Path(tmp) / "source")
            archive = backup.export_backup(source, Path(tmp) / "b.zip")
            target = Path(tmp) / "target"
            planned = backup.import_backup(archive, target, dry_run=True)
            self.assertIn("memory.json", planned)
            self.assertFalse(target.exists())

    def test_zip_slip_entry_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            evil = Path(tmp) / "evil.zip"
            manifest = {
                "format": "b3-backup",
                "format_version": backup.FORMAT_VERSION,
                "includes_secrets": False,
                "files": [{"path": "../escape.txt", "sha256": ""}],
            }
            with zipfile.ZipFile(evil, "w") as bundle:
                bundle.writestr(backup.MANIFEST_NAME, json.dumps(manifest))
                bundle.writestr("../escape.txt", "pwned")
            with self.assertRaises(backup.BackupError):
                backup.import_backup(evil, Path(tmp) / "target")
            self.assertFalse((Path(tmp) / "escape.txt").exists())

    def test_checksum_mismatch_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_data_dir(Path(tmp) / "source")
            archive = backup.export_backup(source, Path(tmp) / "b.zip")
            tampered = Path(tmp) / "tampered.zip"
            with zipfile.ZipFile(archive) as bundle:
                items = {name: bundle.read(name) for name in bundle.namelist()}
            items["memory.json"] = b"tampered"
            with zipfile.ZipFile(tampered, "w") as bundle:
                for name, data in items.items():
                    bundle.writestr(name, data)
            with self.assertRaises(backup.BackupError):
                backup.import_backup(tampered, Path(tmp) / "target")

    def test_non_backup_archive_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.zip"
            with zipfile.ZipFile(plain, "w") as bundle:
                bundle.writestr("hello.txt", "hi")
            with self.assertRaises(backup.BackupError):
                backup.inspect_backup(plain)

    def test_secret_detection(self):
        self.assertTrue(backup.is_secret_path(".env"))
        self.assertTrue(backup.is_secret_path("keys/server.pem"))
        self.assertTrue(backup.is_secret_path("auth.json"))
        self.assertFalse(backup.is_secret_path("memory.json"))
        self.assertFalse(backup.is_secret_path("skills/demo/SKILL.md"))
        self.assertTrue(backup.is_secret_key("OPENAI_API_KEY"))
        self.assertFalse(backup.is_secret_key("model"))

    def test_missing_data_dir_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(backup.BackupError):
                backup.export_backup(Path(tmp) / "nope", Path(tmp) / "b.zip")


if __name__ == "__main__":
    unittest.main()
