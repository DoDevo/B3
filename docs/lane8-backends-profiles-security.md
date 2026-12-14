# Lane 8 — Backends / Profiles / Security parity audit

Hermes (NousResearch/hermes-agent) was read first; approval/security/logging below are adapted for B3 under the MIT License (see NOTICE.md). Status: adapted = B3 implementation with different scope/mechanism, skipped = not implemented; no approval/security/logging area is claimed as identical (same) to Hermes.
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
| Approval policies | manual/smart/never, session + permanent allowlist, hardline floor even in never/yolo | allowlist/session globs blessed chained commands (`git status && rm file`); bare `*` session rule allowed | chained commands never match allow rules; bare `*`: `add('*')` rejected, `rules.allow('*')` never matches; ttl/max_uses validated; adapted, not same as Hermes approval package |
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

- Smart approval (LLM judge), gateway approval wait, and DM pairing are skipped; B3 approval is manual/smart/never policy only, with no hosted gateway wait or pairing flow.
- Container isolation is skipped for the host shell; approval floors are not a sandbox.
- Logging is adapted: agent.log/errors.log + audit.jsonl only; Hermes gateway.log/gui.log and async queue are skipped.

## Verification

`tests/test_lane8_hardening.py`, `tests/test_approval_logging.py`, and `tests/test_security.py` cover the approval/security/logging fixes above. In GitHub Actions Test B3 run 49237786919 (commit b3414a5, the `rules.allow('*')` never-match / `add('*')` rejects fix), those test modules pass on ubuntu and windows; the run's remaining failures (2 failures + 8 errors: providers fallback, commands audit/help-vs-dispatch, evals ancestors, lane7 delegate, slash filter/self-check) belong to other lanes and were not edited here.
