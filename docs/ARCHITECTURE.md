# B3 Architecture

B3 is a small terminal AI agent by MD BIPLOB HOSSAIN. It is built to feel like a
professional agent product — one command to start, clear components, real model
calls, tools, memory, skills, and self-upgrade — while staying Python
standard-library only, so it runs on Windows, Linux, and Termux (and macOS).

This document describes how B3 is arranged, how one message flows through it,
and which well-known agent-architecture patterns B3 adopts, adapts, or
deliberately leaves out. All B3 code and writing are original.

## Design principles

1. **One entry point.** After install, the user opens any terminal and types
   `B3`. Setup, settings, model switching, and upgrade are reachable from
   inside that session, and non-interactive forms exist too (`B3 --ask`,
   `B3 --check`, `B3 upgrade`).
2. **Small, separated components.** Each concern lives in one module with one
   job. The terminal UI never talks to the network directly, and the model
   client never touches the terminal.
3. **Bring your own endpoint.** B3 speaks the OpenAI-compatible chat format to
   any base URL the user configures. There is no demo mode and no bundled key:
   a reply always comes from a real API call (`/ping` proves the connection).
4. **Local-first state.** Config, memory, skills, lessons, and sessions live
   in the user's own folders, in plain files the user can read, edit, back
   up, or delete.
5. **Safe by default.** Tools that change the machine ask first, secrets are
   never written to memory or skills, and upgrades keep the user's data.
6. **Standard library only.** No pip installs are needed to run B3, which keeps
   install and upgrade simple on every supported device.

## Component map

| Component | Responsibility | File |
| --- | --- | --- |
| Launcher | `B3` command, `python -m b3_agent`, flags such as `--check`, `--ask`, `--platform` | `b3.py`, `b3_agent/__main__.py`, `b3_agent/__init__.py` |
| Terminal UI / CLI | Prompt loop, slash-command suggestions, `/settings`, `/setup`, rendering replies | `b3_agent/cli.py` |
| Agent core | One turn: build context, call the model, run requested tools, loop until a final reply | `b3_agent/agent.py` |
| Model client | OpenAI-compatible HTTP calls to any configured base URL, streaming, errors | `b3_agent/client.py` |
| Prompt builder | System prompt from device facts, memory, active skills, and tool list | `b3_agent/prompt.py` |
| Tools | File, shell, and web tools offered to the model, with approval checks | `b3_agent/tools.py` |
| Config | Load/save `.env` settings, environment overrides, defaults | `b3_agent/config.py` |
| Device layer | Detect Windows / Linux / Termux / macOS, shell, home, data folder | `b3_agent/platform_detect.py` |
| Memory | Durable facts about the user and projects, recalled into context | `b3_agent/memory.py` |
| Skills | Load `SKILL.md` playbooks, match them to a task, save new ones | `b3_agent/skills.py`, `skills/` |
| Self-improvement | Lessons after tasks, skill improvement with approval and rollback | `b3_agent/self_improve.py` |
| Sessions | Save and resume conversation history (`/save`, `/sessions`, `--continue`) | `b3_agent/session.py` |
| Updater | Quiet update check on open, fast-forward upgrade, keep user data | `b3_agent/updater.py` |
| Installers | Put the `B3` command on PATH per platform | `install.sh`, `install.ps1`, `install.bat` |
| Tests and CI | Unit tests (network mocked) and automated checks | `tests/`, `.github/workflows/` |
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
  install.sh             Linux / Termux / macOS installer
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

User data is kept apart from the code. Settings live in the install folder's
`.env` file (never committed), and learned data lives in a per-user data
folder chosen by the device layer, for example:

```text
Windows   %APPDATA%\B3\        memory.json, sessions, skills, lessons
Linux     ~/.local/share/b3/   memory.json, sessions, skills, lessons
Termux    ~/.local/share/b3/   (under the Termux home directory)
macOS     ~/Library/Application Support/B3/
```

## Data flow: one user message

```text
Terminal
  user types:  B3
    -> launcher starts b3_agent.cli
    -> device layer detects Windows / Linux / Termux / macOS
    -> updater quietly checks for a newer B3 (offline never blocks opening)
    -> config loads (first run: setup asks for provider, base URL, key, model)

  user types a message (typing / shows slash-command suggestions)
    -> slash command?  handled by the CLI itself, for example
         /settings  /setup  /model  /ping  /memory  /skills  /learn
         /lessons  /improve  /save  /sessions  /skill  /usage  /upgrade
    -> plain message?  handed to the agent core
         prompt builder assembles:
           system instructions + device facts
           + relevant memory + matching skills and lessons + tool list
           + recent session history + the new message
         model client sends it to the configured base URL (real API call)
         model replies with text, or asks for a tool
           -> tool runs locally (approval first for risky actions)
           -> tool result goes back to the model; loop repeats
         final reply streams into the terminal
         session can be saved; /learn and /improve update memory and skills
```

Two rules keep this flow clean:

- **The CLI owns the terminal.** Only `cli.py` reads keystrokes and prints.
  Slash suggestions, menus, and approvals all live there.
- **The agent owns the turn.** Only `agent.py` decides when to call the model
  again after a tool result. Tools return data; they never print or prompt.

## Device and platform layer

`platform_detect.py` answers every platform question in one place: operating
system, whether this is Termux, which shell to use, where home and the data
folder are, and how paths are joined. Other modules ask it instead of
checking `sys.platform` themselves. That is what lets one codebase behave
correctly in Windows PowerShell, a Linux shell, and Termux on Android.
`B3 --platform` prints exactly what was detected, which makes support easy.

Installers mirror the same split: `install.sh` for Linux, Termux, and macOS,
`install.ps1` and `install.bat` for Windows. Each installer only puts the
`B3` command on PATH and points at the package; none contain agent logic.

## Configuration and providers

B3 has one provider shape — an OpenAI-compatible base URL, an API key, and a
model name — so any compatible service works without provider-specific code:
OpenRouter (the default), a hosted gateway, a company endpoint, or a local
server such as Ollama. The base URL may end with `/v1`, a trailing slash, or
the full `/chat/completions` path; B3 normalises it. Switching provider or
model is a settings change (`/setup`, `/settings`, `/model <name>`), never a
code change, and it applies immediately.

Settings resolve from the process environment first (`B3_API_KEY`,
`B3_BASE_URL`, `B3_MODEL`, plus the `OPENAI_API_KEY` / `OPENAI_BASE_URL`
fallbacks), then the saved `.env` file, then built-in defaults. Every
variable is explained in `.env.example`; ready-to-copy setups are in
`examples/custom-api.env.example`.

## Memory, skills, and self-improvement

These three components form B3's learning loop, kept deliberately simple:

- **Memory** (`memory.py`) stores short, durable facts — preferences, project
  details, names — in `memory.json` in the data folder. Relevant facts are
  recalled into the prompt; `/memory`, `/memory forget`, and `/remember` let the
  user inspect and control them.
- **Skills** (`skills.py`) are `SKILL.md` playbooks: a name, a description of
  when to use it, and step-by-step guidance. Built-in skills ship in
  `skills/`; the user's own skills live in the data folder's `skills/` and
  override built-ins with the same name. A copyable template is in
  `examples/write-a-skill/SKILL.md`.
- **Self-improvement** (`self_improve.py`): `/learn` records a lesson from
  recent work, `/lessons` reviews them, and `/improve` proposes a skill
  update that is applied only after the user approves it, with a
  `SKILL.md.bak` backup for rollback. Secrets and one-off details are never
  stored.

The loop is: do the work, notice what generalises, write it down in plain
files, and recall it next time. Because memory and skills are plain files,
the user always owns what B3 has learned.

## Upgrade flow

```text
B3 opens (or the user runs B3 upgrade / /upgrade)
  -> updater quietly fetches the B3 repository
  -> if a newer version exists, it fast-forwards the code and self-checks
  -> B3 restarts on the new version and reports what changed
  -> .env, memory, skills, lessons, and sessions are left untouched
  -> offline, or local edits present: B3 simply opens as it is
```

Upgrades replace code only. User data, keys, and learned skills survive every
upgrade, and nothing is overwritten when the user has uncommitted changes.

## Patterns B3 adopts, adapts, or skips

B3's arrangement follows the same broad component pattern used by larger
terminal agents (studying that pattern is how this layout was chosen), scaled
down to a standard-library-only product. No third-party code or text is used.

### Adopted

- **Separated components**: agent core, model/provider client, tools, memory,
  skills, CLI, config, updating, docs, tests, and install scripts each have
  a named home instead of living in one large file.
- **One-command start with in-session setup**: install once, type one word,
  configure from inside with `/setup` and `/settings`.
- **Slash commands with suggestions** as the main control surface, including
  model switching without restarting.
- **Any-provider model access**: one configurable base URL and model name,
  switchable at runtime.
- **Skills as Markdown playbooks** the agent can create and improve, plus
  persistent memory recalled into context — a small learning loop.
- **Per-platform installers** (shell and PowerShell), a documented update
  path, and an `.env.example` that explains every variable.
- **README as the front door**: install first, then first run, commands,
  configuration, and links to deeper docs.

### Adapted

- **Flat package instead of many sub-packages.** Larger agents split into
  dozens of top-level packages (gateway, providers, tools, scheduling, TUI,
  and more). B3 keeps one flat `b3_agent/` package with one module per
  component, which is easier to read, ship, and upgrade at B3's size.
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
- **Plugin marketplace and third-party skill hub**: user skills in the data
  folder cover the need without supply-chain risk.
- **Voice, browser automation, and desktop control**: heavy dependencies that
  do not fit Windows + Linux + Termux with the standard library alone.
- **Sub-agent fleets and batch/research tooling**: B3 focuses on one reliable
  interactive agent first.

## Where new work should go

- A new tool: add it in `tools.py` (or a future `tools/` sub-package) and
  describe it to the model there; do not add tool logic to the CLI.
- A new provider quirk: handle it in `client.py` behind the same base-URL
  interface; do not add provider branches to the agent core.
- A new slash command: add it in `cli.py`, to the suggestion list, and to
  `/help` together.
- A new platform: teach `platform_detect.py` and add an installer; other
  modules should not need platform checks.
- A new built-in skill: add `skills/<name>/SKILL.md`.
- Anything user-facing: update `README.md`, and add an example under
  `examples/` when a copyable snippet helps.

---

B3 — created and maintained by MD BIPLOB HOSSAIN.


## v0.3.0 provider, auth, and parity mapping

Hermes was studied file by file as a reference for features and UX only;
all B3 code and wording are original. Key Hermes areas read: agent core
and conversation loop, context compression, memory manager, skill
commands and usage, checkpoints, subagents, CLI commands, doctor,
cron, fallback config, MCP config, profiles, auth and provider setup,
model catalogue, provider profile base, Nous and OpenRouter provider
profiles, tool registry, session search, gateway entry, and scheduler.

Hermes exposes 37 model-provider plugin directories: actual,
ai-gateway, alibaba-coding-plan, alibaba, anthropic, arcee,
azure-foundry, bedrock, commandcode, custom, deepinfra, deepseek,
fireworks, gmi, huggingface, kilocode, kimi-coding, lmstudio, meta-ai,
minimax, nebius-token-factory, nous, novita, nvidia, ollama-cloud,
openai-codex, opencode-zen, openrouter, qwen-oauth, router, stepfun,
tencent-tokenhub, upstage, vertex, xai, xiaomi, and zai. B3's
catalogue in `b3_agent/providers.py` includes all 37 plus openai,
google-gemini, and local ollama (40 entries), each with auth type,
auth/key URL where verified, base URL, default model, and notes.

Auth handling in B3 (`b3_agent/auth.py`, `advanced.py`, `cli.py`):
API-key providers show where to get a key and store it privately;
local Ollama/LM Studio need no key; custom accepts any
OpenAI-compatible base URL, key, and model; device-code flow is
implemented generically with polling, timeout, and refresh for
providers that legitimately support third-party use. Nous Portal is
presented with its portal URL and inference base URL, with plain
notice that API use draws on Nous credits/subscription; B3 connects
with the user's own Nous API key and never impersonates another
app's OAuth client or embeds secrets. OpenAI Codex and Qwen OAuth
are likewise explained honestly, with API-key alternatives. Bedrock
and Vertex are marked as cloud-auth providers, not plain API keys.

Parity status: agent loop, tools, memory, skills, self-improvement,
providers/auth, compression, checkpoints/undo, approval policies,
toolsets, session/memory search, scheduler/cron, profiles/personas,
MCP, subagent delegate, plugins, Telegram gateway, doctor, update,
backup, security audit, and terminal banner/status/prompt/suggestions
are implemented or adapted smaller for stdlib-only Windows, Linux,
and Termux. CLI subcommands: `B3` (chat), `B3 setup`, `B3 model`,
`B3 doctor`, `B3 gateway`, `B3 cron`, `B3 backup`, `B3 update` /
`B3 upgrade`, `B3 --run-due`, `B3 --version`, `B3 --help`.
Deliberately skipped or adapted: proprietary OAuth impersonation,
desktop GUI, heavy container/remote backends, and any feature that
would require non-stdlib dependencies; these are explained in the
product instead of being faked.
