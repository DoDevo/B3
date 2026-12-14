"""File checkpoints, undo/redo, approval policies and toolsets for B3.

Original implementation. Hermes-parity behaviour: snapshots before edits
(single file, many files, or a whole workspace with VCS/dependency dirs
excluded), deduplication of unchanged snapshots, per-file size cap,
diff preview, restore that first snapshots current state so it can be
redone, retention pruning that also deletes stored payloads, and a hard
rule that a missing payload never deletes the live file.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .platform_detect import data_dir

APPROVAL_POLICIES = ("ask", "ask-write-run", "trusted")
POLICY_DESCRIPTIONS = {
    "ask": "ask before every tool that changes anything (Hermes: manual)",
    "ask-write-run": "ask before file writes and shell commands (default; Hermes: smart)",
    "trusted": "trusted local mode: run tools without asking (Hermes: off/yolo)",
}
WRITE_TOOLS = {"write_file", "create_file", "edit_file", "delete_file", "move_file",
               "copy_file", "patch", "memory", "skill_manage", "cronjob",
               "send_message", "process"}
RUN_TOOLS = {"run_command", "shell", "run_shell", "terminal", "execute_code"}
READ_TOOLS = {"read_file", "list_files", "search_files", "recall", "web_search",
              "fetch_url", "http_get", "session_search", "skills_list", "skill_view"}
TOOLSETS: Dict[str, List[str]] = {
    "files": ["read_file", "write_file", "create_file", "edit_file", "list_files",
              "delete_file", "move_file", "copy_file", "search_files", "patch"],
    "shell": ["run_command", "shell", "run_shell", "terminal", "execute_code", "process"],
    "web": ["web_search", "fetch_url", "http_get"],
    "memory": ["remember", "recall", "memory", "session_search"],
    "mcp": [],
    "plugins": [],
}
_EXCLUDE_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv",
                 "venv", ".tox", ".mypy_cache", ".pytest_cache", "dist", "build",
                 ".next", "target", ".idea"}
MAX_FILE_BYTES = 10 * 1024 * 1024


def normalise_policy(value) -> str:
    value = str(value or "").strip().lower().replace("_", "-").replace(" ", "-")
    aliases = {"always": "ask", "ask-always": "ask", "manual": "ask",
               "write-run": "ask-write-run", "default": "ask-write-run",
               "smart": "ask-write-run", "local": "trusted",
               "trusted-local": "trusted", "off": "trusted", "yolo": "trusted",
               "none": "trusted"}
    value = aliases.get(value, value)
    return value if value in APPROVAL_POLICIES else "ask-write-run"


def needs_approval(tool_name, policy) -> bool:
    name = str(tool_name or "").strip()
    # Legacy overload: needs_approval(policy, kind) used by older callers.
    if name.lower() in APPROVAL_POLICIES or name.lower() in ("manual", "smart", "off", "yolo"):
        policy_name = normalise_policy(name)
        if policy_name == "trusted":
            return False
        if policy_name == "ask":
            return True
        return str(policy or "").strip().lower() in {"write", "run"}
    policy = normalise_policy(policy)
    if policy == "trusted":
        return False
    if name in WRITE_TOOLS or name in RUN_TOOLS:
        return True
    if name.startswith(("mcp__", "plugin__")):
        lowered = name.lower()
        if any(word in lowered for word in
               ("write", "delete", "run", "exec", "send", "create", "update",
                "remove", "patch", "move", "kill")):
            return True
        return policy == "ask"
    return policy == "ask" and name not in READ_TOOLS


def parse_toolsets(value) -> Dict[str, bool]:
    result = {name: True for name in TOOLSETS}
    for part in str(value or "").split(","):
        if "=" not in part:
            continue
        name, state = part.split("=", 1)
        name = name.strip().lower()
        if name in result:
            result[name] = state.strip().lower() in {"1", "on", "true", "yes", "enabled"}
    return result


def format_toolsets(state) -> str:
    return ",".join(f"{name}={'on' if state.get(name, True) else 'off'}" for name in TOOLSETS)


def tool_enabled(tool_name, state) -> bool:
    name = str(tool_name or "")
    if name.startswith("mcp__"):
        return state.get("mcp", True)
    if name.startswith("plugin__"):
        return state.get("plugins", True)
    for toolset, tools in TOOLSETS.items():
        if name in tools:
            return state.get(toolset, True)
    return True


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class CheckpointStore:
    def __init__(self, root=None, keep=50, retention_days=None,
                 max_total_mb=None, max_file_bytes=MAX_FILE_BYTES) -> None:
        self.root = Path(root) if root else data_dir() / "checkpoints"
        self.keep = max(1, int(keep))
        self.retention_days = retention_days
        self.max_total_mb = max_total_mb
        self.max_file_bytes = max(0, int(max_file_bytes))
        self.index_path = self.root / "index.json"
        self.redo_path = self.root / "redo.json"

    # -- index -------------------------------------------------------------
    def _load_file(self, path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if isinstance(data, dict):
            data = data.get("items") or []
        return [item for item in data if isinstance(item, dict)] \
            if isinstance(data, list) else []

    def _load(self):
        return self._load_file(self.index_path)

    def _write_file(self, path, items):
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.root), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(items, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _save(self, items):
        kept = items[-self.keep:]
        self._write_file(self.index_path, kept)
        self._delete_payloads(items[:-self.keep] if len(items) > self.keep else [])
        return kept

    def _payload_path(self, stored):
        if not stored:
            return None
        candidate = (self.root / str(stored)).resolve()
        root = self.root.resolve()
        if candidate != root and root not in candidate.parents:
            raise ValueError("checkpoint payload escapes the checkpoint store")
        return candidate

    def _delete_payloads(self, items):
        referenced = set()
        for item in self._load() + self._load_file(self.redo_path):
            for record in self._records(item):
                if record.get("stored"):
                    referenced.add(str(record["stored"]))
        for item in items or []:
            for record in self._records(item):
                stored = str(record.get("stored") or "")
                if stored and stored not in referenced:
                    try:
                        payload = self._payload_path(stored)
                        if payload and payload.is_file():
                            payload.unlink()
                    except (OSError, ValueError):
                        pass

    @staticmethod
    def _records(item):
        if isinstance(item.get("files"), list):
            return [r for r in item["files"] if isinstance(r, dict)]
        return [item]

    # -- snapshot ------------------------------------------------------------
    def _record_for(self, path: Path, stamp: str) -> Dict[str, Any]:
        target = path if path.is_absolute() else (Path.cwd() / path)
        record = {"path": str(target), "stored": "", "existed": False,
                  "size": 0, "sha256": "", "skipped": False, "link_target": ""}
        if target.is_symlink():
            record.update(existed=True, link_target=os.readlink(target))
            return record
        if not target.is_file():
            return record
        record["existed"] = True
        record["size"] = target.stat().st_size
        record["sha256"] = _hash_file(target)
        if self.max_file_bytes and record["size"] > self.max_file_bytes:
            record["skipped"] = True
            return record
        digest = hashlib.sha1(str(target).encode("utf-8", "replace")).hexdigest()[:8]
        stored = f"{stamp}-{digest}-{uuid.uuid4().hex[:6]}-{target.name}"
        shutil.copy2(target, self.root / stored)
        record["stored"] = stored
        return record

    def _new_id(self):
        return (time.strftime("%Y%m%d-%H%M%S") +
                f"-{int(time.time() * 1000) % 1000:03d}-{uuid.uuid4().hex[:6]}")

    def snapshot(self, path, reason="edit"):
        self.root.mkdir(parents=True, exist_ok=True)
        target = Path(path)
        if target.is_dir() and not target.is_symlink():
            return self.snapshot_workspace(target, reason=reason)
        record = self._record_for(target, self._new_id())
        items = self._load()
        if items and items[-1].get("path") == record["path"] \
                and items[-1].get("sha256") == record["sha256"] \
                and items[-1].get("existed") == record["existed"]:
            self._delete_payloads([record])
            return items[-1]  # unchanged since last snapshot: dedup
        item = {"id": self._new_id(), "reason": str(reason or "edit"),
                "time": time.time(), **record}
        items.append(item)
        self._save(items)
        self.prune()
        return item

    def snapshot_many(self, paths, reason="edit"):
        self.root.mkdir(parents=True, exist_ok=True)
        stamp = self._new_id()
        files = [self._record_for(Path(p), stamp) for p in paths or []]
        if not files:
            return None
        item = {"id": self._new_id(), "path": files[0]["path"], "files": files,
                "reason": str(reason or "edit"), "time": time.time(),
                "existed": any(f["existed"] for f in files), "stored": ""}
        items = self._load()
        items.append(item)
        self._save(items)
        self.prune()
        return item

    def snapshot_workspace(self, root, reason="workspace", max_files=5000):
        base = Path(root).expanduser()
        if not base.is_absolute():
            base = Path.cwd() / base
        paths = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _EXCLUDE_DIRS
                           and not (Path(dirpath) / d).is_symlink()]
            for name in sorted(filenames):
                paths.append(Path(dirpath) / name)
                if len(paths) >= max_files:
                    break
            if len(paths) >= max_files:
                break
        item = self.snapshot_many(paths, reason=reason)
        if item is not None:
            item["workspace"] = str(base)
            item["path"] = str(base)
            items = self._load()
            for entry in items:
                if entry.get("id") == item["id"]:
                    entry.update(workspace=str(base), path=str(base))
            self._save(items)
        return item

    # -- restore --------------------------------------------------------------
    def _apply_record(self, record):
        target = Path(str(record.get("path") or ""))
        if not str(target):
            raise ValueError("checkpoint record has no path")
        if record.get("skipped"):
            raise ValueError(f"checkpoint skipped oversized file {target}; cannot restore")
        if record.get("link_target"):
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink() or target.is_file():
                target.unlink()
            os.symlink(record["link_target"], target)
            return
        if record.get("existed"):
            payload = self._payload_path(record.get("stored"))
            if payload is None or not payload.is_file():
                raise FileNotFoundError(
                    f"checkpoint payload missing for {target}; live file left untouched")
            if record.get("sha256") and _hash_file(payload) != record["sha256"]:
                raise ValueError(f"checkpoint payload corrupt for {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                target.unlink()
            shutil.copy2(payload, target)
        elif target.is_symlink() or target.is_file():
            target.unlink()

    def _current_state_item(self, item, reason):
        stamp = self._new_id()
        files = [self._record_for(Path(r["path"]), stamp) for r in self._records(item)]
        return {"id": self._new_id(), "path": item.get("path", ""), "files": files,
                "reason": reason, "time": time.time(),
                "existed": any(f["existed"] for f in files), "stored": ""}

    def restore(self, entry_id=None, create_redo=True):
        items = self._load()
        if not items:
            return None
        index = len(items) - 1
        if entry_id is not None:
            matches = [i for i, e in enumerate(items) if str(e.get("id")) == str(entry_id)]
            if not matches:
                return None
            index = matches[-1]
        item = items[index]
        # Validate every payload before touching any live file.
        for record in self._records(item):
            if record.get("existed") and not record.get("link_target"):
                payload = self._payload_path(record.get("stored"))
                if record.get("skipped") or payload is None or not payload.is_file():
                    raise FileNotFoundError(
                        f"checkpoint payload missing for {record.get('path')}; "
                        "live files left untouched")
        if create_redo:
            redo = self._load_file(self.redo_path)
            redo.append(self._current_state_item(item, "redo"))
            self._write_file(self.redo_path, redo[-self.keep:])
        for record in self._records(item):
            self._apply_record(record)
        del items[index]
        self._save(items)
        return item

    def undo_last(self):
        return self.restore()

    def redo_last(self):
        redo = self._load_file(self.redo_path)
        if not redo:
            return None
        item = redo[-1]
        for record in self._records(item):
            if record.get("existed") and not record.get("link_target"):
                payload = self._payload_path(record.get("stored"))
                if payload is None or not payload.is_file():
                    raise FileNotFoundError("redo payload missing; live files untouched")
        current = self._current_state_item(item, "undo-after-redo")
        for record in self._records(item):
            self._apply_record(record)
        redo.pop()
        self._write_file(self.redo_path, redo)
        items = self._load()
        items.append(current)
        self._save(items)
        return item

    def diff(self, entry_id=None, max_lines=200):
        items = self._load()
        if not items:
            return "No checkpoints yet."
        item = items[-1]
        if entry_id is not None:
            found = [e for e in items if str(e.get("id")) == str(entry_id)]
            if not found:
                return f"No checkpoint {entry_id!r}."
            item = found[-1]
        chunks = []
        for record in self._records(item):
            target = Path(str(record.get("path") or ""))
            before = ""
            if record.get("existed") and record.get("stored"):
                payload = self._payload_path(record["stored"])
                if payload and payload.is_file():
                    before = payload.read_text(encoding="utf-8", errors="replace")
            after = target.read_text(encoding="utf-8", errors="replace") \
                if target.is_file() and not target.is_symlink() else ""
            if before == after:
                chunks.append(f"{target}: unchanged")
                continue
            lines = list(difflib.unified_diff(
                before.splitlines(), after.splitlines(),
                fromfile=f"{target} (checkpoint)", tofile=f"{target} (now)",
                lineterm=""))
            chunks.append("\n".join(lines[:max_lines]))
        return "\n".join(chunks)

    def prune(self, retention_days=None, max_total_mb=None):
        days = self.retention_days if retention_days is None else retention_days
        cap_mb = self.max_total_mb if max_total_mb is None else max_total_mb
        items = self._load()
        removed = []
        if days is not None:
            cutoff = time.time() - max(0, float(days)) * 86400
            removed = [e for e in items if float(e.get("time") or 0) < cutoff]
            items = [e for e in items if e not in removed]
        if cap_mb is not None:
            cap = max(0, float(cap_mb)) * 1024 * 1024
            while items and sum(int(r.get("size") or 0) for e in items
                                for r in self._records(e)) > cap:
                removed.append(items.pop(0))
        if removed:
            self._save(items)
            self._delete_payloads(removed)
        return len(removed)

    def list(self):
        return list(reversed(self._load()))

    def describe(self, limit=20):
        items = self.list()
        if not items:
            return "No checkpoints yet. B3 snapshots files before editing them."
        lines = ["Checkpoints (newest first):"]
        for item in items[:max(1, int(limit))]:
            try:
                when = time.strftime("%Y-%m-%d %H:%M",
                                     time.localtime(float(item.get("time") or 0)))
            except (OverflowError, OSError, ValueError):
                when = "unknown time"
            count = len(self._records(item))
            suffix = f" [{count} files]" if count > 1 else ""
            lines.append(f"- {item.get('id', '?')}  {when}  {item.get('path', '?')}"
                         f"{suffix}  ({item.get('reason', 'edit')})")
        lines.append("Use /undo to restore the most recent checkpoint; "
                     "restore snapshots current state for redo.")
        return "\n".join(lines)


def restore_checkpoint(store, entry_id):
    """Restore one named checkpoint; None when the id is unknown."""
    return store.restore(entry_id)
