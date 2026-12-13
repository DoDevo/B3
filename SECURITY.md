# Security policy

## Reporting a problem

If you find a security problem in B3, please open a GitHub issue
with a clear description and steps to reproduce, without including
any real API key or private data. For sensitive reports, contact
the maintainer (MD BIPLOB HOSSAIN, @DoDevo) privately first.

## How B3 protects you

- **API keys:** stored only in your local `.env` (private file
  permissions where supported), masked in `/config`, never
  committed. `.env` is in `.gitignore`.
- **Memory and sessions:** stored locally in your per-device data
  directory, never committed, and only sent as context to your own
  configured API. Turn memory off in `/settings`.
- **Tool approval:** writing files and running shell commands
  always require your explicit approval in the terminal.
- **Safe calculator:** expressions are parsed with `ast`; B3 never
  uses `eval` on user input.
- **Self-improvement:** B3 never silently rewrites its own code.
  Improvements are saved as memory/skills only after you approve,
  with `SKILL.md.bak` rollback.
- **Upgrades:** fast-forward only (`git pull --ff-only`). B3 never
  force-updates or overwrites uncommitted local changes, `.env`,
  memory, or sessions. Auto-upgrade can be turned off in
  `/settings`, with `B3_AUTO_UPGRADE=0`, or `B3 --no-upgrade`.

## Your responsibility

Keep your API key private, review commands before approving them,
and only use API providers you trust, since your messages and
relevant memory context are sent to the API you configure.
