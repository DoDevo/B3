"""Device detection for B3.

B3 runs in Windows terminals, on Linux, in Android Termux, and on
macOS. Each device gets its own data directory and install steps.
"""

from __future__ import annotations

import os
import platform as _platform
from dataclasses import dataclass
from pathlib import Path

LABELS = {
    "windows": "Windows terminal",
    "linux": "Linux",
    "termux": "Android Termux",
    "macos": "macOS",
    "unknown": "Unknown device",
}


@dataclass(frozen=True)
class PlatformInfo:
    name: str
    label: str
    system: str

    @property
    def is_termux(self):
        return self.name == "termux"

    @property
    def is_windows(self):
        return self.name == "windows"


def _is_termux(env):
    if env.get("TERMUX_VERSION"):
        return True
    if "com.termux" in env.get("PREFIX", ""):
        return True
    return os.path.isdir("/data/data/com.termux")


def detect_platform(env=None, system=None):
    """Detect the current device: windows, linux, termux, or macos."""
    env = os.environ if env is None else env
    system = _platform.system() if system is None else system
    if _is_termux(env):
        name = "termux"
    elif system == "Windows":
        name = "windows"
    elif system == "Darwin":
        name = "macos"
    elif system == "Linux":
        name = "linux"
    else:
        name = "unknown"
    return PlatformInfo(name=name, label=LABELS[name], system=system or name)


def data_dir(info=None, env=None):
    """Per-device directory for B3 session data."""
    info = info or detect_platform(env=env)
    env = os.environ if env is None else env
    home = Path(env.get("HOME") or Path.home())
    if info.name == "windows":
        base = Path(env.get("APPDATA") or home / "AppData" / "Roaming")
        return base / "B3"
    if info.name == "macos":
        return home / "Library" / "Application Support" / "B3"
    base = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
    return base / "b3"


def install_instructions(info=None):
    """Install steps written for one specific device."""
    info = info or detect_platform()
    clone = "git clone https://github.com/DoDevo/B3.git"
    if info.name == "windows":
        return "\n".join([
            "Install B3 on Windows (PowerShell):",
            "  " + clone,
            "  cd B3",
            "  powershell -ExecutionPolicy Bypass -File .\\install.ps1",
            "  b3",
            "Requires Python 3.10+. The installer creates a b3 command",
            "and adds it to your user PATH.",
        ])
    if info.name == "termux":
        return "\n".join([
            "Install B3 on Android Termux:",
            "  pkg update && pkg install -y python git",
            "  " + clone,
            "  cd B3",
            "  bash install.sh",
            "  b3",
            "The installer detects Termux and puts the b3 launcher in $PREFIX/bin.",
        ])
    if info.name == "macos":
        return "\n".join([
            "Install B3 on macOS:",
            "  " + clone,
            "  cd B3",
            "  bash install.sh",
            "  python3 b3.py",
            "Requires Python 3.10+ (python3 --version).",
        ])
    return "\n".join([
        "Install B3 on Linux:",
        "  " + clone,
        "  cd B3",
        "  bash install.sh",
        "  b3",
        "Requires Python 3.10+. The installer creates ~/.local/bin/b3.",
    ])


def describe(info=None, env=None):
    info = info or detect_platform(env=env)
    lines = [
        "Device: " + info.label + " (" + info.name + ")",
        "System: " + info.system,
        "Data directory: " + str(data_dir(info, env=env)),
        "",
        install_instructions(info),
    ]
    return "\n".join(lines)
