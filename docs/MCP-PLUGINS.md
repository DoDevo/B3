# MCP over HTTP, OAuth, and plugin sources

This lane adds the parts of MCP and plugin loading that the stdio
client (`b3_agent/mcp.py`) and the user-folder plugin loader
(`b3_agent/plugins.py`) did not cover. Everything here is original,
standard-library-only B3 code.

## Files

| File | What it does |
|---|---|
| `b3_agent/mcp_http.py` | Streamable-HTTP / SSE transport, OAuth browser flow, private token storage, reconnect + parking, sampling/elicitation handling, tool policy + circuit breaker |
| `b3_agent/plugin_sources.py` | Bundled / project / user / entry-point plugin discovery, capability grants, enable-disable state |
| `tests/test_mcp_http_plugins.py` | Mock-HTTP tests for both modules |

## MCP HTTP transport

`HttpTransport` is a callable `payload -> response dict`, the same
shape `McpClient` already accepts for stdio, so no client change is
needed to use it:

```python
from b3_agent.mcp import McpClient
from b3_agent.mcp_http import HttpTransport, TokenStore, transport_from_config

client = McpClient(HttpTransport("https://example.com/mcp"))
# or from one mcp_servers config entry:
transport = transport_from_config("demo", cfg, token_dir="~/.b3/mcp-tokens")
```

Behaviour:

- POSTs JSON-RPC with `Accept: application/json, text/event-stream`,
  `MCP-Protocol-Version`, and `Mcp-Session-Id` once the server issues
  one. Replies may be plain JSON or an SSE stream; `202` with an empty
  body is treated as a notification acknowledgement.
- A standalone GET event stream is available via `listen_once()`
  (sends `Last-Event-ID` for resumability; `405` means the server
  offers no stream and is not an error). `close()` DELETEs the session.
- HTTPS is required except on loopback; URLs with embedded
  credentials or fragments are rejected.
- `429/502/503/504` and connection errors retry with exponential
  backoff (honouring `Retry-After`, capped). After the retry budget a
  server is **parked** for `park_seconds`; calls then fail fast with
  `ParkedError` instead of stalling every agent turn. `health()`,
  `park()` and `unpark()` expose/control that state.
- A `404` on an established session clears it, replays the stored
  `initialize` payload once, then retries the original request
  (session-expired reconnect).
- Server-initiated requests inside an SSE reply are answered and
  POSTed back: `ping` always; `sampling/createMessage`,
  `elicitation/create` (form and URL mode) and `roots/list` only when
  the caller supplied a handler — otherwise sampling/roots are
  refused and elicitation is declined. Elicitation content is
  validated against the requested schema before it is returned.
- `ToolPolicy` provides per-server tool include/exclude glob filters
  plus a trust gate; `CircuitBreaker` stops calling a failing server
  until a reset timeout passes.

## OAuth

- Discovery: RFC 9728 protected-resource metadata, then RFC 8414
  authorization-server metadata (`discover_oauth`).
- Dynamic client registration (`register_client`) when the server
  offers it.
- Authorization-code flow with PKCE (S256) and `state`:
  `authorize_with_browser()` opens the authorization URL and catches
  the loopback redirect; `start_authorization()` +
  `exchange_code()` cover headless/paste-the-code use. On a `401`,
  the transport refreshes once if it holds a refresh token, else
  raises `AuthRequired` carrying the authorization URL.
- Tokens are stored by `TokenStore`: one file per server URL under a
  `0700` directory, written atomically with mode `0600` where the OS
  supports it. Tokens never appear in errors or logs
  (`redact_headers` for diagnostics).

Config entry shape understood by `transport_from_config`:

```json
{"url": "https://example.com/mcp", "timeout": 30,
 "headers": {"X-Api-Key": "..."},
 "oauth": {"client_id": "...", "scopes": ["mcp"],
           "authorization_endpoint": "...", "token_endpoint": "...",
           "redirect_uri": "http://127.0.0.1:8765/callback"}}
```

## Plugin sources

Discovery never executes plugin code; only `load_plugin()` does,
after the checks below.

| Source | Location | Trust |
|---|---|---|
| bundled | `b3_agent/bundled_plugins/<name>/plugin.json` + `plugin.py` | shipped with B3 |
| entrypoint | installed distributions, group `b3.plugins` | discovered via metadata only, not imported |
| user | the user's plugin folder (same folder `plugins.py` reads) | user's own code |
| project | `<project>/.b3/plugins/` | **disabled** until the user trusts that project root; symlinks escaping the root are refused |

Name collisions resolve project > user > entrypoint > bundled
(`merge_sources` / `discover_all`).

A directory plugin declares itself in `plugin.json`:

```json
{"name": "demo", "version": "1.0", "entry": "plugin.py",
 "capabilities": ["tools.register", "network"]}
```

Entry-point plugins may declare capabilities in distribution
metadata as `B3-Capabilities: network, tools.register`.

### Capability grants

Only capabilities with a real enforcing surface exist
(`CAPABILITIES` in `plugin_sources.py`): `tools.register`,
`tools.override`, `hooks`, `commands`, `llm.provider_override`,
`llm.model_override`, `network`, `filesystem.read`,
`filesystem.write`, `shell`, `env.read`, `memory.read`,
`memory.write`, `gateway.send`. Declaring an unknown capability is a
manifest error. Sensitive capabilities (`tools.override`,
`llm.provider_override`, `shell`, `env.read`, `filesystem.write`,
`gateway.send`) always need an explicit grant.

`CapabilityGrants` persists grants (private file, atomic write)
bound to a digest of name + version + capabilities, so a plugin
update that asks for more must be re-consented. `load_plugin()`
fails closed when a declared capability is ungranted;
`consent_summary()` renders the prompt lines; `PluginState`
persists enable/disable choices. Loaded modules expose `TOOLS` /
`HOOKS` / `COMMANDS` dicts or a `register()` callable, normalised by
`collect_registrations()`.

## Integration notes (for the owners of the neighbouring files)

These were deliberately **not** edited from this lane:

1. `b3_agent/mcp.py::load_mcp_config` keeps only entries with
   `command`. It should also keep entries with `url` and route them
   through `transport_from_config(name, cfg, token_dir=...)`, passing
   sampling/elicitation handlers only when the user enabled them.
   The stdio client's protocol version (`2024-11-05`) should be
   negotiated with the transport's (`2025-03-26`) in one place.
2. `b3_agent/plugins.py` should consult
   `plugin_sources.discover_all(...)` + `CapabilityGrants` +
   `PluginState` so bundled/project/entry-point plugins and consent
   appear alongside user-folder plugins, and project plugins stay
   off until trusted.
3. CLI/config lanes: surface `AuthRequired.authorization_url` as an
   "open this URL" prompt, a consent prompt from
   `consent_summary()`, and enable/disable + grant/revoke commands.
   Packaging lane: declare the `b3.plugins` entry-point group in
   `pyproject.toml` documentation for plugin authors.

## Audit against the Hermes reference (file by file)

| Hermes area | Covered here | Remainder / owner |
|---|---|---|
| `tools/mcp/transport.py` | HTTP + SSE, sessions, retries, parking, server-request dispatch | stdio transport stays in `mcp.py`; no async/concurrent multiplexing (B3 client is synchronous) |
| `tools/mcp/connection.py` | session-expiry re-initialize, parking/health | no background keepalive task or config hot-reload (runtime lane) |
| `tools/mcp/policy.py`, `handlers.py` | tool include/exclude + trust gate, circuit breaker, 401 refresh, reconnect | registry integration and per-tool timeouts belong to the agent/registry lane |
| `tools/mcp/elicitation.py` | form + URL mode, schema validation, decline-by-default | interactive prompt UI is the CLI lane |
| `tools/mcp/auth/*` | discovery, dynamic registration, PKCE browser flow, refresh, private storage | no device-code or client-credentials grant, no OS keyring, single account per server URL |
| `tools/mcp/runtime.py` | health/park state per transport | server registry lifecycle is the runtime lane |
| `hermes_cli/plugins_discovery.py` | bundled/user/project/entry-point, precedence, no-import discovery | no git install/update of plugins, JSON manifests only (no YAML) |
| `hermes_cli/plugin_capabilities.py` | capability vocabulary, consent summary, digest-bound grants | consent UI/CLI is the CLI lane |
| plugin manager enable/disable | `PluginState` persistence | wiring into `plugins.py`/CLI is integration (above) |

Known limits of this lane: the GET stream is polled with
`listen_once()` rather than held open on a thread; sampling handlers
receive the raw params and must enforce their own token budget;
capability grants gate loading, they are not an OS sandbox — a
granted plugin runs with B3's privileges.
