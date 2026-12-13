"""Automated Hermes -> B3 importer.

Reads a Hermes home directory (``~/.hermes`` by default, or
``$HERMES_HOME``, or ``%LOCALAPPDATA%\\hermes`` on Windows) and
brings the portable parts into B3's data directory:

- ``config.yaml`` -> a redacted ``config/imported-hermes.json``
  summary (model/provider/endpoint mapped to B3 names).  The
  original YAML is also copied for reference.  B3 still reads its
  real configuration from the environment / ``.env``; the summary
  tells the user what to set.
- ``SOUL.md`` / ``USER.md`` / ``memories/MEMORY.md`` -> the same
  names in the B3 data directory (see ``context_files``), plus
  bullet lines distilled into ``memory.json`` entries tagged
  ``imported``/``hermes``.
- ``skills/`` -> ``skills/imported-hermes/``, file by file.
- ``sessions/*.json`` / ``*.jsonl`` -> ``sessions/imported-hermes/``.
- ``cron/jobs.json`` (if present) -> ``scheduler/imported-cron.json``
  for manual recreation; jobs are never auto-enabled.

Safety rules:

- ``dry_run`` plans everything and writes nothing.
- A real run backs up the current B3 data directory first
  (``b3_agent.backup``) and aborts if that backup fails.
- Secrets are not copied by default: ``.env``, key/token files,
  and secret-looking config values are skipped or redacted.
  ``include_secrets=True`` copies ``.env`` to ``hermes.env.imported``
  (never over B3's own ``.env``) and warns loudly.
- Existing B3 files are never overwritten; an imported file that
  would collide lands beside it with an ``.imported`` suffix.
- Symlinks, oversized files, and binary databases (``state.db``
  and friends) are skipped with a warning rather than guessed at.
- The Hermes directory is only read, never modified.

Standard library only.  The YAML handling is a small subset parser
for flat and one-level-nested ``key: value`` config; anything it
cannot understand is preserved in the copied original.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

__all__ = [
    "ImportError_" ,
    "default_hermes_home",
    "main",
    "plan_import",
    "run_import",
]

MAX_FILE_BYTES = 5 * 1024 * 1024
SECRET_WARNING = (
    "WARNING: importing Hermes secrets. The copied .env file is as "
    "sensitive as the keys inside it; move what you need into B3's "
    "own .env, then delete hermes.env.imported."
)


class ImportError_(Exception):
    """Raised when an import cannot proceed safely."""


# Friendly alias that does not shadow the builtin at import time.
ImporterError = ImportError_


def default_hermes_home(env=None):
    env = os.environ if env is None else env
    if env.get("HERMES_HOME"):
        return Path(env["HERMES_HOME"])
    if os.name == "nt" and env.get("LOCALAPPDATA"):
        return Path(env["LOCALAPPDATA"]) / "hermes"
    return Path(env.get("HOME") or Path.home()) / ".hermes"


def _data_dir(data_dir):
    if data_dir is not None:
        return Path(data_dir)
    from .backup import default_data_dir
    return default_data_dir()


def _is_secret(relative):
    try:
        from .backup import is_secret_path
    except Exception:
        name = Path(relative).name.lower()
        return name == ".env" or name.startswith(".env.")
    return is_secret_path(relative)


def _dest_for(dest):
    """Collision-safe destination: never overwrite an existing file."""
    if not dest.exists():
        return dest
    return dest.with_name(dest.name + ".imported")


def _item(plan, kind, source, dest, action, reason=""):
    plan["items"].append({
        "kind": kind, "source": str(source), "dest": str(dest),
        "action": action, "reason": reason,
    })


def _tree_items(plan, source_root, dest_root, kind, include_secrets,
                suffixes=None):
    if not source_root.is_dir():
        return
    for path in sorted(source_root.rglob("*")):
        if path.is_symlink():
            _item(plan, kind, path, "", "skip", "symlink not followed")
            continue
        if not path.is_file():
            continue
        relative = path.relative_to(source_root)
        if suffixes is not None and path.suffix.lower() not in suffixes:
            _item(plan, kind, path, "", "skip", "unsupported file type")
            continue
        if not include_secrets and _is_secret(relative):
            _item(plan, kind, path, "", "skip", "secret file (default)")
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            _item(plan, kind, path, "", "skip", "file too large")
            continue
        _item(plan, kind, path, _dest_for(dest_root / relative), "copy")


def plan_import(hermes_home=None, data_dir=None, include_secrets=False):
    """Describe an import without writing anything."""
    source = Path(hermes_home) if hermes_home else default_hermes_home()
    dest = _data_dir(data_dir)
    plan = {
        "hermes_home": str(source), "data_dir": str(dest),
        "include_secrets": bool(include_secrets),
        "items": [], "warnings": [],
    }
    if not source.is_dir():
        plan["warnings"].append(
            "Hermes home not found: " + str(source))
        return plan
    for name in ("config.yaml", "config.yml"):
        if (source / name).is_file():
            _item(plan, "config", source / name,
                  _dest_for(dest / "config" / "hermes-config.yaml"),
                  "convert",
                  "also writes config/imported-hermes.json (redacted)")
            break
    env_file = source / ".env"
    if env_file.is_file():
        if include_secrets:
            _item(plan, "secrets", env_file,
                  _dest_for(dest / "hermes.env.imported"), "copy",
                  SECRET_WARNING)
        else:
            _item(plan, "secrets", env_file, "", "skip",
                  "secrets are not copied by default")
    for name in ("SOUL.md", "USER.md"):
        for candidate in (source / name, source / "memories" / name):
            if candidate.is_file():
                _item(plan, "context", candidate,
                      _dest_for(dest / name), "copy")
                break
    memory_md = source / "memories" / "MEMORY.md"
    if not memory_md.is_file():
        memory_md = source / "MEMORY.md"
    if memory_md.is_file():
        _item(plan, "memory", memory_md, _dest_for(dest / "MEMORY.md"),
              "convert", "bullet lines also become memory.json entries")
    _tree_items(plan, source / "skills",
                dest / "skills" / "imported-hermes", "skills",
                include_secrets)
    _tree_items(plan, source / "sessions",
                dest / "sessions" / "imported-hermes", "sessions",
                include_secrets, suffixes={".json", ".jsonl", ".md"})
    for cron in (source / "cron" / "jobs.json", source / "cron.json"):
        if cron.is_file():
            _item(plan, "cron", cron,
                  _dest_for(dest / "scheduler" / "imported-cron.json"),
                  "copy", "recreate jobs manually; never auto-enabled")
            break
    for db in sorted(source.glob("*.db")):
        _item(plan, "database", db, "", "skip",
              "binary database not converted; export from Hermes first")
    return plan


def _parse_simple_yaml(text):
    """Parse flat / one-level-nested key: value YAML into a dict."""
    result = {}
    section = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.match(r"^(\s*)([A-Za-z0-9_.-]+)\s*:\s*(.*)$", line)
        if not match:
            continue
        indent, key, value = len(match.group(1)), match.group(2), \
            match.group(3).strip().strip("'\"")
        if indent == 0:
            if value:
                result[key] = value
                section = None
            else:
                section = key
                result.setdefault(section, {})
        elif section:
            result[section][key] = value
    return result


def _config_summary(config_path, include_secrets):
    from .backup import is_secret_key, REDACTED
    parsed = _parse_simple_yaml(
        config_path.read_text(encoding="utf-8", errors="replace"))
    flat = {}
    for key, value in parsed.items():
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                flat[key + "." + sub_key] = sub_value
        else:
            flat[key] = value
    summary = {"source": "hermes", "settings": {}, "b3_env": {}}
    for key, value in sorted(flat.items()):
        if is_secret_key(key) and not include_secrets:
            summary["settings"][key] = REDACTED
        else:
            summary["settings"][key] = value
    for key, value in flat.items():
        lowered = key.lower()
        if lowered.endswith("model") or lowered == "model":
            summary["b3_env"].setdefault("B3_MODEL", value)
        if "base_url" in lowered or lowered.endswith("endpoint"):
            summary["b3_env"].setdefault("B3_BASE_URL", value)
    summary["note"] = (
        "Set these in B3's environment or .env, and re-enter your "
        "API key; secrets were not imported."
        if not include_secrets else
        "Secrets were imported at your request; see hermes.env.imported."
    )
    return summary


def _memory_entries(memory_md):
    entries = []
    for line in memory_md.read_text(
            encoding="utf-8", errors="replace").splitlines():
        match = re.match(r"^\s*[-*]\s+(.+)$", line)
        if not match:
            continue
        text = match.group(1).strip()
        if len(text) < 3:
            continue
        entries.append({
            "id": hashlib.sha256(text.lower().encode()).hexdigest()[:12],
            "text": text,
            "tags": ["imported", "hermes"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
    return entries


def _merge_memory(data_dir, new_entries):
    path = data_dir / "memory.json"
    existing = []
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            existing = raw.get("entries", []) if isinstance(raw, dict) else raw
        except (OSError, ValueError):
            existing = []
    known = {str(e.get("text", "")).strip().lower()
             for e in existing if isinstance(e, dict)}
    added = [e for e in new_entries if e["text"].strip().lower() not in known]
    if added:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(existing + added, indent=2) + "\n",
                        encoding="utf-8")
    return len(added)


def run_import(hermes_home=None, data_dir=None, dry_run=False,
               include_secrets=False, backup=True):
    """Run (or, with ``dry_run``, only plan) a Hermes -> B3 import."""
    dest = _data_dir(data_dir)
    plan = plan_import(hermes_home, dest, include_secrets)
    report = {
        "dry_run": bool(dry_run), "backup": None, "copied": [],
        "skipped": [], "warnings": list(plan["warnings"]),
        "memory_entries_added": 0, "plan": plan,
    }
    if plan["warnings"] and not plan["items"]:
        raise ImporterError(plan["warnings"][0])
    if dry_run:
        report["skipped"] = [i for i in plan["items"]
                              if i["action"] == "skip"]
        return report
    if include_secrets:
        report["warnings"].append(SECRET_WARNING)
    if backup and dest.is_dir() and any(dest.iterdir()):
        from .backup import export_backup, BackupError
        try:
            report["backup"] = str(export_backup(dest))
        except BackupError as exc:
            raise ImporterError(
                "pre-import backup failed, import aborted: " + str(exc))
    dest.mkdir(parents=True, exist_ok=True)
    for item in plan["items"]:
        if item["action"] == "skip":
            report["skipped"].append(item)
            continue
        source, target = Path(item["source"]), Path(item["dest"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        report["copied"].append(item)
        if item["kind"] == "config":
            summary = _config_summary(source, include_secrets)
            summary_path = _dest_for(
                dest / "config" / "imported-hermes.json")
            summary_path.write_text(
                json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        if item["kind"] == "memory":
            report["memory_entries_added"] += _merge_memory(
                dest, _memory_entries(source))
    return report


def main(argv=None):
    """CLI: plan by default, import only with --yes."""
    parser = argparse.ArgumentParser(prog="b3-import-hermes")
    parser.add_argument("--from", dest="hermes_home")
    parser.add_argument("--data-dir")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--include-secrets", action="store_true")
    parser.add_argument("--yes", action="store_true",
                        help="actually import (default is a dry run)")
    args = parser.parse_args(argv)
    dry_run = args.dry_run or not args.yes
    if args.include_secrets and not dry_run:
        print(SECRET_WARNING, file=sys.stderr)
    try:
        report = run_import(args.hermes_home, args.data_dir,
                            dry_run=dry_run,
                            include_secrets=args.include_secrets)
    except ImporterError as exc:
        print("b3-import-hermes: " + str(exc), file=sys.stderr)
        return 1
    for item in report["plan"]["items"]:
        print(item["action"], item["kind"], item["source"],
              "->", item["dest"] or "-", item["reason"])
    if dry_run:
        print("Dry run only. Re-run with --yes to import "
              "(a backup of the B3 data dir is taken first).")
    else:
        if report["backup"]:
            print("Pre-import backup:", report["backup"])
        print("Copied", len(report["copied"]), "files;",
              report["memory_entries_added"], "memory entries added.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
