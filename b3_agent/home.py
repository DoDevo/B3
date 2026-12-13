"""Familiar B3 home layout and safe migration. Original B3 code."""
from __future__ import annotations
import os
import shutil
from pathlib import Path

SUBDIRS = ("skills", "sessions", "logs", "checkpoints", "plugins")

def b3_home() -> Path:
    override = os.environ.get("B3_HOME")
    return Path(override).expanduser() if override else Path.home() / ".b3"

def ensure_home(home=None) -> Path:
    root = Path(home) if home else b3_home()
    root.mkdir(parents=True, exist_ok=True)
    for name in SUBDIRS:
        (root / name).mkdir(exist_ok=True)
    return root

def migrate_legacy_data(legacy=None, home=None) -> list:
    """Copy legacy data-dir files into ~/.b3 without overwriting."""
    root = ensure_home(home)
    if legacy is None:
        try:
            from .platform_detect import data_dir
            legacy = data_dir()
        except Exception:
            return []
    legacy = Path(legacy)
    copied = []
    if not legacy.is_dir() or legacy.resolve() == root.resolve():
        return copied
    for source in legacy.rglob("*"):
        if not source.is_file():
            continue
        target = root / source.relative_to(legacy)
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(str(target))
    return copied
