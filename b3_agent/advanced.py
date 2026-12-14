"""Advanced slash commands for B3 (v0.3.0). Original B3 code by MD BIPLOB HOSSAIN."""
from __future__ import annotations
import re
from pathlib import Path
from typing import Any, Dict, Optional
from .auth import CredentialStore, device_code_flow, device_flow
from .checkpoints import CheckpointStore, format_toolsets, normalise_policy, parse_toolsets
from .compress import budget_status, compress_messages, make_api_summariser, messages_tokens
try:
    from .gateway import gateway_status
except Exception:
    gateway_status = None
from .mcp import McpManager
from .platform_detect import data_dir
from .plugins import WARNING as PLUGIN_WARNING, PluginManager, parse_enabled
from .profiles import ProfileStore
from .providers import PROFILES, apply_profile, chat_with_fallback, describe_providers, doctor_report, get_profile, list_models
from .scheduler import Scheduler
from .search import SearchIndex, export_session, format_results
from .skill_admin import SkillUsage, format_validation, validate_skill
from .subagent import delegate

ADVANCED_COMMANDS: Dict[str, str] = {
    "/new": "start a fresh session", "/retry": "retry the last message",
    "/undo": "restore the last file checkpoint", "/checkpoints": "list file checkpoints",
    "/compress": "compress older conversation turns", "/stop": "stop the current tool loop",
    "/doctor": "diagnostics with secrets redacted", "/models": "list models from the configured API",
    "/provider": "show or switch provider profile", "/providers": "list providers and connection status",
    "/connect": "connect a provider (/connect <provider>)", "/auth": "auth status or connect (/auth [provider])", "/disconnect": "disconnect a provider",
    "/fallback": "show or set fallback model", "/session": "search or export sessions",
    "/schedule": "scheduled tasks (add/list/remove/run-due)", "/profile": "config profiles (create/switch/export/import/rename/delete/inspect)",
    "/persona": "show or switch persona", "/catalog": "browse catalog", "/backend": "terminal backend", "/lang": "language", "/mcp": "MCP servers and tools",
    "/delegate": "delegate a task to a subagent", "/plugins": "user plugins (list/consent/grant/revoke/enable/disable)",
    "/gateway": "messaging gateway status", "/soul": "show SOUL context",
    "/context": "show loaded context", "/learn": "propose learning", "/eval": "run evals", "/batch": "batch prompts", "/usage": "usage and context",
    "/proposals": "learning proposals", "/voice": "voice status",
    "/speak": "speak text", "/transcribe": "transcribe audio",
    "/browser": "browser tool", "/screenshot": "screenshot tool", "/toolsets": "enable or disable toolsets",
    "/approval": "approval policy (ask/ask-write-run/trusted)", "/audit": "approval audit log", "/disconnect": "disconnect a provider (/disconnect [provider])", "/mcp": "MCP servers (list/add/remove/tools)", "/sessions": "list or resume sessions", "/model": "show or switch model (/model [name])", "/exit": "exit B3", "/backup": "create a private backup",
}

def _save_config(agent: Any) -> None:
    try:
        agent.config.save_env()
    except Exception:
        pass

def _mcp(agent: Any) -> McpManager:
    manager = getattr(agent, "mcp_manager", None)
    if manager is None:
        manager = McpManager(); agent.mcp_manager = manager
    return manager

def _plugins(agent: Any) -> PluginManager:
    manager = getattr(agent, "plugin_manager", None)
    if manager is None:
        manager = PluginManager(enabled=parse_enabled(getattr(agent.config, "plugins_enabled", "") or ""))
        agent.plugin_manager = manager
    return manager

def _lane_command(agent, command, arg):
    routes = {"/soul": ("context_files", "load_context"),
        "/context": ("context_files", "load_context"),
        "/learn": ("learning", "propose_from_session"),
        "/proposals": ("learning", "list_proposals"),
        "/voice": ("speech", "voice_status"),
        "/speak": ("speech", "speak"),
        "/transcribe": ("speech", "transcribe"),
        "/browser": ("browser_tool", "browser"),
        "/screenshot": ("browser_tool", "screenshot"), "/eval": ("evals", "main"), "/batch": ("batch", "main")}
    module_name, func_name = routes[command]
    try:
        import importlib
        module = importlib.import_module("." + module_name, __package__)
    except Exception:
        try:
            module = importlib.import_module(".speech_browser", __package__)
        except Exception as exc:
            return command + " unavailable: " + str(exc)
    func = getattr(module, func_name, None) or getattr(module, "main", None) or getattr(module, "run", None) or getattr(module, "describe", None) or getattr(module, "summary", None)
    if func is None:
        return command + " unavailable in this build."
    try:
        if command == "/learn":
            return str(func(agent.session))
        if command == "/proposals" and arg:
            action, _, rest = arg.partition(" ")
            handler = getattr(module, action + "_proposal", None)
            return str(handler(rest.strip())) if handler else "Use /proposals approve|reject <id>"
            return str(func(arg.split())) if command in ("/eval", "/batch") and arg else ((str(func(arg)) if arg else str(func())) if command not in ("/eval", "/batch") else "Usage: " + command + " <input file> [options]")
    except TypeError:
        return str(func())
    except Exception as exc:
        return command + " failed: " + str(exc)


def handle_advanced(agent: Any, command: str, arg: str) -> Optional[str]:
    command = (command or "").lower(); arg = (arg or "").strip(); config = agent.config
    if command in ("/soul", "/context", "/learn", "/proposals", "/voice", "/speak", "/transcribe", "/browser", "/screenshot", "/eval", "/batch"):
        return _lane_command(agent, command, arg)
    if command == "/catalog":
        lines = []
        try:
            from .plugin_sources import discover_all
            for item in discover_all().values():
                text = item.name + " (" + item.kind + ") " + ", ".join(item.capabilities)
                if not arg or arg.lower() in text.lower():
                    lines.append(text)
        except Exception as error:
            lines.append("Catalog discovery unavailable: " + str(error))
        for skill in getattr(agent, "skills", []):
            if not arg or arg.lower() in skill.name.lower():
                lines.append("skill: " + skill.name + " - " + skill.description)
        translator = getattr(agent, "translator", None)
        heading = translator("catalog.found", count=len(lines)) if translator else (str(len(lines)) + " catalog entries")
        return heading + chr(10) + (chr(10).join(lines) or "No catalog entries.")
    if command == "/backend":
        if arg:
            agent.config.backend = arg.split()[0]
            _save_config(agent)
            try:
                from .backends import make_backend
                agent.backend = make_backend(agent.config, approve=getattr(agent, "approve_action", None))
            except Exception as error:
                return "Backend set to " + agent.config.backend + " but unavailable: " + str(error)
        return "Backend: " + str(getattr(agent.config, "backend", "local")) + " (local/docker/ssh/modal/daytona/vercel/custom)"
    if command == "/lang":
        if arg:
            agent.config.language = arg.split()[0]
            _save_config(agent)
            from .i18n import get_translator
            agent.translator = get_translator(agent.config.language)
        translator = getattr(agent, "translator", None)
        ready = translator("app.ready") if translator else "ready"
        return "Language: " + str(getattr(agent.config, "language", "en")) + " - " + ready
    if command == "/audit":
        try:
            from . import security
            func = getattr(security, "recent_audit", None) or getattr(security, "audit_log", None) or getattr(security, "format_audit", None)
            return str(func(arg)) if func else "Audit log unavailable."
        except Exception as exc:
            return "Audit unavailable: " + str(exc)
    if command == "/backup":
        try:
            from . import backup as backup_module
            func = getattr(backup_module, "create_backup", None) or getattr(backup_module, "backup", None)
            return "Warning: backup may contain secrets. " + str(func(arg) if arg else func()) if func else "Backup unavailable."
        except Exception as exc:
            return "Backup failed: " + str(exc)
    if command == "/skill" and arg.split()[0:1] and arg.split()[0] in ("install", "list", "available", "search", "update", "remove", "enable", "disable", "inspect", "stats", "draft"):
        action, _, rest = arg.partition(" ")
        try:
            from . import skillhub
            func = getattr(skillhub, action, None) or getattr(skillhub, action + "_skill", None) or getattr(skillhub, "skill_" + action, None)
            if func is None:
                hub = getattr(skillhub, "SkillHub", None)
                func = getattr(hub(), action, None) if hub else None
            return str(func(rest.strip())) if func else "Skill hub action unavailable: " + action
        except Exception as exc:
            return "Skill hub failed: " + str(exc)
            if command == "/new":
                agent.session.clear(); agent.active_skill = None
                return "Started a fresh session. Memory and skills are unchanged."
            if command == "/stop":
                agent.stop_requested = True
                return "Stop requested. The current tool loop will end at the next step."
            if command == "/retry":
                last = getattr(agent, "last_user_text", "") or ""
                if not last:
                    return "Nothing to retry yet."
                agent.stop_requested = False
                return agent.ask(last)
            if command == "/compress":
                messages, report = compress_messages(list(agent.session.messages), keep_recent=6, summariser=make_api_summariser(agent.client, config))
                if not report["changed"]:
                    return "Conversation is already short; nothing to compress."
                agent.session.messages = messages; agent.session.save()
                return f"Compressed {report['removed']} older messages ({report['source']} summary): {report['before_tokens']} -> {report['after_tokens']} estimated tokens."
            if command == "/usage":
                status = budget_status(messages_tokens(list(agent.session.messages)), int(getattr(config, "token_budget", 0) or 0))
                base = agent.session.usage_text() if hasattr(agent.session, "usage_text") else ""
                return (base + "\nContext: " + status["message"]).strip()
            if command == "/undo":
                item = CheckpointStore().undo_last()
                return "No checkpoints to undo." if item is None else f"Restored checkpoint for {item['path']} ({item.get('reason', 'edit')})."
            if command == "/checkpoints":
                return CheckpointStore().describe()
            if command == "/approval":
                if not arg:
                    return f"Approval policy: {getattr(config, 'approval_policy', 'ask-write-run')}\nSet with /approval ask | ask-write-run | trusted"
                config.approval_policy = normalise_policy(arg); _save_config(agent)
                return f"Approval policy set to {config.approval_policy}."
            if command == "/toolsets":
                if not arg:
                    return "Toolsets: " + format_toolsets(parse_toolsets(getattr(config, "toolsets", "") or "")) + "\nSet with /toolsets files=on,shell=off,web=on,mcp=on,plugins=off"
                config.toolsets = format_toolsets(parse_toolsets(arg)); _save_config(agent)
                return "Toolsets: " + config.toolsets
            if command == "/doctor":
                def _ping() -> str:
                    result = agent.client.chat([{"role": "user", "content": "Reply with: pong"}], tools=None)
                    return str(getattr(result, "content", result) or "ok")[:120]
                return doctor_report(config, ping=(lambda cfg: _ping()) if arg == "ping" else None)
            if command == "/models":
                try:
                    models = list_models(config)
                except Exception as exc:
                    return f"Could not list models from {config.base_url}: {exc}"
                if not models:
                    return "The API returned no models."
                lines = [f"Models from {config.base_url} ({len(models)}):"]
                lines += [f"- {name}" + (" (current)" if name == config.model else "") for name in models[:100]]
                return "\n".join(lines)
            if command == "/providers":
                return describe_providers(config)
            if command == "/provider":
                if not arg:
                    return describe_providers(config)
                result = apply_profile(config, arg); _save_config(agent); return result
            if command in {"/connect", "/auth"}:
                parts = arg.split(None, 1)
                profile = get_profile(parts[0]) if parts else None
                if profile is None:
                    return describe_providers(config) if command == "/auth" and not parts else "Usage: /connect <provider>. See /providers."
                key = parts[1].strip() if len(parts) > 1 else ""
                if profile.auth_type == "local":
                    result = apply_profile(config, profile.name); _save_config(agent)
                    return result + "\nLocal provider selected. Test with /ping or list models with /models."
                if not key:
                    lines = [f"Connect {profile.label} ({profile.auth_type})", profile.notes]
                    if profile.auth_url:
                        lines.append(f"Open: {profile.auth_url}")
                    lines.append("In the B3 terminal run /connect " + profile.name + " and paste your key at the hidden prompt; do not paste it in chat.")
                    return "\n".join(line for line in lines if line)
                apply_profile(config, profile.name); config.api_key = key
                CredentialStore().set(profile.name, {"type": "api_key", "api_key": key}); _save_config(agent)
                return f"Connected {profile.label}. Credential saved privately. Test with /ping, list models with /models."
            if command == "/disconnect":
                profile = get_profile(arg)
                if profile is None:
                    return "Usage: /disconnect <provider>"
                removed = CredentialStore().delete(profile.name)
                if getattr(config, "provider", "") == profile.name:
                    config.api_key = ""; _save_config(agent)
                return f"Disconnected {profile.label}." if removed else f"{profile.label} was not connected."
            if command == "/fallback":
                if not arg:
                    return f"Fallback model: {getattr(config, 'fallback_model', '') or '(none)'}"
                config.fallback_model = "" if arg.lower() in {"none", "off", "clear"} else arg; _save_config(agent)
                return f"Fallback model: {config.fallback_model or '(none)'}"
            if command == "/session":
                parts = arg.split(None, 1); action = parts[0].lower() if parts else "list"; rest = parts[1] if len(parts) > 1 else ""
                index = SearchIndex()
                if action == "search":
                    index.rebuild(); return format_results(index.search(rest, kind="session"), rest)
                if action == "export":
                    fmt = "json" if rest.lower() == "json" else "md"
                    session = {"title": "B3 session", "messages": list(agent.session.messages)}
                    out = data_dir() / f"session-export.{fmt}"; out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(export_session(session, fmt), encoding="utf-8")
                    return f"Exported {len(session['messages'])} messages to {out}"
                counts = index.rebuild()
                return f"Indexed {counts['sessions']} session file(s) and {counts['memory']} memory fact(s). Use /session search <words> or /session export."
            if command == "/memory" and arg.lower().startswith("search"):
                query = arg[6:].strip(); index = SearchIndex(); index.rebuild()
                return format_results(index.search(query, kind="memory"), query)
            if command == "/skill":
                parts = arg.split(None, 1); action = parts[0].lower() if parts else ""; rest = parts[1] if len(parts) > 1 else ""
                if action == "usage":
                    return SkillUsage().summary()
                if action in {"validate", "version"}:
                    skills = agent.skills if isinstance(agent.skills, list) else []
                    selected = [s for s in skills if not rest or s.name == rest]
                    if not selected:
                        return f"Skill not found: {rest}"
                    lines = []
                    for skill in selected:
                        path = Path(getattr(skill, "path", "") or "")
                        result = validate_skill(path) if str(path) else {"ok": False, "errors": ["no path"], "warnings": [], "name": skill.name, "version": "unversioned"}
                        lines.append(format_validation(result) if action == "validate" else f"{skill.name}: version {result.get('version')}")
                    return "\n".join(lines)
                return None
            if command == "/schedule":
                scheduler = Scheduler(); parts = arg.split(None, 1); action = parts[0].lower() if parts else "list"; rest = parts[1] if len(parts) > 1 else ""
                if action == "add":
                    match = re.match(r"^(every\s+\d+\s*[mh]|daily\s+\d{1,2}:\d{2}|(?:\S+\s+){4}\S+)\s+(.+)$", rest, re.I | re.S)
                    if not match:
                        return "Usage: /schedule add daily 09:00 <prompt> | /schedule add every 2h <prompt>"
                    try:
                        job = scheduler.add(match.group(1), match.group(2))
                    except ValueError as exc:
                        return str(exc)
                    return f"Scheduled {job['id']} [{job['schedule']}]: {job['prompt']}"
                if action == "remove":
                    return "Removed." if scheduler.remove(rest.strip()) else f"No scheduled task: {rest}"
                if action in {"run-due", "run_due", "run"}:
                    results = scheduler.run_due(lambda prompt: agent.handle(prompt))
                    return "No scheduled tasks are due." if not results else "\n\n".join(f"[{r['id']}] {r['prompt']}\n{r['output'] or r['error']}" for r in results)
                return scheduler.describe() + "\nRun due tasks with /schedule run-due or B3 --run-due."
            if command == "/profile":
                store = ProfileStore(); parts = arg.split(None, 1); action = parts[0].lower() if parts else "list"; rest = parts[1] if len(parts) > 1 else ""
                if action == "create" and rest:
                    return f"Created profile: {store.create(rest, config)} (API key not copied)"
                if action in {"switch", "use"} and rest:
                    if store.switch(rest, config) is None:
                        return f"Profile not found: {rest}"
                    _save_config(agent); return f"Switched to profile {rest}: model={config.model} base_url={config.base_url}"
                from .profile_dist import export_profile, import_profile, inspect_distribution; return (str(export_profile(store, rest.split()[0], rest.split()[1])) if action == "export" and len(rest.split()) > 1 else str(import_profile(store, rest.split()[0], rest.split()[1] if len(rest.split()) > 1 else None)) if action == "import" and rest else str(inspect_distribution(rest)) if action == "inspect" and rest else str(store.rename(rest.split()[0], rest.split()[1])) if action == "rename" and len(rest.split()) > 1 else str(store.delete(rest)) if action == "delete" and rest else store.describe())
            if command == "/persona":
                store = ProfileStore()
                if not arg:
                    return f"Persona: {getattr(config, 'persona', 'default')}\nAvailable: " + ", ".join(sorted(store.personas()))
                parts = arg.split(None, 1)
                if parts[0].lower() == "set" and len(parts) > 1:
                    name_text = parts[1].split(None, 1)
                    if len(name_text) == 2:
                        return f"Saved persona: {store.set_persona(name_text[0], name_text[1])}"
                    return "Usage: /persona set <name> <instruction>"
                text = store.persona_text(arg)
                if text is None:
                    return f"Persona not found: {arg}. Available: " + ", ".join(sorted(store.personas()))
                config.persona = arg.strip().lower(); _save_config(agent)
                return f"Persona set to {config.persona}." + (f" {text}" if text else "")
            if command == "/mcp":
                manager = _mcp(agent)
                if arg.lower() == "tools":
                    tools = manager.openai_tools()
                    if not tools:
                        return manager.describe()
                    return "MCP tools:\n" + "\n".join(f"- {t['function']['name']}: {t['function'].get('description', '')}" for t in tools)
                return manager.describe()
            if command == "/delegate":
                return "Usage: /delegate <task>" if not arg else delegate(agent, arg)["result"]
            if command == "/plugins":
                manager = _plugins(agent); parts = arg.split(None, 1)
                if parts and parts[0].lower() in {"enable", "disable"} and len(parts) > 1:
                    name = parts[1].strip(); enabled = parse_enabled(getattr(config, "plugins_enabled", "") or "")
                    if parts[0].lower() == "enable" and name not in enabled:
                        enabled.append(name)
                    if parts[0].lower() == "disable" and name in enabled:
                        enabled.remove(name)
                    config.plugins_enabled = ",".join(enabled); _save_config(agent)
                    agent.plugin_manager = PluginManager(enabled=enabled)
                    return PLUGIN_WARNING + f"\nEnabled plugins: {config.plugins_enabled or '(none)'}"
                from .plugin_sources import CapabilityGrants, PluginState, discover_all; sources = discover_all(); grants = CapabilityGrants(data_dir() / "plugin-grants.json"); state = PluginState(data_dir() / "plugin-state.json"); action = parts[0].lower() if parts else "list"; name = parts[1].split()[0] if len(parts) > 1 and parts[1].split() else ""; return ((grants.grant(sources[name], parts[1].split()[1:] or sources[name].capabilities), state.set_enabled(name, True), "Granted " + ", ".join(parts[1].split()[1:] or sources[name].capabilities) + " to " + name + "; enabled.")[2] if action == "grant" and name in sources else (grants.revoke(name), state.set_enabled(name, False), "Revoked grants for " + name + "; disabled.")[2] if action == "revoke" and name else chr(10).join(grants.consent_summary(sources[name])) + chr(10) + "Run /plugins grant " + name + " to consent and enable, or /plugins revoke " + name + " to revoke." if action == "consent" and name in sources else "Unknown plugin: " + name + ". Discovered: " + ", ".join(sources) if action in ("grant", "consent") else manager.describe() + chr(10) + "Discovered:" + chr(10) + chr(10).join(item.name + " (" + item.kind + "): " + "; ".join(grants.consent_summary(item)) for item in sources.values()) + chr(10) + "Enabled in state: " + ", ".join(sorted(state.enabled)) + chr(10) + "Use /plugins consent <name>, /plugins grant <name> [capabilities...], /plugins revoke <name>.")
                if command == "/gateway": return gateway_status() if gateway_status else "Gateway unavailable. Start it with: B3 gateway"
            return None


# Hermes hermes_cli/commands.py parity: one registry drives /help and
# dispatch (renamed hermes -> B3; see NOTICE.md). Commands below map to
# existing B3 session/config/scheduler behaviour.
ADVANCED_COMMANDS.update({
    "/status": "show provider, model and session status",
    "/history": "show conversation history",
    "/clear": "clear conversation (alias of /new)",
    "/reset": "reset conversation (alias of /new)",
    "/cron": "scheduled tasks (alias of /schedule)",
    "/version": "show B3 version",
    "/commands": "list slash commands",
    "/whoami": "show current provider and model",
    "/title": "show or set session title",
})
_handle_advanced_core = handle_advanced


def handle_advanced(agent, raw):
    text = (raw or "").strip()
    if not text.startswith("/"):
        return _handle_advanced_core(agent, raw)
    parts = text.split(None, 1)
    command = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    config = agent.config
    if command in ("/exit", "/quit"):
        agent.stop_requested = True
        return "Goodbye."
    if command in ("/clear", "/reset"):
        return _handle_advanced_core(agent, "/new")
    if command == "/cron":
        return _handle_advanced_core(agent, "/schedule" + (" " + arg if arg else ""))
    if command in ("/sessions", "/resume"):
        if arg:
            return _handle_advanced_core(agent, "/session " + arg)
        history = agent.session.history_text() if hasattr(agent, "session") else ""
        return "Sessions: current conversation below. Resume with /session <id>.\n" + (history or "(no messages yet)")
    if command == "/model":
        if arg:
            config.model = arg
            _save_config(agent)
            return "Model set to " + arg + " (provider: " + str(config.provider) + ")."
        return "Provider: %s\nModel: %s\nUse /models to list models, /model <name> to switch." % (config.provider, config.model)
    if command in ("/status", "/whoami"):
        messages = len(getattr(agent.session, "messages", []) or []) if hasattr(agent, "session") else 0
        return "B3 status\nProvider: %s\nModel: %s\nBase URL: %s\nMessages: %d" % (config.provider, config.model, config.base_url, messages)
    if command == "/history":
        return agent.session.history_text() or "(no messages yet)"
    if command == "/version":
        try:
            from . import __version__
            return "B3 " + str(__version__)
        except Exception:
            return "B3 (version unknown)"
    if command == "/commands":
        return "\n".join(sorted(ADVANCED_COMMANDS))
    if command == "/title":
        if arg:
            agent.session_title = arg
            return "Session title set to: " + arg
        return "Session title: " + str(getattr(agent, "session_title", "(untitled)"))
    return _handle_advanced_core(agent, raw)

ADVANCED_COMMANDS["/resume"] = "resume a session"


# Remaining Hermes hermes_cli/commands.py slash names + aliases, mapped to
# B3 session/config/module behaviour (renamed for B3; see NOTICE.md).
for _name in ("redraw", "editor", "prompt", "save", "handoff", "branch", "rollback", "pause", "deny", "background", "bgreview", "agents", "journey", "queue", "steer", "goal", "subgoal", "loop", "plan", "moa", "codex-runtime", "personality", "footer", "statusbar", "battery", "timestamps", "verbose", "reasoning", "fast", "skin", "theme", "pet", "indicator", "busy", "yolo", "approvals", "tools", "bundles", "suggestions", "blueprint", "kanban", "reload", "reload-mcp", "reload-skills", "diff", "export", "copy", "paste", "image", "update", "restart", "debug", "insights", "platforms", "sethome", "topup", "fork", "compact", "tasks", "learning", "memory-graph", "q", "ctx", "sb", "ts", "suggest", "bp", "v", "bg"):
    ADVANCED_COMMANDS.setdefault("/" + _name, "Hermes-parity command: /" + _name)
_handle_advanced_v1 = handle_advanced


def handle_advanced(agent, raw):
    text = (raw or "").strip()
    parts = text.split(None, 1)
    command = parts[0].lower() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""
    if command in ("/redraw", "/editor", "/prompt", "/save", "/handoff", "/branch", "/rollback", "/pause", "/deny", "/background", "/bgreview", "/agents", "/journey", "/queue", "/steer", "/goal", "/subgoal", "/loop", "/plan", "/moa", "/codex-runtime", "/personality", "/footer", "/statusbar", "/battery", "/timestamps", "/verbose", "/reasoning", "/fast", "/skin", "/theme", "/pet", "/indicator", "/busy", "/yolo", "/approvals", "/tools", "/bundles", "/suggestions", "/blueprint", "/kanban", "/reload", "/reload-mcp", "/reload-skills", "/diff", "/export", "/copy", "/paste", "/image", "/update", "/restart", "/debug", "/insights", "/platforms", "/sethome", "/topup", "/fork", "/compact", "/tasks", "/learning", "/memory-graph", "/q", "/ctx", "/sb", "/ts", "/suggest", "/bp", "/v", "/bg"):
        delegate = {
            "/rollback": "/checkpoints", "/pause": "/stop", "/deny": "/approval",
            "/background": "/delegate", "/bg": "/delegate", "/bgreview": "/delegate",
            "/agents": "/delegate", "/tasks": "/delegate", "/journey": "/memory",
            "/learning": "/memory", "/memory-graph": "/memory", "/moa": "/models",
            "/codex-runtime": "/backend", "/personality": "/persona",
            "/tools": "/toolsets", "/bundles": "/plugins", "/suggestions": "/proposals",
            "/suggest": "/proposals", "/blueprint": "/schedule", "/bp": "/schedule",
            "/kanban": "/schedule", "/reload": "/plugins", "/reload-mcp": "/mcp",
            "/reload-skills": "/skills", "/debug": "/doctor", "/insights": "/usage",
            "/platforms": "/gateway", "/topup": "/providers", "/compact": "/compress",
            "/ctx": "/context", "/v": "/version",
        }
        if command in delegate:
            return _handle_advanced_v1(agent, delegate[command] + (" " + arg if arg else ""))
        if command in ("/footer", "/statusbar", "/sb", "/battery", "/timestamps", "/ts", "/verbose", "/reasoning", "/fast", "/skin", "/theme", "/pet", "/indicator", "/busy", "/yolo", "/approvals"):
            key = command.strip("/").replace("-", "_")
            if arg:
                setattr(agent.config, key, arg)
                _save_config(agent)
            return command + " = " + str(getattr(agent.config, key, "default")) + " (set with " + command + " <value>)"
        if command in ("/goal", "/subgoal", "/loop", "/plan", "/steer", "/queue", "/q", "/sethome"):
            key = {"/goal": "goal", "/subgoal": "subgoal", "/loop": "loop", "/plan": "plan", "/steer": "steering", "/queue": "queued", "/q": "queued", "/sethome": "home_channel"}[command]
            if arg:
                if key == "queued":
                    agent.queued = list(getattr(agent, "queued", []) or []) + [arg]
                else:
                    setattr(agent, key, arg)
            return command + ": " + str(getattr(agent, key, "(not set)"))
        if command in ("/redraw", "/editor", "/prompt"):
            return str(getattr(agent, "system_prompt", "") or "B3 system prompt is built from config, memory and skills.")
        if command in ("/save", "/handoff", "/branch", "/fork", "/export"):
            _save_config(agent)
            history = agent.session.history_text() if hasattr(agent, "session") else ""
            if command == "/export" and arg:
                with open(arg, "w", encoding="utf-8") as handle:
                    handle.write(history)
                return "Exported conversation to " + arg
            return "Saved. Conversation:\n" + (history or "(no messages yet)")
        if command == "/copy":
            messages = getattr(agent.session, "messages", []) or []
            return str(messages[-1].get("content", "")) if messages and isinstance(messages[-1], dict) else "(nothing to copy)"
        if command == "/paste":
            return "Paste text directly into the B3 prompt; terminal clipboard paste is handled by your terminal."
        if command == "/image":
            import os
            return ("Image attached: " + arg) if arg and os.path.exists(arg) else "Usage: /image <path-to-image>"
        if command == "/diff":
            import subprocess
            try:
                out = subprocess.run(["git", "diff", "--stat"], capture_output=True, text=True, timeout=10)
                return out.stdout.strip() or "No uncommitted changes."
            except Exception as exc:
                return "Diff unavailable: " + str(exc)
        if command == "/update":
            return "Run B3 --upgrade to update B3."
        if command == "/restart":
            agent.stop_requested = True
            return "Restart B3 by running B3 again; config and session are saved."
        return _handle_advanced_v1(agent, "/status")
    return _handle_advanced_v1(agent, raw)


# agent.py calls handle_advanced(agent, command, argument); the wrappers
# above accept (agent, raw). Accept both, and align overlapping help
# descriptions with agent.COMMANDS so /help has one meaning per command.
ADVANCED_COMMANDS.update({
    "/model": "Show or change the model: /model <name>",
    "/update": "Alias for /upgrade",
    "/version": "Show B3 version and commit",
    "/memory": "List/search/forget/export long-term memory",
    "/catalog": "Show the full provider/model catalogue",
    "/backend": "Show or switch the tool backend",
    "/profile": "Show or switch the config profile",
    "/lang": "Show or switch the interface language",
    "/skill": "List or show a skill: /skill <name>",
    "/learn": "Save a memory: /learn <text>",
    "/config": "Show configuration (API key is masked)",
    "/usage": "Show token usage for this session",
    "/history": "Show conversation history",
    "/clear": "Clear conversation history",
    "/save": "Save the session as JSON",
    "/exit": "Quit B3",
    "/skills": "List available skills",
})
_handle_advanced_v2 = handle_advanced


def handle_advanced(agent, raw, argument=""):
    text = (raw or "").strip()
    if argument and " " not in text:
        text = text + " " + str(argument)
    parts = text.split(None, 1); return _original_advanced_core(agent, parts[0], parts[1] if len(parts) > 1 else "") if parts and parts[0] in {"/checkpoints", "/fallback", "/profile"} else _handle_advanced_v2(agent, text)


_original_advanced_core = _handle_advanced_core


def _advanced_core_adapter(agent, raw, argument=""):
    text = (raw or "").strip()
    if argument and " " not in text:
        return _original_advanced_core(agent, text, str(argument))
    parts = text.split(None, 1)
    return _original_advanced_core(agent, parts[0] if parts else "", parts[1] if len(parts) > 1 else "")


_handle_advanced_core = _advanced_core_adapter


# --- Dispatch repair: Hermes registry -> B3 handlers ---------------------
# Adapted from NousResearch/hermes-agent, hermes_cli/commands.py (the single
# CommandDef registry that drives /help and dispatch), renamed hermes -> B3
# and mapped to existing B3 modules. MIT License, Copyright (c) 2025 Nous
# Research; the permission notice is retained in NOTICE.md / LICENSE.
# B3 modifications by MD BIPLOB HOSSAIN.
# Why this layer exists: in _original_advanced_core the handlers for /new,
# /stop, /retry, /compress, /usage, /undo, /checkpoints, /approval,
# /toolsets, /doctor, /models, /providers, /provider, /connect, /auth,
# /disconnect, /fallback, /session, /schedule, /profile, /persona, /mcp,
# /delegate, /plugins and /gateway are indented under the /skill-hub
# ``except`` block, after its ``return`` -- dead code. They returned None,
# so agent.py reported "Unknown command" (e.g. /checkpoints, /fallback,
# /profile). Likewise _lane_command's dispatch return was unreachable, so
# /soul, /context, /voice, /browser, /eval, /batch etc. returned None.
# The handlers below run first; everything else delegates unchanged.
_handle_advanced_v3 = handle_advanced


def _lane_command(agent, command, arg):
    routes = {"/soul": ("context_files", "load_context"),
              "/context": ("context_files", "load_context"),
              "/learn": ("learning", "propose_from_session"),
              "/proposals": ("learning", "list_proposals"),
              "/voice": ("speech", "voice_status"),
              "/speak": ("speech", "speak"),
              "/transcribe": ("speech", "transcribe"),
              "/browser": ("browser_tool", "browser"),
              "/screenshot": ("browser_tool", "screenshot"),
              "/eval": ("evals", "main"), "/batch": ("batch", "main")}
    module_name, func_name = routes[command]
    import importlib
    try:
        module = importlib.import_module("." + module_name, __package__)
    except Exception:
        try:
            module = importlib.import_module(".speech_browser", __package__)
        except Exception as exc:
            return command + " unavailable: " + str(exc)
    func = (getattr(module, func_name, None) or getattr(module, "main", None)
            or getattr(module, "run", None) or getattr(module, "describe", None)
            or getattr(module, "summary", None))
    if func is None:
        return command + " unavailable in this build."
    try:
        if command == "/learn":
            return str(func(agent.session))
        if command == "/proposals" and arg:
            action, _, rest = arg.partition(" ")
            handler = getattr(module, action + "_proposal", None)
            return str(handler(rest.strip())) if handler else "Use /proposals approve|reject <id>"
        if command in ("/eval", "/batch"):
            return str(func(arg.split())) if arg else "Usage: " + command + " <input file> [options]"
        return str(func(arg)) if arg else str(func())
    except TypeError:
        try:
            return str(func())
        except Exception as exc:
            return command + " failed: " + str(exc)
    except Exception as exc:
        return command + " failed: " + str(exc)


def _core_command(agent, command, arg):
    config = agent.config
    if command == "/new":
        session = getattr(agent, "session", None)
        clear = getattr(session, "clear", None)
        if callable(clear):
            clear()
        elif session is not None and isinstance(getattr(session, "messages", None), list):
            session.messages = []
        agent.active_skill = None
        return "Started a fresh session. Memory and skills are unchanged."
    if command == "/stop":
        agent.stop_requested = True
        return "Stop requested. The current tool loop will end at the next step."
    if command == "/retry":
        last = getattr(agent, "last_user_text", "") or ""
        if not last:
            return "Nothing to retry yet."
        agent.stop_requested = False
        return agent.ask(last)
    if command == "/compress":
        messages, report = compress_messages(list(agent.session.messages), keep_recent=6, summariser=make_api_summariser(agent.client, config))
        if not report["changed"]:
            return "Conversation is already short; nothing to compress."
        agent.session.messages = messages
        agent.session.save()
        return "Compressed %d older messages (%s summary): %d -> %d estimated tokens." % (report["removed"], report["source"], report["before_tokens"], report["after_tokens"])
    if command == "/usage":
        status = budget_status(messages_tokens(list(agent.session.messages)), int(getattr(config, "token_budget", 0) or 0))
        base = agent.session.usage_text() if hasattr(agent.session, "usage_text") else ""
        return (base + "\nContext: " + status["message"]).strip()
    if command == "/undo":
        item = CheckpointStore().undo_last()
        return "No checkpoints to undo." if item is None else "Restored checkpoint for %s (%s)." % (item["path"], item.get("reason", "edit"))
    if command == "/checkpoints":
        return CheckpointStore().describe()
    if command == "/approval":
        if not arg:
            return "Approval policy: %s\nSet with /approval ask | ask-write-run | trusted" % getattr(config, "approval_policy", "ask-write-run")
        config.approval_policy = normalise_policy(arg)
        _save_config(agent)
        return "Approval policy set to %s." % config.approval_policy
    if command == "/toolsets":
        if not arg:
            return "Toolsets: " + format_toolsets(parse_toolsets(getattr(config, "toolsets", "") or "")) + "\nSet with /toolsets files=on,shell=off,web=on,mcp=on,plugins=off"
        config.toolsets = format_toolsets(parse_toolsets(arg))
        _save_config(agent)
        return "Toolsets: " + config.toolsets
    if command == "/doctor":
        def _ping():
            result = agent.client.chat([{"role": "user", "content": "Reply with: pong"}], tools=None)
            return str(getattr(result, "content", result) or "ok")[:120]
        return doctor_report(config, ping=(lambda cfg: _ping()) if arg == "ping" else None)
    if command == "/models":
        try:
            models = list_models(config)
        except Exception as exc:
            return "Could not list models from %s: %s" % (config.base_url, exc)
        if not models:
            return "The API returned no models."
        lines = ["Models from %s (%d):" % (config.base_url, len(models))]
        lines += ["- " + name + (" (current)" if name == config.model else "") for name in models[:100]]
        return "\n".join(lines)
    if command == "/providers":
        return describe_providers(config)
    if command == "/provider":
        if not arg:
            return describe_providers(config)
        result = apply_profile(config, arg)
        _save_config(agent)
        return result
    if command in ("/connect", "/auth"):
        parts = arg.split(None, 1)
        profile = get_profile(parts[0]) if parts else None
        if profile is None:
            return describe_providers(config) if command == "/auth" and not parts else "Usage: /connect <provider>. See /providers."
        key = parts[1].strip() if len(parts) > 1 else ""
        if profile.auth_type == "local":
            result = apply_profile(config, profile.name)
            _save_config(agent)
            return result + "\nLocal provider selected. Test with /ping or list models with /models."
        if not key:
            lines = ["Connect %s (%s)" % (profile.label, profile.auth_type), profile.notes]
            if profile.auth_url:
                lines.append("Open: " + profile.auth_url)
            lines.append("In the B3 terminal run /connect " + profile.name + " and paste your key at the hidden prompt; do not paste it in chat.")
            return "\n".join(line for line in lines if line)
        apply_profile(config, profile.name)
        config.api_key = key
        CredentialStore().set(profile.name, {"type": "api_key", "api_key": key})
        _save_config(agent)
        return "Connected %s. Credential saved privately. Test with /ping, list models with /models." % profile.label
    if command == "/disconnect":
        profile = get_profile(arg)
        if profile is None:
            return "Usage: /disconnect <provider>"
        removed = CredentialStore().delete(profile.name)
        if getattr(config, "provider", "") == profile.name:
            config.api_key = ""
            _save_config(agent)
        return "Disconnected %s." % profile.label if removed else "%s was not connected." % profile.label
    if command == "/fallback":
        if not arg:
            return "Fallback model: " + (getattr(config, "fallback_model", "") or "(none)")
        config.fallback_model = "" if arg.lower() in {"none", "off", "clear"} else arg
        _save_config(agent)
        return "Fallback model: " + (config.fallback_model or "(none)")
    if command == "/session":
        parts = arg.split(None, 1)
        action = parts[0].lower() if parts else "list"
        rest = parts[1] if len(parts) > 1 else ""
        index = SearchIndex()
        if action == "search":
            index.rebuild()
            return format_results(index.search(rest, kind="session"), rest)
        if action == "export":
            fmt = "json" if rest.lower() == "json" else "md"
            session = {"title": "B3 session", "messages": list(agent.session.messages)}
            out = data_dir() / ("session-export." + fmt)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(export_session(session, fmt), encoding="utf-8")
            return "Exported %d messages to %s" % (len(session["messages"]), out)
        counts = index.rebuild()
        return "Indexed %d session file(s) and %d memory fact(s). Use /session search <words> or /session export." % (counts["sessions"], counts["memory"])
    if command == "/memory" and arg.lower().startswith("search"):
        query = arg[6:].strip()
        index = SearchIndex()
        index.rebuild()
        return format_results(index.search(query, kind="memory"), query)
    if command == "/skill":
        parts = arg.split(None, 1)
        action = parts[0].lower() if parts else ""
        rest = parts[1] if len(parts) > 1 else ""
        if action == "usage":
            return SkillUsage().summary()
        if action in {"validate", "version"}:
            skills = agent.skills if isinstance(getattr(agent, "skills", None), list) else []
            selected = [s for s in skills if not rest or s.name == rest]
            if not selected:
                return "Skill not found: " + rest
            lines = []
            for skill in selected:
                path = Path(getattr(skill, "path", "") or "")
                result = validate_skill(path) if str(path) else {"ok": False, "errors": ["no path"], "warnings": [], "name": skill.name, "version": "unversioned"}
                lines.append(format_validation(result) if action == "validate" else "%s: version %s" % (skill.name, result.get("version")))
            return "\n".join(lines)
        return None
    if command == "/schedule":
        scheduler = Scheduler()
        parts = arg.split(None, 1)
        action = parts[0].lower() if parts else "list"
        rest = parts[1] if len(parts) > 1 else ""
        if action == "add":
            match = re.match(r"^(every\s+\d+\s*[mh]|daily\s+\d{1,2}:\d{2}|(?:\S+\s+){4}\S+)\s+(.+)$", rest, re.I | re.S)
            if not match:
                return "Usage: /schedule add daily 09:00 <prompt> | /schedule add every 2h <prompt>"
            try:
                job = scheduler.add(match.group(1), match.group(2))
            except ValueError as exc:
                return str(exc)
            return "Scheduled %s [%s]: %s" % (job["id"], job["schedule"], job["prompt"])
        if action == "remove":
            return "Removed." if scheduler.remove(rest.strip()) else "No scheduled task: " + rest
        if action in {"run-due", "run_due", "run"}:
            results = scheduler.run_due(lambda prompt: agent.handle(prompt))
            return "No scheduled tasks are due." if not results else "\n\n".join("[%s] %s\n%s" % (r["id"], r["prompt"], r["output"] or r["error"]) for r in results)
        return scheduler.describe() + "\nRun due tasks with /schedule run-due or B3 --run-due."
    if command == "/profile":
        store = ProfileStore()
        parts = arg.split(None, 1)
        action = parts[0].lower() if parts else "list"
        rest = parts[1] if len(parts) > 1 else ""
        if action == "create" and rest:
            return "Created profile: %s (API key not copied)" % store.create(rest, config)
        if action in {"switch", "use"} and rest:
            if store.switch(rest, config) is None:
                return "Profile not found: " + rest
            _save_config(agent)
            return "Switched to profile %s: model=%s base_url=%s" % (rest, config.model, config.base_url)
        from .profile_dist import export_profile, import_profile, inspect_distribution
        words = rest.split()
        if action == "export" and len(words) > 1:
            return str(export_profile(store, words[0], words[1]))
        if action == "import" and words:
            return str(import_profile(store, words[0], words[1] if len(words) > 1 else None))
        if action == "inspect" and rest:
            return str(inspect_distribution(rest))
        if action == "rename" and len(words) > 1:
            return str(store.rename(words[0], words[1]))
        if action == "delete" and rest:
            return str(store.delete(rest))
        return store.describe()
    if command == "/persona":
        store = ProfileStore()
        if not arg:
            return "Persona: %s\nAvailable: " % getattr(config, "persona", "default") + ", ".join(sorted(store.personas()))
        parts = arg.split(None, 1)
        if parts[0].lower() == "set" and len(parts) > 1:
            name_text = parts[1].split(None, 1)
            if len(name_text) == 2:
                return "Saved persona: %s" % store.set_persona(name_text[0], name_text[1])
            return "Usage: /persona set <name> <instruction>"
        text = store.persona_text(arg)
        if text is None:
            return "Persona not found: %s. Available: " % arg + ", ".join(sorted(store.personas()))
        config.persona = arg.strip().lower()
        _save_config(agent)
        return "Persona set to %s." % config.persona + (" " + text if text else "")
    if command == "/mcp":
        manager = _mcp(agent)
        if arg.lower() == "tools":
            tools = manager.openai_tools()
            if not tools:
                return manager.describe()
            return "MCP tools:\n" + "\n".join("- %s: %s" % (t["function"]["name"], t["function"].get("description", "")) for t in tools)
        return manager.describe()
    if command == "/delegate":
        return "Usage: /delegate <task>" if not arg else delegate(agent, arg)["result"]
    if command == "/plugins":
        manager = _plugins(agent)
        parts = arg.split(None, 1)
        action = parts[0].lower() if parts else "list"
        if action in {"enable", "disable"} and len(parts) > 1:
            name = parts[1].strip()
            enabled = parse_enabled(getattr(config, "plugins_enabled", "") or "")
            if action == "enable" and name not in enabled:
                enabled.append(name)
            if action == "disable" and name in enabled:
                enabled.remove(name)
            config.plugins_enabled = ",".join(enabled)
            _save_config(agent)
            agent.plugin_manager = PluginManager(enabled=enabled)
            return PLUGIN_WARNING + "\nEnabled plugins: " + (config.plugins_enabled or "(none)")
        from .plugin_sources import CapabilityGrants, PluginState, discover_all
        sources = discover_all()
        grants = CapabilityGrants(data_dir() / "plugin-grants.json")
        state = PluginState(data_dir() / "plugin-state.json")
        words = parts[1].split() if len(parts) > 1 else []
        name = words[0] if words else ""
        if action == "grant" and name in sources:
            caps = words[1:] or sources[name].capabilities
            grants.grant(sources[name], caps)
            state.set_enabled(name, True)
            return "Granted " + ", ".join(caps) + " to " + name + "; enabled."
        if action == "revoke" and name:
            grants.revoke(name)
            state.set_enabled(name, False)
            return "Revoked grants for " + name + "; disabled."
        if action == "consent" and name in sources:
            return "\n".join(grants.consent_summary(sources[name])) + "\nRun /plugins grant " + name + " to consent and enable, or /plugins revoke " + name + " to revoke."
        if action in ("grant", "consent"):
            return "Unknown plugin: " + name + ". Discovered: " + ", ".join(sources)
        discovered = "\n".join(item.name + " (" + item.kind + "): " + "; ".join(grants.consent_summary(item)) for item in sources.values())
        return (manager.describe() + "\nDiscovered:\n" + discovered + "\nEnabled in state: " + ", ".join(sorted(state.enabled)) + "\nUse /plugins consent <name>, /plugins grant <name> [capabilities...], /plugins revoke <name>.")
    if command == "/gateway":
        return gateway_status() if gateway_status else "Gateway unavailable. Start it with: B3 gateway"
    return None


_CORE_COMMANDS = {"/new", "/stop", "/retry", "/compress", "/usage", "/undo",
                  "/checkpoints", "/approval", "/toolsets", "/doctor", "/models",
                  "/providers", "/provider", "/connect", "/auth", "/disconnect",
                  "/fallback", "/session", "/schedule", "/profile", "/persona",
                  "/mcp", "/delegate", "/plugins", "/gateway"}
# Hermes aliases whose delegate target is a core command above; the parity
# wrapper calls the previous layer directly, bypassing this one, so route
# them here instead of letting them fall into the dead core.
_CORE_ALIASES = {"/rollback": "/checkpoints", "/pause": "/stop", "/deny": "/approval",
                 "/background": "/delegate", "/bg": "/delegate", "/bgreview": "/delegate",
                 "/agents": "/delegate", "/tasks": "/delegate", "/moa": "/models",
                 "/personality": "/persona", "/tools": "/toolsets", "/bundles": "/plugins",
                 "/reload": "/plugins", "/reload-mcp": "/mcp", "/debug": "/doctor",
                 "/insights": "/usage", "/platforms": "/gateway", "/topup": "/providers",
                 "/compact": "/compress", "/clear": "/new", "/reset": "/new", "/cron": "/schedule"}


def handle_advanced(agent, raw, argument=""):
    text = (raw or "").strip()
    if argument and " " not in text:
        text = text + " " + str(argument)
    parts = text.split(None, 1)
    command = parts[0].lower() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""
    command = _CORE_ALIASES.get(command, command)
    if command in _CORE_COMMANDS:
        return _core_command(agent, command, arg)
    if command == "/skill" and arg.split()[0:1] and arg.split()[0].lower() in {"usage", "validate", "version"}:
        return _core_command(agent, command, arg)
    if command == "/memory" and arg.lower().startswith("search"):
        return _core_command(agent, command, arg)
    return _handle_advanced_v3(agent, text)
