"""Command execution backends for B3 (original implementation).

Local execution is the default.  Docker, SSH and Singularity/Apptainer
backends shell out to the system ``docker`` / ``ssh`` / ``apptainer``
(or ``singularity``) commands, so B3 stays standard-library only, and
they stay disabled until explicitly enabled in configuration.  Cloud
sandboxes that need a vendor SDK or account (Modal, Daytona, Vercel)
are recognised by name but reported as unavailable rather than silently
falling back to local execution.

Every backend shares one interface::

    result = backend.run("echo hi", timeout=30)
    result.exit_code, result.stdout, result.stderr, result.timed_out

An optional approval hook ``approval(backend_name, command) -> bool``
is consulted before anything runs; a refusal returns exit code 126
without executing.  Callers (the CLI/agent) own the user prompt.
"""

from __future__ import annotations

import os
import posixpath
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional, Sequence

ApprovalHook = Callable[[str, str], bool]

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 3600
KNOWN_BACKENDS = ("local", "docker", "ssh", "singularity")
UNAVAILABLE_BACKENDS = ("modal", "daytona", "vercel")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]*$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class BackendError(Exception):
    """Base error for backend configuration or execution problems."""


class BackendDisabled(BackendError):
    """Raised when a non-local backend runs without being enabled."""


class BackendUnavailable(BackendError):
    """Raised for recognised backends B3 cannot provide with stdlib."""


@dataclass
class CommandResult:
    backend: str
    command: str
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    approved: bool = True
    duration: float = 0.0

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def combined_output(self) -> str:
        parts = [p for p in (self.stdout.rstrip(), self.stderr.rstrip()) if p]
        return "\n".join(parts)


@dataclass
class BackendConfig:
    kind: str = "local"
    enabled: bool = False
    timeout: int = DEFAULT_TIMEOUT
    image: str = ""
    network: str = "none"
    workdir: str = "/workspace"
    mounts: tuple = ()
    host: str = ""
    user: str = ""
    port: int = 22
    identity_file: str = ""
    remote_cwd: str = ""
    extra_args: tuple = field(default_factory=tuple)


def _check_timeout(timeout: Optional[int], default: int) -> int:
    value = default if timeout is None else int(timeout)
    if value <= 0 or value > MAX_TIMEOUT:
        raise BackendError("timeout must be between 1 and %d seconds" % MAX_TIMEOUT)
    return value


def _check_command(command: str) -> str:
    if not isinstance(command, str) or not command.strip():
        raise BackendError("command must be a non-empty string")
    if "\x00" in command:
        raise BackendError("command must not contain NUL bytes")
    return command


def _clean_env(env: Optional[Mapping]) -> dict:
    clean = {}
    for key, value in (env or {}).items():
        if not _ENV_KEY_RE.match(str(key)):
            raise BackendError("invalid environment variable name: %r" % (key,))
        clean[str(key)] = str(value)
    return clean


def _cd_target(command: str) -> Optional[str]:
    """Return the target of a bare ``cd <dir>`` command, else None."""
    text = command.strip().rstrip(";")
    if text == "cd":
        return "~"
    if text.startswith("cd "):
        rest = text[3:].strip()
        if rest and not any(c in rest for c in ";&|<>`$"):
            try:
                parts = shlex.split(rest, posix=chr(92) not in rest)
            except ValueError:
                return None
            if len(parts) == 1:
                return parts[0]
    return None


class BaseBackend:
    name = "base"
    requires_enable = False

    def __init__(self, timeout: int = DEFAULT_TIMEOUT, approval: Optional[ApprovalHook] = None, enabled: bool = False):
        self.timeout = _check_timeout(timeout, DEFAULT_TIMEOUT)
        self.approval = approval
        self.enabled = bool(enabled) or not self.requires_enable
        self.cwd: Optional[str] = None

    def describe(self) -> dict:
        return {"kind": self.name, "enabled": self.enabled, "timeout": self.timeout, "cwd": self.cwd}

    def available(self) -> bool:
        return self.enabled

    def _argv(self, command: str, env: dict) -> tuple:
        raise NotImplementedError

    def run(self, command: str, timeout: Optional[int] = None, cwd: Optional[str] = None, env: Optional[Mapping] = None) -> CommandResult:
        command = _check_command(command)
        limit = _check_timeout(timeout, self.timeout)
        clean = _clean_env(env)
        if not self.enabled:
            raise BackendDisabled(
                "%s backend is disabled; enable it explicitly in settings first" % self.name)
        if self.approval is not None and not self.approval(self.name, command):
            return CommandResult(self.name, command, 126, "", "not approved", approved=False)
        argv, use_shell = self._argv(command, clean)
        run_env = dict(os.environ)
        run_env.update(clean)
        started = time.monotonic()
        try:
            proc = subprocess.run(argv, shell=use_shell, cwd=cwd or self._local_cwd(),
                                  env=run_env, capture_output=True, text=True, timeout=limit)
            result = CommandResult(self.name, command, proc.returncode,
                                   proc.stdout or "", proc.stderr or "")
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            result = CommandResult(self.name, command, 124, out, err or "timed out after %ss" % limit,
                                   timed_out=True)
        except FileNotFoundError as exc:
            result = CommandResult(self.name, command, 127, "", str(exc))
        except OSError as exc:
            result = CommandResult(self.name, command, 126, "", str(exc))
        result.duration = round(time.monotonic() - started, 3)
        if result.ok:
            target = _cd_target(command)
            if target:
                self._remember_cwd(target, cwd)
        return result

    def _local_cwd(self) -> Optional[str]:
        return self.cwd if self.name == "local" else None

    def _remember_cwd(self, target: str, cwd: Optional[str]) -> None:
        base = cwd or self.cwd or os.getcwd()
        self.cwd = os.path.normpath(os.path.join(base, os.path.expanduser(target))) \
            if not os.path.isabs(os.path.expanduser(target)) else os.path.expanduser(target)


class LocalBackend(BaseBackend):
    """Run commands on this machine through the platform shell."""

    name = "local"

    def _argv(self, command: str, env: dict) -> tuple:
        return command, True


class DockerBackend(BaseBackend):
    """Run each command in a throwaway container via the docker CLI.

    Networking is off and capabilities are dropped unless the user
    configures otherwise.  Environment values are passed by name
    (``-e KEY``) so secrets do not appear in the docker argument list.
    """

    name = "docker"
    requires_enable = True

    def __init__(self, image: str = "", network: str = "none", workdir: str = "/workspace",
                 mounts: Sequence = (), extra_args: Sequence = (), **kwargs):
        super().__init__(**kwargs)
        self.image = str(image or "").strip()
        self.network = str(network or "none")
        self.workdir = workdir or "/workspace"
        self.cwd = self.workdir
        self.mounts = tuple(mounts or ())
        self.extra_args = tuple(str(a) for a in (extra_args or ()))
        for mount in self.mounts:
            if not isinstance(mount, (list, tuple)) or len(mount) != 2:
                raise BackendError("docker mounts must be (host_path, container_path) pairs")

    def available(self) -> bool:
        return self.enabled and bool(self.image) and shutil.which("docker") is not None

    def describe(self) -> dict:
        info = super().describe()
        info.update({"image": self.image, "network": self.network, "workdir": self.workdir})
        return info

    def _argv(self, command: str, env: dict) -> tuple:
        if not self.image:
            raise BackendDisabled("docker backend needs an image (B3_DOCKER_IMAGE)")
        if self.image.startswith("-"):
            raise BackendError("invalid docker image name")
        argv = ["docker", "run", "--rm", "--network", self.network,
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "-w", self.cwd or self.workdir]
        for host_path, container_path in self.mounts:
            argv += ["-v", "%s:%s" % (host_path, container_path)]
        for key in sorted(env):
            argv += ["-e", key]
        argv += list(self.extra_args)
        argv += [self.image, "sh", "-lc", command]
        return argv, False

    def _remember_cwd(self, target: str, cwd: Optional[str]) -> None:
        if target.startswith("/"):
            self.cwd = target
        elif target == "~":
            self.cwd = self.workdir
        else:
            self.cwd = posixpath.normpath(posixpath.join(self.cwd or self.workdir, target))


class SSHBackend(BaseBackend):
    """Run commands on a remote host via the system ssh client.

    Batch mode is forced so a missing key fails fast instead of hanging
    on a password prompt the agent cannot answer.
    """

    name = "ssh"
    requires_enable = True

    def __init__(self, host: str = "", user: str = "", port: int = 22,
                 identity_file: str = "", remote_cwd: str = "",
                 connect_timeout: int = 10, **kwargs):
        super().__init__(**kwargs)
        self.host = str(host or "").strip()
        self.user = str(user or "").strip()
        self.port = int(port or 22)
        self.identity_file = str(identity_file or "")
        self.cwd = remote_cwd or None
        self.connect_timeout = max(1, int(connect_timeout or 10))
        if self.host and not _HOST_RE.match(self.host):
            raise BackendError("invalid ssh host: %r" % self.host)
        if self.user and not _USER_RE.match(self.user):
            raise BackendError("invalid ssh user: %r" % self.user)
        if not 1 <= self.port <= 65535:
            raise BackendError("ssh port must be between 1 and 65535")

    def available(self) -> bool:
        return self.enabled and bool(self.host) and shutil.which("ssh") is not None

    def describe(self) -> dict:
        info = super().describe()
        info.update({"host": self.host, "user": self.user, "port": self.port})
        return info

    def remote_command(self, command: str, env: dict) -> str:
        prefix = ""
        if self.cwd:
            prefix += "cd %s && " % shlex.quote(self.cwd)
        for key in sorted(env):
            prefix += "export %s=%s; " % (key, shlex.quote(env[key]))
        return prefix + command

    def _argv(self, command: str, env: dict) -> tuple:
        if not self.host:
            raise BackendDisabled("ssh backend needs a host (B3_SSH_HOST)")
        argv = ["ssh", "-p", str(self.port), "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=%d" % self.connect_timeout,
                "-o", "StrictHostKeyChecking=accept-new"]
        if self.identity_file:
            argv += ["-i", os.path.expanduser(self.identity_file)]
        target = "%s@%s" % (self.user, self.host) if self.user else self.host
        argv += [target, self.remote_command(command, env)]
        return argv, False

    def _remember_cwd(self, target: str, cwd: Optional[str]) -> None:
        if target.startswith("/") or target == "~":
            self.cwd = target
        else:
            self.cwd = posixpath.normpath(
                posixpath.join(self.cwd or "~", target))


class SingularityBackend(BaseBackend):
    """Run commands in an Apptainer/Singularity image, if installed."""

    name = "singularity"
    requires_enable = True

    def __init__(self, image: str = "", workdir: str = "", **kwargs):
        super().__init__(**kwargs)
        self.image = str(image or "").strip()
        self.cwd = workdir or None

    def _binary(self) -> Optional[str]:
        return shutil.which("apptainer") or shutil.which("singularity")

    def available(self) -> bool:
        return self.enabled and bool(self.image) and self._binary() is not None

    def describe(self) -> dict:
        info = super().describe()
        info["image"] = self.image
        return info

    def _argv(self, command: str, env: dict) -> tuple:
        if not self.image:
            raise BackendDisabled("singularity backend needs an image (B3_SINGULARITY_IMAGE)")
        binary = self._binary() or "apptainer"
        argv = [binary, "exec"]
        if self.cwd:
            argv += ["--pwd", self.cwd]
        argv += [self.image, "sh", "-lc", command]
        return argv, False

    def _remember_cwd(self, target: str, cwd: Optional[str]) -> None:
        self.cwd = target if target.startswith("/") else posixpath.normpath(
            posixpath.join(self.cwd or "/", target))


def make_backend(config=None, approval: Optional[ApprovalHook] = None) -> BaseBackend:
    """Build a backend from a BackendConfig, a dict, or None (local)."""
    if config is None:
        cfg = BackendConfig()
    elif isinstance(config, BackendConfig):
        cfg = config
    elif isinstance(config, Mapping):
        known = {f for f in BackendConfig.__dataclass_fields__}
        cfg = BackendConfig(**{k: v for k, v in config.items() if k in known})
    else:
        raise BackendError("backend config must be a dict or BackendConfig")
    kind = str(cfg.kind or "local").strip().lower()
    common = {"timeout": cfg.timeout, "approval": approval, "enabled": cfg.enabled}
    if kind == "local":
        return LocalBackend(**common)
    if kind == "docker":
        return DockerBackend(image=cfg.image, network=cfg.network, workdir=cfg.workdir,
                             mounts=cfg.mounts, extra_args=cfg.extra_args, **common)
    if kind == "ssh":
        return SSHBackend(host=cfg.host, user=cfg.user, port=cfg.port,
                          identity_file=cfg.identity_file, remote_cwd=cfg.remote_cwd, **common)
    if kind in ("singularity", "apptainer"):
        return SingularityBackend(image=cfg.image, workdir=cfg.remote_cwd, **common)
    if kind in UNAVAILABLE_BACKENDS:
        raise BackendUnavailable(
            "%s needs a vendor SDK/account and is not built into B3; "
            "use local, docker, ssh or singularity" % kind)
    raise BackendError("unknown backend %r (choose from %s)" % (kind, ", ".join(KNOWN_BACKENDS)))


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def config_from_env(env: Optional[Mapping] = None) -> BackendConfig:
    """Read B3_BACKEND* settings; non-local kinds need B3_BACKEND_ENABLED=1."""
    source = os.environ if env is None else env
    def get(name, default=""):
        return str(source.get(name, default) or default)
    try:
        timeout = int(get("B3_BACKEND_TIMEOUT", str(DEFAULT_TIMEOUT)))
        port = int(get("B3_SSH_PORT", "22"))
    except ValueError:
        raise BackendError("B3_BACKEND_TIMEOUT and B3_SSH_PORT must be numbers")
    return BackendConfig(
        kind=get("B3_BACKEND", "local").lower(),
        enabled=_truthy(source.get("B3_BACKEND_ENABLED")),
        timeout=timeout,
        image=get("B3_DOCKER_IMAGE") or get("B3_SINGULARITY_IMAGE"),
        network=get("B3_DOCKER_NETWORK", "none"),
        workdir=get("B3_DOCKER_WORKDIR", "/workspace"),
        host=get("B3_SSH_HOST"),
        user=get("B3_SSH_USER"),
        port=port,
        identity_file=get("B3_SSH_IDENTITY"),
        remote_cwd=get("B3_SSH_CWD"),
    )


def backend_from_env(env: Optional[Mapping] = None, approval: Optional[ApprovalHook] = None) -> BaseBackend:
    return make_backend(config_from_env(env), approval=approval)


__all__ = [
    "ApprovalHook", "BackendConfig", "BackendDisabled", "BackendError",
    "BackendUnavailable", "BaseBackend", "CommandResult", "DockerBackend",
    "KNOWN_BACKENDS", "LocalBackend", "SSHBackend", "SingularityBackend",
    "backend_from_env", "config_from_env", "make_backend",
]


# -- audit additions: env policy, mount guard, output cap, conformance --
_SECRET_ENV_MARKERS = ("api_key", "apikey", "token", "password", "passwd",
                       "secret", "authorization", "credential", "private_key",
                       "session_key", "access_key")


def scrub_env(env: Optional[Mapping] = None, allow=()) -> dict:
    """Child-process environment with credential-looking vars removed."""
    source = os.environ if env is None else env
    allowed = {str(a).upper() for a in allow}
    clean = {}
    for key, value in source.items():
        name = str(key)
        if name.upper() in allowed:
            clean[name] = str(value)
        elif any(marker in name.lower() for marker in _SECRET_ENV_MARKERS):
            continue
        else:
            clean[name] = str(value)
    return clean


def guard_mounts(mounts: Sequence) -> tuple:
    """Reject docker mounts that would expose the host or credentials."""
    home = os.path.expanduser("~")
    blocked = {"/", home, os.path.join(home, ".ssh"), os.path.join(home, ".aws"),
               os.path.join(home, ".gnupg"), "/etc", "/root", "/var/run", "/run"}
    checked = []
    for mount in mounts or ():
        if not isinstance(mount, (list, tuple)) or len(mount) != 2:
            raise BackendError("docker mounts must be (host_path, container_path) pairs")
        host_path = os.path.expanduser(str(mount[0]))
        if host_path in blocked or host_path.endswith("docker.sock"):
            raise BackendError("refusing unsafe docker mount: %s" % host_path)
        if not os.path.isabs(host_path):
            raise BackendError("docker mount host path must be absolute: %s" % host_path)
        checked.append((host_path, str(mount[1])))
    return tuple(checked)


def truncate_output(text: str, limit: int = 100000) -> str:
    """Cap command output for model context, keeping head and tail."""
    if limit <= 0 or len(text or "") <= limit:
        return text or ""
    head = limit // 2
    tail = limit - head
    omitted = len(text) - limit
    return text[:head] + "\n... [%d chars omitted] ...\n" % omitted + text[-tail:]


def backend_conformance(backend) -> dict:
    """Smoke-test a backend: echo works and describe() is sane."""
    checks = {}
    try:
        result = backend.run("echo b3-conformance", timeout=30)
        checks["echo"] = bool(result.ok and "b3-conformance" in result.stdout)
    except Exception as exc:
        checks["echo"] = False
        checks["error"] = str(exc)
    try:
        checks["describe"] = bool(backend.describe().get("kind"))
    except Exception:
        checks["describe"] = False
    checks["ok"] = bool(checks.get("echo") and checks.get("describe"))
    return checks


# --- Lane 8: wire the audit helpers into every run (they were unused) ---
_FORBIDDEN_DOCKER_ARGS = ("--privileged", "--cap-add", "--device", "--pid",
    "--ipc", "--uts", "--cgroupns", "-v", "--volume", "--mount",
    "--network", "--net", "--userns", "--security-opt", "--runtime")


def validate_docker_args(extra_args) -> tuple:
    """extra_args must not undo the sandbox (privileged, mounts, host net)."""
    checked = []
    for arg in extra_args or ():
        text = str(arg)
        head = text.split("=", 1)[0]
        if head in _FORBIDDEN_DOCKER_ARGS or text.startswith("--cap-add"):
            raise BackendError("refusing unsafe docker argument: %s" % text)
        checked.append(text)
    return tuple(checked)


def validate_network(network) -> str:
    name = str(network or "none").strip()
    if name == "host" or name.startswith(("container:", "service:", "ns:")):
        raise BackendError("refusing docker network %r; use none, bridge, or a named network" % name)
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", name):
        raise BackendError("invalid docker network: %r" % name)
    return name


_orig_guard_mounts = guard_mounts


def guard_mounts(mounts):
    checked = _orig_guard_mounts(mounts)
    home = os.path.realpath(os.path.expanduser("~"))
    out = []
    for host_path, container_path in checked:
        real = os.path.realpath(host_path)
        for blocked in (home, os.path.join(home, ".ssh"), os.path.join(home, ".aws"),
                        os.path.join(home, ".gnupg"), os.path.join(home, ".config"),
                        "/etc", "/root", "/proc", "/sys", "/dev"):
            if real == blocked or real.startswith(blocked + os.sep):
                raise BackendError("refusing unsafe docker mount: %s" % host_path)
        target = str(container_path)
        if not target.startswith("/") or target in ("/", "/etc", "/usr", "/bin", "/proc", "/sys"):
            raise BackendError("refusing unsafe container mount path: %s" % target)
        out.append((host_path if str(host_path).startswith("/") else real, target))  # Hermes docker mount host path verbatim for B3 (MIT; see NOTICE.md)
    return tuple(out)


_orig_docker_argv = DockerBackend._argv


def _docker_argv(self, command, env):
    self.mounts = guard_mounts(self.mounts)
    self.extra_args = validate_docker_args(self.extra_args)
    self.network = validate_network(self.network)
    return _orig_docker_argv(self, command, env)


DockerBackend._argv = _docker_argv

_orig_singularity_argv = SingularityBackend._argv


def _singularity_argv(self, command, env):
    if self.image.startswith("-"):
        raise BackendError("invalid singularity image name")
    argv, use_shell = _orig_singularity_argv(self, command, env)
    if env:
        # Explicit env only; the inherited environment is scrubbed in run().
        prefix = "".join("export %s=%s; " % (k, shlex.quote(env[k])) for k in sorted(env))
        argv = argv[:-1] + [prefix + argv[-1]]
    return argv, use_shell


SingularityBackend._argv = _singularity_argv

_orig_run = BaseBackend.run


def _run(self, command, timeout=None, cwd=None, env=None):
    # Scrub credential-looking variables from the child environment while
    # preserving variables the caller passed explicitly for this command.
    # The original run() builds the child env from os.environ, so swap it
    # for the duration and always restore it.
    explicit = _clean_env(env)
    saved = dict(os.environ)
    try:
        scrubbed = scrub_env(saved, allow=tuple(explicit))
        scrubbed.update(explicit)
        os.environ.clear()
        os.environ.update(scrubbed)
        result = _orig_run(self, command, timeout=timeout, cwd=cwd, env=env)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    try:
        from .security import redact_secrets
        result.stdout = truncate_output(redact_secrets(result.stdout or ""))
        result.stderr = truncate_output(redact_secrets(result.stderr or ""))
    except Exception:
        result.stdout = truncate_output(result.stdout or "")
        result.stderr = truncate_output(result.stderr or "")
    return result


BaseBackend.run = _run


def doctor_backends(env=None) -> list:
    """Availability report for every backend; runs nothing."""
    source = os.environ if env is None else env
    rows = []
    for kind in KNOWN_BACKENDS + UNAVAILABLE_BACKENDS:
        cfg = config_from_env(source)
        cfg.kind = kind
        try:
            backend = make_backend(cfg)
            rows.append({"kind": kind, "available": bool(backend.available()),
                         "enabled": bool(backend.enabled), "detail": backend.describe()})
        except BackendError as exc:
            rows.append({"kind": kind, "available": False, "enabled": False,
                         "detail": str(exc)})
    return rows


_orig_config_from_env = config_from_env


def config_from_env(env=None):
    cfg = _orig_config_from_env(env)
    source = os.environ if env is None else env
    mounts = str(source.get("B3_DOCKER_MOUNTS") or "").strip()
    if mounts:
        pairs = []
        for item in mounts.split(";"):
            host, sep, target = item.partition(":")
            if not sep or not host.strip() or not target.strip():
                raise BackendError("B3_DOCKER_MOUNTS entries must be host:container")
            pairs.append((host.strip(), target.strip()))
        cfg.mounts = guard_mounts(pairs)
    return cfg


__all__ = __all__ + ["scrub_env", "guard_mounts", "truncate_output",
    "backend_conformance", "validate_docker_args", "validate_network",
    "doctor_backends", "UNAVAILABLE_BACKENDS"]


def guard_mounts(mounts):
    # Home itself is blocked, but a project folder under home is the
    # normal workspace mount; credential dirs are blocked with subpaths.
    checked = _orig_guard_mounts(mounts)
    home = os.path.realpath(os.path.expanduser("~"))
    out = []
    for host_path, container_path in checked:
        real = os.path.realpath(host_path)
        if real == home:
            raise BackendError("refusing unsafe docker mount: %s" % host_path)
        for blocked in (os.path.join(home, ".ssh"), os.path.join(home, ".aws"),
                        os.path.join(home, ".gnupg"), os.path.join(home, ".config"),
                        "/etc", "/root", "/proc", "/sys", "/dev"):
            if real == blocked or real.startswith(blocked + os.sep):
                raise BackendError("refusing unsafe docker mount: %s" % host_path)
        target = str(container_path)
        if not target.startswith("/") or target in ("/", "/etc", "/usr", "/bin", "/proc", "/sys"):
            raise BackendError("refusing unsafe container mount path: %s" % target)
        out.append((host_path if str(host_path).startswith("/") else real, target))  # Hermes docker mount host path verbatim for B3 (MIT; see NOTICE.md)
    return tuple(out)
