# Commands audit — B3 vs Hermes (2026-12-14)

Original B3 documentation. Hermes was read only as a command-name
inventory; no Hermes code or text is reproduced. Regression coverage:
`tests/test_commands_audit.py` (help enumeration vs AST dispatch branches,
safe live dispatch, CLI parser/gate, Hermes parity as expected failures).

## Method

- B3 slash surface: `b3_agent/agent.py` `COMMANDS` + `all_commands()` /
  `help_text()`, `b3_agent/advanced.py` `ADVANCED_COMMANDS` +
  `handle_advanced()`, and the REPL intercept in `b3_agent/cli.py`.
- B3 CLI surface: `cli.py` `build_parser()` flags, the `main()` subcommand
  gate, and `_subcommand()` handlers.
- Hermes surface: canonical slash registry (89 commands), its aliases,
  top-level CLI subcommands and top-level flags.
- Every B3 `/help` command was checked for a real dispatch branch (not
  `Unknown command`, not a stub); read-only commands are also dispatched
  live in the test. Side-effecting commands (`/setup`, `/upgrade`,
  `/update`, `/connect`, `/backup`, `/run`, `/speak`, …) are branch-checked
  only, so the test never touches the network, audio, or the filesystem
  outside a temp home.

## Slash commands

### Same name, dispatches in B3 (25)

`/help /new /clear /history /save /retry /undo /compress /stop /model
/fallback /voice /memory /toolsets /browser /skills /learn /mcp /plugins
/profile /usage /context /update /gateway /version`

Note: `/mcp` dispatches but is missing from `/help` (see Hidden, below).

### Adapted — B3 equivalent under a different name (17)

| Hermes | B3 |
|---|---|
| `/personality` | `/persona` |
| `/theme` | `--theme` flag (no slash form) |
| `/approvals` | `/approval` |
| `/tools` | `/toolsets` |
| `/bundles` | `/skills`, `/catalog` |
| `/cron` | `/schedule` |
| `/suggestions` | `/proposals` |
| `/blueprint` | `/schedule`, `/skills` |
| `/curator` | `/proposals`, `/learn` |
| `/resume` | `--continue` flag, `/session` |
| `/sessions` | `/session` (singular only — `/sessions` is Unknown) |
| `/status` | `/sys`, `/doctor` |
| `/export` | `/save` |
| `/debug` | `/doctor`, `/audit` |
| `/insights` | `/usage` |
| `/platforms` | `/platform` |
| `/quit` | `/exit` in help; `/quit` also intercepted by the REPL |

### Missing — no B3 equivalent, returns Unknown command (47)

`/redraw /editor /prompt /title /handoff /branch /rollback /snapshot
/pause /deny /background /bgreview /agents /journey /queue /steer /goal
/subgoal /loop /plan /moa /codex-runtime /footer /statusbar /battery
/timestamps /verbose /reasoning /fast /skin /pet /indicator /busy /yolo
/reload /reload-mcp /reload-skills /commands /whoami /diff /copy /paste
/image /restart /sethome /topup /kanban`

### Hermes aliases — all missing except `/exit`

`reset fork compact tasks learning memory-graph q ctx sb ts suggest bp v
bg` do not dispatch; only `exit` (for `quit`) works.

### B3-only slash commands (no Hermes canonical equivalent)

`/settings /setup /ping /upgrade /remember /catalog /backend /lang /skill
/lessons /improve /config /time /calc /sys /platform /read /run
/checkpoints /doctor /models /provider /providers /connect /auth
/session /schedule /persona /delegate /soul /eval /batch /proposals
/speak /transcribe /screenshot /approval /audit /backup`

### Hidden — dispatches but absent from `/help`

`/quit` (REPL intercept, `cli.py`), `/mcp`, `/disconnect`, `/forget`.

## CLI subcommands

B3 `main()` gate (reachable): `upgrade update setup doctor auth connect
disconnect provider models providers config backup restore backup-inspect
completion import-hermes acp lsp dashboard cron catalog plugins mcp
profile eval batch usage`.

Handled in `_subcommand()` but **unreachable** from `main()` (gate omits
them, so they fall into argparse and exit 2): `model gateway schedule`.

- Same as Hermes and reachable: `setup doctor backup checkpoints* config
  cron plugins mcp profile completion dashboard auth lsp update acp usage`
  (*checkpoints is a slash command in B3, not a CLI subcommand).
- Adapted: `chat` → bare `b3` / `--ask`; `tools` → `/toolsets`;
  `status` → `doctor` / `/sys`; `sessions` → `/session`; `version` →
  `--version`; `skills`/`memory`/`fallback` → slash forms; `curator` →
  `/proposals`; `insights` → `usage`; `approvals` → `/approval`;
  `bundles` → `catalog`; `import`/`migrate` → `import-hermes`;
  `export` → `/save`; `serve` → `gateway`/`dashboard`; `skin` → `--theme`.
- Missing CLI subcommands: `whatsapp login logout dump debug claw
  uninstall logs prompt-size pairing webhook kanban project computer-use
  secrets send proxy hooks pets browser clipboard cloud codex-runtime
  connectors console egress gui monitoring pause peer security slack vault
  verify webapp worktree journey moa`.
- B3-only: `upgrade connect disconnect provider models providers restore
  backup-inspect import-hermes catalog eval batch`.
- There is no positional prompt argument: an unknown first word is an
  argparse error (exit 2), not a one-shot prompt.

## CLI flags

- Same: `-h/--help --version --model --profile --continue`
  (but B3 `--continue` takes no session name/id value, and there is no
  `-c`/`-r` short form or `--resume <id>`).
- Adapted: `--ask` for Hermes `-z/--oneshot` and `-q/--query`; `--theme`
  for skin selection; `--backend`/`--platform`/`--base-url` cover part of
  `--provider`.
- B3-only: `--setup --upgrade --no-upgrade --check --lang --temperature
  --system --stream --no-stream`.
- Missing: `-z --oneshot -q --query --provider -r --resume --yolo
  --reasoning -t --toolsets -s --skills --ignore-user-config
  --ignore-rules --safe-mode --tui --cli -w --worktree --accept-hooks
  --no-restore-cwd --pass-session-id --max-turns --run-budget`.

## Mismatches for the core lane (agent.py / cli.py / advanced.py)

1. `cli.py` `main()` gate omits `model`, `gateway`, `schedule` although
   `_subcommand()` handles them — unreachable, argparse exit 2.
2. `agent.py` `/help` branch appends `ADVANCED_COMMANDS` lines to a
   `HELP_TEXT` that already includes them — every advanced command is
   listed twice.
3. `agent.py` advanced-result guard reads
   `locals().get("ADVANCED_COMMANDS", {})`, which is always empty there,
   so a failing advanced command degrades to `Unknown command` instead of
   surfacing its real error/result.
4. `agent.py` `COMMANDS` and `advanced.py` `ADVANCED_COMMANDS` overlap
   (`/catalog /backend /profile /learn /usage`, …) with different
   descriptions; `all_commands()` silently overwrites one.
5. `/mcp`, `/disconnect`, `/forget`, `/quit` dispatch but are not in
   `/help`; `/exit` is in `/help` but only the `cli.py` REPL intercepts
   it — `Agent.handle("/exit")` returns Unknown command.
6. `docs/EXAMPLES.md` advertises `/sessions`; only `/session` dispatches.
7. `advanced.py` `_lane_command()` falls back to importing an unrelated
   module / `main`/`run` when the named function is missing, which can
   run the wrong handler instead of reporting the command as broken.
8. `/proposals` with no argument falls through instead of printing usage
   (unlike `/eval` and `/batch`, which do).
9. 47 Hermes slash commands, 14 Hermes aliases, the CLI subcommands and
   flags listed above have no B3 equivalent yet.
