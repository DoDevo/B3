"""Interactive line editor for B3 with a slash-command popup.

Typing ``/`` at the start of a line opens command suggestions below the
prompt, the way familiar agent CLIs behave:

- Up/Down (or Ctrl+P/Ctrl+N) move the selection, wrapping around
- Tab completes the highlighted command; Shift+Tab moves up
- Enter runs the highlighted command when the typed text is only a
  prefix of it, and runs the typed text as-is otherwise
- Esc closes the popup (a second Esc clears the line)
- typing, Backspace, or Delete re-filters the list live

Editing follows readline habits: Left/Right/Home/End, Ctrl+Left/Right
or Alt+B/Alt+F by word, Ctrl+A/E, Ctrl+U/K/W, Ctrl+L to clear the
screen, Up/Down history with the in-progress draft preserved, and
Alt+Enter / Shift+Enter for a multi-line message; a bare LF
(web-terminal Enter, indistinguishable from Ctrl+J) submits like
Enter. Ctrl+C
cancels the current line (returns ``""``); Ctrl+D on an empty line is
EOF, and deletes the character under the cursor otherwise. Bracketed
paste is honoured on Unix so pasted newlines do not submit early.

The editor is standard-library only: ``termios``/``tty`` on Unix,
``msvcrt`` on Windows (with virtual-terminal processing enabled for
the redraw sequences). Non-TTY stdin/stdout falls back to ``input()``.
Colour follows :func:`b3_agent.render.supports_color`, so ``NO_COLOR``
removes every colour code from the popup while keeping the marker.
Redraws re-read the terminal width each time, so resizing mid-edit
re-wraps the input and popup instead of leaving ghost lines.
"""

from __future__ import annotations

import os
import sys
from typing import List, Optional, Sequence, Tuple, Union

# Popup suggestions use the canonical core list, not the full COMMANDS
# registry (aliases/advanced stay in /help and dispatch). Adapted from
# Hermes Agent (MIT License; see NOTICE.md), renamed for B3.
from .agent import SLASH_COMMANDS
from .render import (
    enable_windows_vt,
    strip_ansi,
    supports_color,
    supports_unicode,
    terminal_width,
    truncate,
    visible_width,
)

__all__ = [
    "Prompt",
    "LineEditor",
    "filter_commands",
    "complete",
    "suggestion_lines",
    "decode_csi",
    "decode_windows_key",
]

Command = Tuple[str, str]
Key = Union[str, Tuple[str, str]]


def _display_name(name: str) -> str:
    name = str(name).strip()
    return name if name.startswith("/") else "/" + name.lstrip("/")


def filter_commands(text: str, commands: Sequence[Command] = SLASH_COMMANDS) -> List[Command]:
    """Commands matching a ``/prefix`` being typed (case-insensitive).

    Only a slash at the very start with no space or newline yet opens
    the popup; once arguments begin, suggestions stop.
    """
    if not text.startswith("/") or " " in text or "\n" in text:
        return []
    prefix = text.lower()
    matches, seen = [], set()
    for item in commands or []:
        try:
            name, description = item[0], item[1]
        except (TypeError, IndexError, KeyError):
            continue
        shown = _display_name(name)
        if shown.lower().startswith(prefix) and shown.lower() not in seen:
            seen.add(shown.lower())
            matches.append((shown, str(description or "")))
    return matches


def complete(text: str, selected: int = 0,
             commands: Sequence[Command] = SLASH_COMMANDS) -> str:
    """Complete ``text`` to the selected matching command, if any."""
    matches = filter_commands(text, commands)
    if not matches:
        return text
    return matches[selected % len(matches)][0]


def suggestion_lines(text: str, selected: int = 0,
                     commands: Sequence[Command] = SLASH_COMMANDS,
                     limit: int = 8, width: Optional[int] = None,
                     marker: str = "❯") -> List[str]:
    """Popup rows for ``text``; the window always shows the selection.

    Rows are truncated to the terminal width (minus one column, so a
    row can never wrap and corrupt the redraw), long command names get
    a wider column, and hidden matches are counted on a final row.
    """
    matches = filter_commands(text, commands)
    if not matches:
        return []
    limit = max(1, int(limit or 8))
    selected %= len(matches)
    start = min(max(0, selected - limit // 2), max(0, len(matches) - limit))
    window = matches[start:start + limit]
    room = max(10, (width or terminal_width()) - 1)
    name_width = min(20, max(len(name) for name, _ in window))
    lines = []
    for offset, (name, description) in enumerate(window):
        pointer = marker if start + offset == selected else " "
        row = pointer + " " + name.ljust(name_width)
        description = " ".join(str(description).split())
        if description:
            row += " " * 2 + description
        lines.append(truncate(row.rstrip(), room))
    hidden = len(matches) - len(window)
    if hidden > 0:
        lines.append(" " * 2 + f"+{hidden} more")
    return lines


class LineEditor:
    """Pure editing state machine; feed it key names, read the result.

    ``handle`` returns ``"submit"``, ``"cancel"``, ``"eof"``,
    ``"clear"`` (redraw on a cleared screen), or None to keep editing.
    Keys are single characters for typed text, ``("paste", text)`` for
    a paste, and names such as ``"enter"``, ``"tab"``, ``"esc"``,
    ``"up"``, ``"ctrl-c"``, ``"ctrl-d"``, ``"alt-enter"``.
    """

    def __init__(self, commands: Sequence[Command] = SLASH_COMMANDS,
                 history: Optional[List[str]] = None):
        self.commands = commands
        self.history = history if history is not None else []
        self.buffer = ""
        self.cursor = 0
        self.selected = 0
        self.dismissed = False
        self._history_index: Optional[int] = None
        self._draft = ""

    @property
    def matches(self) -> List[Command]:
        return [] if self.dismissed else filter_commands(self.buffer, self.commands)

    def _changed(self) -> None:
        self.selected = 0
        self.dismissed = False
        self._history_index = None

    def _insert(self, text: str) -> None:
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " " * 4)
        text = "".join(ch for ch in text if ch == "\n" or ch.isprintable())
        if not text:
            return
        self.buffer = self.buffer[:self.cursor] + text + self.buffer[self.cursor:]
        self.cursor += len(text)
        self._changed()

    def _set(self, text: str) -> None:
        self.buffer = text
        self.cursor = len(text)
        self.selected = 0
        self.dismissed = False

    def _word_left(self) -> int:
        index = self.cursor
        while index > 0 and not self.buffer[index - 1].isalnum():
            index -= 1
        while index > 0 and self.buffer[index - 1].isalnum():
            index -= 1
        return index

    def _word_right(self) -> int:
        index, end = self.cursor, len(self.buffer)
        while index < end and not self.buffer[index].isalnum():
            index += 1
        while index < end and self.buffer[index].isalnum():
            index += 1
        return index

    def _history_move(self, step: int) -> None:
        if not self.history:
            return
        if self._history_index is None:
            if step > 0:
                return
            self._draft = self.buffer
            self._history_index = len(self.history) - 1
        else:
            self._history_index += step
            if self._history_index >= len(self.history):
                self._history_index = None
                self._set(self._draft)
                return
            self._history_index = max(0, self._history_index)
        index = self._history_index
        self._set(self.history[index])
        self._history_index = index

    def handle(self, key: Key) -> Optional[str]:
        if isinstance(key, tuple):
            if key and key[0] == "paste" and len(key) > 1:
                self._insert(str(key[1]))
            return None
        matches = self.matches
        if key in ("enter", "ctrl-m"):
            if matches and not any(
                    name.lower() == self.buffer.lower() for name, _ in matches):
                self._set(complete(self.buffer, self.selected, self.commands))
            text = self.buffer.strip()
            if text and (not self.history or self.history[-1] != self.buffer):
                self.history.append(self.buffer)
                del self.history[:-500]
            return "submit"
        if key in ("ctrl-c",):
            self.buffer, self.cursor = "", 0
            self._changed()
            return "cancel"
        if key in ("ctrl-d", "ctrl-z"):
            if not self.buffer:
                return "eof"
            if self.cursor < len(self.buffer):
                self.buffer = self.buffer[:self.cursor] + self.buffer[self.cursor + 1:]
                self._changed()
            return None
        if key == "esc":
            if matches:
                self.dismissed = True
            elif self.buffer:
                self._set("")
            return None
        if key == "tab":
            if matches:
                self._set(complete(self.buffer, self.selected, self.commands))
            return None
        if key == "shift-tab":
            if matches:
                self.selected = (self.selected - 1) % len(matches)
            return None
        if key in ("up", "ctrl-p"):
            if matches:
                self.selected = (self.selected - 1) % len(matches)
            else:
                self._history_move(-1)
            return None
        if key in ("down", "ctrl-n"):
            if matches:
                self.selected = (self.selected + 1) % len(matches)
            else:
                self._history_move(1)
            return None
        if key in ("pageup", "pagedown"):
            step = -8 if key == "pageup" else 8
            if matches:
                self.selected = max(0, min(len(matches) - 1, self.selected + step))
            elif self.history:
                if self._history_index is None:
                    self._draft = self.buffer
                self._history_index = 0 if step < 0 else len(self.history) - 1
                index = self._history_index
                self._set(self.history[index])
                self._history_index = index
            return None
        if key in ("left", "ctrl-b"):
            self.cursor = max(0, self.cursor - 1)
        elif key in ("right", "ctrl-f"):
            self.cursor = min(len(self.buffer), self.cursor + 1)
        elif key == "ctrl-left":
            self.cursor = self._word_left()
        elif key == "ctrl-right":
            self.cursor = self._word_right()
        elif key in ("home", "ctrl-a"):
            line_start = self.buffer.rfind("\n", 0, self.cursor) + 1
            self.cursor = line_start if self.cursor > line_start else 0
        elif key in ("end", "ctrl-e"):
            line_end = self.buffer.find("\n", self.cursor)
            self.cursor = len(self.buffer) if line_end < 0 else line_end
        elif key == "backspace":
            if self.cursor > 0:
                self.buffer = self.buffer[:self.cursor - 1] + self.buffer[self.cursor:]
                self.cursor -= 1
                self._changed()
        elif key == "delete":
            if self.cursor < len(self.buffer):
                self.buffer = self.buffer[:self.cursor] + self.buffer[self.cursor + 1:]
                self._changed()
        elif key == "ctrl-u":
            self.buffer, self.cursor = self.buffer[self.cursor:], 0
            self._changed()
        elif key == "ctrl-k":
            self.buffer = self.buffer[:self.cursor]
            self._changed()
        elif key == "ctrl-w":
            index = self.cursor
            while index > 0 and self.buffer[index - 1] in " \n":
                index -= 1
            while index > 0 and self.buffer[index - 1] not in " \n":
                index -= 1
            self.buffer = self.buffer[:index] + self.buffer[self.cursor:]
            self.cursor = index
            self._changed()
        elif key == "ctrl-l":
            return "clear"
        elif key in ("ctrl-j", "alt-enter", "shift-enter", "newline"):
            self._insert("\n")
        elif len(key) == 1 and key.isprintable():
            self._insert(key)
        return None


# ---------------------------------------------------------------------------
# Key decoding (pure, so every sequence is testable)
# ---------------------------------------------------------------------------

_CTRL_KEYS = {
    "\x01": "ctrl-a", "\x02": "ctrl-b", "\x03": "ctrl-c",
    "\x04": "ctrl-d", "\x05": "ctrl-e", "\x06": "ctrl-f",
    "\x0b": "ctrl-k", "\x0c": "ctrl-l", "\x0e": "ctrl-n",
    "\x10": "ctrl-p", "\x15": "ctrl-u", "\x17": "ctrl-w",
    "\x1a": "ctrl-z",
}


def decode_csi(params: str, final: str) -> str:
    """Name a CSI sequence: ``decode_csi('1;5', 'C') == 'ctrl-right'``."""
    parts = params.split(";") if params else []
    code = parts[0] if parts and parts[0].isdigit() else ""
    modifier = parts[1] if len(parts) > 1 else ""
    if final in "ABCDHF":
        names = {"A": "up", "B": "down", "C": "right", "D": "left",
                 "H": "home", "F": "end"}
        if modifier in ("5", "6") and final in "CD":
            return "ctrl-" + names[final]
        if modifier == "2" and final in "AB":
            return "pageup" if final == "A" else "pagedown"
        return names[final]
    if final == "Z":
        return "shift-tab"
    if final == "~":
        if code == "200":
            return "paste-start"
        if code == "201":
            return "paste-end"
        if code == "27" and len(parts) > 2 and parts[2] == "13":
            return "shift-enter"
        return {"1": "home", "7": "home", "4": "end", "8": "end",
                "2": "insert", "3": "delete", "5": "pageup",
                "6": "pagedown"}.get(code, "ignore")
    if final == "u":  # kitty / modifyOtherKeys style
        if code == "13":
            return "shift-enter" if modifier == "2" else "enter"
        if code == "27":
            return "esc"
        if code == "9":
            return "shift-tab" if modifier == "2" else "tab"
    return "ignore"


def decode_windows_key(first: str, second: Optional[str] = None) -> str:
    """Name an ``msvcrt.getwch`` key (``second`` after ``\\x00``/``\\xe0``)."""
    if first in ("\x00", "\xe0"):
        return {"H": "up", "P": "down", "K": "left", "M": "right",
                "G": "home", "O": "end", "S": "delete", "I": "pageup",
                "Q": "pagedown", "s": "ctrl-left", "t": "ctrl-right",
                "\x8d": "ctrl-up", "\x91": "ctrl-down"}.get(second or "", "ignore")
    if first == "\r":
        return "enter"
    if first == "\n":  # LF: web-terminal Enter (was Ctrl+J newline)
        return "enter"
    if first == "\t":
        return "tab"
    if first in ("\x08", "\x7f"):
        return "backspace"
    if first == "\x1b":
        return "esc"
    return _CTRL_KEYS.get(first, first if first.isprintable() else "ignore")


def _layout(label: str, buffer: str, cursor: int, width: int):
    """Physical rows for the input, plus the cursor's row and column.

    Long and multi-line input wraps exactly as the terminal would, so
    the redraw can move up the right number of rows at any width.
    """
    width = max(10, int(width))
    label_width = visible_width(label)
    continuation = " " * label_width
    segments = []  # (prefix, start, end)
    offset = 0
    for logical in buffer.split("\n"):
        start, end = offset, offset + len(logical)
        prefix = label if not segments else continuation
        pos = start
        while True:
            room = max(1, width - visible_width(prefix) - 1)
            take, used = pos, 0
            while take < end and used + visible_width(buffer[take]) <= room:
                used += visible_width(buffer[take])
                take += 1
            if take == pos and pos < end:  # one wide char in a tiny width
                take = pos + 1
            segments.append((prefix, pos, take))
            if take >= end:
                break
            prefix, pos = continuation, take
        offset = end + 1
    lines = [prefix + buffer[start:end] for prefix, start, end in segments]
    for row, (prefix, start, end) in enumerate(segments):
        wrapped = row + 1 < len(segments) and segments[row + 1][1] == end \
            and end < len(buffer) and buffer[end] != "\n"
        if start <= cursor < end or (cursor == end and not wrapped):
            column = visible_width(prefix) + visible_width(buffer[start:cursor])
            return lines, row, column
    prefix, start, _end = segments[-1]
    return lines, len(segments) - 1, visible_width(prefix) + visible_width(buffer[start:])


class Prompt:
    """Reads one (possibly multi-line) message from the terminal."""

    def __init__(self, commands: Sequence[Command] = SLASH_COMMANDS,
                 history: Optional[List[str]] = None,
                 color: Optional[bool] = None):
        self.commands = commands
        self.history = history if history is not None else []
        self.color = supports_color(sys.stdout) if color is None else bool(color)
        self.unicode = self.color and supports_unicode(sys.stdout)

    # -- public -----------------------------------------------------------
    def read_line(self, label: str = "❯ ") -> Optional[str]:
        """Return the submitted line; ``""`` on Ctrl+C, EOFError on Ctrl+D."""
        if not self.unicode:
            label = label.replace("❯", ">")
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return self._fallback(label)
        if os.name == "nt" and not enable_windows_vt():
            return self._fallback(label)  # legacy console: no redraw codes
        try:
            return self._edit(label)
        except EOFError:
            return None

    def _fallback(self, label: str) -> Optional[str]:
        try:
            text = input(strip_ansi(label))
        except EOFError:
            return None
        if text.strip() and (not self.history or self.history[-1] != text):
            self.history.append(text)
        return text

    # -- rendering ----------------------------------------------------------
    def _paint_label(self, label: str) -> str:
        return f"\x1b[1;36m{label}\x1b[0m" if self.color else label

    def _draw(self, editor: LineEditor, label: str, previous_row: int,
              final: str = "") -> int:
        width = terminal_width(sys.stdout)
        lines, row, column = _layout(label, editor.buffer, editor.cursor, width)
        shown = [self._paint_label(lines[0])] + lines[1:]
        if not final:
            marker = "❯" if self.unicode else ">"
            for line in suggestion_lines(editor.buffer, editor.selected,
                                         self.commands, width=width,
                                         marker=marker) \
                    if not editor.dismissed else []:
                if self.color:
                    code = "1;36" if line.startswith(marker) else "2"
                    line = f"\x1b[{code}m{line}\x1b[0m"
                shown.append(line)
        out = "\r"
        if previous_row:
            out += f"\x1b[{previous_row}A"
        out += "\x1b[J" + "\r\n".join(shown)
        if final:
            out += final + "\r\n"
            sys.stdout.write(out)
            sys.stdout.flush()
            return 0
        up = len(shown) - 1 - row
        if up:
            out += f"\x1b[{up}A"
        out += "\r"
        if column:
            out += f"\x1b[{column}C"
        sys.stdout.write(out)
        sys.stdout.flush()
        return row

    # -- key input ------------------------------------------------------------
    def _get_key_windows(self) -> Key:
        import msvcrt

        try:
            first = msvcrt.getwch()
        except KeyboardInterrupt:
            return "ctrl-c"
        if first in ("\x00", "\xe0"):
            return decode_windows_key(first, msvcrt.getwch())
        return decode_windows_key(first)

    def _readable(self, timeout: float) -> bool:
        import select

        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        return bool(ready)

    def _get_key_unix(self) -> Key:
        char = sys.stdin.read(1)
        if char == "":
            return "ctrl-d"
        if char in ("\r", "\n"):
            # CR and bare LF both submit. Web terminals send LF for Enter
            # (indistinguishable from Ctrl+J); bracketed paste is handled
            # separately, so pasted newlines do not submit early.
            return "enter"
        if char == "\t":
            return "tab"
        if char in ("\x7f", "\x08"):
            return "backspace"
        if char != "\x1b":
            return _CTRL_KEYS.get(char, char if char.isprintable() else "ignore")
        # Esc alone must not block: only treat it as a sequence leader
        # when more bytes are already on their way.
        if not self._readable(0.03):
            return "esc"
        second = sys.stdin.read(1)
        if second == "[":
            params = ""
            while self._readable(0.03):
                char = sys.stdin.read(1)
                if "@" <= char <= "~":
                    key = decode_csi(params, char)
                    return self._read_paste() if key == "paste-start" else key
                params += char
            return "ignore"
        if second == "O":
            final = sys.stdin.read(1) if self._readable(0.03) else ""
            return decode_csi("", final) if final else "ignore"
        if second in ("\r", "\n"):
            return "alt-enter"
        if second in ("\x7f", "\x08"):
            return "ctrl-w"
        if second == "b":
            return "ctrl-left"
        if second == "f":
            return "ctrl-right"
        return "ignore"

    def _read_paste(self) -> Key:
        text = ""
        while not text.endswith("\x1b[201~"):
            char = sys.stdin.read(1)
            if char == "":
                break
            text += char
        return ("paste", text[:-6] if text.endswith("\x1b[201~") else text)

    # -- main loop -------------------------------------------------------------
    def _edit(self, label: str) -> str:
        editor = LineEditor(self.commands, self.history)
        get_key = self._get_key_windows if os.name == "nt" else self._get_key_unix
        restore = None
        if os.name != "nt":
            import termios
            import tty

            fd = sys.stdin.fileno()
            restore = termios.tcgetattr(fd)
            tty.setcbreak(fd)
            sys.stdout.write("\x1b[?2004h")  # bracketed paste on
        row = 0
        try:
            row = self._draw(editor, label, 0)
            while True:
                try:
                    key = get_key()
                except KeyboardInterrupt:
                    key = "ctrl-c"
                except EOFError:
                    key = "ctrl-d"
                action = editor.handle(key)
                if action == "submit":
                    self._draw(editor, label, row, final=" ")
                    return editor.buffer
                if action == "cancel":
                    self._draw(editor, label, row, final="^C")
                    return ""
                if action == "eof":
                    self._draw(editor, label, row, final=" ")
                    raise EOFError
                if action == "clear":
                    sys.stdout.write("\x1b[2J\x1b[H")
                    row = 0
                row = self._draw(editor, label, row)
        finally:
            if restore is not None:
                import termios

                sys.stdout.write("\x1b[?2004l")
                sys.stdout.flush()
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, restore)
