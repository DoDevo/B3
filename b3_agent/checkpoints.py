"""File checkpoints, undo, approval policies and toolsets for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. Before B3 edits a file it
stores a snapshot under the user data directory; /undo restores the most
recent snapshot and /checkpoints lists them. Snapshots survive upgrades
because they live outside the install folder.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .platform_detect import data_dir

APPROVAL_POLICIES = ("ask", "ask-write-run", "trusted")
POLICY_DESCRIPTIONS = {
    "ask": "ask before every tool that changes anything",
    "ask-write-run": "ask before file writes and shell commands (default)",
    "trusted": "trusted local mode: run tools without asking",
}
WRITE_TOOLS = {"write_file", "create_file", "edit_file", "delete_file", "move_file", "copy_file"}
RUN_TOOLS = {"run_command", "shell", "run_shell"}
TOOLSETS: Dict[str, List[str]] = {
    "files": ["read_file", "write_file", "create_file", "edit_file", "list_files",
              "delete_file", "move_file", "copy_file", "search_files"],
    "shell": ["run_command", "shell", "run_shell"],
    "web": ["web_search", "fetch_url", "http_get"],
    "memory": ["remember", "recall"],
    "mcp": [],
    "plugins": [],
}


def normalise_policy(value: str) -> str:
    value = (value or "").strip().lower().replace("_", "-").replace(" ", "-")
    aliases = {"always": "ask", "ask-always": "ask", "write-run": "ask-write-run",
               "default": "ask-write-run", "local": "trusted", "trusted-local": "trusted"}
    value = aliases.get(value, value)
    return value if value in APPROVAL_POLICIES else "ask-write-run"


def needs_approval(tool_name: str, policy: str) -> bool:
    if (tool_name or "").strip().lower() in APPROVAL_POLICIES:
        policy_name = normalise_policy(tool_name)
        if policy_name == "trusted":
            return False
        if policy_name == "ask":
            return True
        return (policy or "").strip().lower() in {"write", "run"}
    policy = normalise_policy(policy)
    if policy == "trusted":
        return False
    if tool_name in WRITE_TOOLS or tool_name in RUN_TOOLS:
        return True
    if tool_name.startswith("mcp__") or tool_name.startswith("plugin__"):
        lowered = tool_name.lower()
        if any(word in lowered for word in ("write", "delete", "run", "exec", "send", "create", "update")):
            return True
        return policy == "ask"
    return policy == "ask" and tool_name not in {"read_file", "list_files", "search_files", "recall"}


def parse_toolsets(value: str) -> Dict[str, bool]:
    """Parse 'files=on,shell=off,web=on' style toolset toggles."""
    result = {name: True for name in TOOLSETS}
    for part in (value or "").split(","):
        if "=" not in part:
            continue
        name, state = part.split("=", 1)
        name = name.strip().lower()
        if name in result:
            result[name] = state.strip().lower() in {"1", "on", "true", "yes", "enabled"}
    return result


def format_toolsets(state: Dict[str, bool]) -> str:
    return ",".join(f"{name}={'on' if state.get(name, True) else 'off'}" for name in TOOLSETS)


def tool_enabled(tool_name: str, state: Dict[str, bool]) -> bool:
    if tool_name.startswith("mcp__"):
        return state.get("mcp", True)
    if tool_name.startswith("plugin__"):
        return state.get("plugins", True)
    for name, tools in TOOLSETS.items():
        if tool_name in tools:
            return state.get(name, True)
    return True


class CheckpointStore:
    def __init__(self, root: Optional[Path] = None, keep: int = 50) -> None:
        self.root = Path(root) if root else data_dir() / "checkpoints"
        self.keep = max(1, keep)
        self.index_path = self.root / "index.json"

    def _load(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, items: List[Dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path.write_text(json.dumps(items[-self.keep:], indent=2), encoding="utf-8")

    def snapshot(self, path: Path, reason: str = "edit") -> Optional[Dict[str, Any]]:
        path = Path(path)
        self.root.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        digest = hashlib.sha1(str(path.resolve()).encode("utf-8", "replace")).hexdigest()[:8]
        existed = path.is_file()
        stored = ""
        if existed:
            stored = f"{stamp}-{digest}-{path.name}"
            shutil.copy2(path, self.root / stored)
        item = {"id": f"{stamp}-{digest}", "path": str(path), "stored": stored,
                "existed": existed, "reason": reason, "time": time.time()}
        items = self._load()
        items.append(item)
        self._save(items)
        return item

    def list(self) -> List[Dict[str, Any]]:
        return list(reversed(self._load()))

    def undo_last(self) -> Optional[Dict[str, Any]]:
        items = self._load()
        if not items:
            return None
        item = items.pop()
        target = Path(item["path"])
        if item.get("existed") and item.get("stored"):
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.root / item["stored"], target)
        elif target.is_file():
            target.unlink()
        self._save(items)
        return item

    def describe(self) -> str:
        items = self.list()
        if not items:
            return "No checkpoints yet. B3 snapshots files before editing them."
        lines = ["Checkpoints (newest first):"]
        for item in items[:20]:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(item.get("time", 0)))
            lines.append(f"- {item['id']}  {when}  {item['path']}  ({item.get('reason', 'edit')})")
        lines.append("Use /undo to restore the most recent checkpoint.")
        return "\n".join(lines)

def restore_checkpoint(store, entry_id):
    """Restore one named checkpoint, for /checkpoints <id>.

    Returns the restored entry, or None when the id is unknown so the
    caller can show the list instead of guessing. The entry is removed
    after a successful restore, matching undo_last() semantics.
    """
    items = store._load()
    for index, entry in enumerate(items):
        if str(entry.get("id")) != str(entry_id):
            continue
        target = Path(entry.get("path", ""))
        if entry.get("existed") and entry.get("stored"):
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(store.root / entry["stored"], target)
        elif target.is_file():
            target.unlink()
        del items[index]
        store._save(items)
        return entry
    return None
