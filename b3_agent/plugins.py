"""User plugins for B3, disabled by default.

Original B3 implementation by MD BIPLOB HOSSAIN. A plugin lives in
<data dir>/plugins/<name>/ with plugin.json ({"name": ..., "entry": "main.py"})
and a Python entry defining TOOLS = {"tool_name": callable} plus optional
TOOL_SCHEMAS. WARNING: plugins run local code with your permissions. B3 only
loads a plugin after the user explicitly enables it by name.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .platform_detect import data_dir

WARNING = ("Warning: plugins run local Python code with your permissions. "
           "Only enable plugins you trust.")


def parse_enabled(value: str) -> List[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


class PluginManager:
    def __init__(self, root: Optional[Path] = None, enabled: Optional[List[str]] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.plugins_dir = self.root / "plugins"
        self.enabled = list(enabled or [])
        self.tools: Dict[str, Callable[..., Any]] = {}
        self.schemas: List[Dict[str, Any]] = []
        self.errors: Dict[str, str] = {}
        self.loaded: List[str] = []

    def discover(self) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        if not self.plugins_dir.is_dir():
            return found
        for folder in sorted(self.plugins_dir.iterdir()):
            manifest_path = folder / "plugin.json"
            if not folder.is_dir() or not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
            found.append({"name": str(manifest.get("name") or folder.name),
                          "folder": str(folder),
                          "entry": str(manifest.get("entry") or "main.py"),
                          "description": str(manifest.get("description") or ""),
                          "enabled": str(manifest.get("name") or folder.name) in self.enabled})
        return found

    def describe(self) -> str:
        found = self.discover()
        lines = [WARNING]
        if not found:
            lines.append("No plugins found in " + str(self.plugins_dir))
            return "\n".join(lines)
        lines.append("Plugins:")
        for item in found:
            state = "enabled" if item["enabled"] else "disabled"
            lines.append(f"- {item['name']}: {state} {item['description']}".rstrip())
        for name, error in self.errors.items():
            lines.append(f"- {name}: error {error}")
        return "\n".join(lines)

    def load_enabled(self) -> List[Dict[str, Any]]:
        """Load only explicitly enabled plugins; return OpenAI tool schemas."""
        for item in self.discover():
            if not item["enabled"] or item["name"] in self.loaded:
                continue
            entry = Path(item["folder"]) / item["entry"]
            try:
                spec = importlib.util.spec_from_file_location(
                    f"b3_plugin_{item['name']}", entry)
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot load {entry}")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                tools = getattr(module, "TOOLS", {}) or {}
                schemas = getattr(module, "TOOL_SCHEMAS", []) or []
                for tool_name, fn in tools.items():
                    self.tools[f"plugin__{item['name']}__{tool_name}"] = fn
                for schema in schemas:
                    copied = json.loads(json.dumps(schema))
                    fn_schema = copied.get("function") or {}
                    if fn_schema.get("name"):
                        fn_schema["name"] = f"plugin__{item['name']}__{fn_schema['name']}"
                        self.schemas.append(copied)
                if not schemas:
                    for tool_name in tools:
                        self.schemas.append({"type": "function", "function": {
                            "name": f"plugin__{item['name']}__{tool_name}",
                            "description": f"Plugin tool {tool_name} from {item['name']}",
                            "parameters": {"type": "object", "properties": {}}}})
                self.loaded.append(item["name"])
            except Exception as exc:  # a broken plugin must not break B3
                self.errors[item["name"]] = f"{type(exc).__name__}: {exc}"
        return list(self.schemas)

    def call(self, name: str, arguments: Dict[str, Any]) -> str:
        fn = self.tools.get(name)
        if fn is None:
            return f"Error: plugin tool not loaded: {name}"
        result = fn(**(arguments or {}))
        return result if isinstance(result, str) else json.dumps(result, default=str)
