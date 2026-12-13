# Changelog

All notable changes to B3 are documented in this file. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and B3 uses semantic versioning.

## 0.3.0 - 2026-12-13

- Provider catalogue (40 entries), provider setup wizard, /providers, /connect, /disconnect, /models, fallback model, and /doctor.
- Context compression, token budget, checkpoints and /undo, approval policies, toolsets, session and memory search, scheduler and B3 cron, profiles and personas, MCP client, subagent /delegate, opt-in plugins, optional Telegram gateway, backup, security audit, skill hub, context files, learning proposals, voice/browser tools, and web tools.
- CLI subcommands: B3 setup, model, doctor, gateway, cron, backup, completion, import-hermes, update/upgrade; bare B3 opens chat with banner, status, slash suggestions, and B3 prompt.

## 0.2.0 - 2026-12-13

B3 grows from a small terminal chat script into a professional terminal AI agent: a real package, device-aware installers for Windows, Linux, and Android Termux, a tool-calling work loop that asks before it acts, persistent memory, built-in skills, self-improvement lessons, and safe auto-upgrade. There is no demo or mock mode in the product - B3 always talks to a real API that you configure.

### Added

- **Professional package layout.** The agent now lives in the `b3_agent` package with focused components: configuration (`config`), device and platform detection (`platform_info`), the API client (`api`), tools (`tools`), session persistence (`session`), the agent work loop (`agent`), memory, skills loading, self-improvement, the upgrader, and the command-line interface (`cli`). `b3.py` is a thin launcher, `python -m b3_agent` also works, and `pyproject.toml` provides packaging metadata with a `b3` console script.
- **Device detection and installers.** B3 detects whether it is running on Windows, Linux, or Android Termux (macOS is also recognised) and adapts paths, commands, and advice to the device. Each platform has its own installer: `install.ps1` and `install.bat` for Windows, and `install.sh` for Linux and Termux, with per-device data directories so configuration, memory, and skills live in the right place on every system.
- **Just type `B3`.** After installation, typing `B3` in a new terminal opens the agent from any folder - no need to remember a script path or a `python ...` command. `b3 upgrade`, `b3 --platform`, and the other flags work the same way.
- **Slash-command suggestions.** Typing `/` in the chat shows live suggestions for the available commands, so `/help`, `/settings`, `/setup`, `/run`, `/read`, `/remember`, `/learn`, `/skills`, `/upgrade`, and the rest are discoverable without memorising them.
- **Model setup with `/setup` and `/settings`.** `/setup` walks through first-time configuration step by step, and `/settings` shows and changes the current model, API base URL, and related options from inside the chat. Configuration can also be managed with `/config` and `/model`.
- **Any custom API base URL.** B3 works with OpenRouter by default and with any OpenAI-compatible endpoint: set any custom base URL, model name, and API key, and the same agent, tools, and memory work against that provider. Advanced options include temperature, max tokens, timeout, retries, streaming (`--stream`), and a custom system prompt.
- **Real API, no demo.** Replies always come from the configured real API. If no key is configured, B3 guides you through `/setup` instead of pretending to answer. Streaming replies, retry with backoff on transient API errors, and token-usage tracking (`/usage`) are included.
- **Tool-calling work loop with approval.** The model can request tools - reading files, writing files, running commands, checking system information, remembering facts, and saving lessons - and B3 executes them in a work loop, feeding results back to the model until the task is done. Every file write and every shell command asks for your approval first; nothing runs silently.
- **Persistent memory.** Facts you ask B3 to remember with `/remember` (or that the model saves with the remember tool) persist across sessions on your device and are recalled in later conversations. Sessions can be saved and resumed with `/save`, `/history`, and `--continue`.
- **Built-in skills.** Four professional skills ship in `skills/`: `coding` (understand the repo first, small changes, run tests, never overwrite user work), `research` (verify sources, separate fact from opinion, cite links), `file-organisation` (inventory first, approved plan before moving or deleting), and `terminal-help` (detect Windows, Linux, or Termux and give exact commands for that device). Use `/skills` to see them.
- **Self-improvement.** With `/learn`, B3 saves lessons from mistakes and surprising fixes, and applies them in future sessions. Lessons are stored locally and only saved through the approval-gated flow.
- **Auto-upgrade and `b3 upgrade`.** B3 can check for a newer version and upgrade itself, or on demand with `b3 upgrade` / `/upgrade`. Upgrades are fast-forward only: if your copy has local changes that would conflict, B3 stops and tells you instead of overwriting your work.
- **Device and system commands.** `/sys` and `/platform` (and the `--platform` flag) show the detected device, shell, and install details; `/read` shows a file and `/run` runs a command, always with approval.
- **Tests and CI.** A unit-test suite with a mocked API (no real key or network needed) and GitHub Actions CI on Linux (Python 3.10-3.12) and Windows (Python 3.12).

### Changed

- `b3.py` is now a thin launcher over the `b3_agent` package; `python -m b3_agent` is equivalent.
- The README was rewritten with device-specific install guides for Windows, Linux, and Termux, and the "just type `B3`" flow.
- Configuration, memory, skills, and lessons are stored in per-device data directories instead of next to the script.

### Security

- API keys stay in your local `.env` / configuration and are never committed or sent anywhere except your configured API endpoint.
- Shell commands and file writes require explicit approval, memory and skills stay on your device, self-improvement lessons pass an approval gate, and auto-upgrade is fast-forward only. See `SECURITY.md`.

## 0.1.0 - 2026-12-13

### Added

- First release: a small AI agent for the terminal.
- OpenRouter API by default (`openrouter/free`), with any custom OpenAI-compatible API base URL supported.
- Interactive chat with basic slash commands, file reading, and approved command execution.
