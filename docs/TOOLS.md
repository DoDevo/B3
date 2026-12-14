# B3 tools

Local tools live in `b3_agent/tools.py`. This page is the contract for
anyone wiring them into the agent or a provider payload.

## Schema shape: send definitions, not bare specs

OpenAI-compatible providers (OpenRouter, OpenAI, custom base URLs)
expect each tool wrapped as `type: "function"`:

```json
{
  "type": "function",
  "function": {
    "name": "read_file",
    "description": "Read a text file with line numbers; use offset/limit to paginate.",
    "parameters": {
      "type": "object",
      "properties": {"path": {"type": "string"}},
      "required": ["path"],
      "additionalProperties": false
    }
  }
}
```

Sending the bare `{name, description, parameters}` spec is rejected by
providers with HTTP 400 (`missing field type`). In code:

| Name | Shape | Use |
| --- | --- | --- |
| `FILE_TOOL_SCHEMAS` | bare specs | internal only; kept for existing callers/tests. **Never send to a provider.** |
| `FILE_TOOL_DEFINITIONS` / `TOOL_DEFINITIONS` | `{type: function, function: {...}}` | provider payload |
| `file_tool_definitions()` | same, fresh deep copies | provider payload when you may mutate it |
| `tool_definition(spec)` | wraps one bare spec (idempotent) | normalising a mixed list |
| `validate_tool_definitions(defs=None)` | list of problems, `[]` = OK | audit before sending; catches missing wrapper, bad/duplicate names, `required` not in `properties`, untyped properties |

Every parameter has a `description`, numeric bounds where the tool
clamps anyway, and `additionalProperties: false` so a model inventing
arguments fails loudly instead of being silently ignored.

## Tools

| Tool | Approval | Notes |
| --- | --- | --- |
| `read_file` | no | Line numbers, `offset`/`limit` paging, streamed (large logs are not loaded into memory). Binary files are refused with a pointer to `file_info`/`hash_file`. |
| `search_files` | no | Regex content search or filename glob (`target: "files"`); skips `.git`, venvs, `node_modules`, credential paths, binaries and files over 2 MB; scan stops after 5000 files with a note. Filename patterns may not escape `path` (`..`/absolute are errors). |
| `list_directory` | no | Folders first, capped at `max_entries` (max 1000). |
| `file_info` | no | Type, size, modified time (UTC), entry or line count. |
| `hash_file` | no | Streamed `sha256` (default), `sha512` or `sha1` checksum for integrity checks. |
| `calculate` | no | Numbers and `+ - * / // % **` only, never `eval`. Division by zero and huge powers (`9**9**9`) fail fast with a clear message. |
| `write_file` | **yes** | Full-content write, parents created, atomic via temp file + replace. |
| `patch` | **yes** | Exact-match edit; ambiguous matches need context or `replace_all`; returns a unified diff. |
| `terminal` | **yes** | Shell command, `workdir`, timeout clamped to 1-600 s, output capped at 20000 chars, `[exit N]` always reported. |

Legacy helpers used by `agent.py`/`cli.py` (`calculate`, `system_info`,
`read_text_file`, `write_text_file`, `list_directory`, `run_command`)
keep their signatures and share the same guards.

## Approval

`APPROVAL_REQUIRED_TOOLS = {"write_file", "patch", "terminal"}`;
`requires_approval(name)` checks membership, `READ_ONLY_TOOLS` lists the
rest. Approval is enforced at dispatch time:

```python
from b3_agent.tools import dispatch_file_tool

result = dispatch_file_tool(
    name, args,
    approve=lambda tool, arguments: ask_user(tool, arguments),  # -> bool
    require_approval=True,
)
```

- `approve` returning falsy, or raising, blocks the call: the result is
  `Error: approval denied ...; no change made.` (fail closed).
- `require_approval=True` with no `approve` refuses mutating tools.
- With neither argument, the caller is responsible for having obtained
  approval first. That legacy mode exists for existing callers; new
  wiring should always pass an approver. **Note:** as of this lane,
  `agent.py` does not yet dispatch through `dispatch_file_tool` (it has
  its own approval gate); wiring it to `FILE_TOOL_DEFINITIONS` plus an
  approver is the follow-up, outside the tools lane.

## Error contract

`dispatch_file_tool(name, args)` **never raises** for a tool error and
always returns a string. Failures start with `Error: ` and say how to
fix the call, for example:

- unknown tool -> lists the available tools;
- missing required argument -> names it;
- unexpected argument -> names it and lists the allowed ones;
- `args` may be a dict **or** a JSON-object string (models emit both);
  invalid JSON / non-objects are reported, not crashed on;
- permission, OS, value and type errors from the tool itself are
  wrapped as `Error: <tool> failed: <reason>`.

Direct function calls (`read_file(...)`, `calculate(...)`, ...) may
raise the documented `ValueError`/`OSError`/`PermissionError` instead;
the file tools also return `Error: ...` strings for expected problems
(missing file, directory instead of file, pattern not found, ...).
Integer arguments are coerced and clamped (`limit`, `timeout`, ...);
a non-integer such as `"abc"` or `1.5` is a clear error, not a crash.

## Credential guard

Every file tool refuses credential paths, including through symlinks
(paths are resolved first) and case-insensitively for Windows:

- `.env` and `.env.*` (except `.env.example` / `.env.sample` /
  `.env.template`), `.netrc`, `.git-credentials`, `credentials[.json]`,
  `shadow`, `id_rsa`/`id_ed25519`/`id_ecdsa`/`id_dsa`;
- anything under `.ssh/`, `.gnupg/`, `.aws/`, `.azure/`, `.kube/`;
- private-key suffixes `.pem`, `.key`, `.p12`, `.pfx`, `.keystore`.

Secrets are never read, searched, hashed or written by tools, and no
tool needs an API key. `search_files` silently skips credential files
it walks past; naming one directly is an explicit error.
