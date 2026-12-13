"""Portable backup and restore for a B3 data directory.

A backup is a single zip archive holding the user's own B3 state:
configuration, memory, skills, and sessions.  It is meant for moving
between machines and for keeping a copy before an upgrade.

Secrets are excluded by default.  Files that look like credentials
(``.env``, key files, token stores, and similar) are left out, and
secret-looking values inside JSON config files are replaced with a
placeholder.  Passing ``include_secrets=True`` opts in to carrying
them; such an archive is as sensitive as the keys inside it, so the
manifest and the command-line helper both say so in plain words.

Standard library only.  Nothing here talks to the network.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

__all__ = [
    "BackupError",
    "FORMAT_VERSION",
    "MANIFEST_NAME",
    "SECRET_WARNING",
    "category_for",
    "collect_files",
    "default_data_dir",
    "export_backup",
    "import_backup",
    "inspect_backup",
    "is_secret_key",
    "is_secret_path",
    "main",
]

FORMAT_VERSION = 1
MANIFEST_NAME = "b3-backup.json"
SECRET_WARNING = (
    "WARNING: this backup includes secrets (API keys / tokens). "
    "Anyone with the file can use them. Store it like a password, "
    "never commit it to git, and delete it when you are done."
)
REDACTED = "<redacted-by-b3-backup>"

_SECRET_WORDS = (
    "api_key", "apikey", "access_key", "secret", "token", "password",
    "passwd", "credential", "private_key", "auth",
)
_SECRET_FILENAMES = {
    ".env", "credentials", "credentials.json", "auth.json", "secrets.json",
    ".netrc", "id_rsa", "id_ed25519",
}
_SECRET_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}
_SKIP_DIRS = {"backups", "__pycache__", ".cache", "cache", "tmp", "temp"}
_SKIP_SUFFIXES = {".pyc", ".pyo", ".tmp", ".log", ".swp"}


class BackupError(Exception):
    """Raised when a backup cannot be written, read, or trusted."""


def default_data_dir():
    """Return B3's per-user data directory for this platform."""
    try:
        from .platform_detect import data_dir
    except Exception:
        data_dir = None
    if data_dir is not None:
        return Path(data_dir())
    home = Path(os.environ.get("HOME") or Path.home())
    if os.name == "nt" or sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        return base / "B3"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "B3"
    base = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return base / "b3"


def is_secret_key(name):
    """True when a config key name suggests its value is a secret."""
    lowered = str(name).lower().replace("-", "_")
    return any(word in lowered for word in _SECRET_WORDS)


def is_secret_path(relative_path):
    """True when a path inside the data dir looks like a credential."""
    path = Path(relative_path)
    name = path.name.lower()
    if name in _SECRET_FILENAMES or name.startswith(".env."):
        return True
    if path.suffix.lower() in _SECRET_SUFFIXES:
        return True
    stem = re.sub(r"[^a-z0-9]+", "_", path.stem.lower())
    return any(word in stem for word in _SECRET_WORDS)


def category_for(relative_path):
    """Classify a data-dir path: config, memory, skills, sessions, other."""
    parts = [part.lower() for part in Path(relative_path).parts]
    name = parts[-1] if parts else ""
    if "skills" in parts:
        return "skills"
    if "sessions" in parts or name.endswith(".session.json"):
        return "sessions"
    if name in {"memory.json", "memory.md", "user.md", "notes.json"}:
        return "memory"
    if "memory" in parts:
        return "memory"
    if name in {".env", "config.json", "settings.json", "config.toml"}:
        return "config"
    if "config" in parts:
        return "config"
    return "other"


def _is_skipped(relative_path):
    path = Path(relative_path)
    if any(part in _SKIP_DIRS for part in path.parts[:-1]):
        return True
    return path.suffix.lower() in _SKIP_SUFFIXES


def collect_files(data_dir, include_secrets=False):
    """List data-dir files a backup would carry, as relative Paths.

    Secret-looking files are omitted unless ``include_secrets`` is set.
    Backup archives, caches, logs, and temp files are always omitted,
    so a backup never contains an earlier backup.
    """
    root = Path(data_dir)
    if not root.is_dir():
        raise BackupError("data directory does not exist: " + str(root))
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if _is_skipped(relative):
            continue
        if not include_secrets and is_secret_path(relative):
            continue
        found.append(relative)
    return found


def _redact(value):
    if isinstance(value, dict):
        return {
            key: (REDACTED if is_secret_key(key) else _redact(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _payload(path, relative, include_secrets):
    """Bytes to store for one file, redacting JSON secrets by default."""
    raw = Path(path).read_bytes()
    if include_secrets or Path(relative).suffix.lower() != ".json":
        return raw
    if category_for(relative) != "config":
        return raw
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return raw
    redacted = _redact(parsed)
    if redacted == parsed:
        return raw
    return (json.dumps(redacted, indent=2, sort_keys=True) + "\n").encode("utf-8")


def export_backup(data_dir=None, dest=None, include_secrets=False, now=None):
    """Write a zip backup of ``data_dir`` and return its Path.

    ``dest`` defaults to ``<data_dir>/backups/b3-backup-<stamp>.zip``.
    The archive holds ``b3-backup.json`` (the manifest: format version,
    creation time, whether secrets are inside, and a sha256 + size +
    category for every file) followed by the files themselves under
    their data-dir-relative names.
    """
    root = Path(data_dir) if data_dir is not None else default_data_dir()
    moment = now or datetime.now(timezone.utc)
    if dest is None:
        stamp = moment.strftime("%Y%m%d-%H%M%S")
        dest = root / "backups" / ("b3-backup-" + stamp + ".zip")
    dest = Path(dest)
    relatives = collect_files(root, include_secrets=include_secrets)
    entries = []
    payloads = []
    for relative in relatives:
        data = _payload(root / relative, relative, include_secrets)
        payloads.append((relative.as_posix(), data))
        entries.append({
            "path": relative.as_posix(),
            "category": category_for(relative),
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
    manifest = {
        "format": "b3-backup",
        "format_version": FORMAT_VERSION,
        "created_at": moment.astimezone(timezone.utc).isoformat(),
        "includes_secrets": bool(include_secrets),
        "files": entries,
    }
    if include_secrets:
        manifest["warning"] = SECRET_WARNING
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            MANIFEST_NAME,
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        )
        for name, data in payloads:
            archive.writestr(name, data)
    return dest


def inspect_backup(archive_path):
    """Read and validate a backup's manifest without restoring it."""
    try:
        with zipfile.ZipFile(archive_path) as archive:
            raw = archive.read(MANIFEST_NAME)
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise BackupError("not a B3 backup archive: " + str(archive_path)) from exc
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BackupError("backup manifest is not valid JSON") from exc
    if manifest.get("format") != "b3-backup":
        raise BackupError("backup manifest has an unknown format")
    if manifest.get("format_version") != FORMAT_VERSION:
        raise BackupError(
            "unsupported backup format_version: "
            + repr(manifest.get("format_version"))
        )
    if not isinstance(manifest.get("files"), list):
        raise BackupError("backup manifest has no file list")
    return manifest


def _safe_target(root, name):
    """Resolve an archive entry inside ``root`` or raise BackupError.

    This is the zip-slip guard: absolute paths and ``..`` escapes are
    refused even when the manifest itself lists them.
    """
    if not name or name == MANIFEST_NAME:
        raise BackupError("refusing archive entry: " + repr(name))
    candidate = (root / name).resolve()
    if candidate != root and root not in candidate.parents:
        raise BackupError("archive entry escapes the data directory: " + name)
    return candidate


def import_backup(archive_path, data_dir=None, overwrite=False, dry_run=False):
    """Restore a backup into ``data_dir``; return restored relative paths.

    Every file is checked against the manifest checksum before it is
    written.  Existing files are kept (and reported as skipped by
    their absence from the result) unless ``overwrite`` is set, so a
    restore can never silently clobber newer state.  ``dry_run``
    validates and reports what would be restored, writing nothing.
    """
    root = Path(data_dir) if data_dir is not None else default_data_dir()
    root_resolved = root.resolve()
    manifest = inspect_backup(archive_path)
    restored = []
    with zipfile.ZipFile(archive_path) as archive:
        names = set(archive.namelist())
        for entry in manifest["files"]:
            name = entry.get("path", "")
            target = _safe_target(root_resolved, name)
            if name not in names:
                raise BackupError("backup is missing a listed file: " + name)
            data = archive.read(name)
            digest = hashlib.sha256(data).hexdigest()
            if entry.get("sha256") and digest != entry["sha256"]:
                raise BackupError("checksum mismatch for " + name)
            if target.exists() and not overwrite:
                continue
            restored.append(name)
            if dry_run:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    return restored


def main(argv=None):
    """Small command-line front end (see docs/MIGRATION.md).

    Intended wiring, once the CLI lane adopts it:
    ``b3 backup [--include-secrets] [--out PATH]`` and
    ``b3 restore ARCHIVE [--overwrite] [--dry-run]``.
    """
    parser = argparse.ArgumentParser(prog="b3-backup")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("export", help="write a backup zip")
    make.add_argument("--data-dir")
    make.add_argument("--out")
    make.add_argument("--include-secrets", action="store_true",
                      help="also carry .env / keys (see the warning)")
    take = sub.add_parser("restore", help="restore a backup zip")
    take.add_argument("archive")
    take.add_argument("--data-dir")
    take.add_argument("--overwrite", action="store_true")
    take.add_argument("--dry-run", action="store_true")
    show = sub.add_parser("inspect", help="print a backup manifest")
    show.add_argument("archive")
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            if args.include_secrets:
                print(SECRET_WARNING, file=sys.stderr)
            dest = export_backup(args.data_dir, args.out,
                                 include_secrets=args.include_secrets)
            print(dest)
        elif args.command == "restore":
            manifest = inspect_backup(args.archive)
            if manifest.get("includes_secrets"):
                print(SECRET_WARNING, file=sys.stderr)
            for name in import_backup(args.archive, args.data_dir,
                                      overwrite=args.overwrite,
                                      dry_run=args.dry_run):
                print(("would restore " if args.dry_run else "restored ") + name)
        else:
            print(json.dumps(inspect_backup(args.archive), indent=2))
    except BackupError as exc:
        print("b3-backup: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
