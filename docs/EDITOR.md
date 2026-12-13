# B3 in your editor (ACP + diagnostics)

B3 can be driven from an editor that speaks the Agent Client Protocol
(ACP): the editor launches B3 as a subprocess and exchanges
newline-delimited JSON-RPC 2.0 over stdio. A companion diagnostics
helper runs linters/compilers after edits and reports problems in
language-server shape. Both are original, standard-library-only code:
`b3_agent/acp.py` and `b3_agent/lsp.py`, tested by
`tests/test_acp_lsp.py` with a mock agent (no network, no API key).

## Quick start

```sh
python -m b3_agent.acp            # real B3 agent, ACP over stdio
python -m b3_agent.acp --mock     # offline echo agent (smoke tests)
python -m b3_agent.lsp src/app.py # diagnostics for one file
```

Stdout is reserved for protocol frames; logs go to stderr. Configure
your provider/model the usual B3 way before launching — ACP sessions
reuse the normal B3 configuration and approval policy.

### Zed-style agent server entry

```json
{
  "agent_servers": {
    "B3": {
      "command": "python",
      "args": ["-m", "b3_agent.acp"],
      "env": {}
    }
  }
}
```

Other ACP clients take the same command/args pair. Use `--mock` first
to verify the editor handshake: send a prompt and B3 echoes it; send
`approve: run shell command: ls` and the editor should show a
permission request.

## What the ACP server implements

| Method | Notes |
| --- | --- |
| `initialize` | Protocol version 1, honest capabilities, `agentInfo` |
| `authenticate` | No-op; B3 uses its own configured credentials |
| `session/new` | Absolute `cwd` required; returns modes + config options, advertises slash commands |
| `session/prompt` | Text, embedded resources and resource links; streams updates, returns `stopReason` |
| `session/cancel` | Notification; approvals deny and the turn ends `cancelled` |
| `session/list` / `session/close` / `session/resume` | In-memory sessions of this process |
| `session/set_mode` / `session/set_config_option` | `default`, `readonly`, `plan` |
| `session/set_model` | Sets `agent.config.model` when exposed |
| `ping` | Returns `{}` |

Streamed `session/update` notifications: `agent_message_chunk`
(final reply), `agent_thought_chunk` (status lines), `tool_call` /
`tool_call_update` (from B3 tool status), `available_commands_update`,
and `current_mode_update`. Unknown methods return JSON-RPC `-32601`,
unknown sessions `-32602`, malformed frames `-32700`.

### Tool approvals

When B3 needs approval, the server sends the editor a
`session/request_permission` request with `allow_once`,
`allow_always` and `reject_once` options. Safety rules:

- `allow_always` is remembered for that exact action description,
  per session only — never persisted.
- `readonly` and `plan` modes deny every approval without asking.
- A cancelled turn, a disconnected editor, a client error or a
  permission timeout (300 s) all deny. Approval never defaults open.

### Honest limitations (uncovered remainder)

- `loadSession` is **not** advertised: sessions do not survive a
  restart and `session/load` is not implemented. `session/resume`
  only resumes a session still in memory.
- Image/audio prompt blocks are not advertised; if sent anyway they
  are replaced with an omission note. Embedded text resources work.
- `mcpServers` passed to `session/new` are recorded but not connected
  (no http/sse MCP capability is advertised).
- The server does not call client `fs/*` or `terminal/*` methods;
  B3's own tools read/write the workspace directly, gated by the
  permission flow above.
- One process serves one workspace directory in practice: creating a
  session changes the process working directory to that session's
  `cwd`, so run one ACP process per workspace.
- Cancellation is cooperative: a model/tool call already running
  finishes, but its reply is discarded and approvals deny.

## Diagnostics helper (`b3_agent/lsp.py`)

This is a diagnostics runner, not a full language server. After B3
edits a file it can answer "did that introduce problems?":

```python
from b3_agent.lsp import DiagnosticsService, format_diagnostics

service = DiagnosticsService()          # defaults, see below
service.snapshot(["src/app.py"])        # baseline before the edit
# ... edit the file ...
new = service.new_since_snapshot(["src/app.py"])
print(format_diagnostics(new))          # only newly introduced problems
params = service.publish_params("src/app.py", new)
# params is ready for a textDocument/publishDiagnostics notification
```

Defaults need no configuration: Python files always get an in-process
syntax check (no code runs, no `.pyc` written), and `ruff` (else
`pyflakes`, else `flake8`), `mypy`, `eslint`, `tsc`, `gcc`/`g++`,
`go vet` and `shellcheck` are used when found on PATH. Output parsers
cover ruff/eslint JSON and the common `path:line:col: severity: msg`,
`path:line:col: CODE msg`, `path(line,col): error TSxxxx: msg` and
Python traceback shapes. Commands run without a shell, with a timeout
(30 s default); a missing tool is skipped with a note, a timeout
becomes a warning diagnostic.

Custom checkers come from a dict/list, a JSON file, or the
`B3_LSP_CHECKERS` environment variable. `{file}`, `{files}` and
`{cwd}` placeholders are substituted; without a placeholder the file
is appended:

```json
{"checkers": [
  {"name": "mine", "extensions": [".py"],
   "command": ["my-linter", "--json", "{file}"], "parser": "json"}
]}
```

CLI: `python -m b3_agent.lsp [--json] [--config FILE] files...`
exits 1 when any error-severity diagnostic is found.

Limitations: no long-lived language-server process, no
completion/hover/definition, no file watching, and one subprocess per
file per checker. Diagnostics are deduplicated and sorted; the
baseline delta compares path/line/column/severity/message/code, so a
problem that merely moves lines counts as new.

## Integration notes for the CLI owner

This lane intentionally did not edit `cli.py`, `agent.py`, `config.py`
or the workflow. To expose the subcommands, wire in `b3_agent/cli.py`
where other subcommands are dispatched:

```python
if argv and argv[0] == "acp":
    from .acp import main as acp_main
    return acp_main(argv[1:])
if argv and argv[0] == "lsp":
    from .lsp import main as lsp_main
    return lsp_main(argv[1:])
```

Until then, `python -m b3_agent.acp` and `python -m b3_agent.lsp`
are the entry points. A natural follow-up in the agent/tool layer is
calling `DiagnosticsService.snapshot` before a file write and
`new_since_snapshot` after it, feeding `format_diagnostics` back into
the conversation — that hook belongs to the tools lane, not here.

## Tests

```sh
python -m unittest tests.test_acp_lsp -v
```

The suite uses a mock echo agent and mock checker runners: handshake,
session lifecycle, streamed chunks, permission allow/reject/always/
failure, NDJSON round trip, diagnostic parsers (gcc/flake8/tsc/ruff/
eslint/traceback), baseline delta and publish-params shape.
