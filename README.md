# B3

[![Test B3](https://github.com/DoDevo/B3/actions/workflows/test.yml/badge.svg)](https://github.com/DoDevo/B3/actions/workflows/test.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20Termux%20%7C%20macOS-lightgrey)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

**B3 is a professional AI agent for terminals** by MD BIPLOB HOSSAIN.

## Just type B3

Open a new terminal and type B3.

```text
B3
```

That's it. No need to write py or python3. After the one-time
clone + installer step below, typing `B3` (or `b3`) is the only way
you start it. First run goes straight into the setup wizard, then
the chat screen. Everything happens in that one terminal screen:
setup, settings, slash suggestions, tool work, memory, skills, and
results. Just type naturally and B3 does the work until `/exit`.

B3 runs on **Windows, Linux, Android Termux, and macOS**, detects
your device, updates itself automatically on open, remembers what
matters, and improves through lessons and skills. It talks to a
real AI model through an API — **no demo mode, an API key is
required**. Default: OpenRouter free, tool-capable model `meta/muse-ember-1.1:free` (Meta: Muse Ember 1.1 (free); `openrouter/free` can route to models without tool support, so B3 does not default to it)
(free key at <https://openrouter.ai/keys>). **Any custom
OpenAI-compatible API base URL, key, and model works instead.**
Python standard library only, zero dependencies.

## Install (one line)

Linux / macOS / Termux:

```bash
git clone https://github.com/DoDevo/B3.git && cd B3 && bash install.sh && B3
```

Windows (PowerShell):

```powershell
git clone https://github.com/DoDevo/B3.git; cd B3; powershell -ExecutionPolicy Bypass -File .\install.ps1; B3
```

Docs: [⚡ Quickstart](docs/QUICKSTART.md) · [Documentation](docs/ARCHITECTURE.md) · [Commands](docs/FAQ.md) · [Configuration](docs/INSTALL.md) · [Security](docs/SECURITY-GUIDE.md) · [Providers](docs/MIGRATION.md) · [Skills](docs/SKILLS.md) · [MCP](docs/MCP-PLUGINS.md) · [Plugins](docs/CATALOG.md)

## ⚡ 1-minute quickstart / ১ মিনিটে শুরু

> **New here? Start with [docs/QUICKSTART.md](docs/QUICKSTART.md)** — install, first prompt, and fixes in English + বাংলা.
>
> 1. Run the one-line install above, open a **new terminal**, type `B3`.
> 2. In setup, pick a **tool-capable model** (provider labels it tool/function calling). A chat-only model can answer but cannot reliably read files or run commands; B3 may fall back to **plain chat** — text only, no actions.
> 3. Verify: `B3 --check`, then ask in Bangla or English: `এই ফোল্ডারে কী আছে বুঝিয়ে বলো / Explain what's in this folder.`
> 4. **Answer not coming?** Try `B3 --ask "say hi"`, then `B3 doctor`; check key/quota/network and switch model with `/model`. Step-by-step: [Quickstart troubleshooting](docs/QUICKSTART.md#-troubleshooting--সমস্যা-হলে).
>
> **Hermes parity, honestly:** parity is a goal, not a blanket claim — some areas are adapted, some partial or skipped (see the audit below and [docs/MIGRATION.md](docs/MIGRATION.md)). Test any exact Hermes workflow you depend on before switching.

## Hermes parity audit

Portions of B3 are adapted from Hermes (NousResearch/hermes-agent) under the MIT License (see NOTICE.md); Hermes branding, prompts, and assets are not copied. Status key: same = equivalent behavior, adapted = same job with B3 design, skipped = intentionally not included, with reason.

| Area | Status | B3 implementation |
| --- | --- | --- |
| Terminal CLI, slash commands, sessions | adapted | cli.py, agent.py, advanced.py, session.py, session_store.py; B3/b3 entry points |
| Renderer footer/status, themes, i18n | adapted | render.py status_line/footer/footer_hints in cli _deep_status; i18n.py translator, locales/ |
| Providers, models, OAuth/auth, custom base URL | adapted | providers.py, auth.py, client.py; bring-your-own-key, OpenAI-compatible |
| Approval gate, read/write checks, secret scan/redaction | adapted | approval.py ApprovalGate/check_read_path/propose_write, security.py scan_before_write/redact_secrets; session rules allow('*') never matches, add('*') rejected; single B3 modules vs Hermes approval package |
| Logging | adapted | agent.log + errors.log rotation, secret redaction, audit.jsonl (logging_setup.py); Hermes gateway.log/gui.log + async queue skipped |
| Smart approval, gateway approval wait, DM pairing | skipped | no LLM judge, hosted gateway wait, or pairing flow in B3 |
| Container isolation | skipped | host shell only; approval floors are not a sandbox |
| Untrusted tool output, injection warnings | adapted | security.py mark_untrusted/injection_warnings surfaced for external tools |
| Terminal backends and shell session | adapted | backends.py routing, terminal_session.py ShellSession for local runs |
| Profiles and personas | adapted | profiles.py, profile_dist.py export/import/inspect, /profile and /persona |
| Skills bundles, taps, trust, quarantine | adapted | skill_curator.py create_bundle, pin_skill, run_curator, list_archived, restore_skill, list_taps, scan_installed, set_trust, quarantine_skill, release_quarantine, write_lockfile, verify_lockfile, audit_log |
| Skill marketplace, duplicates, snapshots | adapted | marketplace_search, find_duplicates, consolidation_plan, snapshot_skill, rollback_skill; quarantined/archived/disabled skipped |
| MCP stdio | adapted | mcp.py McpManager, tool schema scan/sanitize in agent.py |
| MCP HTTP/SSE and OAuth | adapted | mcp_http.py transport_from_config for url entries; AuthRequired URL surfaced |
| Plugins and catalog | adapted | plugin_sources.py discover_all, CapabilityGrants, PluginState; /plugins consent/grant/revoke/enable/disable, /catalog |
| Speech and browser tools | adapted | speech.py, speech_local.py, browser_tool.py, browser_cdp.py TOOL_SPECS in agent.py |
| Memory, context, compression, lessons | adapted | memory/context modules, /context, /learn, /proposals |
| Gateway, dashboard, ACP, LSP | adapted | gateway status, dashboard/acp/lsp subcommands; no hosted gateway |
| Evals, batch, usage, persistence | adapted | evals.py main, batch.py main, monitoring.py UsageStore.record, persistence.py StateDB |
| Packaging and release | adapted | pyproject B3/b3 scripts, b3.plugins group, skills/locales/catalog data, flake.nix, installers |
| Hosted subscription/portal | skipped | bring-your-own-key; no hosted billing |
| Upstream branding and assets | skipped | B3 name and docs; adapted code credited in NOTICE.md |

## Install (one time, step by step)

### Windows (PowerShell)

```powershell
git clone https://github.com/DoDevo/B3.git
cd B3
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Then open a new terminal and type B3. (In cmd, run `install.bat`
instead of the PowerShell installer.)

### Linux

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

Then open a new terminal and type B3.

### Android Termux

```bash
pkg update && pkg install -y python git
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

Then open a new terminal and type B3.

### macOS

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
```

Then open a new terminal and type B3.

Installers put both `B3` and `b3` commands on your PATH and run a
self-check. Developer fallback only: `python b3.py` from the clone.

## First run and settings

Typing `B3` the first time opens the setup wizard: choose a
provider (1 OpenRouter free, 2 Custom base URL, 3 Local Ollama),
paste your API key (hidden), pick a model, and B3 tests the
connection. Then the chat screen opens. No extra commands.

Anytime inside B3: `/setup` reruns the wizard, `/settings` opens
the settings menu (base URL, model, temperature, streaming,
auto-upgrade, memory, skills, self-improvement), `/model <name>`
switches model, `/ping` tests the connection. Changes save to
`.env` and apply immediately.

Custom API in `.env`:

```text
B3_API_KEY=your-custom-api-key
B3_BASE_URL=https://api.example.com/v1
B3_MODEL=your-model-name
```

Base URL may have a trailing slash or be a full
`.../chat/completions` endpoint. `OPENAI_API_KEY` /
`OPENAI_BASE_URL` also work.

## Upgrade

**B3 updates itself automatically on open** when GitHub has
something new: quiet fetch, show what arrived, fast-forward pull,
self-check, restart into the new version. Settings, `.env`, API
key, memory, and session are kept. Offline: B3 opens normally.
Uncommitted local changes are never overwritten; B3 shows a notice.

Force an immediate check:

```text
B3 upgrade
```

Inside B3: `/upgrade` (alias `/update`), `/version` shows version +
commit. Turn auto-upgrade off in `/settings`, with
`B3_AUTO_UPGRADE=0`, or skip once with `B3 --no-upgrade`.

## Memory

Local long-term memory (facts, preferences, project context,
lessons), loaded into context at start; banner shows the count.
Stored on your device only: `%APPDATA%\B3\memory.json` (Windows),
`~/.local/share/b3/memory.json` (Linux/Termux),
`~/Library/Application Support/B3/memory.json` (macOS). Never
committed; only sent as context to your configured API.

```text
/remember I prefer short answers with examples
/memory
/memory search short
/memory forget 3
/memory export
/memory clear
```

## Skills

Built-in skills in `skills/`: **coding, research,
file-organisation, terminal-help**. User skills in the data
folder `skills/` override/add to built-ins.

```text
/skills
/skill coding
/skill off
/skill rollback my-skill
```

## Self-improvement

```text
/learn Running tests first caught the bug early
/lessons
/improve
```

`/improve` proposes memory/skill improvements from recent work.
Nothing is saved until you approve. B3 never silently rewrites its
own code; saved skills keep a `SKILL.md.bak` for rollback.

## Commands

Type `/` and suggestions appear as you type (Tab completes, arrows
move, Enter runs).

| Command | What it does |
| --- | --- |
| `/help` | Show help |
| `/settings`, `/setup` | Settings menu / setup wizard |
| `/model [name]`, `/ping` | Model / connection test |
| `/upgrade`, `/version` | Update now / version + commit |
| `/remember`, `/memory` | Long-term memory |
| `/skills`, `/skill <name>` | Skills |
| `/learn`, `/lessons`, `/improve` | Self-improvement |
| `/calc`, `/sys`, `/platform` | Calculator / device info |
| `/read <file>`, `/run <command>` | Files / approved commands |
| `/usage`, `/history`, `/clear`, `/save` | Session tools |
| `/exit` | Quit B3 |

```text
B3 --ask "Explain Linux in one line"
B3 --platform
B3 --check
B3 --continue
```

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `B3_API_KEY` | - (required) | API key |
| `B3_BASE_URL` | `https://openrouter.ai/api/v1` | Any custom base URL |
| `B3_MODEL` | `meta/muse-ember-1.1:free` | Model (pick a tool-capable one for agent actions) |
| `B3_TEMPERATURE` | `0.7` | Temperature |
| `B3_STREAM` | `true` | Streaming replies |
| `B3_AUTO_UPGRADE` | `true` | Auto-upgrade on open |
| `B3_MEMORY` / `B3_SKILLS` / `B3_SELF_IMPROVE` | `true` | Feature toggles |
| `B3_MAX_TOKENS`, `B3_TIMEOUT`, `B3_MAX_RETRIES` | - / `120` / `3` | Advanced |
| `B3_SYSTEM_PROMPT` | built in | System prompt |

## Architecture

```text
B3/
  b3.py                    Thin launcher
  b3_agent/                config, platform, client, tools, session,
                           memory, skills, self_improve, updater,
                           prompt (slash suggestions), agent, cli
  skills/                  Built-in SKILL.md skills
  install.sh               Linux + Termux (B3 and b3 launchers)
  install.ps1, install.bat Windows (B3 and b3 launchers)
  tests/test_b3.py         Tests (API/git mocked)
  .github/workflows/test.yml  CI Linux + Windows, Python 3.10-3.12
```

## Testing

```bash
B3 --check
```

Developers: `python -m unittest discover -s tests -v`. CI runs on
Ubuntu (3.10/3.11/3.12) and Windows (3.12), mocking API and git.

## Security

Never commit `.env` or share your key. Memory/sessions stay local.
Write/run tools always need approval. Calculator never uses
`eval`. Upgrades are fast-forward only. See [SECURITY.md](SECURITY.md).

## Licence

Copyright (c) 2026 MD BIPLOB HOSSAIN. All rights reserved.
You may clone and run B3 for personal use. See [LICENSE](LICENSE).


## Version 0.3.0 commands and providers

Type `B3` to chat. Subcommands: `B3 setup`, `B3 model`, `B3 doctor`,
`B3 gateway`, `B3 cron`, `B3 backup`, `B3 completion`,
`B3 import-hermes`, `B3 acp`, `B3 lsp`, `B3 dashboard`,
`B3 update` / `B3 upgrade`, `B3 --run-due`, `B3 --profile NAME`,
`B3 --lang CODE`, `B3 --version`, `B3 --help`.

In chat, type `/` for suggestions. Key commands: `/setup`,
`/providers`, `/connect <provider>`, `/disconnect <provider>`,
`/model`, `/models`, `/settings`, `/memory`, `/skills`, `/new`,
`/retry`, `/undo`, `/compress`, `/usage`, `/doctor`, `/delegate`,
`/schedule`, `/mcp`, `/plugins`, `/gateway`, `/audit`, `/backup`,
`/soul`, `/context`, `/learn`, `/proposals`, `/voice`, `/browser`,
`/upgrade`, `/exit`.

Providers: 40-entry catalogue including OpenRouter, Nous Portal,
OpenAI, Anthropic, Google Gemini, xAI, DeepSeek, Qwen, Kimi,
MiniMax, GLM/Z.AI, Ollama local/cloud, LM Studio, and any custom
OpenAI-compatible base URL. Nous Portal connecting uses your own
Nous API key and draws on Nous credits/subscription; B3 never
impersonates another app's OAuth client. Gateway env vars:
`B3_GATEWAY=1`, `B3_TELEGRAM_TOKEN`, `B3_TELEGRAM_ALLOWLIST`.
Familiar home: `~/.b3` on Linux/Termux, `%USERPROFILE%\.b3` on
Windows, with safe migration from the legacy data directory.

Docs: [Architecture](docs/ARCHITECTURE.md), [Install](docs/INSTALL.md),
[Examples](examples/), [Scripts](scripts/), [Changelog](CHANGELOG.md).
