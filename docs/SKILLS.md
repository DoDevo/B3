# B3 skills

A **skill** is a folder with a `SKILL.md` file: a small frontmatter
block, then Markdown instructions the agent follows. Supporting files
(references, templates, scripts) may sit beside it.

```markdown
---
name: tidy-notes
description: Keep notes tidy and findable.
version: 1.0.0
tags: [notes]
---

# tidy-notes

Steps the agent should follow...
```

Installed skills live in `<data-dir>/skills/<name>/`, the same place B3
already reads user skills from. Two modules manage them:

- `b3_agent/skillhub.py` — install, list, update, remove, usage stats,
  and drafting a skill from a lesson.
- `b3_agent/skill_curator.py` — bundles, lifecycle, bundled sync,
  lockfile/ledger, quarantine/trust, and catalog taps.

## Installing

Install from a git URL or a raw `SKILL.md` URL, from a local folder or
zip, or draft one from a lesson learned in a session. Nothing fetched
is written until it validates (frontmatter, size limits, no symlinks,
risky-pattern warnings) **and** the user approves the install note.
Skills guide the agent, so only approve sources you trust.

Proposed commands (wired in the CLI):

```text
/skill install <git-or-raw-url>
/skill list
/skill search <words>        search catalog taps
/skill update [name]
/skill remove <name>
/skill enable|disable <name>
/skill inspect <name>
/skill stats                 uses and success rate per skill
/skill draft <lesson>        propose a skill from experience
```

## Catalog taps

A tap is a catalog JSON URL (a list of `{name, description, source}`
entries) with a trust tier. Several taps merge into one searchable
list; on a name clash the higher trust tier wins, and a broken tap is
reported instead of failing the merge.

```text
/skill tap add <name> <catalog-url> [trust]
/skill tap list
/skill tap remove <name>
```

## Bundles

A bundle is a named group of skills loaded together, with an optional
extra instruction. Bundles can be exported/imported as a small
YAML-style text block for sharing.

```text
/skill bundle create <name> <skill>...
/skill bundle list
/skill bundle use <name>
```

## Lifecycle (curator)

Unused skills go **stale** after 14 idle days and are **archived**
after 30 (both configurable). Archiving moves the folder to
`skills/.archive/` — it never deletes — and needs approval. Pinned
skills and built-ins are exempt. Archived skills can be restored;
using or touching a skill resets its idle clock.

```text
/skill pin|unpin <name>
/skill curate [--dry-run]
/skill archived
/skill restore <name>
```

## Bundled skills

Skills shipped with B3 sync into the data dir on startup: new ones are
copied in, previously synced ones update only if the user has not
edited them, and a bundled skill the user deleted stays deleted
(unless a forced resync is requested).

## Trust, guard, quarantine

Every skill has a trust tier: `builtin`, `trusted`, `community`
(default), or `untrusted`. A static guard scans skill files —
Markdown patterns (download-piped-to-shell, recursive deletes,
instruction-override attempts, credential paths) and a Python AST
walk (`eval`/`exec`, `os.system`, `subprocess` with `shell=True`,
network calls) — and returns `allow`, `warn`, `quarantine`, or
`block` depending on the tier. Quarantined skills move to
`skills/.quarantine/`, out of service until released with approval.

```text
/skill scan
/skill trust <name> <tier>
/skill quarantine <name> [reason]
/skill release <name>
```

## Lockfile and ledger

`skills/skills.lock.json` pins the installed set (name, version,
source, SHA-256, trust). It can be verified against disk (`ok`,
`changed`, `missing`, `unlocked`) and used to reinstall missing
skills from their recorded sources. `skills/.ledger.jsonl` is an
append-only audit trail of curation actions (installs via sync,
archives, restores, quarantine, taps, lockfile writes).

```text
/skill lock
/skill verify
/skill audit [name]
```

## Files in the skills folder

| Path | Meaning |
| --- | --- |
| `<name>/SKILL.md` | an installed skill |
| `.hub.json` | where each skill came from |
| `.usage.json` | use counts and outcomes |
| `.curator.json` | lifecycle state, bundles, taps, trust |
| `.bundled.json` | bundled-sync manifest (hashes) |
| `.ledger.jsonl` | audit trail |
| `skills.lock.json` | pinned installed set |
| `.archive/<name>/` | archived skills |
| `.quarantine/<name>/` | quarantined skills |
