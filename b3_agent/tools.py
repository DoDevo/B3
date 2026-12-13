"""Local tools for B3: calculator, system info, files, commands."""

from __future__ import annotations

import ast
import operator
import platform as _platform
import subprocess
import sys
from pathlib import Path

from . import __version__
from .platform_detect import data_dir, detect_platform

_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_node(node):
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        return _OPERATORS[type(node.op)](
            _eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
        return _OPERATORS[type(node.op)](_eval_node(node.operand))
    raise ValueError("unsupported expression")


def calculate(expression):
    """Safely calculate a maths expression like 2+3*4 (never eval)."""
    result = _eval_node(ast.parse(expression, mode="eval"))
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return result


def system_info(info=None):
    info = info or detect_platform()
    lines = [
        "B3 version: " + __version__,
        "Device: " + info.label + " (" + info.name + ")",
        "Operating system: " + _platform.system() + " " + _platform.release(),
        "Machine: " + (_platform.machine() or "unknown"),
        "Python: " + sys.version.split()[0],
        "Data directory: " + str(data_dir(info)),
        "Working directory: " + str(Path.cwd()),
    ]
    return "\n".join(lines)


def read_text_file(path, max_chars=20000):
    """Read a text file, capped at max_chars characters."""
    target = Path(path).expanduser()
    if not target.is_file():
        raise FileNotFoundError("No such file: " + str(path))
    text = target.read_text(encoding="utf-8", errors="replace")
    if len(text) > max_chars:
        text = text[:max_chars] + "\n... [truncated]"
    return text


def run_command(command, timeout=30, max_output=4000):
    """Run a shell command with a timeout and capped output.

    Only call this after explicit human approval (see Agent /run).
    """
    try:
        completed = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return "Command timed out after " + str(timeout) + " seconds."
    output = (completed.stdout or "") + (completed.stderr or "")
    output = output.strip()
    if len(output) > max_output:
        output = output[:max_output] + "\n... [truncated]"
    if completed.returncode != 0:
        suffix = "(exit code " + str(completed.returncode) + ")"
        output = (output + "\n" + suffix).strip()
    return output or "(no output)"


def write_text_file(path, content):
    """Write a text file, creating parent folders.

    Only call this after explicit human approval (see Agent tools).
    """
    target = Path(path).expanduser()
    if target.parent and str(target.parent) not in ("", "."):
        target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(content), encoding="utf-8")
    return "Wrote " + str(len(str(content))) + " characters to " + str(target)


def list_directory(path=".", max_entries=100):
    """List a directory, folders first, capped at max_entries."""
    target = Path(path or ".").expanduser()
    if not target.is_dir():
        raise FileNotFoundError("No such directory: " + str(path))
    entries = sorted(
        target.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
    lines = []
    for entry in entries[:max_entries]:
        lines.append(entry.name + ("/" if entry.is_dir() else ""))
    if len(entries) > max_entries:
        lines.append("... and " + str(len(entries) - max_entries) + " more")
    return "\n".join(lines) if lines else "(empty directory)"
