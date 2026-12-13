# B3

[![Test B3](https://github.com/DoDevo/B3/actions/workflows/test.yml/badge.svg)](https://github.com/DoDevo/B3/actions/workflows/test.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20Termux%20%7C%20macOS-lightgrey)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

**B3 is a professional AI agent for terminals** by MD BIPLOB HOSSAIN.
It runs on **Windows, Linux, Android Termux, and macOS**, detects your
device, and uses a separate installer and data directory for each one.

B3 talks to a real AI model through an API. **There is no demo mode: an
API key is required.** The default is [OpenRouter](https://openrouter.ai)
with the free model router `openrouter/free`, so a free key works.
**Any custom OpenAI-compatible API base URL, key, and model can be used
instead.**

Python standard library only, zero dependencies. Anyone can clone this
repository, add their own free API key, and run the agent.

## Features

- Real API chat with conversation history and token-usage tracking
- Any custom OpenAI-compatible base URL (`B3_BASE_URL` / `--base-url`)
- Streaming replies (`--stream`), automatic retry with backoff
- Device detection: Windows, Linux, Android Termux, macOS (`--platform`)
- Separate installers: `install.ps1` / `install.bat`, `install.sh`
- Local tools: safe calculator, system info, file reading, and shell
  commands that only run after your explicit approval (`/run`)
- Session save/continue in a per-device data directory
- First-run setup that asks for base URL, hidden API key, and model

## Requirements

- Python 3.10 or newer
- Git (to clone)
- A free OpenRouter API key from <https://openrouter.ai/keys>, or any
  OpenAI-compatible API key

## Install

### Windows (PowerShell)

```powershell
git clone https://github.com/DoDevo/B3.git
cd B3
powershell -ExecutionPolicy Bypass -File .\install.ps1
b3
```

The installer finds Python (or installs it with `winget`), creates a
`b3` command in `%USERPROFILE%\.local\bin`, adds it to your user PATH,
and runs the self-check. In `cmd`, run `install.bat` instead.

### Linux

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
b3
```

The installer installs Python/git if missing (apt, dnf, pacman, or
apk), creates `~/.local/bin/b3`, and runs the self-check.

### Android Termux

```bash
pkg update && pkg install -y python git
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
b3
```

The installer detects Termux and puts the `b3` launcher in `$PREFIX/bin`.

### macOS

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
bash install.sh
python3 b3.py
```

You can also run B3 without installing anything:

```bash
python b3.py          # or: python -m b3_agent
python b3.py --platform   # detected device + its install steps
python b3.py --check      # self-test, no API key needed
```

## API key setup

On the first run B3 asks for your API base URL (press Enter for the
OpenRouter default, or paste any custom base URL), your API key
(hidden input), and the model name. It saves them in a local `.env`
file and starts chatting.

Or set the key yourself before running:

```bash
cp .env.example .env    # Windows: Copy-Item .env.example .env
nano .env               # add your key
python b3.py
```

`.env`:

```text
B3_API_KEY=your-api-key-here
B3_BASE_URL=https://openrouter.ai/api/v1
B3_MODEL=openrouter/free
```

Free OpenRouter models are rate limited (about 50 requests per day on
a free account). Set `B3_MODEL` to any OpenRouter model ID, for
example a model ending in `:free`, or a paid model if your account has
credits.

## Use a custom API

Any OpenAI-compatible API works. Set its base URL, key, and model in
`.env`:

```text
B3_API_KEY=your-custom-api-key
B3_BASE_URL=https://api.example.com/v1
B3_MODEL=your-model-name
```

The base URL may be given with or without a trailing slash, or as the
full `.../chat/completions` endpoint. `OPENAI_API_KEY` and
`OPENAI_BASE_URL` are also accepted as fallback variable names.

Override the base URL and model for one run:

```bash
python b3.py --base-url https://api.example.com/v1 --model your-model-name
python b3.py --base-url https://api.example.com/v1 --model your-model-name --ask "Hello"
```

## Usage

```bash
b3                                  # interactive chat
b3 --ask "Explain Linux in one line"  # one question, then exit
b3 --stream                         # stream replies token by token
b3 --continue                       # continue the saved session
b3 --platform                       # device detection + install steps
b3 --check                          # self-test without an API key
b3 --version
```

### Commands

| Command | What it does |
| --- | --- |
| `/help` | Show help |
| `/time` | Current date and time |
| `/calc 2+3*4` | Safe calculator (no `eval`) |
| `/sys` | Device and system information |
| `/platform` | Detected device and its install steps |
| `/read <file>` | Read a local text file |
| `/run <command>` | Run a shell command, only after you approve it |
| `/model [name]` | Show or change the model |
| `/config` | Show configuration (API key masked) |
| `/usage` | Token usage for this session |
| `/history` | Conversation history |
| `/clear` | Clear conversation history |
| `/save [file]` | Save the session as JSON |
| `/exit` | Quit B3 |

Anything else is sent to the AI model through the configured API.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `B3_API_KEY` | - (required) | API key (`OPENAI_API_KEY` also works) |
| `B3_BASE_URL` | `https://openrouter.ai/api/v1` | Any OpenAI-compatible base URL |
| `B3_MODEL` | `openrouter/free` | Model name |
| `B3_TEMPERATURE` | `0.7` | Sampling temperature |
| `B3_MAX_TOKENS` | - | Maximum reply tokens |
| `B3_TIMEOUT` | `120` | API timeout in seconds |
| `B3_MAX_RETRIES` | `3` | Retries on transient API errors |
| `B3_SYSTEM_PROMPT` | built in | Custom system prompt |

Session data is stored per device: `%APPDATA%\B3` on Windows,
`~/.local/share/b3` on Linux and Termux, and
`~/Library/Application Support/B3` on macOS.

## Architecture

```text
B3/
  b3.py                    Thin launcher (python b3.py)
  b3_agent/
    __init__.py            Version
    __main__.py            python -m b3_agent entry point
    config.py              .env loading, settings, custom base URL
    platform_detect.py     Windows / Linux / Termux / macOS detection
    client.py              API client: retry, streaming (SSE)
    tools.py               Calculator, system info, files, commands
    session.py             History, token usage, JSON persistence
    agent.py               Commands and chat handling
    cli.py                 Argument parsing, first-run setup, chat loop
  install.sh               Linux + Termux installer
  install.ps1              Windows PowerShell installer
  install.bat              Windows cmd installer
  tests/test_b3.py         Unit tests (API mocked, no key needed)
  .github/workflows/test.yml  CI: Linux + Windows, Python 3.10-3.12
```

## Development and testing

```bash
python b3.py --check
python -m unittest discover -s tests -v
```

Every push is tested automatically by GitHub Actions on Ubuntu
(Python 3.10, 3.11, 3.12) and Windows (Python 3.12). The tests mock
the API, so no real key is needed or used in CI.

## Security

- Never commit your `.env` file or share your API key. `.env` is
  already listed in `.gitignore`, and first-run setup saves it with
  private file permissions where the OS supports them.
- `/run` never executes a command without your explicit approval.
- The calculator parses expressions safely; it never uses `eval`.
- See [SECURITY.md](SECURITY.md) for how to report a problem.

## Licence

Copyright (c) 2026 MD BIPLOB HOSSAIN. All rights reserved.
You may clone and run B3 for personal use. See [LICENSE](LICENSE).
