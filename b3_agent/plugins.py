"""User plugins for B3, disabled by default.

Original B3 implementation by MD BIPLOB HOSSAIN. A plugin is a folder in
``<data dir>/plugins/<folder>/`` containing ``plugin.json``::

    {"name": "notes", "version": "1.0", "description": "...",
     "entry": "main.py"}

The entry module either defines ``TOOLS = {"tool_name": callable}`` (plus
optional ``TOOL_SCHEMAS``), or a ``register(registry)`` function that fills
the dict it is given with callables. Tools reach the agent as
``plugin_<plugin>_<tool>``.

WARNING: plugins run local Python code with your permissions. Discovery
only reads manifests; entry code is imported solely for plugins the user
has explicitly enabled by name. Stdlib only.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .platform_detect import data_dir

WARNING = ("Warning: plugins run local Python code with your permissions. "
           "Only enable plugins you trust.")
LOCAL_CODE_WARNING = WARNING


def parse_enabled(value: str) -> List[str]:
    """Parse a comma-separated enabled-plugins setting."""
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _slug(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", str(name)).strip("_")
    return slug or "plugin"


def parse_manifest(folder: Path) -> Dict[str, Any]:
    """Read one ``plugin.json``; invalid manifests yield an error record."""
    folder = Path(folder)
    record: Dict[str, Any] = {
        "name": folder.name, "folder": str(folder), "entry": "main.py",
        "description": "", "version": "", "author": "", "valid": True,
        "error": "",
    }
    try:
        manifest = json.loads(
            (folder / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        record.update(valid=False, error=f"unreadable plugin.json: {exc}")
        return record
    if not isinstance(manifest, dict):
        record.update(valid=False, error="plugin.json must be a JSON object")
        return record
    for key in ("name", "entry", "description", "version", "author"):
        if manifest.get(key):
            record[key] = str(manifest[key])
    return record


class PluginManager:
    """Discovers plugins and loads only explicitly enabled ones."""

    def __init__(self, root: Optional[Path] = None,
                 enabled: Optional[List[str]] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.plugins_dir = self.root / "plugins"
        self.enabled = list(enabled or [])
        self.tools: Dict[str, Callable[..., Any]] = {}
        self.schemas: List[Dict[str, Any]] = []
        self.errors: Dict[str, str] = {}
        self.loaded: List[str] = []; self.hooks: Dict[str, List[Callable[..., Any]]] = {}

    def discover(self) -> List[Dict[str, Any]]:
        """Manifest records for every plugin folder (no code imported)."""
        found: List[Dict[str, Any]] = []
        if not self.plugins_dir.is_dir():
            return found
        for folder in sorted(self.plugins_dir.iterdir()):
            if not folder.is_dir() or not (folder / "plugin.json").is_file():
                continue
            record = parse_manifest(folder)
            record["enabled"] = record["name"] in self.enabled
            found.append(record)
        return found

    def enable(self, name: str) -> str:
        """Explicitly enable a discovered plugin; returns the warning."""
        known = {item["name"] for item in self.discover()}
        if name not in known:
            raise ValueError(f"unknown plugin: {name}")
        if name not in self.enabled:
            self.enabled.append(name)
        return WARNING

    def disable(self, name: str) -> None:
        if name in self.enabled:
            self.enabled.remove(name)

    def describe(self) -> str:
        found = self.discover()
        lines = [WARNING]
        if not found:
            lines.append("No plugins found in " + str(self.plugins_dir))
            return "\n".join(lines)
        lines.append("Plugins:")
        for item in found:
            state = "enabled" if item["enabled"] else "disabled"
            if not item["valid"]:
                state = "invalid: " + item["error"]
            version = f" {item['version']}" if item["version"] else ""
            desc = f" - {item['description']}" if item["description"] else ""
            lines.append(f"  {item['name']}{version} [{state}]{desc}")
        return "\n".join(lines)

    def load(self) -> None:
        """Import enabled plugins only; failures land in ``self.errors``."""
        self.tools, self.schemas, self.errors, self.loaded = {}, [], {}, []; self.hooks = {}
        for item in self.discover():
            if not item["enabled"]:
                continue
            name = item["name"]
            if not item["valid"]:
                self.errors[name] = item["error"]
                continue
            try:
                self._load_one(item)
                self.loaded.append(name)
            except Exception as exc:
                self.errors[name] = str(exc)

    def _load_one(self, item: Dict[str, Any]) -> None:
        folder = Path(item["folder"]).resolve()
        entry = (folder / item["entry"]).resolve()
        if folder not in entry.parents:
            raise ValueError("plugin entry must stay inside the plugin folder")
        if not entry.is_file():
            raise ValueError(f"entry file not found: {item['entry']}")
        module_name = f"b3_plugin_{_slug(item['name'])}"
        spec = importlib.util.spec_from_file_location(module_name, entry)
        if spec is None or spec.loader is None:
            raise ValueError(f"cannot load entry file: {item['entry']}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        registry: Dict[str, Callable[..., Any]] = {}
        register = getattr(module, "register", None)
        if callable(register):
            register(registry)
        tools = dict(getattr(module, "TOOLS", {}) or {})
        tools.update(registry)
        if not tools and not getattr(module, 'HOOKS', None):
            raise ValueError("plugin defines no TOOLS and no register()")
        [self.hooks.setdefault(_slug(str(k)), []).append(v) for k, v in (getattr(module, 'HOOKS', {}) or {}).items() if callable(v)]; prefix = f"plugin_{_slug(item['name'])}_"
        for tool_name, func in tools.items():
            if callable(func):
                self.tools[prefix + _slug(str(tool_name))] = func
        for schema in getattr(module, "TOOL_SCHEMAS", []) or []:
            if isinstance(schema, dict):
                self.schemas.append(schema)

    def openai_tools(self) -> List[Dict[str, Any]]:
        """Tool schemas for the agent, synthesizing any that are missing."""
        if not self.loaded and self.enabled:
            self.load()
        declared = set()
        for schema in self.schemas:
            func = schema.get("function")
            if isinstance(func, dict) and func.get("name"):
                declared.add(str(func["name"]))
        tools = list(self.schemas)
        for name in sorted(self.tools):
            if name not in declared:
                tools.append({
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": f"Plugin tool {name}",
                        "parameters": {"type": "object", "properties": {}},
                    },
                })
        return tools

    def call(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> str:
        func = self.tools.get(name)
        if func is None:
            return f"Error: unknown plugin tool: {name}"
        try:
            result = func(**dict(arguments or {}))
        except TypeError:
            try:
                result = func(dict(arguments or {}))
            except Exception as exc:
                return f"Error: plugin tool {name} failed: {exc}"
        except Exception as exc:
            return f"Error: plugin tool {name} failed: {exc}"
        return result if isinstance(result, str) else json.dumps(result, default=str)


    def run_hooks(self, event: str, **kwargs: Any) -> List[Any]:
        """Call enabled plugins' HOOKS[event] handlers; errors are skipped."""
        if not self.loaded and self.enabled:
            self.load()
        results = []
        for hook in self.hooks.get(_slug(event), []):
            try:
                results.append(hook(**kwargs))
            except TypeError:
                try:
                    results.append(hook(dict(kwargs)))
                except Exception:
                    pass
            except Exception:
                pass
        return results
