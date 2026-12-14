# B3 terminal UX

B3's terminal presentation lives in two standard-library-only modules:
`b3_agent/render.py` (pure string builders: banner, status line,
context meter, prompt/input box, footer hints, slash suggestions,
spinner/thinking/tool/notice lines, Markdown, streaming) and
`b3_agent/prompt.py` (the interactive line editor and slash-command
popup). Branding is B3's own: cyan accent, `B3 ❯` prompt (`B3 >` in
the plain fallback), rounded boxes on Unicode terminals.

## What you see

- **Banner** — boxed brand line with version, a one-line hint, and
  labelled facts (model, provider, device, cwd, session, context
  meter with token counts), plus the footer key hints. Everything
  truncates to the live terminal width; a `v` prefix on the version
  is not doubled.
- **Status line** — state (`ready`, `thinking`, `tool`, `error`,
  `done`), device, provider, model, session, elapsed, context meter
  (`ctx [█████░░░░░] 50%`, yellow from 75%, red from 90%) and token
  counts (`84k/200k`). When narrow, provider drops first, then
  device, session, elapsed, and token counts; model and meter stay
  longest. It accepts keyword facts or a config object/dict.
- **Footer hints** — `/ commands · Enter send · Tab complete ·
  Esc close · Ctrl+J newline · ↑↓ history · Ctrl+C cancel ·
  Ctrl+D exit`, dropping from the right to fit the width.
- **Activity lines** — braille spinner (ASCII `-\|/` in plain mode)
  with label and elapsed, thinking line, tool lines
  (`⚙ name  detail`, `✓`/`[ok]` done, `✗`/`[x]` error), and notices.
- **Messages** — role heading (`❯ You` / `B3`) with the Markdown
  body indented two columns.

## Typing: the slash popup and editing

Typing `/` at the start of a line opens command suggestions below
the prompt. Matching is a case-insensitive prefix and stops once
arguments begin (first space).

| Key | Action |
| --- | --- |
| Up / Down, Ctrl+P / Ctrl+N | Move selection (wraps); history when no popup |
| Tab | Complete the highlighted command |
| Shift+Tab | Move selection up |
| Enter | Run the highlighted command if the text is only a prefix of it; otherwise run the text as typed (an exact command always runs as typed) |
| Esc | Close the popup; a second Esc clears the line |
| PageUp / PageDown | Jump selection; oldest/newest history without popup |
| Left / Right, Home / End | Move cursor (Home/End are line-aware) |
| Ctrl+Left / Ctrl+Right, Alt+B / Alt+F | Move by word |
| Ctrl+A / Ctrl+E, Ctrl+B / Ctrl+F | Line start/end, char left/right |
| Ctrl+U / Ctrl+K / Ctrl+W | Delete to start / to end / word before |
| Ctrl+L | Clear screen and redraw |
| Ctrl+J, Alt+Enter, Shift+Enter | Insert a newline (multi-line message) |
| Ctrl+C | Cancel the current line (shown as `^C`); the prompt returns |
| Ctrl+D | EOF on an empty line; deletes the character under the cursor otherwise |

History keeps the in-progress draft: press Up to browse, Down past
the newest entry to get your draft back. Submitted lines are
recorded once (no consecutive duplicates, capped at 500). On Unix,
bracketed paste is enabled, so pasted newlines do not submit early.
The popup window always contains the highlighted row, counts hidden
matches (`+N more`), aligns descriptions, and truncates rows to the
terminal width so a row can never wrap and corrupt the redraw.

## Colour, NO_COLOR, and plain fallback

Colour is on for a TTY unless `NO_COLOR` is set (any value, wins
over forcing), `CLICOLOR=0`, `FORCE_COLOR=0`/`false`, or
`TERM=dumb`. `FORCE_COLOR`/`CLICOLOR_FORCE` with a truthy value
forces colour on, even into a pipe. When colour is off, B3 uses its
plain ASCII fallback everywhere — `+--+` boxes, `-\|/` spinner,
`[ok]`/`[x]` markers, `B3 >` prompt — and emits no escape codes at
all, including in the slash popup. Unicode glyphs need colour on
plus a UTF-8-capable terminal; Windows Terminal, ConEmu, and
ANSICON count as Unicode despite reporting a legacy code page, and
`B3_ASCII=1` forces ASCII.

On Windows, virtual-terminal processing is enabled on both stdout
and stderr before any redraw sequences are used; if it cannot be
enabled (legacy console), the prompt falls back to plain `input()`
instead of printing raw escape codes. Non-TTY stdin/stdout also
falls back to `input()`.

## Resize

Widths are re-read from the terminal on every render and every
prompt redraw (unless a fixed width was given), so resizing
mid-edit re-wraps the input — including long and multi-line input
and the popup — without leaving ghost lines.

## Markdown and streaming

Replies render light Markdown wrapped to the live width: ATX and
setext headings, bold/italic/strikethrough, inline code (markup
inside code spans stays literal), links (`text (url)`), images as
`[image: alt]`, bullet/numbered/task lists with nesting,
blockquotes, tables, rules, and fenced code (backtick or tilde
fences, language label, long lines clipped). Unknown markup is
shown as-is rather than swallowed.

`StreamRenderer` (or `Renderer.stream()`) renders token-by-token
replies line by line: chunks may split mid-word, mid-fence, or
between CR and LF; only completed lines are emitted, a fence opened
in one chunk stays open across chunks, and `flush()` renders the
final partial line. This keeps partial Markdown from flashing
half-formatted.

## Known remaining differences from a full-screen TUI

These are deliberate for a zero-dependency, line-based CLI, or live
outside `render.py`/`prompt.py`:

- No full-screen alternate-buffer TUI, mouse support, or scrollback
  search; output stays in the terminal's own scrollback.
- No syntax highlighting inside code blocks beyond the language
  label, and no inline images; links print their URL.
- Interrupt-and-redirect while a turn is running, and wiring the
  banner/status/streaming renderer into every CLI path, belong to
  the CLI/agent loop, not these modules. The builders accept a
  config object so that wiring needs no format changes.
- Windows paste of multi-line text can still submit at the first
  newline: `msvcrt` delivers pasted keys one at a time with no
  bracketed-paste signal. Unix terminals are covered.
- Shift+Enter only inserts a newline where the terminal reports it
  distinctly (kitty/modifyOtherKeys sequences); Ctrl+J and
  Alt+Enter work everywhere.
