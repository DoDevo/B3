# Memory, sessions, and learning

B3's memory/session/learning lane, modelled on the same user-facing
behaviour as Hermes Agent (original B3 code throughout).

## Memory (`b3_agent/memory.py`)

Two bounded targets are injected at session start: `memory` (agent
notes, 2,200 chars) and `user` (profile, 1,375 chars). Writes are
deduplicated, scanned for prompt injection and credentials, and saved
atomically. `add` / `replace` / `remove` work by unique substring,
`batch` applies several operations all-or-nothing, and the prompt view
can be frozen for the session (`format_for_prompt(frozen=True)`), so
mid-session writes take effect next session. Legacy bare-list
`memory.json` files and non-integer ids from older importers are
repaired on load; a corrupt file is quarantined to `.corrupt.bak`
before it is overwritten. `export_markdown` / `import_markdown` use
the §-delimited interchange format.

## Sessions (`session.py`, `persistence.py`, `search.py`)

Sessions have timestamped ids, unique sanitized titles, and
source/model/cwd/parent-lineage/pin/archive metadata. A session can
be forked, renamed, undone/redone by turn, recapped on resume, and
exported as JSON, JSONL, Markdown, HTML, redacted trace, or
prompts-only. Saving to a custom path never touches the default
store; the SQLite mirror (`state.db`, WAL) is written for the default
path or an explicit `db_path`.

`StateDB` keeps full session metadata with FTS5 message search and
Hermes search shapes: discovery (query), scroll (session + sequence
window), and browse (recent sessions). Fork, import, and
replace-messages (compression/undo) are atomic; sessions can be
pinned, archived, pruned by age, and checked with `integrity_check`.

The file search index covers `session.json`, `sessions/*.json`,
sessions inside `state.db`, and memory/profile notes. It rebuilds
itself when sources change, and queries support Unicode terms,
"quoted phrases", `OR`, and `NOT`/`-term`, with kind/source/date
filters.

## Compression (`compress.py`)

Compression triggers at a configurable fraction of the context window
(default 50%), protects the opening exchange and a recent tail, prunes
bulky old tool output first, merges the previous summary iteratively
instead of stacking summaries, supports a focus topic, and never
splits an assistant tool call from its results (orphans are dropped,
missing results are stubbed). Secrets are redacted from summaries and
summariser transcripts; an extractive local summary works offline.

## Checkpoints and undo (`checkpoints.py`)

Files are snapshotted before edits — single files, many files, or a
whole workspace (VCS/dependency directories excluded, 10 MB per-file
cap, unchanged snapshots deduplicated). `diff` previews a restore;
restoring first snapshots the current state, so it can be redone.
Retention pruning deletes stored payloads too, and a missing payload
never deletes the live file.

## Context files (`context_files.py`)

`SOUL.md` (persona) is global-only from the data directory, alongside
`USER.md`, `MEMORY.md`, and `B3.md`. Project instructions load from
the working directory and ancestors up to the git root, one type per
directory by priority: `.b3.md`/`B3.md`, `.hermes.md`/`HERMES.md`,
`AGENTS.md`, `CLAUDE.md`, `.cursorrules`/`.cursor/rules/*.mdc`.
Per-file cap is 20,000 chars with a visible truncation marker; the
total budget is allocated strongest-first. Project files are
injection-scanned and blocked by default; escaping symlinks and
binary files are refused. `ensure_context_files` seeds SOUL/USER
templates, personalities are available via `get_personality`, and
`expand_context_refs` handles `@file`, `@folder`, `@diff`, `@staged`,
and `@git:N` references (sensitive paths refused).

## Learning (`learning.py`, `self_improve.py`)

Review nudges fire by turns (memory) and tool calls (skills). Lessons
become staged proposals — memory, user-profile, or skill — that apply
nothing until approved; rejected lessons are never re-proposed, and
approved memory is written canonically through the bounded memory
store. `journey` shows the learning timeline, and the curator report
tracks skill usage and staleness. Self-improvement proposals are
secret-redacted, evaluated, applied idempotently, and rolled back if
the skill save fails. B3 never rewrites its own code.

## Backup and Hermes import (`backup.py`, `importer.py`)

A backup is one zip (config, memory, skills, sessions, state DB,
checkpoints, learning, context files) with checksums; secrets are
excluded/redacted by default in every text format, and SQLite files
are copied consistently through the backup API. Restore
pre-validates the whole archive before writing and rolls back on
failure. `verify`, `list`, `prune`, and a state-only quick snapshot
are available from the module CLI.

`import-hermes` reads a Hermes home read-only: redacted config
summary, SOUL/USER/MEMORY with § entries distilled into bounded
memory, skills, session files and `state.db` sessions (converted to
JSON and imported into B3's StateDB), cron jobs (never
auto-enabled), and named profiles. Dry-run by default; a real run
backs B3 up first and rolls back created files on failure.
