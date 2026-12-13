# Changelog

All notable changes to B3 are documented in this file.

## 0.2.0 - 2026-12-13

### Added

- Professional package layout: `b3_agent` with config, platform
  detection, API client, tools, session, agent, and CLI modules.
- Device detection for Windows, Linux, Android Termux, and macOS,
  with separate installers (`install.ps1`, `install.bat`,
  `install.sh`) and per-device data directories.
- `--platform` flag showing the detected device and its install steps.
- Streaming replies (`--stream`), retry with backoff on transient
  API errors, and token-usage tracking.
- Commands: `/sys`, `/platform`, `/read`, `/run` (approval required),
  `/model`, `/config`, `/usage`, `/history`, `/clear`, `/save`.
- Session save and `--continue`.
- Advanced configuration: temperature, max tokens, timeout, retries,
  and custom system prompt.
- `pyproject.toml` packaging with a `b3` console script.
- Full unit-test suite with a mocked API and GitHub Actions CI on
  Linux (Python 3.10-3.12) and Windows (Python 3.12).

### Changed

- `b3.py` is now a thin launcher; `python -m b3_agent` also works.
- README rewritten with device-specific install guides.

## 0.1.0 - 2026-12-13

- First release: small AI agent for the terminal.
- OpenRouter API by default (`openrouter/free`), any custom
  OpenAI-compatible API base URL supported.
- API key required; no demo mode.
