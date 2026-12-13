"""Terminal prompt with live slash-command suggestions.

Typing `/` shows matching commands under the prompt as you type.
Tab completes, arrow keys move in suggestions and history,
Enter runs the line, Ctrl+C cancels it, Ctrl+D exits.

Pure filtering/completion helpers are unit-tested; the raw-mode
line editor uses termios on Linux/Termux/macOS, msvcrt on Windows,
and plain input() when stdin/stdout is not a TTY.
"""

from __future__ import annotations

import os
import sys

from .agent import COMMANDS


def filter_commands(text, commands=COMMANDS):
    """Commands matching the typed slash prefix, e.g. /mo -> /model."""
    if not text or not text.startswith("/") or " " in text:
        return []
    prefix = text.lower()
    return [(name, desc) for name, desc in commands
            if name.startswith(prefix)]


def complete(text, selected=0, commands=COMMANDS):
    """Complete the typed prefix to the selected suggestion."""
    suggestions = filter_commands(text, commands)
    if not suggestions:
        return text
    return suggestions[selected % len(suggestions)][0]


def suggestion_lines(text, selected=0, commands=COMMANDS, limit=8):
    """Formatted suggestion lines shown under the prompt."""
    suggestions = filter_commands(text, commands)
    lines = []
    for index, (name, description) in enumerate(suggestions[:limit]):
        marker = "❯" if index == selected % max(1, len(suggestions)) else " "
        lines.append("  " + marker + " " + name.ljust(12) + description)
    return lines


class Prompt:
    """One-line editor with history and slash suggestions."""

    def __init__(self, commands=COMMANDS):
        self.commands = commands
        self.history = []
        self.color = "NO_COLOR" not in os.environ

    def read_line(self, label="❯ "):
        """Read one line. Returns None on Ctrl+D / EOF (exit)."""
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            try:
                line = input(label)
            except EOFError:
                return None
            except KeyboardInterrupt:
                print()
                return ""
            self._remember(line)
            return line
        try:
            if os.name == "nt":
                return self._read_windows(label)
            return self._read_unix(label)
        except (ImportError, OSError):
            try:
                line = input(label)
            except EOFError:
                return None
            self._remember(line)
            return line

    def _remember(self, line):
        if line.strip() and (not self.history or self.history[-1] != line):
            self.history.append(line)

    # -- shared editing loop --------------------------------------------
    def _edit(self, label, get_key):
        buffer = ""
        cursor = 0
        selected = 0
        history_index = len(self.history)
        rendered = 0

        def render():
            nonlocal rendered
            suggestions = suggestion_lines(buffer, selected, self.commands)
            out = sys.stdout
            out.write("\r\x1b[K")
            shown_label = label
            if self.color:
                shown_label = "\x1b[1;36m" + label + "\x1b[0m"
            out.write(shown_label + buffer)
            for line in suggestions:
                out.write("\n\r\x1b[K\x1b[2m" + line + "\x1b[0m")
            for _ in range(rendered - len(suggestions)):
                out.write("\n\r\x1b[K")
            up = max(rendered, len(suggestions))
            if up:
                out.write("\x1b[" + str(up) + "A")
            out.write("\r")
            move = len(label) + cursor
            if move:
                out.write("\x1b[" + str(move) + "C")
            out.flush()
            rendered = len(suggestions)

        def finish(result):
            nonlocal rendered
            sys.stdout.write("\r\x1b[K" + label + buffer)
            for _ in range(rendered):
                sys.stdout.write("\n\r\x1b[K")
            if rendered:
                sys.stdout.write("\x1b[" + str(rendered) + "A")
            sys.stdout.write("\n")
            sys.stdout.flush()
            rendered = 0
            if result:
                self._remember(result)
            return result

        render()
        while True:
            try:
                key = get_key()
            except KeyboardInterrupt:
                return finish("")
            suggestions = filter_commands(buffer, self.commands)
            if key in ("ENTER", "\r", "\n"):
                return finish(buffer)
            if key == "CTRL_C":
                return finish("")
            if key == "CTRL_D":
                if not buffer:
                    return finish(None)
                continue
            if key == "TAB":
                if suggestions:
                    buffer = complete(buffer, selected, self.commands)
                    cursor = len(buffer)
                    selected = 0
            elif key == "UP":
                if suggestions:
                    selected = (selected - 1) % len(suggestions)
                elif self.history and history_index > 0:
                    history_index -= 1
                    buffer = self.history[history_index]
                    cursor = len(buffer)
            elif key == "DOWN":
                if suggestions:
                    selected = (selected + 1) % len(suggestions)
                elif history_index < len(self.history):
                    history_index += 1
                    buffer = (
                        self.history[history_index]
                        if history_index < len(self.history) else "")
                    cursor = len(buffer)
            elif key == "LEFT":
                cursor = max(0, cursor - 1)
            elif key == "RIGHT":
                cursor = min(len(buffer), cursor + 1)
            elif key == "HOME":
                cursor = 0
            elif key == "END":
                cursor = len(buffer)
            elif key == "BACKSPACE":
                if cursor > 0:
                    buffer = buffer[:cursor - 1] + buffer[cursor:]
                    cursor -= 1
                    selected = 0
            elif key == "DELETE":
                if cursor < len(buffer):
                    buffer = buffer[:cursor] + buffer[cursor + 1:]
                    selected = 0
            elif len(key) == 1 and key.isprintable():
                buffer = buffer[:cursor] + key + buffer[cursor:]
                cursor += 1
                selected = 0
                history_index = len(self.history)
            render()

    # -- Unix (Linux, Termux, macOS) --------------------------------------
    def _read_unix(self, label):
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)

        def get_key():
            char = sys.stdin.read(1)
            if char == "\x1b":
                rest = sys.stdin.read(2)
                return {
                    "[A": "UP", "[B": "DOWN", "[C": "RIGHT",
                    "[D": "LEFT", "[H": "HOME", "[F": "END",
                }.get(rest, "")
            return {
                "\r": "ENTER", "\n": "ENTER", "\t": "TAB",
                "\x7f": "BACKSPACE", "\x08": "BACKSPACE",
                "\x03": "CTRL_C", "\x04": "CTRL_D",
                "\x01": "HOME", "\x05": "END",
            }.get(char, char)

        try:
            tty.setcbreak(fd)
            return self._edit(label, get_key)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    # -- Windows ------------------------------------------------------------
    def _read_windows(self, label):
        import msvcrt

        def get_key():
            char = msvcrt.getwch()
            if char in ("\xe0", "\x00"):
                code = msvcrt.getwch()
                return {
                    "H": "UP", "P": "DOWN", "M": "RIGHT", "K": "LEFT",
                    "G": "HOME", "O": "END", "S": "DELETE",
                }.get(code, "")
            return {
                "\r": "ENTER", "\n": "ENTER", "\t": "TAB",
                "\x08": "BACKSPACE", "\x03": "CTRL_C",
                "\x04": "CTRL_D",
            }.get(char, char)

        return self._edit(label, get_key)
