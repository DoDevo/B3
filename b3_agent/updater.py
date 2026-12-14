"""Self-upgrade for B3.

`b3 upgrade` fetches the latest from GitHub immediately, and B3 also
checks automatically every time it opens (disable with
B3_AUTO_UPGRADE=0, --no-upgrade, or the /settings toggle).
Git-clone installs update with `git pull --ff-only` (never force,
never overwrite user work). Pip installs upgrade via pip from the
GitHub repository. Settings, .env, API key, and session survive.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from . import __version__
from .platform_detect import detect_platform

REPO_URL = "https://github.com/DoDevo/B3.git"
PIP_SOURCE = "git+" + REPO_URL
SKIP_FLAG = "B3_SKIP_AUTO_UPGRADE"


def find_repo_root(start=None):
    here = Path(start) if start else Path(__file__).resolve()
    if here.is_file():
        here = here.parent
    for folder in [here] + list(here.parents):
        # Only a real B3 clone: a pip install inside another
        # project's repo must never pull that unrelated repo.
        if ((folder / ".git").exists() and (folder / "b3.py").is_file()
                and (folder / "b3_agent" / "updater.py").is_file()):
            return folder
    return None


def git_install_instructions(info=None):
    info = info or detect_platform()
    if info.name == "windows":
        return "Install git: winget install -e --id Git.Git"
    if info.name == "termux":
        return "Install git: pkg install git"
    if info.name == "macos":
        return "Install git: xcode-select --install (or: brew install git)"
    return ("Install git: sudo apt install git  "
            "(or: sudo dnf install git / sudo pacman -S git)")


def pip_upgrade_command():
    command = [sys.executable, "-m", "pip", "install",
               "--upgrade", PIP_SOURCE]
    # Quote so the printed command still works when the Python
    # path contains spaces (common on Windows/macOS).
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    return shlex.join(command)


def _default_runner(command, cwd=None, timeout=300):
    # stdin closed and no credential prompt: an auto-check on open
    # must never hang waiting for a password/host-key answer.
    # UTF-8/replace so unicode commit subjects cannot crash decoding
    # on a legacy Windows codepage.
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    return subprocess.run(command, cwd=str(cwd) if cwd else None,
                          capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, env=env,
                          timeout=timeout)


def _run(runner, command, cwd=None, timeout=300):
    try:
        try:
            return runner(command, cwd=cwd, timeout=timeout)
        except TypeError:
            return runner(command, cwd=cwd)
    except FileNotFoundError:
        return subprocess.CompletedProcess(command, 127, "", "not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", "timed out")


def current_commit(root=None, runner=None):
    root = root or find_repo_root()
    if root is None:
        return ""
    runner = runner or _default_runner
    result = _run(runner, ["git", "rev-parse", "--short", "HEAD"], cwd=root)
    return (result.stdout or "").strip() if result.returncode == 0 else ""


def version_text(root=None, runner=None):
    commit = current_commit(root=root, runner=runner)
    text = "B3 v" + __version__
    if commit:
        text += " (commit " + commit + ")"
    return text


def _installed_version(root):
    try:
        text = (Path(root) / "b3_agent" / "__init__.py").read_text(
            encoding="utf-8")
    except OSError:
        return __version__
    match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    return match.group(1) if match else __version__


def _restart(exec_fn=None):
    os.environ[SKIP_FLAG] = "1"
    exec_function = exec_fn or os.execv
    if sys.argv and sys.argv[0].endswith(".py"):
        exec_function(sys.executable, [sys.executable] + sys.argv)
    else:
        exec_function(sys.executable, [sys.executable, "-m", "b3_agent"]
                      + sys.argv[1:])


def run_upgrade(root=None, runner=None, print_fn=print, restart=False,
                exec_fn=None, self_check_fn=None, quiet=False,
                fetch_timeout=300):
    """Fetch and update if new. quiet=True is the startup auto-check."""
    runner = runner or _default_runner
    root = Path(root) if root else find_repo_root()
    messages = []

    def say(line=""):
        messages.append(line)
        print_fn(line)

    if root is None or not (Path(root) / ".git").exists():
        if quiet:
            say("Update check: pip install - run `b3 upgrade` "
                "to upgrade from GitHub.")
            return {"status": "pip_notice", "messages": messages}
        say("B3 was not installed from a git clone, so it will "
            "upgrade with pip from GitHub.")
        say("Running: " + pip_upgrade_command())
        result = _run(runner, [sys.executable, "-m", "pip", "install",
                               "--upgrade", PIP_SOURCE])
        if result.returncode == 0:
            say("✓ B3 upgraded with pip. Restart B3 to use the new version.")
            say("Your settings, .env, API key, and session are kept.")
            return {"status": "pip", "messages": messages}
        say("✗ Pip upgrade did not finish. Run this command yourself:")
        say("  " + pip_upgrade_command())
        return {"status": "error", "messages": messages}

    git_check = _run(runner, ["git", "--version"], cwd=root)
    if git_check.returncode != 0:
        if quiet:
            say("Update check skipped: git is not installed.")
        else:
            say("✗ Git is not installed, so B3 cannot fetch updates.")
            say(git_install_instructions())
            say("Then run: b3 upgrade")
        return {"status": "git_missing", "messages": messages}

    old_version = __version__
    old_commit = current_commit(root=root, runner=runner)
    if not quiet:
        say("Current: B3 v" + old_version
            + (" (" + old_commit + ")" if old_commit else ""))
        say("Checking GitHub for updates...")

    fetch = _run(runner, ["git", "fetch", "origin"], cwd=root,
                 timeout=fetch_timeout)
    if fetch.returncode != 0:
        if quiet:
            say("Update check skipped (offline?). Opening B3 v"
                + old_version + ".")
        else:
            detail = (fetch.stderr or fetch.stdout or "").strip()[:300]
            say("✗ Could not fetch from GitHub"
                + (": " + detail if detail else "."))
            say("B3 keeps working on the current version. "
                "Check your connection and try: b3 upgrade")
        return {"status": "error", "messages": messages}

    upstream_result = _run(
        runner, ["git", "rev-parse", "--abbrev-ref",
                 "--symbolic-full-name", "@{u}"], cwd=root)
    upstream = (upstream_result.stdout or "").strip()
    if upstream_result.returncode != 0 or not upstream:
        upstream = "origin/main"
    count_result = _run(
        runner, ["git", "rev-list", "--count", "HEAD.." + upstream], cwd=root)
    try:
        new_count = int((count_result.stdout or "0").strip())
    except ValueError:
        new_count = -1
    if count_result.returncode != 0 or new_count < 0:
        # A failed comparison (missing upstream, shallow clone) is
        # not proof of being up to date.
        say("Update check skipped (could not compare with "
            + upstream + "). Opening B3 v" + old_version + "."
            if quiet else
            "✗ Could not compare with " + upstream
            + "; B3 keeps working on v" + old_version + ".")
        return {"status": "error", "messages": messages}
    if new_count == 0:
        if not quiet:
            say("✓ B3 is already up to date: v" + old_version
                + (" (" + old_commit + ")" if old_commit else "") + ".")
        return {"status": "up_to_date", "messages": messages}

    status = _run(runner, ["git", "status", "--porcelain",
                           "--untracked-files=no"], cwd=root)
    dirty = [line for line in (status.stdout or "").splitlines() if line.strip()]
    if dirty:
        if quiet:
            say("Update available, but you have local changes. "
                "Commit or stash them, then run: b3 upgrade")
        else:
            say("✗ You have uncommitted changes to tracked files, so B3 "
                "will not update and overwrite your work:")
            for line in dirty:
                say("  " + line)
            say("Commit or stash them first, then run: b3 upgrade")
            say("(.env and session data are ignored and always preserved.)")
        return {"status": "dirty", "messages": messages, "dirty": dirty}

    log_result = _run(runner, ["git", "log", "--oneline",
                               "HEAD.." + upstream], cwd=root)
    new_commits = [line for line in (log_result.stdout or "").splitlines()
                   if line.strip()]
    say("Updating B3..." if quiet
        else str(new_count) + " new update(s) arrived:")
    for line in new_commits:
        say("  " + line)
    if not quiet:
        say("Updating now (fast-forward only)...")
    pull = _run(runner, ["git", "pull", "--ff-only"], cwd=root)
    if pull.returncode != 0:
        detail = (pull.stderr or pull.stdout or "").strip()[:300]
        say("✗ Update did not finish" + (": " + detail if detail else "."))
        say("Nothing was overwritten. B3 keeps working on v"
            + old_version + ".")
        return {"status": "error", "messages": messages}

    new_version = _installed_version(root)
    new_commit = current_commit(root=root, runner=runner)
    say("✓ Updated: v" + old_version
        + (" (" + old_commit + ")" if old_commit else "")
        + " -> v" + new_version
        + (" (" + new_commit + ")" if new_commit else ""))
    if not quiet:
        say("Your settings, .env, API key, and session were kept.")
        say("Running self-check...")
    if self_check_fn is not None:
        check_code = self_check_fn()
    else:
        check = _run(runner, [sys.executable, str(Path(root) / "b3.py"),
                              "--check"], cwd=root)
        if check.stdout and not quiet:
            for line in check.stdout.splitlines():
                say(line)
        check_code = check.returncode
    if check_code == 0:
        if not quiet:
            say("✓ Self-check passed.")
    else:
        say("✗ Self-check reported a problem.")
    result = {"status": "updated", "messages": messages,
              "old_version": old_version, "new_version": new_version,
              "old_commit": old_commit, "new_commit": new_commit,
              "new_commits": new_commits}
    if restart and check_code == 0:
        say("Restarting B3...")
        _restart(exec_fn=exec_fn)
    elif restart:
        say("Not restarting into a version that failed its "
            "self-check. Fix it or roll back, then reopen B3.")
    return result


def auto_upgrade_enabled(config=None, env=None):
    env = os.environ if env is None else env
    if env.get(SKIP_FLAG) == "1":
        return False
    if str(env.get("B3_AUTO_UPGRADE", "")).strip().lower() in {
            "0", "false", "no", "off"}:
        return False
    if config is not None and not getattr(config, "auto_upgrade", True):
        return False
    return True


def auto_upgrade_check(config=None, root=None, runner=None,
                       print_fn=print, restart=True, exec_fn=None,
                       env=None, self_check_fn=None):
    """Quiet update check on every start; never blocks opening B3."""
    if not auto_upgrade_enabled(config=config, env=env):
        return {"status": "disabled", "messages": []}
    return run_upgrade(root=root, runner=runner, print_fn=print_fn,
                       restart=restart, exec_fn=exec_fn,
                       self_check_fn=self_check_fn, quiet=True,
                       fetch_timeout=10)
