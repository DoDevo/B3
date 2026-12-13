# Contributing to B3

Thanks for your interest in B3, a professional terminal AI agent by MD BIPLOB HOSSAIN. B3 is proprietary (see `LICENSE`); you may clone and run it for personal use. Bug reports, platform reports, and suggestions are welcome through GitHub Issues, and small, well-tested improvements are welcome as pull requests.

## Development setup

You need Python 3.10 or newer and git. There is nothing else to install: B3 uses only the Python standard library.

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
python b3.py --check
python -m unittest discover -s tests -v
```

On Windows, use `py` instead of `python` if `python` is not on your PATH. On Termux, install the prerequisites first with `pkg install python git`.

To try your checkout the way users run B3, run the installer for your platform (`install.ps1` or `install.bat` on Windows, `install.sh` on Linux and Termux), open a new terminal, and just type:

```text
B3
```

Use `/setup` for first-time model configuration and `/settings` to review or change the model and API base URL. For development you can also run the package directly with `python -m b3_agent` or the thin launcher `python b3.py`.

## The standard-library-only rule

B3 must run on a fresh Windows machine, a minimal Linux install, and Termux with no `pip install` step. That means:

- **Python standard library only.** Do not add third-party dependencies, vendored packages, or build steps. If a feature seems to need a library, look for a standard-library way first and discuss it in an issue before proposing an exception.
- Keep compatibility with Python 3.10+ and with all three platforms. Avoid POSIX-only or Windows-only APIs in shared code; put platform differences behind `b3_agent/platform_info.py`.
- Prefer small, readable modules over clever code. The next contributor may be reading on a phone in Termux.

## Component layout

| Path | Responsibility |
| --- | --- |
| `b3.py` | Thin launcher; the real code lives in the package. |
| `b3_agent/cli.py` | Command-line interface, chat loop, slash commands, suggestions, `/setup` and `/settings`. |
| `b3_agent/agent.py` | The tool-calling work loop that talks to the model and executes approved tools. |
| `b3_agent/api.py` | OpenAI-compatible API client: any custom base URL, streaming, retries, usage. |
| `b3_agent/config.py` | Configuration loading and saving, `.env` handling, defaults. |
| `b3_agent/platform_info.py` | Device detection for Windows, Linux, Termux, and macOS; per-device paths. |
| `b3_agent/tools.py` | Tools the model can request: file read/write, approved shell commands, system info, memory, lessons. |
| `b3_agent/session.py` | Saving, loading, and continuing chat sessions. |
| Memory, skills, and self-improvement modules | Local persistent memory, `skills/*/SKILL.md` loading, and approval-gated lessons. |
| Upgrader module | `b3 upgrade` / auto-upgrade, fast-forward only. |
| `install.ps1`, `install.bat`, `install.sh` | Per-platform installers so users can just type `B3`. |
| `skills/` | Built-in skills: `coding`, `research`, `file-organisation`, `terminal-help`. |
| `tests/` | Unit tests. They must run offline with a mocked API. |
| `docs/` | Longer user documentation. |

Keep changes inside the component that owns the behavior. If a change needs to touch several components, say why in the pull request description.

## Tests

- Run the full suite before proposing a change: `python -m unittest discover -s tests -v`, plus `python b3.py --check`.
- **Tests must mock the API.** No test may need a real API key, a network connection, or a real git remote. Mock HTTP responses, subprocesses, and the filesystem where a test would otherwise touch the user's real configuration, memory, or sessions.
- Add or update tests for every behavior change, including the failure case: missing key, unreachable API, declined approval, conflicting upgrade, and each platform branch you touch.
- CI runs on Linux (Python 3.10-3.12) and Windows (Python 3.12). A change that only works on your machine is not finished.

## Rules that must never break

- **Real API only.** No demo, mock, or fake-answer mode in the product. Any custom OpenAI-compatible base URL must keep working, not only the default provider.
- **Shell approval rule.** Write and run tools must always ask for human approval before acting. Never add a silent execution path, an auto-approve default, or a way for model output, a skill, or a web page to approve its own command. `/run` follows the same rule.
- **Never commit keys or `.env`.** API keys belong in your local `.env` or configuration only. Never commit a real key, a filled-in `.env`, memory files, session files, or lessons from your machine. Check `git status` before every commit; if a secret was committed, rotate it immediately and say so in the issue or pull request.
- **Local data stays local.** Memory, skills, sessions, and self-improvement lessons live on the user's device and are never uploaded by B3.
- **Upgrades stay fast-forward only** and must never overwrite local changes, `.env`, memory, or sessions.
- Keep the one-screen terminal experience: setup, settings, slash suggestions, tool work, and results all inside `B3`.

## Skills

Skills live in `skills/<name>/SKILL.md` with simple frontmatter (`name` and `description`) followed by: When to use, Instructions, Workflow/steps, Safety rules, and Examples. Write instructions a terminal agent can actually follow with its file and approved-command tools, and keep the safety rules at least as strict as the core approval rules. A skill must never instruct B3 to skip approval, hide an action from the user, or delete without explicit approval.

## Proposing a change

1. Open an issue first for anything larger than a small fix, describing the problem and the platform you saw it on.
2. Make the smallest change that solves it, with tests.
3. Run the full test suite and `python b3.py --check`.
4. **Mention the platform you tested on** in the pull request - for example "Tested on Windows 11 PowerShell, Python 3.12" or "Tested on Termux, Python 3.12" - and say which platforms you could not test.
5. Describe what changed, why, and how you verified it. Note any behavior, configuration, or file-format change so it can go into `CHANGELOG.md`.

Security problems are the exception to public issues: report them privately as described in `SECURITY.md`.
