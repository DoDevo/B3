# B3 frequently asked questions

Short answers to the questions new B3 users ask most. For setup
steps see `docs/INSTALL.md`; for moving from another agent see
`docs/MIGRATION.md`.

## What is B3?

B3 is a terminal AI agent written in Python using only the standard
library. You type `b3`, ask for things in plain language, and it can
read and edit files, run commands with your approval, remember facts
between sessions, and use skills. It runs on Windows, Linux, macOS,
and Android Termux.

## What do I need to run it?

Python 3.10 or newer and an API key for a model provider. There are
no third-party Python packages to install. Run `/doctor` inside B3
to check your platform, paths, and configuration.

## Which models and providers work?

Set `B3_API_KEY` (or a provider key such as `OPENAI_API_KEY`,
`OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, or `GEMINI_API_KEY`) in
your environment or a local `.env` file, pick a model with
`B3_MODEL` or `/model NAME`, and optionally point `B3_BASE_URL` at a
compatible endpoint, including a local server. See `.env.example`
for the full list. B3 has no account or subscription of its own;
you bring your own key and pay your provider directly.

## Where does B3 keep my data?

In a per-user data directory:

| Platform | Data directory |
| --- | --- |
| Windows | `%APPDATA%\B3` |
| macOS | `~/Library/Application Support/B3` |
| Linux / Termux | `$XDG_DATA_HOME/b3`, else `~/.local/share/b3` |

Memory (`memory.json`), sessions, personal skills, and backups live
there. API keys belong in environment variables or `.env`, not in
the data directory.

## How do I back up or move B3 to another machine?

```text
python -m b3_agent.backup export
python -m b3_agent.backup inspect <archive.zip>
python -m b3_agent.backup restore <archive.zip> --dry-run
python -m b3_agent.backup restore <archive.zip>
```

The export is one zip (by default in `<data directory>/backups/`)
holding config copies, memory, skills, and sessions, plus a
manifest with a checksum for every file. Restore verifies those
checksums and refuses to overwrite existing files unless you pass
`--overwrite`. On the new machine, install B3, restore, then
re-enter your API key.

## Are my API keys inside the backup?

No, not by default. `.env`, key files, and token stores are left
out, and secret-looking values in JSON config are replaced with a
redaction placeholder. `--include-secrets` opts in for your own
machine-to-machine moves and prints a warning: that archive is as
sensitive as the keys in it, so store it like a password and never
commit it to git.

## How does memory work?

`/remember NOTE` stores a fact, `/memory` lists what B3 remembers,
and relevant notes are offered back to the model in later sessions.
Memory is a plain JSON file in the data directory, so you can read,
edit, or delete it yourself. Do not store passwords or API keys in
memory notes.

## What are skills, and are they safe?

A skill is a folder with a `SKILL.md` file describing how to do a
task, sometimes with helper scripts. B3 loads skills from its
`skills/` areas and lists them with `/skills`. Treat a skill like
any code you run: read it before first use, prefer skills from
sources you trust, and be extra careful with bundled scripts.

## Will B3 run commands without asking?

No. Commands that change your system go through an approval prompt,
and you can allowlist patterns you trust. Read approval prompts
carefully, especially for delete, move, network, and install
commands. If you are ever unsure, decline and ask B3 to explain.

## Can B3 talk to Telegram, Discord, or other chat apps?

Yes, through its gateway support. Set up one platform at a time
with a fresh bot token, confirm exactly who is allowed to talk to
the bot, and never run two agents against the same token at once.
Gateway tokens are credentials: keep them in `.env`, out of git,
and out of backups you share.

## Can B3 run tasks on a schedule?

Yes, B3 has a scheduler for recurring prompts. After creating a
job, watch its first run and double-check the time zone, so a
09:00 job really means 09:00 where you live.

## Does B3 work offline or with a local model?

B3 itself needs no account and makes no calls of its own, but the
model does the thinking. Point `B3_BASE_URL` at a local compatible
server and B3 can work without sending prompts to a cloud provider.
Tools that fetch web pages obviously still need a network.

## I use Hermes Agent. What changes if I switch?

See `docs/MIGRATION.md`. In short: skills move as files, memory is
re-entered or distilled into notes, schedules and gateways are
recreated, and credentials are re-entered by hand because B3 uses
plain API keys instead of OAuth or a portal subscription.

## How do I update B3?

`git pull` in your B3 clone, then re-run the installer if the
release notes say to. Back up first (`python -m b3_agent.backup
export`) so you can roll back your data as well as the code. See
`docs/RELEASE.md` for how versions and changelogs work.

## Something broke. What should I check first?

1. Run `/doctor` and read what it reports.
2. Confirm your API key and model name are set where B3 reads them
   (environment or `.env`), and that the key has quota.
3. Try `/new` for a fresh conversation if a session seems stuck.
4. Check whether a backup restore or skill edit coincided with the
   problem; restore into a scratch folder to compare.
5. If you file an issue, include your platform, Python version,
   the exact error, and the steps that reproduce it. Never paste
   API keys or gateway tokens into an issue.

## How do I report a security problem?

Follow `SECURITY.md` in the repository root. Do not open a public
issue containing a live credential or an unpatched exploit.

## I just installed B3. What do I do first?

Run `b3 first-run` for a 2-minute guide, or go straight to:

1. `b3 setup` - choose a provider and model. Press Enter to accept
   each default in [brackets]. Local needs no API key; a cloud key is
   typed hidden and never printed. Safe to re-run any time.
2. `b3 doctor` - verify config, key and connection. If a line flags
   provider, key or model, re-run `b3 setup`.
3. `b3` to chat (just type; `/help` lists slash commands, typing `/`
   shows suggestions, Ctrl+C cancels, `/exit` leaves), or one-shot
   with `b3 --ask "hello"`.

`b3 help` groups commands into Start here / Setup and health /
Everyday / Inside chat. When a command fails, B3 prints a
"Next step:" hint - usually `b3 doctor` first, then `b3 setup` if
it flags provider, key or model.
