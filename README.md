# B3

[![Test B3](https://github.com/DoDevo/B3/actions/workflows/test.yml/badge.svg)](https://github.com/DoDevo/B3/actions/workflows/test.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20Termux%20%7C%20macOS-lightgrey)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

**B3 is a professional AI agent for terminals** by MD BIPLOB HOSSAIN.

Open a terminal, type **`b3`**, press Enter — and everything happens
in that one screen: setup, settings, slash-command suggestions, tool
work, memory, skills, and results. Just type naturally and B3 does
the work there until you `/exit`.

B3 runs on **Windows, Linux, Android Termux, and macOS**, detects
your device, updates itself automatically on open when GitHub has
something new, remembers what matters, and improves through lessons
and skills.

It talks to a real AI model through an API. **There is no demo mode:
an API key is required.** The default is
[OpenRouter](https://openrouter.ai) with the free model router
`openrouter/free`, so a free key works. **Any custom
OpenAI-compatible API base URL, key, and model can be used instead.**

Python standard library only, zero dependencies. Anyone can clone
this repository, add their own free API key, and run the agent.

## Features

- One-screen terminal CLI: type `b3`, then just type
- Slash suggestions while typing: type `/` and pick a command
  (Tab completes, arrow keys move, Enter runs)
- Tool-calling work loop: read/write files, list folders, run
  approved commands, calculate, system info — with clean status
  lines (`⚙ read_file README.md`, `✓ done`)
- Write/run actions always ask for your approval first
- Long-term memory, skills, and self-improvement lessons
- Auto-upgrade on open plus `b3 upgrade` anytime
- Any custom OpenAI-compatible base URL, streaming replies, retry
- Device detection with separate Windows/Linux/Termux installers
- Settings and model setup inside the CLI (`/settings`, `/setup`)

## Install

### Windows (PowerShell)

```powershell
git clone https://github.com/DoDevo/B3.git
cd B3
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Then open a terminal and type:

```powershell
b3
```

The installer finds Python (or installs it with `winget`), creates a
`b3` command, adds it to your user PATH, and runs the self-check.
In `cmd`, run `install.bat` instead.

### Linux

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

Then open a terminal and type:

```bash
b3
```

(`B3` also works.) The installer installs Python/git if missing
(apt, dnf, pacman, or apk) and creates `~/.local/bin/b3`.

### Android Termux

```bash
pkg update && pkg install -y python git
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

Then just type:

```bash
b3
```

The installer detects Termux and puts the launcher in `$PREFIX/bin`.

### macOS

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
b3
```

No installer? Run it directly: `python b3.py` or `python -m b3_agent`.

## First run: API setup inside B3

The first time you type `b3`, B3 guides you through setup in the
terminal: choose a provider preset (1 OpenRouter free, 2 Custom base
URL, 3 Local Ollama), paste your API key (hidden), pick a model, and
B3 tests the connection. Free OpenRouter key:
<https://openrouter.ai/keys>.

Anytime later: `/setup` reruns the wizard, `/settings` opens the
settings menu, `/model <name>` switches model, `/ping` tests the
connection. Changes save to `.env` and apply immediately.

Custom API example (`.env`):

```text
B3_API_KEY=your-custom-api-key
B3_BASE_URL=https://api.example.com/v1
B3_MODEL=your-model-name
```

The base URL may have a trailing slash or be a full
`.../chat/completions` endpoint. `OPENAI_API_KEY` and
`OPENAI_BASE_URL` also work. One-run override:

```bash
b3 --base-url https://api.example.com/v1 --model your-model-name
```

## Upgrade

**B3 updates itself automatically on open** when the GitHub
repository has something new: it fetches quietly, shows what
arrived, pulls fast-forward only, runs its self-check, and restarts
into the new version. Your settings, `.env`, API key, memory, and
session are kept. If you are offline, B3 opens normally on the
current version. If you have uncommitted local changes, B3 will not
overwrite them; it shows a notice instead.

Force an immediate check anytime:

```bash
b3 upgrade
```

(`/upgrade` or `/update` inside B3, `/version` shows version + commit.)

Turn auto-upgrade off in `/settings`, with `B3_AUTO_UPGRADE=0`, or
skip it once with `b3 --no-upgrade`. Manual `b3 upgrade` always works.

## Memory

B3 remembers facts, preferences, project context, and lessons in a
local store on your device only:

- Windows: `%APPDATA%\B3\memory.json`
- Linux / Termux: `~/.local/share/b3/memory.json`
- macOS: `~/Library/Application Support/B3/memory.json`

Relevant memories are loaded into context at session start (the
banner shows how many). Memory is never committed to this repo and
is only sent as context to your own configured API. Turn it off in
`/settings`.

```text
/remember I prefer short answers with examples
/memory
/memory search short
/memory forget 3
/memory export
/memory clear
```

The model can also use `remember`, `recall`, and `forget` tools
while it works.

## Skills

A skill is a folder with a `SKILL.md` (name, description, when to
use it, instructions). Built-in skills ship in `skills/`:
**coding, research, file-organisation, terminal-help**. Your own
skills live in the data-directory `skills/` folder and override or
add to built-ins.

```text
/skills
/skill coding
/skill off
/skill rollback my-skill
```

The model can load a matching skill itself with the `load_skill`
tool. The banner shows the active skill.

## Self-improvement

B3 gets better through memory and skills — never by silently
rewriting its own code.

```text
/learn Running tests first caught the bug early
/lessons
/improve
```

`/improve` reviews recent work, failures, and lessons, then proposes
new memory entries and a draft skill. **Nothing is saved until you
approve it.** Saved skills are versioned (`SKILL.md.bak`), so
`/skill rollback <name>` undoes a bad lesson. Toggle it in
`/settings`.

## Commands

Type `/` in B3 and suggestions appear as you type.

| Command | What it does |
| --- | --- |
| `/help` | Show help |
| `/settings` | Settings menu (model, streaming, memory, upgrade...) |
| `/setup` | Model setup wizard with connection test |
| `/model [name]` | Show or change the model |
| `/ping` | Test the API connection |
| `/upgrade`, `/update` | Update B3 from GitHub now |
| `/version` | Version and commit |
| `/remember <text>` | Remember a fact |
| `/memory ...` | List/search/forget/export/clear memory |
| `/skills`, `/skill <name>` | List/activate skills |
| `/learn`, `/lessons`, `/improve` | Lessons and self-review |
| `/calc 2+3*4` | Safe calculator |
| `/sys`, `/platform` | Device and install information |
| `/read <file>` | Read a local text file |
| `/run <command>` | Run a command, only after approval |
| `/usage`, `/history`, `/clear`, `/save` | Session tools |
| `/exit` | Quit B3 |

Anything else: just type naturally and B3 does the work in the same
terminal, using tools when needed.

```bash
b3 --ask "Explain Linux in one line"  # one question, then exit
b3 --platform                         # device + install steps
b3 --check                            # self-test, no API key needed
b3 --continue                         # continue the saved session
```

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `B3_API_KEY` | - (required) | API key (`OPENAI_API_KEY` also works) |
| `B3_BASE_URL` | `https://openrouter.ai/api/v1` | Any OpenAI-compatible base URL |
| `B3_MODEL` | `openrouter/free` | Model name |
| `B3_TEMPERATURE` | `0.7` | Sampling temperature |
| `B3_STREAM` | `true` | Streaming replies |
| `B3_AUTO_UPGRADE` | `true` | Auto-upgrade on open |
| `B3_MEMORY` | `true` | Long-term memory |
| `B3_SKILLS` | `true` | Skills system |
| `B3_SELF_IMPROVE` | `true` | Self-improvement |
| `B3_MAX_TOKENS` | - | Maximum reply tokens |
| `B3_TIMEOUT` | `120` | API timeout in seconds |
| `B3_MAX_RETRIES` | `3` | Retries on transient API errors |
| `B3_SYSTEM_PROMPT` | built in | Custom system prompt |

## Architecture

```text
B3/
  b3.py                    Thin launcher
  b3_agent/
    config.py              Settings, .env, custom base URL
    platform_detect.py     Windows / Linux / Termux / macOS
    client.py              API client: tools, retry, streaming
    tools.py               Calculator, files, commands, system
    session.py             History, token usage, persistence
    memory.py              Long-term local memory
    skills.py              Skill loading, save, rollback
    self_improve.py        Lessons and improvement proposals
    updater.py             Auto/manual self-upgrade
    prompt.py              Slash suggestions while typing
    agent.py               Commands and tool-calling work loop
    cli.py                 Banner, settings, setup, chat loop
  skills/                  Built-in skills (SKILL.md each)
  install.sh               Linux + Termux installer (b3 and B3)
  install.ps1, install.bat Windows installers
  tests/test_b3.py         Unit tests (API/git mocked)
  .github/workflows/test.yml  CI: Linux + Windows, Python 3.10-3.12
```

## Development and testing

```bash
python b3.py --check
python -m unittest discover -s tests -v
```

Every push is tested by GitHub Actions on Ubuntu (Python 3.10,
3.11, 3.12) and Windows (Python 3.12). Tests mock the API and git,
so no real key or network is needed in CI.

## Security

- Never commit your `.env` or share your API key.
- Memory and sessions stay on your device.
- `/run` and file writes always need your explicit approval.
- The calculator never uses `eval`.
- Upgrades are fast-forward only and never overwrite local changes.
- See [SECURITY.md](SECURITY.md).

## Licence

Copyright (c) 2026 MD BIPLOB HOSSAIN. All rights reserved.
You may clone and run B3 for personal use. See [LICENSE](LICENSE).
