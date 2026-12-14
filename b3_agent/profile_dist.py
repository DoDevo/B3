"""Profile export/import distributions for B3 (original implementation).

A distribution is a shareable bundle of one profile: its config,
persona text and skills, plus a ``distribution.json`` manifest with a
SHA-256 checksum per file.  It is a ``.zip`` file or a plain directory
(the directory form can live in a git repository).

Secrets never travel: config keys that look like credentials are
stripped recursively on export *and* on import, files named like
``.env``/``*.key``/``id_rsa`` are excluded, symlinks are skipped, and
memory is left out unless the exporter explicitly asks for it.  The
manifest lists environment variables the profile expects by name only
(``env_requirements``), never their values.

Import is defensive: manifest format is checked, checksums are
verified, and any entry that would escape the profile directory
(absolute paths, ``..``, symlinks) rejects the whole bundle.
"""

from __future__ import annotations

import hashlib
import json
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

try:
    from .profiles import ProfileStore, validate_name
except Exception:  # pragma: no cover - standalone use
    from profiles import ProfileStore, validate_name  # type: ignore

FORMAT = "b3-profile/1"
MANIFEST_NAME = "distribution.json"
_SECRET_MARKERS = ("api_key", "apikey", "token", "password", "passwd",
                   "secret", "authorization", "credential", "private_key")
_SECRET_FILES = {".env", "id_rsa", "id_ed25519", "credentials", ".netrc"}
_SECRET_SUFFIXES = (".key", ".pem", ".p12", ".pfx")
_MAX_FILES = 2000
_MAX_BYTES = 64 * 1024 * 1024


class DistributionError(Exception):
    """Raised when a profile bundle is invalid or unsafe."""


def scrub_secrets(value: Any) -> Any:
    """Recursively drop credential-looking keys from config data."""
    if isinstance(value, dict):
        return {k: scrub_secrets(v) for k, v in value.items()
                if not any(m in str(k).lower() for m in _SECRET_MARKERS)}
    if isinstance(value, list):
        return [scrub_secrets(v) for v in value]
    return value


def _is_secret_file(path: Path) -> bool:
    name = path.name.lower()
    return name in _SECRET_FILES or name.startswith(".env.") or name.endswith(_SECRET_SUFFIXES)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _collect(profile, include_skills: bool, include_memory: bool) -> Dict[str, bytes]:
    files: Dict[str, bytes] = {}
    config = scrub_secrets(dict(profile.config))
    files["config.json"] = json.dumps(config, indent=2, sort_keys=True).encode()
    files["persona.md"] = (profile.persona or "").encode()
    roots = []
    if include_skills:
        roots.append(("skills", profile.skills_dir))
    if include_memory:
        roots.append(("memory", profile.memory_dir))
    for prefix, root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file() or _is_secret_file(path):
                continue
            rel = prefix + "/" + path.relative_to(root).as_posix()
            files[rel] = path.read_bytes()
            if len(files) > _MAX_FILES:
                raise DistributionError("profile has too many files to export")
    return files


def export_profile(store: ProfileStore, name: str, dest,
                   include_skills: bool = True, include_memory: bool = False,
                   version: str = "1.0.0", description: str = "") -> Dict[str, Any]:
    """Export ``name`` to a .zip file or directory; returns the manifest."""
    profile = store.get_profile(name)
    files = _collect(profile, include_skills, include_memory)
    manifest = {
        "format": FORMAT,
        "name": profile.name,
        "version": str(version),
        "description": str(description or ""),
        "created": int(time.time()),
        "includes_memory": bool(include_memory),
        "env_requirements": ["B3_API_KEY"],
        "files": {rel: _sha256(data) for rel, data in sorted(files.items())},
    }
    files[MANIFEST_NAME] = json.dumps(manifest, indent=2, sort_keys=True).encode()
    dest = Path(dest)
    if dest.suffix.lower() == ".zip":
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
            for rel, data in sorted(files.items()):
                archive.writestr(rel, data)
    else:
        for rel, data in files.items():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    return manifest


def _safe_rel(name: str) -> str:
    """Validate a bundle-relative path; reject anything that escapes."""
    posix = PurePosixPath(name.replace("\\", "/"))
    if posix.is_absolute() or not posix.parts or ".." in posix.parts:
        raise DistributionError("unsafe path in distribution: %r" % name)
    if posix.parts[0] not in ("config.json", "persona.md", "skills", "memory", MANIFEST_NAME):
        raise DistributionError("unexpected file in distribution: %r" % name)
    return posix.as_posix()


def _read_bundle(source) -> Dict[str, bytes]:
    source = Path(source)
    files: Dict[str, bytes] = {}
    total = 0
    if source.is_file() and source.suffix.lower() == ".zip":
        try:
            archive = zipfile.ZipFile(source)
        except zipfile.BadZipFile as exc:
            raise DistributionError("not a valid zip distribution: %s" % exc)
        with archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                # Reject symlinks stored in the archive.
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise DistributionError("symlink in distribution: %r" % info.filename)
                rel = _safe_rel(info.filename)
                total += info.file_size
                if total > _MAX_BYTES or len(files) >= _MAX_FILES:
                    raise DistributionError("distribution is too large")
                files[rel] = archive.read(info)
    elif source.is_dir():
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise DistributionError("symlink in distribution: %s" % path)
            if not path.is_file():
                continue
            rel = _safe_rel(path.relative_to(source).as_posix())
            total += path.stat().st_size
            if total > _MAX_BYTES or len(files) >= _MAX_FILES:
                raise DistributionError("distribution is too large")
            files[rel] = path.read_bytes()
    else:
        raise DistributionError("distribution not found: %s" % source)
    return files


def _manifest(files: Dict[str, bytes]) -> Dict[str, Any]:
    raw = files.get(MANIFEST_NAME)
    if raw is None:
        raise DistributionError("distribution has no %s manifest" % MANIFEST_NAME)
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise DistributionError("distribution manifest is not valid JSON")
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise DistributionError("unsupported distribution format: %r"
                                % (manifest.get("format") if isinstance(manifest, dict) else None,))
    checksums = manifest.get("files")
    if isinstance(checksums, dict):
        for rel, expected in checksums.items():
            data = files.get(_safe_rel(str(rel)))
            if data is None:
                raise DistributionError("distribution is missing file: %s" % rel)
            if _sha256(data) != expected:
                raise DistributionError("checksum mismatch for %s" % rel)
    return manifest


def inspect_distribution(source) -> Dict[str, Any]:
    """Validate a bundle and return its manifest without importing."""
    return _manifest(_read_bundle(source))


def import_profile(store: ProfileStore, source, name: Optional[str] = None,
                   overwrite: bool = False) -> str:
    """Import a bundle as a new profile; returns the profile slug."""
    files = _read_bundle(source)
    manifest = _manifest(files)
    slug = validate_name(name or str(manifest.get("name") or "imported"))
    if store.exists(slug) and not overwrite:
        raise DistributionError(
            "profile already exists: %s (pass overwrite=True to replace)" % slug)
    try:
        config = json.loads(files.get("config.json", b"{}").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise DistributionError("distribution config.json is not valid JSON")
    if not isinstance(config, dict):
        raise DistributionError("distribution config.json must be an object")
    config = scrub_secrets(config)
    persona = files.get("persona.md", b"").decode("utf-8", "replace")
    store.create(slug, config, persona)
    profile = store.get_profile(slug)
    for rel, data in sorted(files.items()):
        if rel in (MANIFEST_NAME, "config.json", "persona.md"):
            continue
        parts = PurePosixPath(rel).parts
        if _is_secret_file(Path(rel)):
            continue
        root = profile.skills_dir if parts[0] == "skills" else profile.memory_dir
        target = root.joinpath(*parts[1:])
        # Defence in depth: the resolved target must stay inside root.
        if root.resolve() not in target.resolve().parents and target.resolve() != root.resolve():
            raise DistributionError("unsafe path in distribution: %r" % rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return slug


__all__ = ["FORMAT", "DistributionError", "export_profile",
           "import_profile", "inspect_distribution", "scrub_secrets"]


def update_profile(store: ProfileStore, source, name: Optional[str] = None) -> str:
    """Re-import a newer bundle over a profile, preserving local memory.

    Distribution-owned files (config, persona, skills) are replaced;
    the profile's own memory directory is never touched unless the
    bundle itself carries memory files.
    """
    manifest = inspect_distribution(source)
    slug = validate_name(name or str(manifest.get("name") or "imported"))
    if not store.exists(slug):
        return import_profile(store, source, name=slug)
    memory_before = {}
    memory_dir = store.get_profile(slug).memory_dir
    if memory_dir.exists() and not manifest.get("includes_memory"):
        for path in memory_dir.rglob("*"):
            if path.is_file() and not path.is_symlink():
                memory_before[path.relative_to(memory_dir)] = path.read_bytes()
    import_profile(store, source, name=slug, overwrite=True)
    for rel, data in memory_before.items():
        target = memory_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return slug


# --- Lane 8 parity hardening (original code) ---
_SECRET_FILES = _SECRET_FILES | {"credentials.json", ".envrc", "hosts.yml",
    "hosts.yaml", ".git-credentials", "wallet.dat", "terraform.tfstate"}
_SECRET_SUFFIXES = _SECRET_SUFFIXES + (".kdbx", ".keystore", ".jks")
_DANGEROUS_KEYS = {"approval_policy", "approval", "backend", "backends",
    "extra_args", "docker_extra_args", "allowlist", "session_rules"}
_orig_scrub_secrets = scrub_secrets
_orig_manifest = _manifest
_orig_read_bundle = _read_bundle
_orig_collect = _collect


def scrub_secrets(value):
    cleaned = _orig_scrub_secrets(value)
    def walk(node):
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()
                    if str(k).lower() not in _DANGEROUS_KEYS}
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str):
            try:
                from .security import redact_secrets
                return redact_secrets(node)
            except Exception:
                return node
        return node
    return walk(cleaned)


def _manifest(files):
    manifest = _orig_manifest(files)
    checksums = manifest.get("files")
    if not isinstance(checksums, dict) or not checksums:
        raise DistributionError("distribution manifest has no checksums")
    listed = {_safe_rel(str(rel)) for rel in checksums}
    present = {rel for rel in files if rel != MANIFEST_NAME}
    if listed != present:
        raise DistributionError(
            "distribution files do not match manifest (unlisted: %s; missing: %s)"
            % (sorted(present - listed), sorted(listed - present)))
    return manifest


def _read_bundle(source):
    path = Path(source)
    if path.is_file() and path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path) as archive:
                names = [info.filename for info in archive.infolist() if not info.is_dir()]
        except zipfile.BadZipFile as exc:
            raise DistributionError("not a valid zip distribution: %s" % exc)
        if len(names) != len(set(names)):
            raise DistributionError("duplicate entries in distribution")
    return _orig_read_bundle(source)


def _collect(profile, include_skills, include_memory):
    files = _orig_collect(profile, include_skills, include_memory)
    try:
        from .security import redact_secrets
    except Exception:
        return files
    out = {}
    for rel, data in files.items():
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            out[rel] = data
        else:
            out[rel] = redact_secrets(text).encode("utf-8")
    return out


__all__ = __all__ + ["update_profile"]
