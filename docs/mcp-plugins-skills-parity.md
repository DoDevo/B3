# MCP, plugins and skills — Hermes parity (lane 5)

B3 was audited file by file against Hermes Agent (NousResearch/hermes-agent,
read-only reference). All B3 code below is original; no Hermes code was copied.
Only the lane files, tests and docs were changed — `agent.py`, `cli.py` and
`advanced.py` were not edited, so wiring new helpers into the CLI/agent is a
follow-up for those owners.

| Area | Hermes behaviour | B3 file(s) | Status |
| --- | --- | --- | --- |
| MCP stdio transport | JSON-RPC over stdio, initialize handshake, tools/resources/prompts, ping, utility tools | `b3_agent/mcp.py` | Present; protocol negotiation now covers 2025-06-18, 2025-03-26 and 2024-11-05 |
| MCP config | `mcp_servers` config, `${ENV_VAR}` substitution everywhere, enabled/disabled, per-server timeouts | `mcp.py` (`servers_from_config`, `expand_config_env`, `normalize_server_config`, `validate_server_config`) | Added |
| MCP tool selection | Persisted include/exclude globs per server | `mcp.py` (`tool_matches_filter`, `filter_mcp_tools`, `save_tool_selection`) | Added |
| MCP tool naming | Sanitised, collision-free tool names | `mcp.py` (`safe_tool_name`, `ToolNameRegistry`) | Added |
| MCP results | Text/image/audio/resource content, structured content, error flag, truncation | `mcp.py` (`render_tool_result`) | Added; binary payloads are summarised, not dumped |
| MCP annotations | readOnly/destructive/idempotent/openWorld hints drive approval | `mcp.py` (`tool_annotations`, `tool_needs_approval`) | Added |
| MCP sampling/elicitation/roots | Server-initiated requests, spend limits, decline by default | `mcp.py` (`ServerRequestHandler`, `build_client_capabilities`), `mcp_http.py` validators | Added |
| MCP lifecycle | Lazy start, recycling memory-heavy stdio servers, presets | `mcp.py` (`should_recycle_server`, `MCP_PRESETS`) | Policy added; process recycling is wired by the manager owner |
| MCP HTTP transport | Streamable HTTP, SSE responses, session id, resumability | `b3_agent/mcp_http.py` | Present; SSE parsing/`last_event_id` added |
| MCP OAuth | Protected-resource + authorization-server discovery (path-aware), dynamic registration, PKCE, refresh, own OAuth app (no DCR), client-secret/private-key auth, scope step-up on `insufficient_scope` | `mcp_http.py` | Discovery URLs, `parse_www_authenticate_full`, `scope_step_up`, `validate_oauth_config`, `oauth_client_auth`, revocation/introspection forms added |
| MCP HTTP security | mTLS, custom CA, per-user identity header, env substitution in headers | `mcp_http.py` (`mtls_context`, `identity_headers`, `expand_headers_env`) | Added |
| Plugin manifests | `plugin.yaml` with kind (standalone/backend/exclusive), provides_tools/hooks/commands, requires_env, platforms, config | `b3_agent/plugins.py` (`read_plugin_manifest`, `parse_plugin_yaml`, `validate_plugin_manifest`) | Added; `plugin.json` still supported |
| Plugin discovery | User, project (opt-in env), bundled, pip entry points (`b3_agent.plugins` and `hermes_agent.plugins`), category folders, enabled/disabled lists (disabled wins), exclusive selection | `plugins.py`, `b3_agent/plugin_sources.py` | Added/completed |
| Plugin registration | `register(ctx)` with register_tool/hook/command/cli_command/skill/provider, namespaced tool schemas | `plugins.py` (`PluginContext`, `load_plugin_with_context`) | Added |
| Plugin grants/consent | Capability grants, declared-capability enforcement, consent bound to code digest (code change re-prompts), consent prompt text, grant expiry | `plugins.py`, `plugin_sources.py` (`request_plugin_consent`, `install_plugin_local`, `remove_plugin`, `plugin_doctor`) | Added |
| Skills format | `SKILL.md` frontmatter incl. nested `metadata.hermes`, version/author/license/platforms/tags/related_skills, categories, external dirs, disabled list, conditional activation (requires/fallback tools, toolsets, env) | `b3_agent/skills.py` (`parse_skill_frontmatter`, `discover_skill_records`, `skill_is_active`) | Added |
| Skill rendering | `${SKILL_DIR}`/`${SESSION_ID}` substitution, opt-in inline shell, supporting files (references/templates/scripts/assets) with traversal guard | `skills.py` | Added |
| Skill usage | use/view/patch counts, first-seen, created-by, pinning | `skills.py`, `b3_agent/skill_admin.py` | Added |
| Skill safety | Trust tiers, security scan verdicts, audit with hash drift, `skill_manage` create/edit/patch/write_file/remove_file/delete (archive), version bump/diff | `skill_admin.py` | Added |
| Skill hub | Identifiers (`official/name`, `owner/repo@skill`, URLs, well-known), catalog search, install/update/uninstall, taps (custom repos with trust), well-known index, quarantine with scan/approve/reject/prune, bundles (save/list/load/invoke/install), hub lockfile + audit | `b3_agent/skillhub.py` | Added/completed |
| Skill curator | Config (interval/idle/stale/archive/consolidate/backup/prune-builtins), status/pause/resume/due, provenance eligibility (agent-created or adopted only; hub/builtin/pinned protected), first-seen seeding, dry-run reports, umbrella consolidation, backup pruning, lifecycle/ledger/snapshots | `b3_agent/skill_curator.py` | Added/completed |

## Remaining gaps (need owners outside this lane)

- `cli.py`/`agent.py` wiring: surface the new helpers as commands
  (`mcp test/configure`, `plugins install/enable/doctor`, `skills tap/bundle/
  quarantine/audit`, `curator status/run --dry-run`) and feed tool filters,
  annotations and recycling policy into the live MCP manager.
- Live stdio read timeouts and reconnect/backoff inside the existing client
  loop, and dynamic `tools/list_changed` refresh in the agent.
- OAuth browser flow already exists; wiring scope step-up re-authorisation and
  mTLS/identity headers into the HTTP client constructor is a follow-up.
- Marketplace is catalog-based; a hosted registry with ratings/downloads is
  out of scope for the client.

## Tests

`tests/test_mcp_plugins_skills_parity_lane5.py` covers every row above that is
pure or filesystem-local. CI also compiles every Python source file.
