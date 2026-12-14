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


# --- Lane 7 parity: Hermes-style file/search/terminal tool surface (original B3 code) ---
import difflib as _difflib
import fnmatch as _fnmatch
import os as _os
import re as _re

_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".tox", ".mypy_cache"}

def read_file(path, offset=1, limit=500):
    """Read a text file with 1-based line numbers (Hermes read_file equivalent)."""
    target = _resolve(path)
    _guard(target)
    if not target.is_file():
        return f"Error: not a file: {target}"
    raw = target.read_bytes()
    if b"\x00" in raw[:8192]:
        return f"Error: binary file ({len(raw)} bytes): {target}"
    lines = raw.decode("utf-8", errors="replace").splitlines()
    start = max(1, int(offset or 1))
    count = max(1, min(int(limit or 500), 2000))
    chunk = lines[start - 1:start - 1 + count]
    body = "\n".join(f"{start + i:6d}|{line}" for i, line in enumerate(chunk))
    note = "" if start - 1 + count >= len(lines) else f"\n[truncated: {len(lines)} lines total, next offset {start + count}]"
    return body + note

def write_file(path, content):
    """Write/overwrite a file, creating parents (Hermes write_file equivalent)."""
    target = _resolve(path)
    _guard(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = "" if content is None else str(content)
    tmp = target.with_name(target.name + ".b3tmp")
    tmp.write_text(text, encoding="utf-8")
    _os.replace(tmp, target)
    return f"Wrote {len(text.encode('utf-8'))} bytes to {target}"

def patch(path, old_string=None, new_string="", replace_all=False):
    """Exact-match edit with diff (Hermes patch replace-mode equivalent)."""
    target = _resolve(path)
    _guard(target)
    if not target.is_file():
        return f"Error: not a file: {target}"
    if not old_string:
        return "Error: old_string is required"
    before = target.read_text(encoding="utf-8", errors="replace")
    hits = before.count(old_string)
    if hits == 0:
        return "Error: old_string not found (no change made)"
    if hits > 1 and not replace_all:
        return f"Error: old_string matches {hits} places; add context or replace_all=True (no change made)"
    after = before.replace(old_string, new_string or "")
    tmp = target.with_name(target.name + ".b3tmp")
    tmp.write_text(after, encoding="utf-8")
    _os.replace(tmp, target)
    diff = "\n".join(list(_difflib.unified_diff(before.splitlines(), after.splitlines(), fromfile=str(target), tofile=str(target), lineterm=""))[:200])
    return f"Patched {target} ({hits} replacement(s))\n{diff}"

def search_files(pattern, path=".", target="content", file_glob=None, limit=50, offset=0, context=0):
    """Regex content search or filename glob (Hermes search_files equivalent)."""
    root = _resolve(path)
    _guard(root)
    limit = max(1, min(int(limit or 50), 500))
    offset = max(0, int(offset or 0))
    results = []
    if target == "files":
        for hit in sorted(root.rglob(pattern)):
            if any(part in _SKIP_DIRS for part in hit.parts):
                continue
            results.append(str(hit))
        page = results[offset:offset + limit]
        return "\n".join(page) + (f"\n[{len(results)} total]" if len(results) > offset + limit else "") or "No matches."
    try:
        regex = _re.compile(pattern)
    except _re.error as exc:
        return f"Error: invalid regex: {exc}"
    files = [root] if root.is_file() else [p for p in sorted(root.rglob("*")) if p.is_file() and not any(part in _SKIP_DIRS for part in p.parts)]
    for fp in files:
        if file_glob and not _fnmatch.fnmatch(fp.name, file_glob):
            continue
        try:
            raw = fp.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:8192] or len(raw) > 2_000_000:
            continue
        lines = raw.decode("utf-8", errors="replace").splitlines()
        for i, line in enumerate(lines):
            if regex.search(line):
                lo, hi = max(0, i - int(context or 0)), min(len(lines), i + int(context or 0) + 1)
                for j in range(lo, hi):
                    mark = ":" if j == i else "-"
                    results.append(f"{fp}{mark}{j + 1}{mark}{lines[j][:300]}")
    page = results[offset:offset + limit]
    return "\n".join(page) + (f"\n[{len(results)} total matches]" if len(results) > offset + limit else "") or "No matches."

def terminal(command, timeout=60, workdir=None):
    """Hermes terminal equivalent; delegates to the guarded run_command."""
    if workdir:
        cwd = _resolve(workdir)
        _guard(cwd)
        try:
            proc = subprocess.run(command, shell=True, cwd=str(cwd), capture_output=True, text=True, timeout=max(1, min(int(timeout or 60), 600)))
        except subprocess.TimeoutExpired:
            return f"Error: command timed out after {timeout}s"
        out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
        return (out.strip() or "(no output)") + f"\n[exit {proc.returncode}]"
    return run_command(command, timeout=timeout)

FILE_TOOL_SCHEMAS = [
    {"name": "read_file", "description": "Read a text file with line numbers; use offset/limit to paginate.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer", "default": 1}, "limit": {"type": "integer", "default": 500}}, "required": ["path"]}},
    {"name": "write_file", "description": "Create or overwrite a file with full content.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}},
    {"name": "patch", "description": "Replace an exact unique old_string with new_string; returns a diff.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "old_string": {"type": "string"}, "new_string": {"type": "string"}, "replace_all": {"type": "boolean", "default": False}}, "required": ["path", "old_string", "new_string"]}},
    {"name": "search_files", "description": "Regex content search (target=content) or filename glob (target=files).", "parameters": {"type": "object", "properties": {"pattern": {"type": "string"}, "path": {"type": "string", "default": "."}, "target": {"type": "string", "enum": ["content", "files"]}, "file_glob": {"type": "string"}, "limit": {"type": "integer", "default": 50}, "offset": {"type": "integer", "default": 0}, "context": {"type": "integer", "default": 0}}, "required": ["pattern"]}},
    {"name": "terminal", "description": "Run a shell command, optionally in workdir, with timeout.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}, "timeout": {"type": "integer", "default": 60}, "workdir": {"type": "string"}}, "required": ["command"]}},
]

def dispatch_file_tool(name, args=None):
    args = dict(args or {})
    table = {"read_file": read_file, "write_file": write_file, "patch": patch, "search_files": search_files, "terminal": terminal}
    fn = table.get(name)
    if fn is None:
        return f"Error: unknown file tool {name!r}"
    try:
        return fn(**args)
    except TypeError as exc:
        return f"Error: bad arguments for {name}: {exc}"


_SENSITIVE_NAMES = {"id_rsa", "id_ed25519", "id_ecdsa", ".netrc", "credentials", "shadow"}
_SENSITIVE_DIRS = {".ssh", ".gnupg", ".aws"}

def _resolve(path):
    p = Path(str(path or ".")).expanduser()
    return p if p.is_absolute() else (Path.cwd() / p).resolve()

def _guard(target):
    parts = set(Path(target).parts)
    if parts & _SENSITIVE_DIRS or Path(target).name in _SENSITIVE_NAMES:
        raise PermissionError(f"refusing to access credential path: {target}")
    return target
