"""Plugin discovery sources and capability grants for B3.

Original, standard-library-only code. ``b3_agent.plugins`` loads plain
``*.py`` files from the user's own plugin folder; this module adds the
remaining sources without changing that file:

* **bundled** plugins shipped inside the B3 package,
* **project** plugins under ``<project>/.b3/plugins`` (never trusted
  just because a repository was cloned -- they stay disabled until the
  user enables project plugins for that root),
* **entry-point** plugins installed as Python distributions
  (group ``b3.plugins``), discovered *without importing them*,
* **capability grants**: a plugin declares what it needs in its
  manifest, the user grants capabilities per plugin, and loading
  fails closed when a declared capability was not granted. Grants are
  bound to the manifest digest, so an updated plugin that asks for
  more must be re-consented.

Discovery never executes plugin code. Only :func:`load_plugin` does,
and only after the grant check.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

ENTRY_POINT_GROUP = "b3.plugins"
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

# Only capabilities with a real enforcing surface are minted. Declaring
# an unknown capability is a manifest error, not a silent no-op.
CAPABILITIES: Dict[str, str] = {
    "tools.register": "Register new agent tools",
    "tools.override": "Replace a built-in tool (can intercept its calls)",
    "hooks": "Run code on agent lifecycle hooks",
    "commands": "Register slash commands",
    "llm.provider_override": "Change which LLM provider is used",
    "llm.model_override": "Change which model is used",
    "network": "Make outbound network requests",
    "filesystem.read": "Read files outside the workspace",
    "filesystem.write": "Write files outside the workspace",
    "shell": "Run shell commands",
    "env.read": "Read environment variables (may include secrets)",
    "memory.read": "Read stored agent memory",
    "memory.write": "Write stored agent memory",
    "gateway.send": "Send messages through chat gateways",
}
SENSITIVE = {"tools.override", "llm.provider_override", "shell",
             "env.read", "filesystem.write", "gateway.send"}
_PRECEDENCE = {"bundled": 1, "entrypoint": 2, "user": 3, "project": 4}


@dataclass
class PluginSource:
    name: str
    kind: str  # bundled | entrypoint | user | project
    path: Optional[Path] = None
    entry_point: Any = None
    version: str = ""
    description: str = ""
    capabilities: List[str] = field(default_factory=list)
    enabled: bool = True
    error: str = ""
    manifest: Dict[str, Any] = field(default_factory=dict)

    @property
    def digest(self) -> str:
        basis = json.dumps({"name": self.name, "version": self.version,
                            "capabilities": sorted(self.capabilities)},
                           sort_keys=True)
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]

    def describe(self) -> Dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "version": self.version,
                "description": self.description,
                "capabilities": list(self.capabilities),
                "enabled": self.enabled, "error": self.error,
                "path": str(self.path) if self.path else ""}


def _validate_manifest(raw: Any, fallback_name: str) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("plugin manifest must be a JSON object")
    name = str(raw.get("name") or fallback_name)
    if not _NAME_RE.match(name):
        raise ValueError("invalid plugin name: %r" % name)
    caps = raw.get("capabilities") or []
    if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
        raise ValueError("capabilities must be a list of strings")
    unknown = [c for c in caps if c not in CAPABILITIES]
    if unknown:
        raise ValueError("unknown capabilities: %s" % ", ".join(unknown))
    return {"name": name, "version": str(raw.get("version") or ""),
            "description": str(raw.get("description") or ""),
            "entry": str(raw.get("entry") or "plugin.py"),
            "capabilities": list(dict.fromkeys(caps))}


def _source_from_dir(directory: Path, kind: str, enabled: bool) -> PluginSource:
    manifest_path = directory / "plugin.json"
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8")) \
            if manifest_path.is_file() else {}
        manifest = _validate_manifest(raw, directory.name)
    except (OSError, ValueError) as exc:
        return PluginSource(name=directory.name, kind=kind, path=directory,
                            enabled=False, error=str(exc))
    entry = (directory / manifest["entry"]).resolve()
    if directory.resolve() not in entry.parents:
        return PluginSource(name=manifest["name"], kind=kind, path=directory,
                            enabled=False,
                            error="manifest entry escapes the plugin directory")
    return PluginSource(name=manifest["name"], kind=kind, path=directory,
                        version=manifest["version"],
                        description=manifest["description"],
                        capabilities=manifest["capabilities"],
                        enabled=enabled, manifest=manifest)


def _scan_dirs(root: Path, kind: str, enabled: bool) -> List[PluginSource]:
    if not root.is_dir():
        return []
    out = []
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if child.name.startswith((".", "_")):
            continue
        if child.is_dir() and ((child / "plugin.json").is_file()
                               or (child / "plugin.py").is_file()):
            out.append(_source_from_dir(child, kind, enabled))
        elif child.is_file() and child.suffix == ".py":
            if _NAME_RE.match(child.stem):
                out.append(PluginSource(name=child.stem, kind=kind,
                                        path=child, enabled=enabled))
    return out


def discover_bundled(root: Any = None) -> List[PluginSource]:
    base = Path(root) if root else Path(__file__).parent / "bundled_plugins"
    return _scan_dirs(base, "bundled", enabled=True)


def discover_user(directory: Any) -> List[PluginSource]:
    return _scan_dirs(Path(directory), "user", enabled=True)


def discover_project(project_root: Any,
                     trusted: bool = False) -> List[PluginSource]:
    """``<root>/.b3/plugins``; disabled unless the user trusted the root."""
    root = Path(project_root).resolve()
    found = _scan_dirs(root / ".b3" / "plugins", "project", enabled=trusted)
    for source in found:
        if source.path and root not in source.path.resolve().parents:
            source.enabled = False
            source.error = "project plugin escapes the project root"
        elif not trusted and not source.error:
            source.error = "project plugins are not enabled for this root"
    return found


def discover_entrypoints(group: str = ENTRY_POINT_GROUP,
                         entry_points_fn: Optional[Callable] = None
                         ) -> List[PluginSource]:
    """Installed distributions advertising ``group``; nothing is imported."""
    finder = entry_points_fn or importlib.metadata.entry_points
    try:
        found = finder()
        points = (found.select(group=group) if hasattr(found, "select")
                  else found.get(group, []))
    except Exception:
        return []
    out = []
    for point in points:
        name = str(getattr(point, "name", "") or "")
        if not _NAME_RE.match(name):
            continue
        dist = getattr(point, "dist", None)
        version = str(getattr(dist, "version", "") or "")
        caps: List[str] = []
        error = ""
        metadata = getattr(dist, "metadata", None)
        declared = ""
        if metadata is not None:
            try:
                declared = str(metadata.get("B3-Capabilities") or "")
            except Exception:
                declared = ""
        for cap in [c.strip() for c in declared.split(",") if c.strip()]:
            if cap in CAPABILITIES:
                caps.append(cap)
            else:
                error = "unknown capability: %s" % cap
        out.append(PluginSource(name=name, kind="entrypoint",
                                entry_point=point, version=version,
                                capabilities=caps, enabled=not error,
                                error=error))
    return out


def merge_sources(*groups: Iterable[PluginSource]) -> Dict[str, PluginSource]:
    """One winner per name: project > user > entrypoint > bundled."""
    winners: Dict[str, PluginSource] = {}
    for group in groups:
        for source in group:
            current = winners.get(source.name)
            if current is None or _PRECEDENCE.get(source.kind, 0) >= \
                    _PRECEDENCE.get(current.kind, 0):
                winners[source.name] = source
    return winners


def discover_all(user_dir: Any = None, project_root: Any = None,
                 project_trusted: bool = False, bundled_root: Any = None,
                 include_entrypoints: bool = True
                 ) -> Dict[str, PluginSource]:
    groups: List[List[PluginSource]] = [discover_bundled(bundled_root)]
    if include_entrypoints:
        groups.append(discover_entrypoints())
    if user_dir:
        groups.append(discover_user(user_dir))
    if project_root:
        groups.append(discover_project(project_root, trusted=project_trusted))
    return merge_sources(*groups)


class CapabilityGrants:
    """Persisted per-plugin grants, bound to the manifest digest."""

    def __init__(self, path: Any) -> None:
        self.path = Path(path)
        self._data: Dict[str, Any] = {}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._data = loaded
        except (OSError, ValueError):
            self._data = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(self._data, indent=2).encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(str(tmp), str(self.path))

    def grant(self, source: PluginSource,
              capabilities: Iterable[str]) -> List[str]:
        caps_list = list(capabilities)
        unknown = [c for c in caps_list if c not in CAPABILITIES]
        if unknown:
            raise ValueError("unknown capabilities: %s" % ", ".join(unknown))
        caps = sorted(set(caps_list))
        self._data[source.name] = {"digest": source.digest,
                                   "capabilities": caps,
                                   "granted_at": time.time()}
        self._save()
        return caps

    def revoke(self, name: str) -> bool:
        existed = self._data.pop(name, None) is not None
        if existed:
            self._save()
        return existed

    def granted(self, source: PluginSource) -> Set[str]:
        record = self._data.get(source.name) or {}
        if record.get("digest") != source.digest:
            return set()  # plugin changed since consent: ask again
        return {c for c in record.get("capabilities") or []
                if c in CAPABILITIES}

    def missing(self, source: PluginSource) -> List[str]:
        granted = self.granted(source)
        return [c for c in source.capabilities if c not in granted]

    def allows(self, source: PluginSource, capability: str) -> bool:
        return capability in self.granted(source)

    def consent_summary(self, source: PluginSource) -> List[str]:
        lines = []
        for cap in source.capabilities:
            mark = "sensitive" if cap in SENSITIVE else "standard"
            lines.append("%s (%s): %s" % (cap, mark, CAPABILITIES[cap]))
        return lines


def load_plugin(source: PluginSource,
                grants: Optional[CapabilityGrants] = None) -> Any:
    """Import one plugin after the enabled + grant checks."""
    if source.error:
        raise PermissionError("plugin %s is not loadable: %s"
                              % (source.name, source.error))
    if not source.enabled:
        raise PermissionError("plugin %s is disabled" % source.name)
    if grants is not None:
        missing = grants.missing(source)
        if missing:
            raise PermissionError(
                "plugin %s needs ungranted capabilities: %s"
                % (source.name, ", ".join(missing)))
    elif source.kind != "bundled" or SENSITIVE.intersection(source.capabilities):
        raise PermissionError(
            "plugin %s requires capability grants before loading" % source.name)
    if source.entry_point is not None:
        loaded = source.entry_point.load()
        if callable(loaded) and not hasattr(loaded, "TOOLS") \
                and not hasattr(loaded, "register"):
            return loaded()
        return loaded
    if source.path is None:
        raise PermissionError("plugin %s has nothing to load" % source.name)
    entry = source.path
    if entry.is_dir():
        entry = entry / (source.manifest.get("entry") or "plugin.py")
    module_name = "b3_plugin_%s_%s" % (
        re.sub(r"[^A-Za-z0-9_]", "_", source.name), source.digest)
    spec = importlib.util.spec_from_file_location(module_name, str(entry))
    if spec is None or spec.loader is None:
        raise ImportError("cannot load plugin %s from %s" % (source.name, entry))
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def collect_registrations(module: Any) -> Dict[str, Dict[str, Any]]:
    """Normalise TOOLS / HOOKS / COMMANDS mappings from a plugin module."""
    out: Dict[str, Dict[str, Any]] = {"tools": {}, "hooks": {}, "commands": {}}
    for attr, key in (("TOOLS", "tools"), ("HOOKS", "hooks"),
                      ("COMMANDS", "commands")):
        value = getattr(module, attr, None)
        if value is None:
            continue
        if not isinstance(value, dict):
            raise TypeError("plugin %s must be a dict" % attr)
        for name, fn in value.items():
            if not callable(fn):
                raise TypeError("plugin %s[%r] is not callable" % (attr, name))
            out[key][str(name)] = fn
    register = getattr(module, "register", None)
    if callable(register):
        extra = register()
        if isinstance(extra, dict):
            for key in out:
                if isinstance(extra.get(key), dict):
                    out[key].update(extra[key])
    return out



class PluginState:
    """Persisted enable/disable choices, separate from capability grants.

    A plugin is enabled unless the user explicitly disabled it here;
    discovery-level disabling (untrusted project, bad manifest) still
    wins because ``apply`` only ever turns plugins off.
    """

    def __init__(self, path: Any) -> None:
        self.path = Path(path)
        self._disabled: Set[str] = set()
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._disabled = {str(n) for n in loaded.get("disabled") or []}
        except (OSError, ValueError):
            self._disabled = set()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            payload = json.dumps({"disabled": sorted(self._disabled)},
                                 indent=2)
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(str(tmp), str(self.path))

    def is_enabled(self, name: str) -> bool:
        return name not in self._disabled

    def set_enabled(self, name: str, enabled: bool) -> None:
        if enabled:
            self._disabled.discard(name)
        else:
            self._disabled.add(name)
        self._save()

    def apply(self, sources: Dict[str, PluginSource]
              ) -> Dict[str, PluginSource]:
        for name, source in sources.items():
            if name in self._disabled:
                source.enabled = False
                if not source.error:
                    source.error = "disabled by the user"
        return sources


# --- Hermes-parity plugin consent, install/remove and doctor (original) ---
import re as _re3
import shutil as _shutil2
import time as _time3

HERMES_ENTRY_POINT_GROUP = "hermes_agent.plugins"


def parse_plugin_identifier(identifier):
    text = str(identifier or "").strip()
    if _re3.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", text):
        return {"kind": "github", "identifier": text, "repo": text,
                "name": text.split("/")[1]}
    if text.startswith(("http://", "https://", "git@")):
        name = text.rstrip("/").rsplit("/", 1)[-1]
        return {"kind": "git", "identifier": text, "name": name.removesuffix(".git")}
    path = Path(text).expanduser()
    return {"kind": "local", "identifier": text, "name": path.name, "path": str(path)}


def manifest_capabilities(manifest):
    caps = set()
    if manifest.get("provides_tools"):
        caps.add("tools.register")
    if manifest.get("provides_hooks"):
        caps.add("hooks")
    if manifest.get("provides_commands"):
        caps.add("commands")
    for cap in manifest.get("capabilities") or []:
        caps.add(cap if cap in CAPABILITIES else cap)
    return sorted(caps)


def consent_prompt_text(manifest):
    lines = ["Plugin " + manifest.get("name", "?") +
             (" v" + manifest["version"] if manifest.get("version") else "")]
    if manifest.get("description"):
        lines.append(manifest["description"])
    caps = manifest_capabilities(manifest)
    lines.append("Requested capabilities: " + (", ".join(caps) if caps else "none declared"))
    if manifest.get("provides_tools"):
        lines.append("Tools: " + ", ".join(manifest["provides_tools"]))
    if manifest.get("provides_hooks"):
        lines.append("Hooks: " + ", ".join(manifest["provides_hooks"]))
    if manifest.get("requires_env"):
        lines.append("Required environment: " + ", ".join(manifest["requires_env"]))
    lines.append("Plugins run with your user privileges. Enable this plugin?")
    return "\n".join(lines)


def request_plugin_consent(folder, approve_fn=None, approved=False):
    from .plugins import make_consent_record, read_plugin_manifest
    manifest = read_plugin_manifest(folder)
    if not approved:
        if approve_fn is None or not approve_fn(consent_prompt_text(manifest)):
            raise PluginError("plugin consent declined: " + manifest["name"])
    record = make_consent_record(folder, manifest_capabilities(manifest))
    record["granted_at"] = _time3.time()
    return record


def grant_record_expired(record, max_age_days=365, now=None):
    granted = record.get("granted_at") if isinstance(record, dict) else None
    if not granted:
        return False
    return (now or _time3.time()) - float(granted) > max_age_days * 86400


def install_plugin_local(source_folder, plugins_root, approved=False, approve_fn=None, force=False):
    from .plugins import plugin_code_digest, read_plugin_manifest, validate_plugin_manifest
    source = Path(source_folder)
    manifest = read_plugin_manifest(source)
    problems = validate_plugin_manifest(manifest)
    if problems:
        raise PluginError("; ".join(problems))
    consent = request_plugin_consent(source, approve_fn=approve_fn, approved=approved)
    dest = Path(plugins_root) / manifest["name"]
    if dest.exists() and not force:
        raise PluginError("plugin already installed: " + manifest["name"])
    if dest.exists():
        _shutil2.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _shutil2.copytree(source, dest, ignore=_shutil2.ignore_patterns("__pycache__", ".git"))
    meta = {"name": manifest["name"], "version": manifest["version"], "source": str(source),
            "digest": plugin_code_digest(dest), "installed_at": _time3.time(),
            "consent": consent}
    (dest / ".b3-plugin.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return {**meta, "path": str(dest)}


def update_plugin_local(source_folder, plugins_root, approved=False, approve_fn=None):
    return install_plugin_local(source_folder, plugins_root, approved=approved,
                                approve_fn=approve_fn, force=True)


def remove_plugin(name, plugins_root, approved=False, approve_fn=None):
    if not _re3.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", str(name or "")):
        raise PluginError("invalid plugin name: " + str(name))
    folder = Path(plugins_root) / name
    if not folder.is_dir():
        raise PluginError("plugin not installed: " + name)
    if not approved and (approve_fn is None or not approve_fn("Remove plugin " + name + "?")):
        raise PluginError("plugin removal declined: " + name)
    _shutil2.rmtree(folder)
    return True


def list_installed_plugins(plugins_root):
    from .plugins import discover_plugins
    return discover_plugins(user_root=plugins_root)


def plugin_doctor(plugins_root, env=None):
    environ = os.environ if env is None else env
    rows = []
    for manifest in list_installed_plugins(plugins_root):
        missing = [k for k in manifest.get("requires_env") or [] if not environ.get(k)]
        rows.append({"name": manifest["name"], "kind": manifest.get("kind"),
                     "source": manifest.get("source"), "enabled": manifest.get("enabled"),
                     "problems": manifest.get("problems") or [], "missing_env": missing,
                     "ok": not manifest.get("problems") and not missing})
    return rows


def discover_all_entrypoints():
    from .plugins import discover_entrypoint_plugins
    return discover_entrypoint_plugins(groups=(ENTRY_POINT_GROUP, HERMES_ENTRY_POINT_GROUP))


class PluginError(Exception):
    """Raised when plugin consent, install or removal cannot proceed."""
