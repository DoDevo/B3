# B3 skills & memory — easy guide

Each skill is a folder here with a `SKILL.md`:

```markdown
---
name: code-review
description: Review a diff for bugs, risks and missing tests.
---

1. Read the whole diff first.
2. List findings by severity.
3. Suggest the smallest fix.
```

Keep the description to one short sentence (it powers search), give the
body numbered steps, and use a `kebab-case` name. Names are forgiving:
`Code Review`, `code_review` and `code-review` all resolve to the same
skill, and a unique prefix (`code-rev`) works too. A mistyped name gets
"did you mean" suggestions instead of a silent failure.

## `/skills` commands

| Command | What it does |
| --- | --- |
| `/skills` | List skills |
| `/skills search <words>` | Fuzzy search (alias: `find`) |
| `/skills show <name>` | Show one skill (alias: `info`) |
| `/skills use <name>` | Activate a skill |
| `/skills create <name>` | New skill — validated, asks first |
| `/skills rollback <name>` | Restore the previous version — asks first |
| `/skills stats` | Usage counts |
| `/skills improve` | Self-improvement proposals (see below) |
| `/skills help` | Full help text |

Bare words (`/skills review`) are treated as a search. In code:
`parse_skills_command`, `resolve_skill`, `suggest_skills` and
`validate_skill_draft` in `b3_agent/skills.py` implement this.

## `/memory` commands

| Command | What it does |
| --- | --- |
| `/memory` | Recent entries |
| `/memory add <text>` | Remember something (alias: `remember`, `note`) |
| `/memory add user: <text>` | Remember a profile fact (`me:`/`profile:` work too) |
| `/memory search <words>` | Find entries (alias: `find`, `recall`) |
| `/memory forget <id\|words>` | Forget matching entries — empty forgets nothing |
| `/memory stats` / `/memory export` | Counts / Markdown export |
| `/memory clear [user\|memory]` | Clear a target — asks first |
| `/memory improve` | Self-improvement proposals (see below) |

In code: `parse_memory_command` and `MEMORY_HELP` in
`b3_agent/memory.py` implement this.

## Self-improvement is approval-gated

`propose_skill_improvements()` and `propose_memory_improvements()` are
**read-only**: they report duplicates, near-duplicates, missing
descriptions, unused skills, overlong entries and unsafe memory, each
as a `pending` proposal with `requires_approval: true`.

Nothing changes until a human approves and the caller passes
`approved=True` to `apply_skill_proposal()` /
`apply_memory_proposal()`. Even then, only safe mechanical fixes run
automatically (exact-duplicate memory removal; skill saves with a
backup for rollback). Merges, splits, renames and deletions always stay
manual. There is no auto-apply path.
