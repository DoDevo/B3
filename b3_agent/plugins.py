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


# --- Hermes-parity plugin manifests, discovery, context and consent (original) ---
import hashlib as _hashlib2
import inspect as _inspect
import sys as _sys2

HOOK_EVENTS = ("pre_tool_call", "post_tool_call", "pre_llm_call", "post_llm_call",
               "on_session_start", "on_session_end", "on_session_finalize",
               "on_session_reset", "subagent_start", "subagent_stop",
               "pre_gateway_dispatch", "pre_approval_request", "post_approval_response",
               "transform_tool_result", "transform_llm_output", "transform_terminal_output")
PLUGIN_KINDS = ("standalone", "backend", "exclusive")
PLUGIN_CAPABILITIES = ("tools", "hooks", "commands", "cli_commands", "skills", "providers")


def _yaml_scalar(value):
    value = value.strip().strip("\"'")
    if value.startswith("[") and value.endswith("]"):
        return [p.strip().strip("\"'") for p in value[1:-1].split(",") if p.strip()]
    if value.lower() in ("true", "yes"):
        return True
    if value.lower() in ("false", "no"):
        return False
    return value


def parse_plugin_yaml(text):
    root, stack = {}, [(-1, None)]
    stack = [(-1, root)]
    for raw in str(text or "").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        stripped = raw.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if stripped.startswith("- "):
            if isinstance(parent, list):
                parent.append(_yaml_scalar(stripped[2:]))
            continue
        if ":" not in stripped or not isinstance(parent, dict):
            continue
        key, _, value = stripped.partition(":")
        key, value = key.strip(), value.strip()
        if value == "":
            child = []
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _yaml_scalar(value)
    def clean(node):
        if isinstance(node, dict):
            return {k: ({} if v == [] else clean(v)) for k, v in node.items()}
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node
    return clean(root)


def _str_list(value):
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if str(v).strip()]
    if value:
        return [p.strip() for p in str(value).split(",") if p.strip()]
    return []


def read_plugin_manifest(folder):
    folder = Path(folder)
    data, manifest_file = {}, ""
    for filename in ("plugin.yaml", "plugin.yml", "plugin.json"):
        candidate = folder / filename
        if candidate.is_file():
            manifest_file = filename
            text = candidate.read_text(encoding="utf-8", errors="replace")
            data = json.loads(text) if filename.endswith(".json") else parse_plugin_yaml(text)
            break
    if not isinstance(data, dict):
        data = {}
    entry = str(data.get("entry") or data.get("main") or "")
    if not entry:
        entry = "__init__.py" if (folder / "__init__.py").is_file() else "plugin.py"
    return {"name": str(data.get("name") or folder.name),
            "version": str(data.get("version") or ""),
            "description": str(data.get("description") or ""),
            "author": str(data.get("author") or ""),
            "kind": str(data.get("kind") or "standalone"),
            "entry": entry, "path": str(folder), "manifest_file": manifest_file,
            "provides_tools": _str_list(data.get("provides_tools")),
            "provides_hooks": _str_list(data.get("provides_hooks")),
            "provides_commands": _str_list(data.get("provides_commands")),
            "requires_env": _str_list(data.get("requires_env")),
            "platforms": _str_list(data.get("platforms")),
            "dependencies": _str_list(data.get("dependencies")),
            "capabilities": _str_list(data.get("capabilities") or data.get("permissions")),
            "config": data.get("config") if isinstance(data.get("config"), dict) else {},
            "raw": data}


def validate_plugin_manifest(manifest):
    problems = []
    if manifest.get("kind") not in PLUGIN_KINDS:
        problems.append("kind must be one of " + ", ".join(PLUGIN_KINDS))
    for hook in manifest.get("provides_hooks") or []:
        if hook not in HOOK_EVENTS:
            problems.append("unknown hook event: " + hook)
    for cap in manifest.get("capabilities") or []:
        if cap not in PLUGIN_CAPABILITIES:
            problems.append("unknown capability: " + cap)
    if not (Path(manifest.get("path", "")) / manifest.get("entry", "")).is_file():
        problems.append("entry file not found: " + str(manifest.get("entry")))
    return problems


def plugin_code_digest(folder):
    base = Path(folder)
    digest = _hashlib2.sha256()
    for item in sorted(base.rglob("*")) if base.is_dir() else [base]:
        if item.is_file() and not item.is_symlink() and item.suffix.lower() in (".py", ".json", ".yaml", ".yml", ".toml"):
            digest.update(str(item.relative_to(base)).encode())
            digest.update(item.read_bytes())
    return digest.hexdigest()


def consent_is_current(folder, consent):
    if not isinstance(consent, dict):
        return False
    return bool(consent.get("digest") == plugin_code_digest(folder)
                and consent.get("capabilities") is not None)


def make_consent_record(folder, capabilities, granted_by="user"):
    manifest = read_plugin_manifest(folder)
    return {"plugin": manifest["name"], "version": manifest["version"],
            "digest": plugin_code_digest(folder),
            "capabilities": sorted(capabilities or manifest["capabilities"]),
            "granted_by": granted_by}


def _truthy(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def discover_plugins(user_root=None, project_root=None, config=None, env=None):
    environ = os.environ if env is None else env
    plugins_cfg = (config or {}).get("plugins") if isinstance(config, dict) else {}
    if not isinstance(plugins_cfg, dict):
        plugins_cfg = {}
    enabled = set(_str_list(plugins_cfg.get("enabled")))
    disabled = set(_str_list(plugins_cfg.get("disabled")))
    roots = []
    if user_root:
        roots.append((Path(user_root), "user"))
    if project_root and (_truthy(environ.get("B3_ENABLE_PROJECT_PLUGINS"))
                         or _truthy(environ.get("HERMES_ENABLE_PROJECT_PLUGINS"))):
        roots.append((Path(project_root), "project"))
    found = {}
    for base, source in roots:
        if not base.is_dir():
            continue
        candidates = [p for p in sorted(base.iterdir()) if p.is_dir()]
        nested = []
        for candidate in candidates:
            if any((candidate / f).is_file() for f in ("plugin.yaml", "plugin.yml", "plugin.json", "__init__.py")):
                nested.append((candidate, ""))
            else:
                nested += [(p, candidate.name) for p in sorted(candidate.iterdir()) if p.is_dir()]
        for folder, category in nested:
            manifest = read_plugin_manifest(folder)
            if manifest["name"] in found:
                continue
            manifest["source"] = source
            manifest["category"] = category
            manifest["enabled"] = manifest["name"] in enabled and manifest["name"] not in disabled
            manifest["disabled"] = manifest["name"] in disabled
            manifest["problems"] = validate_plugin_manifest(manifest)
            found[manifest["name"]] = manifest
    return [found[k] for k in sorted(found)]


def discover_entrypoint_plugins(groups=("b3_agent.plugins", "hermes_agent.plugins")):
    rows = []
    try:
        from importlib import metadata as _metadata
        all_eps = _metadata.entry_points()
        for group in groups:
            eps = all_eps.select(group=group) if hasattr(all_eps, "select") else all_eps.get(group, [])
            for ep in eps:
                rows.append({"name": ep.name, "group": group, "value": ep.value,
                             "source": "entrypoint", "kind": "standalone"})
    except Exception:
        pass
    return rows


def select_exclusive_plugins(records, chosen=None):
    """At most one enabled plugin per exclusive category."""
    chosen = chosen or {}
    selected, seen = [], set()
    for record in records:
        if record.get("kind") == "exclusive" and record.get("enabled"):
            category = record.get("category") or record.get("name")
            wanted = chosen.get(category)
            if category in seen or (wanted and wanted != record.get("name")):
                continue
            seen.add(category)
        selected.append(record)
    return selected


def plugin_config(manifest, config=None):
    merged = {}
    schema = manifest.get("config") or {}
    for key, spec in schema.items():
        if isinstance(spec, dict) and "default" in spec:
            merged[key] = spec["default"]
        elif not isinstance(spec, dict):
            merged[key] = spec
    plugins_cfg = (config or {}).get("plugins") if isinstance(config, dict) else {}
    per_plugin = {}
    if isinstance(plugins_cfg, dict):
        per_plugin = (plugins_cfg.get("config") or {}).get(manifest.get("name")) or {}
    if isinstance(per_plugin, dict):
        merged.update(per_plugin)
    return merged


class PluginContext:
    """Registration surface handed to a plugin's register(ctx)."""

    def __init__(self, manifest, grants=None, config=None):
        self.manifest = manifest
        self.name = manifest.get("name", "plugin")
        self.grants = set(grants) if grants is not None else None
        self.config = plugin_config(manifest, config)
        self.tools, self.schemas, self.hooks = {}, [], {}
        self.commands, self.cli_commands, self.skills, self.providers = {}, {}, {}, {}

    def _check(self, capability, declared, item):
        if self.grants is not None and capability not in self.grants:
            raise PermissionError("plugin " + self.name + " was not granted capability: " + capability)
        if declared and item not in declared:
            raise PermissionError("plugin " + self.name + " did not declare " + item + " in its manifest")

    def register_tool(self, name, fn, schema=None, description="", toolset=""):
        self._check("tools", self.manifest.get("provides_tools"), name)
        if not callable(fn):
            raise TypeError("tool handler is not callable: " + name)
        qualified = "plugin_" + _slug(self.name) + "_" + _slug(name)
        if qualified in self.tools:
            raise ValueError("duplicate plugin tool: " + qualified)
        self.tools[qualified] = fn
        params = {"type": "object", "properties": {}}
        if isinstance(schema, dict):
            params = schema.get("parameters") or schema.get("input_schema") or params
        self.schemas.append({"type": "function", "function": {
            "name": qualified, "description": description or ("Plugin tool " + name),
            "parameters": params}, "toolset": toolset or ("plugin:" + self.name)})
        return qualified

    def register_hook(self, event, fn):
        self._check("hooks", self.manifest.get("provides_hooks"), event)
        if event not in HOOK_EVENTS:
            raise ValueError("unknown hook event: " + event)
        self.hooks.setdefault(event, []).append(fn)
        return fn

    def register_command(self, name, fn, description=""):
        self._check("commands", self.manifest.get("provides_commands"), name)
        self.commands[name] = {"handler": fn, "description": description}
        return fn

    def register_cli_command(self, name, fn, description=""):
        self._check("cli_commands", [], name)
        self.cli_commands[name] = {"handler": fn, "description": description}
        return fn

    def register_skill(self, name, path):
        self._check("skills", [], name)
        self.skills[name] = str(path)
        return path

    def register_provider(self, kind, name, provider):
        self._check("providers", [], name)
        self.providers.setdefault(kind, {})[name] = provider
        return provider


def load_plugin_with_context(folder, grants=None, config=None, env=None):
    manifest = read_plugin_manifest(folder)
    environ = os.environ if env is None else env
    missing = [k for k in manifest["requires_env"] if not environ.get(k)]
    if missing:
        return {"manifest": manifest, "ok": False,
                "error": "missing required environment: " + ", ".join(missing)}
    problems = validate_plugin_manifest(manifest)
    if problems:
        return {"manifest": manifest, "ok": False, "error": "; ".join(problems)}
    entry_path = Path(folder) / manifest["entry"]
    module_name = "b3_plugin_" + _slug(manifest["name"]) + "_" + plugin_code_digest(folder)[:8]
    spec = importlib.util.spec_from_file_location(module_name, entry_path)
    if spec is None or spec.loader is None:
        return {"manifest": manifest, "ok": False, "error": "cannot load entry: " + manifest["entry"]}
    module = importlib.util.module_from_spec(spec)
    _sys2.modules[module_name] = module
    ctx = PluginContext(manifest, grants=grants, config=config)
    try:
        spec.loader.exec_module(module)
        register = getattr(module, "register", None)
        if callable(register):
            if len(_inspect.signature(register).parameters) >= 1:
                register(ctx)
            else:
                register()
        for tool_name, fn in (getattr(module, "TOOLS", {}) or {}).items():
            if callable(fn):
                ctx.register_tool(str(tool_name), fn)
        for event, fn in (getattr(module, "HOOKS", {}) or {}).items():
            handlers = fn if isinstance(fn, (list, tuple)) else [fn]
            for handler in handlers:
                ctx.register_hook(str(event), handler)
        for cmd_name, fn in (getattr(module, "COMMANDS", {}) or {}).items():
            ctx.register_command(str(cmd_name), fn)
    except Exception as exc:
        return {"manifest": manifest, "ok": False, "error": str(exc), "context": ctx}
    return {"manifest": manifest, "ok": True, "context": ctx, "tools": ctx.tools,
            "schemas": ctx.schemas, "hooks": ctx.hooks, "commands": ctx.commands,
            "cli_commands": ctx.cli_commands, "skills": ctx.skills, "providers": ctx.providers}

import os  # used by discovery/loading helpers above
