"""Portable backup and restore for a B3 data directory (original code).

A backup is one zip holding config, memory, skills, sessions, state
DB, checkpoints, learning proposals, and context files. Secrets are
excluded/redacted by default in every text format; SQLite databases
are copied through the SQLite backup API so WAL state is consistent.
Restore pre-validates the whole archive (checksums, duplicates, size
caps, zip-slip) before writing anything, and rolls back overwritten
files if a write fails. Hermes-style verify/list/prune/quick-snapshot
helpers are included. Standard library only; no network.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

__all__ = ["BackupError", "FORMAT_VERSION", "MANIFEST_NAME", "SECRET_WARNING",
           "category_for", "collect_files", "default_data_dir", "export_backup",
           "import_backup", "inspect_backup", "is_secret_key", "is_secret_path",
           "list_backups", "main", "prune_backups", "quick_snapshot",
           "verify_backup"]

FORMAT_VERSION = 1
MANIFEST_NAME = "b3-backup.json"
SECRET_WARNING = ("WARNING: this backup includes secrets (API keys / tokens). "
                  "Anyone with the file can use them. Store it like a password, "
                  "never commit it to git, and delete it when you are done.")
REDACTED = "<redacted-by-b3-backup>"
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
_SECRET_WORDS = ("api_key", "apikey", "access_key", "secret", "token",
                 "password", "passwd", "credential", "private_key")
_SECRET_FILENAMES = {".env", "credentials", "credentials.json", "auth.json",
                     "secrets.json", ".netrc", "id_rsa", "id_ed25519"}
_SECRET_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}
_SKIP_DIRS = {"backups", "__pycache__", ".cache", "cache", "tmp", "temp"}
_SKIP_SUFFIXES = {".pyc", ".pyo", ".tmp", ".log", ".swp", "-wal", "-shm"}
_SECRET_VALUE = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+\S+)" )
_SECRET_LINE = re.compile(
    r"(?im)^([ \t\"']*[\w.-]*(?:api[_-]?key|access[_-]?token|token|secret|"
    r"password|passwd|credential|private[_-]?key)[\w.-]*[ \t\"']*[:=][ \t]*).+$")


class BackupError(Exception):
    """Raised when a backup cannot be written, read, or trusted."""


def default_data_dir():
    try:
        from .platform_detect import data_dir
        return Path(data_dir())
    except Exception:
        pass
    home = Path(os.environ.get("HOME") or Path.home())
    if os.name == "nt" or sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "B3"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "B3"
    return Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "b3"


def is_secret_key(name):
    lowered = str(name).lower().replace("-", "_")
    return any(word in lowered for word in _SECRET_WORDS) or lowered == "auth"


def is_secret_path(relative_path):
    path = Path(relative_path)
    name = path.name.lower()
    if name in _SECRET_FILENAMES or name.startswith(".env."):
        return True
    if path.suffix.lower() in _SECRET_SUFFIXES:
        return True
    stem = re.sub(r"[^a-z0-9]+", "_", path.stem.lower())
    return any(word in stem for word in _SECRET_WORDS)


def category_for(relative_path):
    parts = [part.lower() for part in Path(relative_path).parts]
    name = parts[-1] if parts else ""
    if "skills" in parts:
        return "skills"
    if name in {"state.db", "search.db"}:
        return "sessions"
    if "sessions" in parts or name in {"session.json"} or name.endswith(".session.json"):
        return "sessions"
    if "checkpoints" in parts:
        return "checkpoints"
    if "learning" in parts:
        return "learning"
    if name in {"memory.json", "memory.md", "user.md", "soul.md", "notes.json"}:
        return "memory"
    if "memory" in parts:
        return "memory"
    if name in {".env", "config.json", "settings.json", "config.toml",
                "config.yaml", "config.yml", "b3.md"} or "config" in parts:
        return "config"
    return "other"


def _is_skipped(relative_path):
    path = Path(relative_path)
    if any(part in _SKIP_DIRS for part in path.parts[:-1]):
        return True
    return path.suffix.lower() in _SKIP_SUFFIXES or path.name.endswith(("-wal", "-shm"))


def collect_files(data_dir, include_secrets=False, categories=None):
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
        if categories and category_for(relative) not in categories:
            continue
        found.append(relative)
    return found


def _redact(value):
    if isinstance(value, dict):
        return {key: (REDACTED if is_secret_key(key) else _redact(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(REDACTED, value)
    return value


def _sqlite_bytes(path):
    """Consistent copy of a (possibly WAL) SQLite database."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            dest = sqlite3.connect(tmp)
            try:
                source.backup(dest)
            finally:
                dest.close()
        finally:
            source.close()
        return Path(tmp).read_bytes()
    except sqlite3.Error:
        return Path(path).read_bytes()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _payload(path, relative, include_secrets):
    if Path(relative).suffix.lower() == ".db":
        return _sqlite_bytes(path)
    raw = Path(path).read_bytes()
    if include_secrets:
        return raw
    suffix = Path(relative).suffix.lower()
    if suffix == ".json":
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            parsed = None
        if parsed is not None:
            redacted = _redact(parsed)
            if redacted != parsed:
                return (json.dumps(redacted, ensure_ascii=False, indent=2,
                                   sort_keys=True) + "\n").encode("utf-8")
            return raw
    if suffix in {".toml", ".yaml", ".yml", ".md", ".txt", ".ini", ".cfg", ""}:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw
        cleaned = _SECRET_LINE.sub(r"\1" + REDACTED, text)
        cleaned = _SECRET_VALUE.sub(REDACTED, cleaned)
        return cleaned.encode("utf-8") if cleaned != text else raw
    return raw


def export_backup(data_dir=None, dest=None, include_secrets=False, now=None,
                  categories=None):
    root = Path(data_dir) if data_dir is not None else default_data_dir()
    moment = now or datetime.now(timezone.utc)
    if dest is None:
        stamp = moment.strftime("%Y%m%d-%H%M%S")
        dest = root / "backups" / ("b3-backup-" + stamp + ".zip")
    dest = Path(dest)
    relatives = collect_files(root, include_secrets=include_secrets,
                              categories=categories)
    entries, payloads = [], []
    for relative in relatives:
        if (root / relative).resolve() == dest.resolve():
            continue  # never back up the archive into itself
        data = _payload(root / relative, relative, include_secrets)
        payloads.append((relative.as_posix(), data))
        entries.append({"path": relative.as_posix(),
                        "category": category_for(relative),
                        "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest()})
    manifest = {"format": "b3-backup", "format_version": FORMAT_VERSION,
                "app": "B3", "platform": sys.platform,
                "created_at": moment.astimezone(timezone.utc).isoformat(),
                "includes_secrets": bool(include_secrets), "files": entries}
    if include_secrets:
        manifest["warning"] = SECRET_WARNING
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(dest.parent), suffix=".zip.tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST_NAME,
                             json.dumps(manifest, indent=2, sort_keys=True) + "\n")
            for name, data in payloads:
                archive.writestr(name, data)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return dest


def quick_snapshot(data_dir=None, dest=None, now=None):
    """State-only snapshot (config/memory/sessions), no skills/checkpoints."""
    return export_backup(data_dir, dest, include_secrets=False, now=now,
                         categories={"config", "memory", "sessions", "learning"})


def inspect_backup(archive_path):
    try:
        with zipfile.ZipFile(archive_path) as archive:
            raw = archive.read(MANIFEST_NAME)
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise BackupError("not a B3 backup archive: " + str(archive_path)) from exc
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BackupError("backup manifest is not valid JSON") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != "b3-backup":
        raise BackupError("backup manifest has an unknown format")
    if manifest.get("format_version") != FORMAT_VERSION:
        raise BackupError("unsupported backup format_version: " +
                          repr(manifest.get("format_version")))
    if not isinstance(manifest.get("files"), list):
        raise BackupError("backup manifest has no file list")
    return manifest


def _validate_archive(archive_path):
    """Check every entry before anything is written; return (manifest, payloads)."""
    manifest = inspect_backup(archive_path)
    payloads, seen, total = [], set(), 0
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise BackupError("backup contains duplicate entries")
        for entry in manifest["files"]:
            if not isinstance(entry, dict):
                raise BackupError("backup manifest entry is not a mapping")
            name = entry.get("path")
            if not isinstance(name, str) or not name or name in seen:
                raise BackupError("backup manifest has a bad or duplicate path")
            seen.add(name)
            if name not in names:
                raise BackupError("backup is missing a listed file: " + name)
            info = archive.getinfo(name)
            if info.file_size > MAX_FILE_BYTES:
                raise BackupError("backup file too large: " + name)
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise BackupError("backup is too large to restore safely")
            data = archive.read(name)
            if entry.get("sha256") and hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise BackupError("checksum mismatch for " + name)
            if entry.get("size") is not None and int(entry["size"]) != len(data):
                raise BackupError("size mismatch for " + name)
            payloads.append((name, data))
    return manifest, payloads


def verify_backup(archive_path):
    manifest, payloads = _validate_archive(archive_path)
    return {"ok": True, "files": len(payloads),
            "bytes": sum(len(data) for _, data in payloads),
            "created_at": manifest.get("created_at", ""),
            "includes_secrets": bool(manifest.get("includes_secrets"))}


def _safe_target(root, name):
    if not name or name == MANIFEST_NAME:
        raise BackupError("refusing archive entry: " + repr(name))
    candidate = (root / name).resolve()
    if candidate != root and root not in candidate.parents:
        raise BackupError("archive entry escapes the data directory: " + name)
    return candidate


def import_backup(archive_path, data_dir=None, overwrite=False, dry_run=False):
    root = Path(data_dir) if data_dir is not None else default_data_dir()
    root_resolved = root.resolve()
    _, payloads = _validate_archive(archive_path)  # all-or-nothing gate
    planned = []
    for name, data in payloads:
        target = _safe_target(root_resolved, name)
        if target.exists() and not overwrite:
            continue
        planned.append((name, target, data))
    if dry_run:
        return [name for name, _, _ in planned]
    backups = {}
    written = []
    try:
        for name, target, data in planned:
            if target.is_file():
                backups[target] = target.read_bytes()
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.replace(tmp, target)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            written.append(target)
    except BaseException:
        for target in written:  # roll back to the pre-restore state
            try:
                if target in backups:
                    target.write_bytes(backups[target])
                elif target.is_file():
                    target.unlink()
            except OSError:
                pass
        raise
    return [name for name, _, _ in planned]


def list_backups(data_dir=None):
    root = Path(data_dir) if data_dir is not None else default_data_dir()
    folder = root / "backups"
    rows = []
    if folder.is_dir():
        for path in sorted(folder.glob("b3-backup-*.zip"), reverse=True):
            rows.append({"path": str(path), "size": path.stat().st_size,
                         "modified": datetime.fromtimestamp(
                             path.stat().st_mtime, timezone.utc).isoformat()})
    return rows


def prune_backups(data_dir=None, keep=5, older_than_days=None):
    rows = list_backups(data_dir)
    doomed = rows[max(0, int(keep)):]
    if older_than_days is not None:
        cutoff = time.time() - max(0, float(older_than_days)) * 86400
        doomed = [r for r in rows if Path(r["path"]).stat().st_mtime < cutoff]
        doomed = doomed[max(0, int(keep)):] if keep else doomed
    removed = []
    for row in doomed:
        try:
            Path(row["path"]).unlink()
            removed.append(row["path"])
        except OSError:
            pass
    return removed


def main(argv=None):
    parser = argparse.ArgumentParser(prog="b3-backup")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("export", help="write a backup zip")
    make.add_argument("--data-dir")
    make.add_argument("--out")
    make.add_argument("--include-secrets", action="store_true")
    make.add_argument("--quick", action="store_true", help="state-only snapshot")
    take = sub.add_parser("restore", help="restore a backup zip")
    take.add_argument("archive")
    take.add_argument("--data-dir")
    take.add_argument("--overwrite", action="store_true")
    take.add_argument("--dry-run", action="store_true")
    show = sub.add_parser("inspect", help="print a backup manifest")
    show.add_argument("archive")
    check = sub.add_parser("verify", help="verify checksums without restoring")
    check.add_argument("archive")
    listing = sub.add_parser("list", help="list backups in the data dir")
    listing.add_argument("--data-dir")
    prune = sub.add_parser("prune", help="delete old backups")
    prune.add_argument("--data-dir")
    prune.add_argument("--keep", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            if args.include_secrets:
                print(SECRET_WARNING, file=sys.stderr)
            if args.quick:
                print(quick_snapshot(args.data_dir, args.out))
            else:
                print(export_backup(args.data_dir, args.out,
                                    include_secrets=args.include_secrets))
        elif args.command == "restore":
            if inspect_backup(args.archive).get("includes_secrets"):
                print(SECRET_WARNING, file=sys.stderr)
            for name in import_backup(args.archive, args.data_dir,
                                      overwrite=args.overwrite, dry_run=args.dry_run):
                print(("would restore " if args.dry_run else "restored ") + name)
        elif args.command == "inspect":
            print(json.dumps(inspect_backup(args.archive), indent=2))
        elif args.command == "verify":
            print(json.dumps(verify_backup(args.archive), indent=2))
        elif args.command == "list":
            for row in list_backups(args.data_dir):
                print(f"{row['modified']}  {row['size']:>10}  {row['path']}")
        else:
            for path in prune_backups(args.data_dir, keep=args.keep):
                print("removed " + path)
    except BackupError as exc:
        print("b3-backup: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
