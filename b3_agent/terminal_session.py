"""Persistent terminal sessions for B3 (original implementation).

Three session flavours, all standard-library only and all gated by the
same approval hook as ``b3_agent.backends``:

* ``ShellSession`` -- one long-lived local shell.  On POSIX it runs on a
  real PTY (so programs see a terminal); on Windows it uses pipes to
  ``cmd``.  ``cd``, ``export``/``set`` and shell functions persist
  between commands because it is literally the same process.  Each
  command is followed by a unique marker line carrying the exit code,
  which is how output boundaries are found without a prompt.
* ``ContainerSession`` -- a named, labelled Docker container that is
  reused across commands (``docker exec``), can be snapshotted with
  ``docker commit`` and restored by starting from a snapshot image.
  Disabled unless explicitly enabled, like the one-shot backend.
* ``SSHSession`` -- SSH with ControlMaster multiplexing on POSIX (one
  authenticated connection reused for every command and file sync),
  tracked remote cwd/environment, and rsync/scp file synchronisation.
  Disabled unless explicitly enabled.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import queue
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Mapping, Optional

try:
    from .backends import BackendDisabled, BackendError, CommandResult
    from .backends import _check_command, _check_timeout, _clean_env
except Exception:  # pragma: no cover - standalone use
    from backends import BackendDisabled, BackendError, CommandResult  # type: ignore
    from backends import _check_command, _check_timeout, _clean_env  # type: ignore

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]*$")


def _approved(approval, name: str, command: str) -> bool:
    return approval is None or bool(approval(name, command))


def _run_argv(argv, backend: str, command: str, timeout: int,
              env: Optional[Mapping] = None) -> CommandResult:
    started = time.monotonic()
    run_env = dict(os.environ)
    run_env.update(_clean_env(env))
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, env=run_env)
        result = CommandResult(backend, command, proc.returncode,
                               proc.stdout or "", proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        result = CommandResult(backend, command, 124, out, "timed out", timed_out=True)
    except FileNotFoundError as exc:
        result = CommandResult(backend, command, 127, "", str(exc))
    result.duration = round(time.monotonic() - started, 3)
    return result


class ShellSession:
    """A persistent local shell with PTY on POSIX, pipes on Windows."""

    name = "session"

    def __init__(self, cwd: Optional[str] = None, env: Optional[Mapping] = None,
                 approval=None, timeout: int = 120, shell: Optional[str] = None):
        self.cwd = cwd
        self.env = _clean_env(env)
        self.approval = approval
        self.timeout = _check_timeout(timeout, 120)
        self.shell = shell or os.environ.get("SHELL") or ("cmd" if os.name == "nt" else "/bin/sh")
        self.history: List[str] = []
        self._proc: Optional[subprocess.Popen] = None
        self._master_fd: Optional[int] = None
        self._chunks: "queue.Queue" = queue.Queue()
        self._reader: Optional[threading.Thread] = None
        self._broken = False

    # -- lifecycle ------------------------------------------------------
    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and not self._broken

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc else None

    @property
    def uses_pty(self) -> bool:
        return self._master_fd is not None

    def start(self) -> "ShellSession":
        if self.alive:
            return self
        self.close()
        self._chunks = queue.Queue()
        env = dict(os.environ)
        env.update(self.env)
        env.setdefault("TERM", "dumb")
        env["PS1"] = ""
        if os.name != "nt":
            try:
                import pty
                import termios
                master, slave = pty.openpty()
                attrs = termios.tcgetattr(slave)
                attrs[3] = attrs[3] & ~termios.ECHO
                termios.tcsetattr(slave, termios.TCSANOW, attrs)
                self._proc = subprocess.Popen(
                    [self.shell], stdin=slave, stdout=slave, stderr=slave,
                    cwd=self.cwd, env=env, start_new_session=True, close_fds=True)
                os.close(slave)
                self._master_fd = master
            except (ImportError, OSError):
                self._master_fd = None
                self._proc = subprocess.Popen(
                    [self.shell], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, cwd=self.cwd, env=env,
                    start_new_session=True)
        else:
            self._proc = subprocess.Popen(
                [self.shell], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, cwd=self.cwd, env=env)
        self._broken = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        return self

    def _read_loop(self) -> None:
        try:
            if self._master_fd is not None:
                while True:
                    data = os.read(self._master_fd, 4096)
                    if not data:
                        break
                    self._chunks.put(data.decode("utf-8", "replace"))
            elif self._proc is not None and self._proc.stdout is not None:
                while True:
                    data = self._proc.stdout.read1(4096)
                    if not data:
                        break
                    self._chunks.put(data.decode("utf-8", "replace"))
        except (OSError, TypeError, ValueError):
            pass
        self._chunks.put(None)  # EOF sentinel

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass

    def restart(self) -> "ShellSession":
        self.close()
        return self.start()

    def __enter__(self) -> "ShellSession":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    # -- I/O ------------------------------------------------------------
    def _write(self, text: str) -> None:
        if self._master_fd is not None:
            os.write(self._master_fd, text.encode())
        elif self._proc is not None and self._proc.stdin is not None:
            self._proc.stdin.write(text.encode())
            self._proc.stdin.flush()

    def interrupt(self) -> None:
        if not self.alive:
            return
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(self._proc.pid), signal.SIGINT)
            else:
                self._proc.send_signal(signal.CTRL_BREAK_EVENT)
        except (OSError, ValueError):
            pass

    def read_available(self, wait: float = 0.3) -> str:
        """Collect whatever output arrives within ``wait`` seconds."""
        out, deadline = [], time.monotonic() + wait
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                chunk = self._chunks.get(timeout=remaining)
            except queue.Empty:
                break
            if chunk is None:
                break
            out.append(chunk)
        return "".join(out).replace("\r\n", "\n")

    def send_input(self, text: str, wait: float = 0.5) -> str:
        """Answer an interactive prompt, then collect fresh output."""
        self.start()
        self._write(text + "\n")
        return self.read_available(wait)

    def run(self, command: str, timeout: Optional[int] = None) -> CommandResult:
        command = _check_command(command)
        limit = _check_timeout(timeout, self.timeout)
        if not _approved(self.approval, self.name, command):
            return CommandResult(self.name, command, 126, "", "not approved", approved=False)
        self.start()
        self.read_available(0.05)  # drain stale output/prompts
        token = uuid.uuid4().hex[:12]
        marker = re.compile(r"__B3_DONE_%s:(\d+)" % token)
        if os.name == "nt":
            payload = "%s\r\necho __B3_DONE_%s:%%ERRORLEVEL%%\r\n" % (command, token)
        else:
            payload = ("%s\n__b3_ec=$?; printf '\\n__B3_DONE_%s:%%s\\n' \"$__b3_ec\"\n"
                       % (command, token))
        started = time.monotonic()
        self.history.append(command)
        try:
            self._write(payload)
        except OSError as exc:
            self._broken = True
            return CommandResult(self.name, command, 126, "", str(exc))
        out, exit_code, timed_out = "", None, False
        deadline = started + limit
        while exit_code is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                self.interrupt()
                deadline = time.monotonic() + 2  # grace to reach the marker
                limit = -1  # only interrupt once
                continue
            try:
                chunk = self._chunks.get(timeout=min(remaining, 0.2))
            except queue.Empty:
                if self._proc is not None and self._proc.poll() is not None:
                    break
                continue
            if chunk is None:
                break
            out += chunk
            match = marker.search(out)
            if match:
                exit_code = int(match.group(1))
                out = out[:match.start()]
        if timed_out and exit_code is None:
            self._broken = True  # next run() restarts a clean shell
            exit_code = 124
        elif exit_code is None:
            exit_code = self._proc.poll() if self._proc else 126
            exit_code = 126 if exit_code is None else exit_code
        output = out.replace("\r\n", "\n").strip("\n")
        if output:
            output += "\n"
        result = CommandResult(self.name, command, 124 if timed_out else exit_code,
                               output, "timed out" if timed_out else "",
                               timed_out=timed_out)
        result.duration = round(time.monotonic() - started, 3)
        return result


class SessionManager:
    """Named ShellSessions, created lazily and closed together."""

    def __init__(self, approval=None, timeout: int = 120):
        self.approval = approval
        self.timeout = timeout
        self._sessions: Dict[str, ShellSession] = {}

    def get(self, name: str = "default", cwd: Optional[str] = None) -> ShellSession:
        if name not in self._sessions or (self._sessions[name]._proc is not None and not self._sessions[name].alive):
            self._sessions[name] = ShellSession(cwd=cwd, approval=self.approval,
                                                timeout=self.timeout)
        return self._sessions[name]

    def names(self) -> List[str]:
        return sorted(self._sessions)

    def close(self, name: str) -> None:
        session = self._sessions.pop(name, None)
        if session:
            session.close()

    def close_all(self) -> None:
        for name in list(self._sessions):
            self.close(name)


class ContainerSession:
    """A reusable named Docker container with commit-based snapshots."""

    name = "docker-session"

    def __init__(self, image: str = "", session: str = "default", enabled: bool = False,
                 network: str = "none", workdir: str = "/workspace", mounts=(),
                 approval=None, timeout: int = 120):
        if not _NAME_RE.match(session or ""):
            raise BackendError("invalid container session name: %r" % session)
        self.image = str(image or "").strip()
        self.session = session
        self.container = "b3-" + session
        self.enabled = bool(enabled)
        self.network = network or "none"
        self.cwd = workdir or "/workspace"
        self.mounts = tuple(mounts or ())
        self.approval = approval
        self.timeout = _check_timeout(timeout, 120)
        self._ensured = False

    def _docker(self, argv, command: str, timeout: Optional[int] = None) -> CommandResult:
        return _run_argv(["docker"] + argv, self.name, command,
                         _check_timeout(timeout, self.timeout))

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise BackendDisabled("docker session is disabled; enable it explicitly first")
        if not self.image:
            raise BackendDisabled("docker session needs an image (B3_DOCKER_IMAGE)")

    def status(self) -> str:
        """Return 'running', 'stopped' or 'absent' for the container."""
        result = self._docker(
            ["inspect", "-f", "{{.State.Status}}", self.container], "inspect")
        if result.exit_code != 0:
            return "absent"
        return "running" if result.stdout.strip() == "running" else "stopped"

    def ensure_container(self) -> str:
        """Reuse the labelled container if present, else create it."""
        self._require_enabled()
        state = self.status()
        if state == "running":
            self._ensured = True
            return self.container
        if state == "stopped":
            result = self._docker(["start", self.container], "start")
        else:
            argv = ["run", "-d", "--name", self.container,
                    "--label", "b3.session=" + self.session,
                    "--label", "b3.managed=true",
                    "--network", self.network, "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges", "-w", self.cwd]
            for host_path, container_path in self.mounts:
                argv += ["-v", "%s:%s" % (host_path, container_path)]
            argv += [self.image, "sleep", "infinity"]
            result = self._docker(argv, "create")
        if result.exit_code != 0:
            raise BackendError("could not start container %s: %s"
                               % (self.container, result.combined_output()))
        self._ensured = True
        return self.container

    def run(self, command: str, timeout: Optional[int] = None,
            env: Optional[Mapping] = None) -> CommandResult:
        command = _check_command(command)
        self._require_enabled()
        if not _approved(self.approval, self.name, command):
            return CommandResult(self.name, command, 126, "", "not approved", approved=False)
        if not self._ensured:
            self.ensure_container()
        argv = ["exec", "-w", self.cwd]
        clean = _clean_env(env)
        for key in sorted(clean):
            argv += ["-e", key]
        argv += [self.container, "sh", "-lc", command]
        result = _run_argv(["docker"] + argv, self.name, command,
                           _check_timeout(timeout, self.timeout), env=clean)
        if result.ok and command.strip().startswith("cd "):
            target = command.strip()[3:].strip().strip("'\"")
            if target and not any(c in target for c in ";&|"):
                self.cwd = target if target.startswith("/") else posixpath.normpath(
                    posixpath.join(self.cwd, target))
        return result

    def snapshot(self, tag: str) -> str:
        """Commit the container filesystem to ``b3-snapshot:<tag>``."""
        self._require_enabled()
        if not _NAME_RE.match(tag or ""):
            raise BackendError("invalid snapshot tag: %r" % tag)
        if not _approved(self.approval, self.name, "snapshot " + tag):
            raise BackendError("snapshot not approved")
        self.ensure_container()
        image = "b3-snapshot:" + tag
        result = self._docker(
            ["commit", "--change", "LABEL b3.snapshot=" + tag,
             self.container, image], "snapshot")
        if result.exit_code != 0:
            raise BackendError("snapshot failed: %s" % result.combined_output())
        return image

    def restore(self, tag: str) -> str:
        """Replace the container with a fresh one from a snapshot image."""
        self._require_enabled()
        if not _NAME_RE.match(tag or ""):
            raise BackendError("invalid snapshot tag: %r" % tag)
        if not _approved(self.approval, self.name, "restore " + tag):
            raise BackendError("restore not approved")
        self._docker(["rm", "-f", self.container], "remove")
        self._ensured = False
        original, self.image = self.image, "b3-snapshot:" + tag
        try:
            return self.ensure_container()
        except BackendError:
            self.image = original
            raise

    def list_snapshots(self) -> List[str]:
        result = self._docker(
            ["images", "--filter", "label=b3.snapshot", "--format",
             "{{.Repository}}:{{.Tag}}"], "list snapshots")
        if result.exit_code != 0:
            return []
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    def stop(self, remove: bool = False) -> None:
        if remove:
            self._docker(["rm", "-f", self.container], "remove")
        else:
            self._docker(["stop", self.container], "stop")
        self._ensured = False


class SSHSession:
    """SSH with ControlMaster reuse, tracked state and file sync."""

    name = "ssh-session"

    def __init__(self, host: str = "", user: str = "", port: int = 22,
                 identity_file: str = "", remote_cwd: str = "", enabled: bool = False,
                 approval=None, timeout: int = 120, persist: int = 600,
                 control_dir: Optional[str] = None):
        self.host = str(host or "").strip()
        self.user = str(user or "").strip()
        self.port = int(port or 22)
        if self.host and not _HOST_RE.match(self.host):
            raise BackendError("invalid ssh host: %r" % self.host)
        if self.user and not _USER_RE.match(self.user):
            raise BackendError("invalid ssh user: %r" % self.user)
        if not 1 <= self.port <= 65535:
            raise BackendError("ssh port must be between 1 and 65535")
        self.identity_file = str(identity_file or "")
        self.cwd = remote_cwd or None
        self.env: Dict[str, str] = {}
        self.enabled = bool(enabled)
        self.approval = approval
        self.timeout = _check_timeout(timeout, 120)
        self.persist = max(0, int(persist))
        digest = hashlib.sha1(("%s@%s:%d" % (self.user, self.host, self.port)).encode()).hexdigest()[:12]
        base = Path(control_dir) if control_dir else Path(tempfile.gettempdir())
        self.control_path = str(base / ("b3-ssh-" + digest))

    @property
    def multiplexed(self) -> bool:
        """ControlMaster sockets are a POSIX OpenSSH feature."""
        return os.name != "nt"

    @property
    def target(self) -> str:
        return "%s@%s" % (self.user, self.host) if self.user else self.host

    def ssh_options(self) -> List[str]:
        options = ["-p", str(self.port), "-o", "BatchMode=yes",
                   "-o", "ConnectTimeout=10",
                   "-o", "StrictHostKeyChecking=accept-new"]
        if self.multiplexed:
            options += ["-o", "ControlMaster=auto",
                        "-o", "ControlPath=" + self.control_path,
                        "-o", "ControlPersist=%d" % self.persist]
        if self.identity_file:
            options += ["-i", os.path.expanduser(self.identity_file)]
        return options

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise BackendDisabled("ssh session is disabled; enable it explicitly first")
        if not self.host:
            raise BackendDisabled("ssh session needs a host (B3_SSH_HOST)")

    def remote_command(self, command: str) -> str:
        prefix = ""
        if self.cwd:
            prefix += "cd %s && " % shlex.quote(self.cwd)
        for key in sorted(self.env):
            prefix += "export %s=%s; " % (key, shlex.quote(self.env[key]))
        return prefix + command

    def run(self, command: str, timeout: Optional[int] = None) -> CommandResult:
        command = _check_command(command)
        self._require_enabled()
        if not _approved(self.approval, self.name, command):
            return CommandResult(self.name, command, 126, "", "not approved", approved=False)
        argv = ["ssh"] + self.ssh_options() + [self.target, self.remote_command(command)]
        result = _run_argv(argv, self.name, command, _check_timeout(timeout, self.timeout))
        if result.ok:
            text = command.strip()
            if text.startswith("cd ") and not any(c in text for c in ";&|"):
                target = text[3:].strip().strip("'\"")
                self.cwd = target if target.startswith(("/", "~")) else posixpath.normpath(
                    posixpath.join(self.cwd or "~", target))
            elif text.startswith("export ") and "=" in text:
                key, _, value = text[7:].partition("=")
                if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key.strip()):
                    self.env[key.strip()] = value.strip().strip("'\"")
        return result

    def check_master(self) -> bool:
        if not self.multiplexed or not self.host:
            return False
        argv = ["ssh", "-O", "check", "-o", "ControlPath=" + self.control_path, self.target]
        return _run_argv(argv, self.name, "check master", 15).exit_code == 0

    def close_master(self) -> None:
        if self.multiplexed and self.host:
            argv = ["ssh", "-O", "exit", "-o", "ControlPath=" + self.control_path, self.target]
            _run_argv(argv, self.name, "close master", 15)

    def sync(self, local_path: str, remote_path: str, direction: str = "up",
             delete: bool = False, timeout: Optional[int] = None) -> CommandResult:
        """Sync files with rsync when present, else scp.  Approval-gated."""
        self._require_enabled()
        if direction not in ("up", "down"):
            raise BackendError("direction must be 'up' or 'down'")
        if not local_path or not remote_path or remote_path.startswith("-"):
            raise BackendError("sync needs a local and a remote path")
        label = "sync %s %s %s" % (direction, local_path, remote_path)
        if not _approved(self.approval, self.name, label):
            return CommandResult(self.name, label, 126, "", "not approved", approved=False)
        remote = "%s:%s" % (self.target, remote_path)
        source, dest = (local_path, remote) if direction == "up" else (remote, local_path)
        if shutil.which("rsync"):
            ssh_cmd = "ssh " + " ".join(shlex.quote(o) for o in self.ssh_options())
            argv = ["rsync", "-az"]
            if delete:
                argv.append("--delete")
            argv += ["-e", ssh_cmd, source, dest]
        else:
            argv = ["scp", "-r", "-P", str(self.port),
                    "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
            if self.multiplexed:
                argv += ["-o", "ControlMaster=auto",
                         "-o", "ControlPath=" + self.control_path]
            if self.identity_file:
                argv += ["-i", os.path.expanduser(self.identity_file)]
            argv += [source, dest]
        return _run_argv(argv, self.name, label, _check_timeout(timeout, self.timeout))


__all__ = ["ContainerSession", "SSHSession", "SessionManager", "ShellSession"]


# -- audit additions: background process registry, orphan pruning --
class BackgroundRegistry:
    """Track long-running local processes started by the agent."""

    def __init__(self, approval=None):
        self.approval = approval
        self._procs: Dict[str, subprocess.Popen] = {}
        self._commands: Dict[str, str] = {}

    def start(self, name: str, command: str, cwd: Optional[str] = None) -> int:
        command = _check_command(command)
        if not _approved(self.approval, "background", command):
            raise BackendError("background command not approved")
        self.stop(name)
        os.environ.setdefault("SystemRoot", "C:\Windows") if os.name == "nt" else None; os.environ.setdefault("ComSpec", os.environ.get("SystemRoot", "C:\Windows") + "\System32\cmd.exe") if os.name == "nt" else None; proc = subprocess.Popen(command, shell=True, cwd=cwd, env={**os.environ, **({"SystemRoot": os.environ.get("SystemRoot", "C:\Windows"), "ComSpec": os.environ.get("ComSpec", os.environ.get("SystemRoot", "C:\Windows") + "\System32\cmd.exe")} if os.name == "nt" else {})},  # Hermes Windows shell env for B3 (MIT; see NOTICE.md)
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, start_new_session=(os.name != "nt"))
        self._procs[name] = proc
        self._commands[name] = command
        return proc.pid

    def poll(self, name: str) -> Optional[int]:
        proc = self._procs.get(name)
        return None if proc is None else proc.poll()

    def running(self) -> List[str]:
        return sorted(n for n, p in self._procs.items() if p.poll() is None)

    def output(self, name: str, wait: float = 0) -> str:
        proc = self._procs.get(name)
        if proc is None:
            return ""
        try:
            out, _ = proc.communicate(timeout=wait or None) if wait else ("", None)
        except subprocess.TimeoutExpired:
            return ""
        return out or ""

    def stop(self, name: str) -> bool:
        proc = self._procs.pop(name, None)
        self._commands.pop(name, None)
        if proc is None or proc.poll() is not None:
            return False
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            else:
                proc.terminate()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass
        return True

    def stop_all(self) -> None:
        for name in list(self._procs):
            self.stop(name)


def prune_orphan_containers(approval=None, keep=()) -> List[str]:
    """Remove stopped b3-managed containers not in ``keep`` (by name)."""
    if not _approved(approval, "docker-session", "prune orphan containers"):
        raise BackendError("prune not approved")
    listing = _run_argv(
        ["docker", "ps", "-a", "--filter", "label=b3.managed=true",
         "--filter", "status=exited", "--format", "{{.Names}}"],
        "docker-session", "list orphans", 30)
    if listing.exit_code != 0:
        return []
    removed = []
    for name in listing.stdout.split():
        if name in keep:
            continue
        result = _run_argv(["docker", "rm", name], "docker-session", "prune", 30)
        if result.exit_code == 0:
            removed.append(name)
    return removed


# --- Lane 8 parity hardening (original code) ---
def _scrubbed_environ():
    try:
        from .backends import scrub_env
        return scrub_env(dict(os.environ))
    except Exception:
        return dict(os.environ)


def _cap_text(text, limit=200_000):
    text = text or ""
    try:
        from .security import redact_secrets
        text = redact_secrets(text)
    except Exception:
        pass
    if len(text) > limit:
        return text[:limit] + "\n[output truncated by B3]"
    return text


_orig_run_argv = _run_argv


def _run_argv(argv, backend, command, timeout):
    saved = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(_scrubbed_environ())
        result = _orig_run_argv(argv, backend, command, timeout)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    result.stdout = _cap_text(result.stdout)
    result.stderr = _cap_text(result.stderr)
    return result


_orig_shell_start = ShellSession.start
_orig_shell_run = ShellSession.run
_orig_send_input = ShellSession.send_input
_orig_read_available = ShellSession.read_available


def _shell_start(self):
    saved = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(_scrubbed_environ())
        return _orig_shell_start(self)
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _shell_run(self, command, timeout=60):
    result = _orig_shell_run(self, command, timeout)
    result.stdout = _cap_text(result.stdout)
    result.stderr = _cap_text(result.stderr)
    # History is shown back to the model/user; keep it bounded and clean.
    self.history = [_cap_text(item, 2000) for item in self.history[-200:]]
    return result


def _send_input(self, text):
    # Typing into a live shell can run commands, so it needs the same
    # approval as run() when an approval hook is configured.
    if len(str(text)) > 10_000:
        raise BackendError("input too large for one send_input call")
    if self.approval is not None and not _approved(self.approval, "local-session", str(text)):
        raise BackendError("input not approved")
    return _orig_send_input(self, text)


def _read_available(self, wait=0.2):
    return _cap_text(_orig_read_available(self, max(0.0, min(float(wait), 60.0))))


ShellSession.start = _shell_start
ShellSession.run = _shell_run
ShellSession.send_input = _send_input
ShellSession.read_available = _read_available

_orig_container_ensure = ContainerSession.ensure_container
_orig_ssh_sync = SSHSession.sync


def _container_ensure(self):
    try:
        from .backends import guard_mounts, validate_network
        self.mounts = list(guard_mounts(self.mounts))
        self.network = validate_network(self.network)
    except BackendError:
        raise
    except Exception:
        pass
    return _orig_container_ensure(self)


def _ssh_sync(self, local_path, remote_path, delete=False):
    if str(local_path).startswith("-") or str(remote_path).startswith("-"):
        raise BackendError("sync paths must not look like options")
    return _orig_ssh_sync(self, local_path, remote_path, delete)


ContainerSession.ensure_container = _container_ensure
SSHSession.sync = _ssh_sync

# BackgroundRegistry.output() returned "" unless wait was set, and a full
# pipe could deadlock a chatty process. Drain each process in a thread.
_orig_bg_start = BackgroundRegistry.start


def _bg_start(self, name, command, cwd=None):
    if not str(name).strip() or len(str(name)) > 80:
        raise BackendError("invalid background process name")
    saved = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(_scrubbed_environ())
        pid = _orig_bg_start(self, name, command, cwd)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    buffers = getattr(self, "_buffers", None)
    if buffers is None:
        buffers = self._buffers = {}
    buffers[name] = []
    proc = self._procs.get(name)
    if proc is not None and proc.stdout is not None:
        def drain():
            try:
                for chunk in iter(lambda: proc.stdout.read(4096), ""):
                    buf = buffers.setdefault(name, [])
                    buf.append(chunk)
                    total = sum(len(part) for part in buf)
                    while total > 200_000 and len(buf) > 1:
                        total -= len(buf.pop(0))
            except (OSError, ValueError):
                pass
        threading.Thread(target=drain, daemon=True).start()
    return pid


def _bg_output(self, name, wait=0):
    proc = self._procs.get(name)
    if proc is None:
        return ""
    if wait:
        try:
            proc.wait(timeout=max(0.0, min(float(wait), 600.0)))
        except subprocess.TimeoutExpired:
            pass
    return _cap_text("".join(getattr(self, "_buffers", {}).get(name, [])))


BackgroundRegistry.start = _bg_start
BackgroundRegistry.output = _bg_output

__all__ = __all__ + ["BackgroundRegistry", "prune_orphan_containers"]


# Signature-correct wrappers (env/wait/direction must pass through).
def _run_argv(argv, backend, command, timeout, env=None):
    saved = dict(os.environ)
    try:
        scrubbed = _scrubbed_environ()
        if env:
            scrubbed.update(env)
        os.environ.clear()
        os.environ.update(scrubbed)
        result = _orig_run_argv(argv, backend, command, timeout, env=env)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    result.stdout = _cap_text(result.stdout)
    result.stderr = _cap_text(result.stderr)
    return result


def _shell_run(self, command, timeout=None):
    result = _orig_shell_run(self, command, timeout)
    result.stdout = _cap_text(result.stdout)
    result.stderr = _cap_text(result.stderr)
    self.history = [_cap_text(item, 2000) for item in self.history[-200:]]
    return result


def _send_input(self, text, wait=0.0):
    if len(str(text)) > 10_000:
        raise BackendError("input too large for one send_input call")
    if self.approval is not None and not _approved(self.approval, "local-session", str(text)):
        raise BackendError("input not approved")
    return _cap_text(_orig_send_input(self, text, wait))


def _ssh_sync(self, local_path, remote_path, direction="push", delete=False, timeout=120):
    if str(local_path).startswith("-") or str(remote_path).startswith("-"):
        raise BackendError("sync paths must not look like options")
    return _orig_ssh_sync(self, local_path, remote_path, direction, delete, timeout)


ShellSession.run = _shell_run
ShellSession.send_input = _send_input
SSHSession.sync = _ssh_sync
