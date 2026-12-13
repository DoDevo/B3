# Migrating from Hermes Agent to B3

This guide is for people who already use Hermes Agent and want to try
B3 without losing the things they have taught their agent. B3 is a
smaller, standard-library-only terminal agent: it aims at the same
kind of work (chat, tools, memory, skills, scheduling, gateways) with
a much smaller footprint, so the move is mostly about carrying over
your configuration, memory, and skills, then re-entering credentials
by hand.

Nothing in this guide deletes or modifies your Hermes install. Keep
it until B3 has earned the job.

## 1. Before you start

1. Back up Hermes the way you normally would (copy its home directory,
   typically `~/.hermes` on Linux/macOS/WSL2 or `%LOCALAPPDATA%\hermes`
   on native Windows).
2. Note down, on paper or in a password manager, which providers and
   messaging platforms you actually use. You will re-enter those
   credentials in B3; do not plan to copy token files across.
3. List the skills and scheduled jobs you rely on. Skills mostly move
   as files; schedules are recreated.

## 2. Install B3 and find its data directory

Follow `docs/INSTALL.md`, then run `b3` once and use `/doctor` to see
the platform B3 detected and where it keeps its data:

| Platform | B3 data directory |
| --- | --- |
| Windows | `%APPDATA%\B3` |
| macOS | `~/Library/Application Support/B3` |
| Linux | `$XDG_DATA_HOME/b3`, else `~/.local/share/b3` |
| Termux | under the Termux home, following the Linux rule |

Memory, sessions, skills you add, and backups live in that directory.
Configuration comes from environment variables and a local `.env`
file (see `.env.example`); it does not live in the data directory.

## 3. Providers and authentication: the main difference

Hermes offers many providers, OAuth logins, and a bundled portal
subscription. B3 deliberately keeps this simple:

- Set one API key: `B3_API_KEY`, or a provider key such as
  `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, or
  `GEMINI_API_KEY` in your environment or `.env`.
- Pick the model with `B3_MODEL`, or in-session with `/model NAME`.
- Point at a compatible endpoint (including a local one) with
  `B3_BASE_URL`.
- There is no B3 account, portal, or OAuth flow to sign in to. If a
  Hermes provider was reached through an OAuth login rather than an
  API key, obtain a key from that provider, or choose a key-based
  provider, before switching.
- Messaging gateway tokens (Telegram, Discord, and friends) are
  also re-entered in B3's own configuration. Never copy another
  program's credential store and expect B3 to read it.

Treat the move as a chance to rotate keys you have not rotated in a
while: create fresh keys for B3, and revoke the old ones once you
stop using Hermes.

## 4. Configuration

There is no automatic config converter, because the two config
formats describe different option sets. Translate by intent:

| Hermes setting | B3 equivalent |
| --- | --- |
| Provider + model choice | `B3_API_KEY` / provider key, `B3_MODEL`, `/model` |
| Custom endpoint URL | `B3_BASE_URL` |
| Personality / persona file | Project instructions plus memory notes; review the text and paste what still applies |
| Command approval patterns | B3's approval prompts and allowlist settings; re-approve commands as they come up |
| Gateway platform settings | B3 gateway configuration, with fresh tokens |
| Cron jobs | Recreate with B3's scheduler (see section 7) |
| Terminal backend choice | B3 runs locally by default; see the backends documentation for alternatives |

Work through your Hermes config file top to bottom once, and for
each line either find its B3 counterpart above or consciously drop
it. Anything you cannot map is a candidate for a B3 issue.

## 5. Memory

Hermes keeps curated memory and a user profile as Markdown
(`MEMORY.md`, `USER.md`). B3 keeps memory as JSON in its data
directory (`memory.json`) and adds to it with `/remember NOTE`
(`/memory` shows what is stored).

Recommended path:

1. Read your Hermes memory files. They are yours; skim for anything
   stale, wrong, or too sensitive to carry into a new tool.
2. Re-enter the keepers with `/remember`, one fact per note, in your
   own words. This takes minutes and doubles as a cleanup.
3. Alternatively, copy the Markdown files into the B3 data directory
   as reference notes and distil them into `/remember` entries over
   your first sessions. B3 backups will carry those files along.

Do not paste secrets into memory notes in either system.

## 6. Skills

Both systems use skill folders built around a `SKILL.md` file, so
skills are the most portable part of the move:

1. Copy each skill folder you wrote or trust into B3's `skills/`
   area (the data directory for personal skills, or the repo
   `skills/` folder for shared ones).
2. Read every `SKILL.md` and any bundled script before first use.
   A skill is instructions plus code your agent may run; only carry
   over skills you would run yourself.
3. Check for Hermes-specific commands, paths (`~/.hermes/...`), or
   tool names inside the skill text and update them to B3's.
4. Test each skill on a small task before trusting it with real work.

Skills installed from a hub should be re-fetched from their original
source where possible, so you get the current version and its
provenance, rather than a stale copy.

## 7. Sessions, schedules, and gateways

- **Sessions:** conversation history does not import directly. If a
  past conversation matters, export or copy a summary and seed B3
  with `/remember` notes or a project instruction file.
- **Schedules:** recreate each cron-style job in B3's scheduler and
  watch its first run. Check time zones explicitly; a job that ran
  at 09:00 in one system should still mean 09:00 in the other.
- **Gateways:** set up one platform at a time, with fresh tokens,
  and confirm who is allowed to talk to the bot before announcing
  it. Do not run both agents against the same bot token at once.

## 8. Command equivalents

| Task | Hermes | B3 |
| --- | --- | --- |
| Start chatting | `hermes` | `b3` |
| Choose provider/model | `hermes model`, `/model` | `B3_MODEL`, `/model NAME` |
| First-time setup | `hermes setup` | `b3` once, then `/doctor` |
| Fresh conversation | `/new`, `/reset` | `/new` |
| Compress context | `/compress` | `/compress` |
| Browse/use skills | `/skills`, `/<skill>` | `/skills` |
| Scheduled tasks | cron commands | B3 scheduler commands |
| Messaging gateway | `hermes gateway ...` | B3 gateway commands |
| Usage / insights | `/usage`, `/insights` | `/usage` where available |
| Stop current work | `/stop`, Ctrl+C | `/stop`, Ctrl+C |
| Health check | doctor-style commands | `/doctor` |
| Update | Hermes updater | `git pull` in the B3 clone, then reinstall if needed |

Exact B3 spellings are listed by `/help` inside a session; if this
table and `/help` disagree, `/help` wins.

## 9. Back up B3 (and move it again later)

B3 ships a backup module that zips its data directory - config
copies, memory, skills, and sessions - with a manifest of checksums:

```text
python -m b3_agent.backup export
python -m b3_agent.backup inspect <archive.zip>
python -m b3_agent.backup restore <archive.zip> --dry-run
python -m b3_agent.backup restore <archive.zip>
```

By default the archive lands in `<data directory>/backups/` and
**secrets are excluded**: `.env`, key files, and token stores are
left out, and secret-looking values in JSON config are redacted.
`--include-secrets` exists for moving your own machine-to-machine
copy, and prints a warning, because that archive is then as
sensitive as the keys inside it. Never commit a secrets-bearing
backup to git.

Restore never overwrites existing files unless you pass
`--overwrite`, and every file is checksum-verified before it is
written, so a damaged or tampered archive is refused.

## 10. Verify the move

- [ ] `b3` starts and `/doctor` reports the expected platform.
- [ ] A trivial prompt answers with the model you chose.
- [ ] `/memory` shows the facts you carried over.
- [ ] Each migrated skill runs on a small test task.
- [ ] Each recreated schedule fires once, at the right time.
- [ ] Each gateway answers only the people it should.
- [ ] A fresh B3 backup exports and restores into a scratch folder.
- [ ] Old Hermes keys are revoked once you no longer need them.

## 11. What does not migrate

Expect to leave behind, or rebuild by hand: OAuth sessions and
portal subscriptions, gateway pairing state, terminal-backend
containers and their filesystems, desktop/TUI preferences, voice
settings, usage history and billing views, and any plugin that
has no B3 counterpart. None of these block the move; they are the
price of a smaller tool, and each is a reasonable feature request
if you miss it.

## 12. Rolling back

B3 does not touch your Hermes home directory, so rollback is simply
starting Hermes again. If you rotated keys during the move, issue
fresh ones for Hermes rather than resurrecting revoked keys. Keep
your first B3 backup until the new setup has survived a week of
real work.
