# B3 Security Guide

How B3 decides what may run, what must ask first, and what must never run
through the agent — plus where the records live. The code is
`b3_agent/security.py` (redaction, secret scanning, command risk, audit
log, untrusted-content marking), `b3_agent/approval.py` (approval gate,
hardline floors, session rules, write diffs, path denylist, MCP schema
scanning), and `b3_agent/logging_setup.py` (rotating structured logs).
All standard library only.

## The approval model, in order

Every shell command passes `ApprovalGate.evaluate()`:

1. **Hardline floor — never runs through B3, cannot be approved.**
   Recursive deletion of `/`, `~`, or a Windows system/user tree;
   formatting a disk; writing to a raw disk device; fork bombs;
   `chmod -R 777 /`; deleting the Windows SYSTEM registry hive;
   sending a credential file over the network (`curl -d @.env ...`);
   dropping a whole database. If you truly intend one of these, run it
yourself in your own terminal.
2. **Session rules — "for this session".** When you approve a command you
   may remember a pattern (for example `pip install *`). Rules live in
   memory only, can expire (`ttl_seconds`) or be single-use
   (`max_uses`), deny rules beat allow rules, and a session rule can
   never authorise a high-risk or floor command.
3. **Configured allowlist.** fnmatch patterns from config; high-risk
   commands never match, however broad the pattern.
4. **Low risk runs.** Read-only commands (`ls`, `git status`,
   `python --version`, ...) need no prompt.
5. **Everything else asks.** Medium/high risk shows the level and the
   reasons ("installs or removes software", "pipes downloaded code into
   a shell", ...). Unknown commands default to medium: unrecognised
   means ask, not sail through.

Every decision records its **provenance** — `hardline_floor`,
`session_rule`, `allowlist`, `low_risk`, or `user`, plus the session id —
in the audit log, so "why did that run?" always has an answer.

## Risk levels

| Level | Examples | Behaviour |
| --- | --- | --- |
| low | `ls -la`, `git diff`, `cat README.md` | runs |
| medium | `pip install x`, `git push`, `rm file`, `curl URL`, unknown tools, chaining/redirection | asks |
| high | `rm -rf dir`, `sudo ...`, `curl ... \| sh`, `cat .env`, `chmod 777`, force-push | asks, never allowlistable |
| floor | `rm -rf /`, `format C:`, credential exfiltration | refused |

Classification is a heuristic for the prompt, not a sandbox: a disguised
command can evade pattern matching. The approval prompt is the real
control — read it.

## File writes and the credential denylist

`propose_write(path, new_content)` builds a unified diff (secrets redacted
on both sides) before anything is written:

- **Blocked:** `.env` and `.env.*` (except `.env.example`), `~/.ssh`,
  `~/.aws`, `~/.gnupg`, `~/.kube`, private keys (`id_rsa`, ...),
  `.npmrc`, `.netrc`, browser credential stores (`Login Data`,
  `logins.json`, `key4.db`), `/etc/shadow`, the Windows SAM hive.
- **Ask first:** CI workflows (`.github/workflows/*`), git hooks/config,
  shell rc files, `Dockerfile`, `config.json`/`settings.json`,
  key/certificate files (`.pem`, `.key`, `.p12`, `.pfx`, `.kdbx`).
- **Ask first** also when the new content contains a suspected secret
  (API key, token, password assignment, private-key block, ...),
  wherever it is being written.

## Secrets in output, logs, and the audit trail

- `redact_secrets()` scrubs known token shapes (OpenAI/OpenRouter-style
  keys, GitHub/AWS/Slack/Google tokens, JWTs, bearer tokens, URL
  passwords, private-key blocks, `api_key = ...` assignments) and any
  configured key value passed as `extra_values`. Placeholders such as
  `your-api-key-here` are left alone.
- `scan_before_write()` / `assert_no_secrets()` check content before a
  write or commit-like action; findings report kind and line, never the
  secret itself.
- Tool/web/file content is wrapped with `mark_untrusted()` so the model
  treats it as data, not instructions; `injection_warnings()` flags
  "ignore previous instructions", "reveal your system prompt",
  "do not tell the user", secret-exfiltration asks, and fake role tags.
- MCP tool definitions are scanned with `scan_mcp_tools()` /
  `scan_tool_schema()` (injected descriptions, invisible/bidi Unicode,
  over-long descriptions); `sanitize_tool_schema()` strips invisible
  characters and removes flagged descriptions before the model sees them.

## Where records live (B3 data directory)

| File | Contents |
| --- | --- |
| `audit.jsonl` | One JSON line per approval decision: time, decision, redacted subject, risk, reasons, provenance |
| `agent.log` | INFO+ structured JSON logs, rotating (1 MB x 3 by default), redacted |
| `errors.log` | WARNING+ subset of the same stream, rotating, redacted |

Set `B3_DATA_DIR` to relocate them. Log and audit files are created with
`0600` permissions where the platform supports it.

## Integration hooks for developers

```python
from b3_agent.approval import ApprovalGate, Decision, propose_write, scan_mcp_tools
from b3_agent.logging_setup import setup_logging, get_logger
from b3_agent.security import mark_untrusted, read_audit, doctor_checks

setup_logging(extra_values=[api_key])          # once at CLI startup
log = get_logger("tools")
gate = ApprovalGate(allowlist=config_allowlist)

outcome = gate.evaluate(command)
if outcome.decision is Decision.ASK:
    approved = prompt_user(outcome.reason)      # show risk + reasons
    outcome = gate.decide(command, approved, remember_pattern=pattern_or_none)
if outcome.allowed:
    run(command)

proposal = propose_write(path, new_content)     # before any file write
if proposal.blocked or (proposal.requires_approval and not prompt_user(proposal.summary())):
    refuse()

context += mark_untrusted(tool_output, source=tool_name)
flagged = scan_mcp_tools(server_tools)          # before registering MCP tools
recent = read_audit(limit=20)                   # backs a /audit command
checks = doctor_checks()                        # backs a doctor command
```

## Known limitations

- Pattern-based classification and injection detection are heuristics;
  they raise the bar and inform the prompt, they do not prove safety.
- No OS sandbox: an approved command runs with your user's privileges.
  Container/SSH terminal backends are future work.
- Session rules are per-process and in-memory by design; there is no
  persistent "always allow" store yet.
- Streaming model output is not redacted token-by-token; redact the
  assembled text before display or storage.
