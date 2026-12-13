# B3 Architecture

B3 is a small terminal AI agent by MD BIPLOB HOSSAIN. It is built to feel like a
professional agent product — one command to start, clear components, real model
calls, tools, memory, skills, and self-upgrade — while staying Python
standard-library only, so it runs the same on Windows, Linux, and Termux.

This document describes how B3 is arranged, how one message flows through it,
and which well-known agent-architecture patterns B3 adopts, adapts, or
 deliberately leaves out. All B3 code and writing are original.

## Design principles

1. **One entry point.** After install, the user opens any terminal and types
   `B3`. Everything else — setup, settings, model switching, upgrade — is
   reachable from inside that session.
2. **Small, separated components.** Each concern lives in one module with one
   job. The terminal UI never talks to the network directly, and the model
   client never touches the terminal.
3. **Bring your own endpoint.** B3 speaks the OpenAI-compatible chat format to
   any base URL the user configures. There is no demo mode and no bundled key:
   a reply always comes from a real API call.
4. **Local-first state.** Config, memory, skills, and sessions live in the
   user's own home folder (`~/.b3/`), in plain files the user can read, edit,
   back up, or delete.
5. **Safe by default.** Tools that change the machine ask first, secrets are
   never written to memory or skills, and upgrades keep the user's data.
6. **Standard library only.** No pip installs are needed to run B3, which keeps
   install and upgrade simple on every supported device.

## Component map

| Component | Responsibility | File |
| --- | --- | --- |
| Launcher | `B3` command shim, `python -m b3_agent`, version banner | `b3.py`, `b3_agent/__main__.py`, `b3_agent/__init__.py` |
| Terminal UI / CLI | Prompt loop, slash-command suggestions, `/settings`, `/setup`, rendering replies | `b3_agent/cli.py` |
| Agent core | One turn: build context, call the model, run requested tools, loop until a final reply | `b3_agent/agent.py` |
| Model client | OpenAI-compatible HTTP calls to any configured base URL, streaming, error handling | `b3_agent/client.py` |
| Prompt builder | System prompt from device facts, memory, active skills, and tool list | `b3_agent/prompt.py` |
| Tools | File, shell, and web tools offered to the model, with approval checks | `b3_agent/tools.py` |
| Config | Load/save `~/.b3/config.json`, environment overrides, defaults | `b3_agent/config.py` |
| Device layer | Detect Windows / Linux / Termux, shell, home, and path conventions | `b3_agent/platform_detect.py` |
| Memory | Durable facts about the user and projects, recalled into context | `b3_agent/memory.py` |
| Skills | Load `SKILL.md` playbooks, match them to a task, save new ones | `b3_agent/skills.py`, `skills/` |
| Self-improvement | Reflect after tasks, propose memory and skill updates | `b3_agent/self_improve.py` |
| Sessions | Save and resume conversation history | `b3_agent/session.py` |
| Updater | Check for a newer B3, download it, keep user data, restart cleanly | `b3_agent/updater.py` |
| Installers | Put the `B3` command on PATH per platform | `install.sh`, `install.ps1`, `install.bat` |
| Tests and CI | Unit tests and automated checks | `tests/`, `.github/workflows/` |
| Docs and examples | Architecture, first-session guide, copyable examples | `docs/`, `examples/` |
| Developer scripts | One-command local checks for contributors | `scripts/` |

The package is intentionally flat: one module per component inside
`b3_agent/`. A reader can open any file and understand that component without
chasing a deep package tree. Sub-packages should only appear when a component
genuinely outgrows one file (for example, a future `b3_agent/tools/` split by
tool family).

## Repository layout

```text
B3/
  b3.py                  small launcher at the root
  b3_agent/              the product: one module per component (see table)
  skills/                built-in SKILL.md playbooks shipped with B3
  docs/                  architecture and design notes
  examples/              copyable config, first session, skill template
  scripts/               developer check scripts (check.sh, check.ps1)
  tests/                 unit tests
  .github/workflows/     CI
  install.sh             Linux / Termux installer
  install.ps1            Windows PowerShell installer
  install.bat            Windows Command Prompt installer
  pyproject.toml         package metadata and the B3 console entry point
  .env.example           every supported environment variable, explained
  README.md              install, first run, commands, configuration
  CHANGELOG.md           release notes
  CONTRIBUTING.md        how to contribute
  SECURITY.md            security policy
  LICENSE                proprietary licence
```

User data is never stored in the repository. At runtime B3 keeps its own
folder:

```text
~/.b3/
  config.json            base URL, model, and preferences (key stays local)
  memory/                durable facts B3 has learned, as plain text
  skills/                the user's own SKILL.md playbooks
  sessions/              saved conversations
```

## Data flow: one user message

```text
Terminal
  user types:  B3
    -> launcher starts b3_agent.cli
    -> device layer detects Windows / Linux / Termux
    -> config loads (first run: /setup asks for base URL, key, model)

  user types a message (typing / shows slash-command suggestions)
    -> slash command?  handled by the CLI itself
         /settings  /setup  /model  /memory  /skills  /upgrade  /help  /exit
    -> plain message?  handed to the agent core
         prompt builder assembles:
           system instructions + device facts
           + relevant memory + matching skills + tool definitions
           + recent session history + the new message
         model client sends it to the configured base URL (real API call)
         model replies with text, or asks for a tool
           -> tool runs locally (approval first for risky actions)
           -> tool result goes back to the model; loop repeats
         final reply is rendered in the terminal
         session is saved; self-improvement may note a fact or skill
```

Two rules keep this flow clean:

- **The CLI owns the terminal.** Only `cli.py` reads keystrokes and prints.
  Slash suggestions, menus, and approvals all live there.
- **The agent owns the turn.** Only `agent.py` decides when to call the model
  again after a tool result. Tools return data; they never print or prompt.

## Device and platform layer

`platform_detect.py` answers every platform question in one place: operating
system, whether this is Termux, which shell to use, where home is, and how
paths are joined. Other modules ask it instead of checking `sys.platform`
themselves. That is what lets one codebase behave correctly in Windows
PowerShell, a Linux shell, and Termux on Android, and it is where a future
macOS or WSL distinction would be added.

Installers mirror the same split: `install.sh` for Linux and Termux,
`install.ps1` and `install.bat` for Windows. Each installer only puts the
`B3` command on PATH and points at the package; none of them contain agent
logic.

## Configuration and providers

B3 has one provider shape — an OpenAI-compatible base URL, an API key, and a
model name — so any compatible service works without provider-specific code:
OpenRouter, a hosted gateway, a company endpoint, or a local server such as
Ollama. Switching provider or model is a settings change (`/settings`,
`/setup`, or the model command), never a code change.

Settings resolve in this order, highest first:

1. Environment variables (`B3_API_KEY`, `B3_BASE_URL`, `B3_MODEL`, and the
   rest listed in `.env.example`).
2. `~/.b3/config.json`, written by `/setup` and `/settings`.
3. Built-in defaults (for example the OpenRouter base URL).

See `examples/custom-api.env.example` for ready-to-copy setups.

## Memory, skills, and self-improvement

These three components form B3's learning loop, kept deliberately simple:

- **Memory** (`memory.py`) stores short, durable facts — preferences, project
  details, names — as plain text under `~/.b3/memory/`. Relevant facts are
  recalled into the prompt; the user can view and delete them at any time.
- **Skills** (`skills.py`) are `SKILL.md` playbooks: a name, a description of
  when to use it, and step-by-step guidance. Built-in skills ship in
  `skills/`; user skills live in `~/.b3/skills/` and win on a name clash.
  A template is in `examples/write-a-skill/SKILL.md`.
- **Self-improvement** (`self_improve.py`) runs after a task: it asks whether
  anything durable was learned and, if so, proposes a memory note or a new or
  improved skill. Secrets, keys, and one-off details are never stored.

The loop is: do the work, notice what generalises, write it down in plain
files, and recall it next time. Because memory and skills are plain text,
the user always owns what B3 has learned.

## Upgrade flow

```text
B3 starts (or the user runs /upgrade)
  -> updater checks the B3 repository for a newer version
  -> if one exists, it downloads the new code beside the old install
  -> ~/.b3/ (config, memory, skills, sessions) is left untouched
  -> the B3 command now points at the new version
  -> the user is told what changed (see CHANGELOG.md)
```

Upgrades replace code only. User data, keys, and learned skills survive every
upgrade, and a failed download leaves the working version in place.

## Patterns B3 adopts, adapts, or skips

B3's arrangement follows the same broad component pattern used by larger
terminal agents (studying that pattern is how this layout was chosen), scaled
down to a standard-library-only product. No third-party code or text is used.

### Adopted

- **Separated components**: agent core, model/provider client, tools, memory,
  skills, CLI, config, scheduling/updating, docs, tests, and install scripts
  each have a named home instead of living in one large file.
- **One-command start with in-session setup**: install once, type one word,
  configure from inside with `/setup` and `/settings`.
- **Slash commands with suggestions** as the main control surface, including
  model switching without restarting.
- **Any-provider model access**: one configurable base URL and model name,
  switchable at runtime.
- **Skills as Markdown playbooks** the agent can create and improve, plus
  persistent memory recalled into context — a small learning loop.
- **Per-platform installers** (shell and PowerShell) and a documented update
  path, with an `.env.example` that explains every variable.
- **README as the front door**: install first, then first run, commands,
  configuration, and links to deeper docs.

### Adapted

- **Flat package instead of many sub-packages.** Larger agents split into
  dozens of top-level packages (gateway, providers, tools, cron, TUI, and
  more). B3 keeps one flat `b3_agent/` package with one module per component,
  which is easier to read, ship, and upgrade at B3's size.
- **Plain-file memory and skills** instead of a database or external memory
  service: readable, portable between Windows, Linux, and Termux, and easy
  to back up.
- **Terminal-only interface.** Slash suggestions and menus in the terminal
  replace a separate TUI application, keeping the standard-library promise.
- **Self-upgrade from the repository** instead of a package-manager or
  app-store channel, matching how B3 is installed.

### Deliberately skipped (for now)

- **Messaging gateways** (chat apps, email): valuable later, but each gateway
  is a product of its own and would break the small, dependency-free design.
- **Multiple terminal backends** (containers, remote sandboxes): B3 runs where
  the user runs it; approval prompts provide the safety layer.
- **Plugin marketplace and third-party skill hub**: user skills in
  `~/.b3/skills/` cover the need without supply-chain risk.
- **Voice, browser automation, and desktop control**: heavy dependencies that
  do not fit Windows + Linux + Termux with the standard library alone.
- **Sub-agent fleets and batch/research tooling**: B3 focuses on one reliable
  interactive agent first.

## Where new work should go

- A new tool: add it in `tools.py` (or a future `tools/` sub-package) and
  describe it to the model there; do not add tool logic to the CLI.
- A new provider quirk: handle it in `client.py` behind the same base-URL
  interface; do not add provider branches to the agent core.
- A new slash command: add it in `cli.py` and to the suggestion list and
  `/help` together.
- A new platform: teach `platform_detect.py` and add an installer; other
  modules should not need platform checks.
- A new built-in skill: add `skills/<name>/SKILL.md`.
- Anything user-facing: update `README.md`, and add an example under
  `examples/` when a copyable snippet helps.

---

B3 — created and maintained by MD BIPLOB HOSSAIN.
