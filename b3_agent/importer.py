"""Automated Hermes -> B3 importer (original implementation).

Reads a Hermes home (``~/.hermes``, ``$HERMES_HOME``, or
``%LOCALAPPDATA%\\hermes``) read-only and brings the portable parts
into B3's data directory: redacted config summary + redacted original,
SOUL/USER/MEMORY context files with §-delimited entries distilled into
canonical bounded memory (memory + user targets), skills, session
files *and* sessions stored in Hermes ``state.db`` (converted to JSON
and imported into B3's StateDB), cron jobs (never auto-enabled), and
named profiles under ``profiles/*/``.

Safety: dry-run plans only; a real run backs up B3 first and rolls
back created files on failure; secrets are skipped/redacted by
default (including inside the copied config); existing files are
never overwritten (numbered ``.imported`` suffixes); symlinks and
oversized files are skipped; importing into the Hermes home itself
is refused.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

__all__ = ["ImportError_", "ImporterError", "default_hermes_home", "main",
           "plan_import", "run_import"]

MAX_FILE_BYTES = 5 * 1024 * 1024
SECRET_WARNING = ("WARNING: importing Hermes secrets. The copied .env file is as "
                  "sensitive as the keys inside it; move what you need into B3's "
                  "own .env, then delete hermes.env.imported.")
_SECRET_VALUE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|"
                           r"AKIA[0-9A-Z]{16}|Bearer\s+\S+)")
_SECRET_LINE = re.compile(
    r"(?im)^([ \t\"']*[\w.-]*(?:api[_-]?key|access[_-]?token|token|secret|"
    r"password|passwd|credential|private[_-]?key)[\w.-]*[ \t\"']*[:=][ \t]*).+$")


class ImportError_(Exception):
    """Raised when an import cannot proceed safely."""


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
    from .backup import is_secret_path
    return is_secret_path(relative)


def _dest_for(dest):
    if not dest.exists():
        return dest
    candidate = dest.with_name(dest.name + ".imported")
    number = 2
    while candidate.exists():
        candidate = dest.with_name(f"{dest.name}.imported.{number}")
        number += 1
    return candidate


def _item(plan, kind, source, dest, action, reason=""):
    plan["items"].append({"kind": kind, "source": str(source),
                          "dest": str(dest), "action": action, "reason": reason})


def _tree_items(plan, source_root, dest_root, kind, include_secrets, suffixes=None):
    if not source_root.is_dir() or source_root.is_symlink():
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


def _plan_home(plan, source, dest, include_secrets, prefix="", dry_run=False):
    for name in ("config.yaml", "config.yml"):
        candidate = source / name
        if candidate.is_file() and not candidate.is_symlink():
            _item(plan, "config", candidate,
                  _dest_for(dest / "config" / (prefix + "hermes-config.yaml")),
                  "convert", "redacted copy + config/imported-hermes.json summary")
            break
    env_file = source / ".env"
    if env_file.is_file():
        if include_secrets and not env_file.is_symlink():
            _item(plan, "secrets", env_file,
                  _dest_for(dest / (prefix + "hermes.env.imported")), "copy",
                  SECRET_WARNING)
        else:
            _item(plan, "secrets", env_file, "", "skip",
                  "secrets are not copied by default")
    for name in ("auth.json", "credentials.json", "secrets.json"):
        if (source / name).is_file():
            _item(plan, "secrets", source / name, "", "skip",
                  "credential store never imported; re-authenticate in B3")
    for name in ("SOUL.md", "USER.md"):
        for candidate in (source / name, source / "memories" / name):
            if candidate.is_file() and not candidate.is_symlink():
                _item(plan, "context" if name == "SOUL.md" else "memory",
                      candidate, _dest_for(dest / (prefix + name)), "copy",
                      "entries also distilled into memory.json" if name == "USER.md" else "")
                break
    memory_md = source / "memories" / "MEMORY.md"
    if not memory_md.is_file():
        memory_md = source / "MEMORY.md"
    if memory_md.is_file() and not memory_md.is_symlink():
        _item(plan, "memory", memory_md, _dest_for(dest / (prefix + "MEMORY.md")),
              "convert", "§ entries also become memory.json entries")
    _tree_items(plan, source / "skills", dest / "skills" / ("imported-hermes" if not prefix else prefix.rstrip("-")),
                "skills", include_secrets)
    _tree_items(plan, source / "sessions",
                dest / "sessions" / "imported-hermes", "sessions",
                include_secrets, suffixes={".json", ".jsonl", ".md"})
    for cron in (source / "cron" / "jobs.json", source / "cron.json"):
        if cron.is_file() and not cron.is_symlink():
            _item(plan, "cron", cron,
                  _dest_for(dest / "scheduler" / (prefix + "imported-cron.json")),
                  "copy", "recreate jobs manually; never auto-enabled")
            break
    state_db = source / "state.db"
    if state_db.is_file() and not state_db.is_symlink():
        _item(plan, "database", state_db,
              dest / "sessions" / "imported-hermes",              "skip" if dry_run else "convert",
              "dry run: database conversion skipped; re-run with --yes to convert "              "sessions into B3 StateDB" if dry_run else              "sessions converted to JSON and imported into B3 StateDB")
    for db in sorted(source.glob("*.db")):
        if db.name != "state.db":
            _item(plan, "database", db, "", "skip",
                  "unknown binary database not converted")


def plan_import(hermes_home=None, data_dir=None, include_secrets=False, dry_run=False):
    source = Path(hermes_home) if hermes_home else default_hermes_home()
    dest = _data_dir(data_dir)
    plan = {"hermes_home": str(source), "data_dir": str(dest),
            "include_secrets": bool(include_secrets), "dry_run": bool(dry_run),            "items": [], "warnings": []}
    if not source.is_dir():
        plan["warnings"].append("Hermes home not found: " + str(source))
        return plan
    try:
        if dest.resolve() == source.resolve() or source.resolve() in dest.resolve().parents:
            plan["warnings"].append("refusing to import into the Hermes home itself")
            return plan
    except OSError:
        pass
    _plan_home(plan, source, dest, include_secrets, dry_run=dry_run)
    profiles = source / "profiles"
    if profiles.is_dir() and not profiles.is_symlink():
        for profile in sorted(p for p in profiles.iterdir()
                              if p.is_dir() and not p.is_symlink()):
            safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", profile.name)
            _plan_home(plan, profile, dest / "profiles" / safe,
                       include_secrets, prefix="", dry_run=dry_run)
    return plan


def _scalar(value):
    value = value.strip()
    if " #" in value and not value.startswith(("'", '"')):
        value = value.split(" #", 1)[0].rstrip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [_scalar(part) for part in inner.split(",")] if inner else []
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    if value.lower() in ("null", "~", ""):
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def _parse_simple_yaml(text):
    """Nested key:value / list YAML subset (config files, not arbitrary YAML)."""
    root = {}
    stack = [(-1, root)]
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1] if stack else root
        if stripped.startswith("- ") or stripped == "-":
            if isinstance(parent, list):
                parent.append(_scalar(stripped[1:]))
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$", stripped)
        if not match or not isinstance(parent, dict):
            continue
        key, value = match.group(1), match.group(2).strip()
        if value in ("|", ">", "|-", ">-"):
            block = []
            while index < len(lines) and (not lines[index].strip() or
                                          len(lines[index]) - len(lines[index].lstrip()) > indent):
                block.append(lines[index].strip())
                index += 1
            parent[key] = "\n".join(block) if value.startswith("|") else " ".join(block)
        elif value:
            parent[key] = _scalar(value)
        else:
            # Peek: list or mapping?
            nxt = next((l for l in lines[index:] if l.strip()), "")
            container = [] if nxt.strip().startswith("- ") else {}
            parent[key] = container
            stack.append((indent, container))
    return root


def _flatten(parsed, prefix=""):
    flat = {}
    for key, value in (parsed or {}).items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            flat.update(_flatten(value, name))
        else:
            flat[name] = value
    return flat


def _redact_text(text, include_secrets=False):
    if include_secrets:
        return text
    from .backup import REDACTED
    cleaned = _SECRET_LINE.sub(r"\1" + REDACTED, text)
    return _SECRET_VALUE.sub(REDACTED, cleaned)


def _config_summary(config_path, include_secrets):
    from .backup import is_secret_key, REDACTED
    parsed = _parse_simple_yaml(config_path.read_text(encoding="utf-8", errors="replace"))
    flat = _flatten(parsed)
    summary = {"source": "hermes", "settings": {}, "b3_env": {}}
    for key, value in sorted(flat.items()):
        if is_secret_key(key) and not include_secrets:
            summary["settings"][key] = REDACTED
        elif isinstance(value, str):
            summary["settings"][key] = _redact_text(value, include_secrets)
        else:
            summary["settings"][key] = value
    mapping = (("model", "B3_MODEL"), ("provider", "B3_PROVIDER"),
               ("base_url", "B3_BASE_URL"), ("endpoint", "B3_BASE_URL"),
               ("api_mode", "B3_API_MODE"), ("context_length", "B3_CONTEXT_LENGTH"))
    for key, value in flat.items():
        lowered = key.lower()
        for suffix, env_name in mapping:
            if lowered == suffix or lowered.endswith("." + suffix):
                if not (is_secret_key(key) and not include_secrets):
                    summary["b3_env"].setdefault(env_name, value)
    summary["note"] = ("Set these in B3's environment or .env, and re-enter your "
                       "API key; secrets were not imported."
                       if not include_secrets else
                       "Secrets were imported at your request; see hermes.env.imported.")
    return summary


def _memory_entries(path, target="memory"):
    text = path.read_text(encoding="utf-8", errors="replace")
    chunks = re.split(r"^\s*§\s*$", text, flags=re.M)
    entries = []
    if len(chunks) > 1:
        raw_entries = [chunk.strip() for chunk in chunks]
    else:
        raw_entries = []
        for line in text.splitlines():
            match = re.match(r"^\s*[-*]\s+(.+)$", line)
            if match:
                raw_entries.append(match.group(1).strip())
            elif line.strip() and not line.lstrip().startswith("#"):
                raw_entries.append(line.strip())
    for entry_text in raw_entries:
        cleaned = " ".join(entry_text.split()).strip()
        if len(cleaned) < 3 or cleaned.startswith("<!--"):
            continue
        if _SECRET_VALUE.search(cleaned):
            continue  # never distil a credential into memory
        entries.append({"text": cleaned, "target": target,
                        "tags": ["imported", "hermes"]})
    return entries


def _merge_memory(data_dir, new_entries):
    from .memory import MemoryStore
    path = Path(data_dir) / "memory.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    store = MemoryStore(path)
    before = {(e.target, e.text.casefold()) for e in store.entries}
    added = 0
    for entry in new_entries:
        key = (entry.get("target", "memory"), entry["text"].casefold())
        if key in before:
            continue
        try:
            store.add(entry["text"], tags=entry.get("tags") or ["imported", "hermes"],
                      target=entry.get("target", "memory"), enforce_limit=False)
        except ValueError:
            continue
        before.add(key)
        added += 1
    return added


def _convert_state_db(source, dest_root, data_dir, created):
    """Convert Hermes state.db sessions to JSON + B3 StateDB rows."""
    dest_root.mkdir(parents=True, exist_ok=True)
    converted = 0
    conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "sessions" not in tables or "messages" not in tables:
            return 0
        session_cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
        message_cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
        for row in conn.execute("SELECT * FROM sessions"):
            meta = dict(row)
            sid = str(meta.get("id") or meta.get("session_id") or converted + 1)
            order = "seq" if "seq" in message_cols else "rowid"
            messages = []
            for msg in conn.execute(
                    f"SELECT * FROM messages WHERE session_id=? ORDER BY {order}",
                    (meta.get("id"),)):
                item = dict(msg)
                message = {"role": str(item.get("role") or "user"),
                           "content": item.get("content") or ""}
                for extra in ("tool_calls", "tool_call_id", "name", "created_at"):
                    if item.get(extra):
                        message[extra] = item[extra]
                messages.append(message)
            payload = {"id": sid, "title": meta.get("title") or "",
                       "source": meta.get("source") or "hermes-import",
                       "model": meta.get("model") or "",
                       "parent_id": meta.get("parent_id") or "",
                       "created_at": meta.get("created_at") or meta.get("started_at") or "",
                       "messages": messages}
            safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", sid)[:120]
            target = _dest_for(dest_root / (safe + ".json"))
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
            created.append(target)
            try:
                from .persistence import StateDB
                db = StateDB(Path(data_dir) / "state.db")
                try:
                    db.import_session(payload)
                finally:
                    db.close()
            except Exception:
                pass  # JSON copy above is the portable record
            converted += 1
    except sqlite3.DatabaseError:
               return 0
    finally:
        conn.close()
    return converted


def _atomic_copy(source, target, include_secrets=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    data = Path(source).read_bytes()
    if not include_secrets and Path(source).suffix.lower() in {
            ".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".toml"}:
        try:
            data = _redact_text(data.decode("utf-8")).encode("utf-8")
        except UnicodeDecodeError:
            pass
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


def run_import(hermes_home=None, data_dir=None, dry_run=False,
               include_secrets=False, backup=True):
    dest = _data_dir(data_dir)
    plan = plan_import(hermes_home, dest, include_secrets, dry_run=dry_run)
    report = {"dry_run": bool(dry_run), "backup": None, "copied": [],
              "skipped": [], "warnings": list(plan["warnings"]),
              "memory_entries_added": 0, "sessions_imported": 0, "plan": plan}
    if plan["warnings"] and not plan["items"]:
        raise ImporterError(plan["warnings"][0])
    if dry_run:
        [i.update(action="skip") for i in plan["items"] if i["kind"] == "database"]; report["skipped"] = [i for i in plan["items"] if i["action"] == "skip"]
        return report
    if include_secrets:
        report["warnings"].append(SECRET_WARNING)
    if backup and dest.is_dir() and any(dest.iterdir()):
        from .backup import export_backup, BackupError
        try:
            report["backup"] = str(export_backup(dest))
        except BackupError as exc:
            raise ImporterError("pre-import backup failed, import aborted: " + str(exc))
    dest.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for item in plan["items"]:
            if item["action"] == "skip":
                report["skipped"].append(item)
                continue
            source, target = Path(item["source"]), Path(item["dest"])
            if item["kind"] == "database":
                report["sessions_imported"] += _convert_state_db(
                    source, target, dest, created)
                report["copied"].append(item)
                continue
            _atomic_copy(source, target, include_secrets=include_secrets)
            created.append(target)
            report["copied"].append(item)
            if item["kind"] == "config":
                summary_path = _dest_for(dest / "config" / "imported-hermes.json")
                summary_path.parent.mkdir(parents=True, exist_ok=True)
                summary_path.write_text(
                    json.dumps(_config_summary(source, include_secrets), indent=2) + "\n",
                    encoding="utf-8")
                created.append(summary_path)
            if item["kind"] == "memory":
                target_name = "user" if source.name.upper() == "USER.MD" else "memory"
                report["memory_entries_added"] += _merge_memory(
                    dest, _memory_entries(source, target=target_name))
    except BaseException:
        for path in created:  # roll back a partial import
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return report


def main(argv=None):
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
        report = run_import(args.hermes_home, args.data_dir, dry_run=dry_run,
                            include_secrets=args.include_secrets)
    except ImporterError as exc:
        print("b3-import-hermes: " + str(exc), file=sys.stderr)
        return 1
    for item in report["plan"]["items"]:
        print(item["action"], item["kind"], item["source"], "->",
              item["dest"] or "-", item["reason"])
    if dry_run:
        print("Dry run only. Re-run with --yes to import "
              "(a backup of the B3 data dir is taken first).")
    else:
        if report["backup"]:
            print("Pre-import backup:", report["backup"])
        print("Copied", len(report["copied"]), "files;",
              report["memory_entries_added"], "memory entries added;",
              report["sessions_imported"], "sessions imported.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
