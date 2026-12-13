"""Device detection for B3.

B3 runs in Windows terminals, in WSL, on Linux, in Android Termux, and
on macOS. Each device gets its own data directory and install steps,
but on every device the command is the same: just type B3.
"""

from __future__ import annotations

import os
import platform as _platform
from dataclasses import dataclass
from pathlib import Path

LABELS = {
    "windows": "Windows terminal",
    "wsl": "Windows WSL (Linux)",
    "linux": "Linux",
    "termux": "Android Termux",
    "macos": "macOS",
    "unknown": "Unknown device",
}

# One-line installers (see scripts/bootstrap.sh and scripts/bootstrap.ps1).
BOOTSTRAP_SH = (
    "curl -fsSL https://raw.githubusercontent.com/DoDevo/B3/main/"
    "scripts/bootstrap.sh | bash"
)
BOOTSTRAP_PS1 = (
    "irm https://raw.githubusercontent.com/DoDevo/B3/main/"
    "scripts/bootstrap.ps1 | iex"
)


@dataclass(frozen=True)
class PlatformInfo:
    name: str
    label: str
    system: str
    arch: str = ""
    is_wsl: bool = False

    @property
    def is_termux(self):
        return self.name == "termux"

    @property
    def is_windows(self):
        return self.name == "windows"

    @property
    def is_macos(self):
        return self.name == "macos"

    @property
    def is_linux(self):
        return self.name in ("linux", "wsl")


def _is_termux(env):
    return bool(env.get("TERMUX_VERSION")) or "com.termux" in env.get("PREFIX", "") or os.path.isdir("/data/data/com.termux")


def _is_wsl(env, proc_version=None):
    if env.get("WSL_DISTRO_NAME") or env.get("WSL_INTEROP"):
        return True
    if proc_version is None:
        try:
            proc_version = Path("/proc/version").read_text(errors="ignore")
        except OSError:
            proc_version = ""
    text = proc_version.lower()
    return "microsoft" in text or "wsl" in text


def detect_platform(env=None, system=None, machine=None, proc_version=None):
    env = os.environ if env is None else env
    system = system or _platform.system()
    arch = (machine if machine is not None else _platform.machine()) or "unknown"
    if _is_termux(env):
        name = "termux"
    elif system == "Windows":
        name = "windows"
    elif system == "Darwin":
        name = "macos"
    elif system == "Linux":
        name = "wsl" if _is_wsl(env, proc_version) else "linux"
    else:
        name = "unknown"
    return PlatformInfo(name=name, label=LABELS[name], system=system, arch=arch, is_wsl=(name == "wsl"))


def shell_name(env=None):
    env = os.environ if env is None else env
    shell = env.get("SHELL")
    if shell:
        return Path(shell).name
    if env.get("PSModulePath"):
        return "powershell"
    if env.get("ComSpec"):
        return "cmd"
    return "unknown"


def data_dir(info=None, env=None):
    info = info or detect_platform(env=env)
    env = os.environ if env is None else env
    home = Path(env.get("HOME") or Path.home())
    if info.name == "windows":
        appdata = env.get("APPDATA")
        base = Path(appdata) if appdata else home / "AppData" / "Roaming"
        return base / "B3"
    if info.name == "macos":
        return home / "Library" / "Application Support" / "B3"
    xdg = env.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else home / ".local" / "share"
    return base / "b3"


def install_instructions(info=None):
    info = info or detect_platform()
    if info.name == "windows":
        return (
            "Windows: run this once in PowerShell:\n"
            f"  {BOOTSTRAP_PS1}\n"
            "Or from a clone: install.bat (cmd) or .\\install.ps1 (PowerShell).\n"
            "Then open a new terminal and just type: B3"
        )
    if info.name == "termux":
        return (
            "Android Termux: run this once:\n"
            f"  pkg install -y git python curl && {BOOTSTRAP_SH}\n"
            "Then just type: B3"
        )
    if info.name == "wsl":
        return (
            "Windows WSL: run this once inside your WSL terminal:\n"
            f"  {BOOTSTRAP_SH}\n"
            "Then open a new WSL terminal and just type: B3"
        )
    if info.name == "macos":
        return (
            "macOS: run this once in Terminal:\n"
            f"  {BOOTSTRAP_SH}\n"
            "Then open a new terminal and just type: B3"
        )
    return (
        "Linux: run this once:\n"
        f"  {BOOTSTRAP_SH}\n"
        "Then open a new terminal and just type: B3"
    )


def describe(info=None, env=None):
    info = info or detect_platform(env=env)
    lines = [
        f"Device: {info.label}",
        f"System: {info.system}",
        f"CPU architecture: {info.arch or 'unknown'}",
        f"Shell: {shell_name(env)}",
        f"Data directory: {data_dir(info, env)}",
    ]
    if info.is_wsl:
        lines.append("WSL: yes (Linux inside Windows)")
    lines += ["", install_instructions(info)]
    return "\n".join(lines)
