# Gateway / Cron / Dashboard / ACP / LSP — Hermes parity (lane 4)

Original B3 code; Hermes was read-only reference for behaviour only.

| Area | Hermes | B3 | Status |
|---|---|---|---|
| Telegram gateway, allowlist, per-chat sessions, commands | yes | `gateway.py` router + Telegram long polling | implemented |
| DM pairing codes | yes | `PairingStore` (8-char, 1h, reuse, approve/revoke) | implemented (CLI wiring outside lane) |
| Home channel / sethome | yes | `set_home_channel`/`home_channel` persisted | implemented (command wiring outside lane) |
| Silence tokens `[SILENT]`/`NO_REPLY` | cron/gateway | `is_silent`, script-job suppression | implemented |
| Discord/Slack/Matrix/Teams/Google Chat/Mattermost/ntfy | native | signed generic webhook bridge (`normalize_webhook`, `verify_webhook_signature`) | adapted: no native sockets, avoids new deps |
| WhatsApp/Signal/SMS/Feishu/WeCom/DingTalk/QQ/Yuanbao/BlueBubbles/IRC/LINE/SimpleX/Raft | native | listed in `PLATFORMS` with reason | skipped: daemon/paid/region credentials or relay host required |
| Cron schedules (cron/interval/daily/one-shot), misfire collapse | yes | `scheduler.py` | implemented |
| Cron create/list/remove, pause/resume, update, trigger/run-now | yes | `update_job`/`trigger_job`/`pause_job`/`resume_job` | implemented |
| Cron repeat, deliver, skills, model/provider, context_from, script/no_agent, workdir, reasoning, toolsets | yes | `CRON_FIELDS` + `validate_cron_fields`, `cron_prompt_with_context`, `run_script_job`, `deliver_result`, `repeat_exhausted` | implemented as job fields/helpers; runner honours where wired |
| Dashboard status/sessions/memory/skills/usage | yes | existing sections | implemented |
| Dashboard cron/logs/config/gateway pages+APIs | yes | `/cron` `/logs` `/config` `/gateway` + `/api/...`, nav items | implemented read-only; config masked (set/empty only) |
| Dashboard chat + editable config/keys | yes | — | adapted/skipped: read-only dashboard by design, edit via CLI/env |
| ACP initialize/new/resume/fork/list/close/prompt/cancel/modes/models/commands/permissions | yes | `acp.py` | implemented |
| ACP session/load + history replay | yes | `session/load`, `loadSession: true` | implemented |
| LSP diagnostics (checkers, baseline delta, publish params) | yes | `lsp.py` DiagnosticsService | implemented |
| Real language servers (pyright/ts/gopls/rust-analyzer) | yes | `LspClient` stdio initialize/didOpen/publishDiagnostics/shutdown, `lsp_server_diagnostics` | implemented when server installed |

## Honest gaps

- Native non-Telegram gateway adapters are not implemented; the webhook
  bridge is the supported path and `PLATFORMS` says so per platform.
- Pairing/home/cron-field helpers need CLI/agent wiring, which lives in
  files outside lane 4 (`cli.py`/`agent.py` were not edited).
- Dashboard remains read-only; no in-browser chat or secret editing.
