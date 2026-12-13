"""Advanced slash commands for B3 (v0.3.0).

Original B3 implementation by MD BIPLOB HOSSAIN. This module wires the
newer components (compression, checkpoints, providers, search, scheduler,
profiles, MCP, subagent, plugins, gateway) into the agent command registry
without bloating the core loop. handle_advanced returns None for commands
it does not own, so existing commands keep their behaviour.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Optional

from .checkpoints import CheckpointStore, format_toolsets, normalise_policy, parse_toolsets
from .compress import budget_status, compress_messages, make_api_summariser, messages_tokens
from .gateway import GatewayConfig
from .mcp import McpManager
from .platform_detect import data_dir
from .plugins import WARNING as PLUGIN_WARNING, PluginManager, parse_enabled
from .profiles import ProfileStore
from .auth import CredentialStore; from .providers import PROFILES, apply_profile, describe_providers, doctor_report, get_profile, list_models
from .scheduler import Scheduler
from .search import SearchIndex, export_session, format_results
from .skill_admin import SkillUsage, format_validation, validate_skill
from .subagent import delegate

ADVANCED_COMMANDS: Dict[str, str] = {
    "/new": "start a fresh session",
    "/retry": "retry the last message",
    "/undo": "restore the last file checkpoint",
    "/checkpoints": "list file checkpoints",
    "/compress": "compress older conversation turns",
    "/stop": "stop the current tool loop",
    "/doctor": "diagnostics with secrets redacted",
    "/models": "list models from the configured API",
    "/provider": "show or switch provider profile",
    "/fallback": "show or set fallback model",
    "/session": "search or export sessions (/session search <words>)",
    "/schedule": "scheduled tasks (add/list/remove/run-due)",
    "/profile": "config profiles (list/create/switch)",
    "/persona": "show or switch persona",
    "/mcp": "MCP servers and tools",
    "/delegate": "delegate a task to a subagent",
    "/plugins": "user plugins (disabled by default)",
    "/gateway": "messaging gateway status", "/providers": "list providers and connection status", "/connect": "connect a provider (/connect <provider> [api-key])", "/disconnect": "disconnect a provider",
    "/toolsets": "enable or disable toolsets",
    "/approval": "approval policy (ask/ask-write-run/trusted)",
}


def _save_config(agent: Any) -> None:
    try:
        agent.config.save_env()
    except Exception:
        pass


def _mcp(agent: Any) -> McpManager:
    manager = getattr(agent, "mcp_manager", None)
    if manager is None:
        manager = McpManager()
        agent.mcp_manager = manager
    return manager


def _plugins(agent: Any) -> PluginManager:
    manager = getattr(agent, "plugin_manager", None)
    if manager is None:
        enabled = parse_enabled(getattr(agent.config, "plugins_enabled", "") or "")
        manager = PluginManager(enabled=enabled)
        agent.plugin_manager = manager
    return manager


def handle_advanced(agent: Any, command: str, arg: str) -> Optional[str]:
    command = (command or "").lower()
    arg = (arg or "").strip()
    config = agent.config

    if command == "/new":
        agent.session.clear()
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
        messages, report = compress_messages(
            list(agent.session.messages), keep_recent=6,
            summariser=make_api_summariser(agent.client, config))
        if not report["changed"]:
            return "Conversation is already short; nothing to compress."
        agent.session.messages = messages
        agent.session.save()
        return (f"Compressed {report['removed']} older messages "
                f"({report['source']} summary): {report['before_tokens']} -> "
                f"{report['after_tokens']} estimated tokens.")
    if command == "/usage":
        used = messages_tokens(list(agent.session.messages))
        budget = int(getattr(config, "token_budget", 0) or 0)
        status = budget_status(used, budget)
        base = agent.session.usage_text() if hasattr(agent.session, "usage_text") else ""
        return (base + "\nContext: " + status["message"]).strip()
    if command == "/undo":
        item = CheckpointStore().undo_last()
        if item is None:
            return "No checkpoints to undo."
        return f"Restored checkpoint for {item['path']} ({item.get('reason', 'edit')})."
    if command == "/checkpoints":
        return CheckpointStore().describe()
    if command == "/approval":
        if not arg:
            return (f"Approval policy: {getattr(config, 'approval_policy', 'ask-write-run')}\n"
                    "Set with /approval ask | ask-write-run | trusted")
        config.approval_policy = normalise_policy(arg)
        _save_config(agent)
        return f"Approval policy set to {config.approval_policy}."
    if command == "/toolsets":
        if not arg:
            return "Toolsets: " + format_toolsets(parse_toolsets(getattr(config, "toolsets", "") or "")) + \
                   "\nSet with /toolsets files=on,shell=off,web=on,mcp=on,plugins=off"
        config.toolsets = format_toolsets(parse_toolsets(arg))
        _save_config(agent)
        return "Toolsets: " + config.toolsets
    if command == "/doctor":
        def _ping() -> str:
            result = agent.client.chat([{"role": "user", "content": "Reply with: pong"}], tools=None)
            return str(getattr(result, "content", result) or "ok")[:120]
        return doctor_report(config, ping=_ping if arg == "ping" else None)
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
    if command == "/provider":
        if not arg:
            current = getattr(config, "provider", "") or "custom"
            lines = [f"Provider profile: {current}", "Available:"]
            lines += [f"- {p.name}: {p.label} {p.base_url} {p.notes}".rstrip()
                      for p in PROFILES.values()]
            lines.append("Switch with /provider <name>; any custom base URL still works in /settings.")
            return "\n".join(lines)
        result = apply_profile(config, arg)
        _save_config(agent)
        return result
    if command == "/fallback":
        if not arg:
            return f"Fallback model: {getattr(config, 'fallback_model', '') or '(none)'}"
        config.fallback_model = "" if arg.lower() in {"none", "off", "clear"} else arg
        _save_config(agent)
        return f"Fallback model: {config.fallback_model or '(none)'}"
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
            text = export_session(session, fmt)
            out = data_dir() / f"session-export.{fmt}"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            return f"Exported {len(session['messages'])} messages to {out}"
        counts = index.rebuild()
        return (f"Indexed {counts['sessions']} saved session file(s) and "
                f"{counts['memory']} memory fact(s). Use /session search <words> "
                "or /session export.")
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
            skills = agent.skills.list() if hasattr(agent.skills, "list") else []
            selected = [s for s in skills if not rest or s.name == rest]
            if not selected:
                return f"Skill not found: {rest}"
            lines = []
            for skill in selected:
                path = Path(getattr(skill, "path", "") or "")
                result = validate_skill(path) if str(path) else {"ok": False, "errors": ["no path"],
                                                                  "warnings": [], "name": skill.name,
                                                                  "version": "unversioned"}
                lines.append(format_validation(result) if action == "validate"
                             else f"{skill.name}: version {result.get('version')}")
            return "\n".join(lines)
        return None  # existing /skill <name> behaviour
    if command == "/schedule":
        scheduler = Scheduler()
        parts = arg.split(None, 1)
        action = parts[0].lower() if parts else "list"
        rest = parts[1] if len(parts) > 1 else ""
        if action == "add":
            match = re.match(r"^(every\s+\d+\s*[mh]|daily\s+\d{1,2}:\d{2}|"
                             r"(?:\S+\s+){4}\S+)\s+(.+)$", rest, re.I | re.S)
            if not match:
                return ("Usage: /schedule add daily 09:00 <prompt> | "
                        "/schedule add every 2h <prompt> | /schedule add '0 9 * * 1-5' <prompt>")
            try:
                job = scheduler.add(match.group(1), match.group(2))
            except ValueError as exc:
                return str(exc)
            return f"Scheduled {job['id']} [{job['schedule']}]: {job['prompt']}"
        if action == "remove":
            return "Removed." if scheduler.remove(rest.strip()) else f"No scheduled task: {rest}"
        if action in {"run-due", "run_due", "run"}:
            results = scheduler.run_due(lambda prompt: agent.handle(prompt))
            if not results:
                return "No scheduled tasks are due."
            return "\n\n".join(f"[{r['id']}] {r['prompt']}\n{r['output'] or r['error']}" for r in results)
        return scheduler.describe() + "\nRun due tasks with /schedule run-due or B3 --run-due."
    if command == "/profile":
        store = ProfileStore()
        parts = arg.split(None, 1)
        action = parts[0].lower() if parts else "list"
        rest = parts[1] if len(parts) > 1 else ""
        if action == "create" and rest:
            return f"Created profile: {store.create(rest, config)} (API key not copied)"
        if action in {"switch", "use"} and rest:
            profile = store.switch(rest, config)
            if profile is None:
                return f"Profile not found: {rest}"
            _save_config(agent)
            return f"Switched to profile {rest}: model={config.model} base_url={config.base_url}"
        return store.describe()
    if command == "/persona":
        store = ProfileStore()
        if not arg:
            return (f"Persona: {getattr(config, 'persona', 'default')}\nAvailable: "
                    + ", ".join(sorted(store.personas())))
        parts = arg.split(None, 1)
        if parts[0].lower() == "set" and len(parts) > 1:
            name_text = parts[1].split(None, 1)
            if len(name_text) == 2:
                slug = store.set_persona(name_text[0], name_text[1])
                return f"Saved persona: {slug}"
            return "Usage: /persona set <name> <instruction>"
        text = store.persona_text(arg)
        if text is None:
            return f"Persona not found: {arg}. Available: " + ", ".join(sorted(store.personas()))
        config.persona = arg.strip().lower()
        _save_config(agent)
        return f"Persona set to {config.persona}." + (f" {text}" if text else "")
    if command == "/mcp":
        manager = _mcp(agent)
        if arg.lower() == "tools":
            tools = manager.openai_tools()
            if not tools:
                return manager.describe()
            return "MCP tools:\n" + "\n".join(
                f"- {tool['function']['name']}: {tool['function'].get('description', '')}"
                for tool in tools)
        return manager.describe() + "\nList tools with /mcp tools."
    if command == "/delegate":
        if not arg:
            return "Usage: /delegate <task>"
        return delegate(agent, arg)["result"]
    if command == "/plugins":
        manager = _plugins(agent)
        parts = arg.split(None, 1)
        if parts and parts[0].lower() in {"enable", "disable"} and len(parts) > 1:
            name = parts[1].strip()
            enabled = parse_enabled(getattr(config, "plugins_enabled", "") or "")
            if parts[0].lower() == "enable" and name not in enabled:
                enabled.append(name)
            if parts[0].lower() == "disable" and name in enabled:
                enabled.remove(name)
            config.plugins_enabled = ",".join(enabled)
            _save_config(agent)
            agent.plugin_manager = PluginManager(enabled=enabled)
            return PLUGIN_WARNING + f"\nEnabled plugins: {config.plugins_enabled or '(none)'}"
        return manager.describe()
    if command == "/providers":         return describe_providers(config)     if command == "/connect":         parts = arg.split(None, 1)         profile = get_profile(parts[0]) if parts else None         if profile is None:             return "Usage: /connect <provider> [api-key]. See /providers."         key = parts[1].strip() if len(parts) > 1 else ""         if profile.auth_type == "local":             result = apply_profile(config, profile.name); _save_config(agent)             return result + "
Local provider selected. Test with /ping or list models with /models."         if not key:             lines = [f"Connect {profile.label} ({profile.auth_type})", profile.notes]             if profile.auth_url:                 lines.append(f"Open: {profile.auth_url}")             lines.append("Run /setup and choose this provider for the guided browser/key flow, or /connect " + profile.name + " <api-key>.")             return "
".join(line for line in lines if line)         apply_profile(config, profile.name)         config.api_key = key         CredentialStore().set(profile.name, {"type": "api_key", "api_key": key})         _save_config(agent)         return f"Connected {profile.label}. Credential saved privately. Test with /ping, list models with /models."     if command == "/disconnect":         profile = get_profile(arg)         if profile is None:             return "Usage: /disconnect <provider>"         removed = CredentialStore().delete(profile.name)         if getattr(config, "provider", "") == profile.name:             config.api_key = ""; _save_config(agent)         return f"Disconnected {profile.label}." if removed else f"{profile.label} was not connected."     if command == "/gateway":
        return GatewayConfig.from_env().status() + " Start it with: B3 gateway"
    return None
