# Lane 8 — Backends / Profiles / Security parity audit

Hermes (NousResearch/hermes-agent) was read only; all B3 code below is original.
Scope: `backends.py`, `terminal_session.py`, `profiles.py`, `profile_dist.py`,
`approval.py`, `security.py`, `logging_setup.py` + tests/docs.
`agent.py` / `cli.py` / `advanced.py` were not edited.

| Area | Hermes behaviour | B3 before | Fix in this lane |
|---|---|---|---|
| Local/Docker/SSH/Singularity backends | env scrubbing, guarded mounts, network choice | `scrub_env`/`guard_mounts`/`truncate_output` existed but were never called; full `os.environ` reached children | wired into `BaseBackend.run`; output redacted + capped |
| Docker extra args | config cannot undo sandbox | `--privileged`, `-v /:/host`, `--network host` accepted | `validate_docker_args` / `validate_network` reject sandbox-breaking args |
| Docker mounts | credential dirs never mounted | exact-path check only, symlinks/subpaths slipped | realpath guard blocks home, `.ssh/.aws/.gnupg/.config`, `/etc` etc. and system container paths |
| Cloud (Modal/Daytona) | real remote execution | honest unavailable stub | kept stub; `doctor_backends()` reports availability for every kind |
| Terminal sessions | persistent shell, background procs with readable output | `BackgroundRegistry.output()` returned `""` without wait and could pipe-deadlock; `send_input` bypassed approval | drain threads + bounded buffers; `send_input` consults approval; history bounded/redacted |
| Container/SSH sessions | guarded mounts, sync | mounts/network unvalidated; sync path could look like an option | validated on `ensure_container`; option-like sync paths rejected |
| Profiles/personas | isolated profiles, SOUL/persona, validated config | `approval_policy`, temperature, base_url unvalidated; base_url could embed credentials; default profile deletable; corrupt index silently reset | config validation, credential-free base_url, delete guard, corrupt-index backup, `persona_warnings()` |
| Profile distribution | manifest + checksums, secrets excluded | checksums optional/incomplete, duplicate zip entries, dangerous config (`approval_policy: never`, backend args) travelled, secret values in text files exported | complete-manifest check, duplicate rejection, dangerous keys stripped, secret values redacted in config/persona/skills |
| Approval policies | manual/smart/never, session + permanent allowlist, hardline floor even in never/yolo | allowlist/session globs blessed chained commands (`git status && rm file`); bare `*` session rule allowed | chained commands never match allow rules; bare `*` rejected; ttl/max_uses validated |
| Hardline blocks | rm -rf /, device wipes, credential exfiltration always blocked | split/long flags, trailing `--no-preserve-root`, `find / -delete`, vd/mmc/nvme devices, `cat cred \| curl` missed | all added to the floor |
| Path safety | credential paths denied, symlink-aware | `credentials.json`, service-account JSON, docker/gh credential stores allowed; symlink laundering; denied-file diff leaked shape | denied; resolved-path classification; diff withheld for denied paths |
| Secret redaction | provider tokens + assigned secrets everywhere | `OPENAI_API_KEY=...` / `AWS_SECRET_ACCESS_KEY=...` escaped (underscore defeats `\b`); several provider shapes missing | prefixed env assignments + Anthropic/Groq/xAI/HF/npm/PyPI/Stripe/Telegram/PEM patterns |
| Injection warnings | fake roles/tool calls, disregard, secrecy demands | narrower set; schema list strings unscanned | extended rules; schema text keys + list strings sanitized |
| Audit/logging | tamper-evident audit, private rotating logs, doctor | audit had no chain/fsync; rotated logs recreated with umask; doctor shallow | hash-chained audit + fsync + `verify_audit_chain`; rotation re-chmods 600; doctor checks chain/permissions/allowlist |

## Remaining gaps (honest)

- Cloud backends (Modal/Daytona) remain unavailable stubs — no SDK/credentials
  in B3; Hermes runs them for real.
- Env scrubbing swaps `os.environ` during a run (not thread-safe for parallel
  backend runs in one process).
- Timeout kills the shell, not the whole process group, in `backends.py`.
- SSH env values travel in the remote command string (visible in remote `ps`).
- Distribution integrity is checksum-based, not signed.
- Persona text from an imported profile is warned about, not sandboxed.

## Verification

`tests/test_lane8_hardening.py` covers the fixes above. GitHub Actions compile
step passes for every lane-8 file; the workflow currently stops at an
IndentationError in `b3_agent/subagent.py` (another lane, out of scope here),
so unit tests do not run until that is fixed.
