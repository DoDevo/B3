"""Command-line interface for B3.

Open a terminal, type `b3`, and everything happens in that one
screen: auto-upgrade, setup, settings, slash suggestions, memory,
skills, tool activity, and results.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import threading
import time
from urllib.parse import urlparse

from . import __version__
from .agent import Agent
from .client import APIClient, APIError, parse_sse_line
from .config import DEFAULT_BASE_URL, DEFAULT_MODEL, SETUP_TEXT, Config; from .connect import connect_instructions, connect_provider
from .platform_detect import describe as describe_platform
from .platform_detect import detect_platform
from .prompt import Prompt, complete, filter_commands
from .session import Session
from .tools import calculate
from .updater import auto_upgrade_check, run_upgrade, version_text


def _color_enabled():
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def _paint(text, code):
    return "\x1b[" + code + "m" + text + "\x1b[0m" if _color_enabled() else text


def _deep_status(config):
    lines = []
    try:
        from .render import Renderer
        renderer = Renderer()
        for method in ("status_line", "footer", "footer_hints"):
            func = getattr(renderer, method, None)
            if callable(func):
                try:
                    lines.append(str(func(config)))
                except TypeError:
                    lines.append(str(func()))
    except Exception:
        lines.append("B3 " + __version__ + " | " + config.model)
        lines.append("/help commands | Ctrl+C cancel | Ctrl+D exit")
    try:
        from .home import migrate_legacy_data
        migrate_legacy_data()
    except Exception:
        pass
    return chr(10).join(line for line in lines if line)


def _approve(prompt):
    try:
        answer = input(str(prompt) + chr(10) + "Approve? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes"}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="b3",
        description="B3 - AI agent for your terminal. Just type b3. "
                    "Use `b3 upgrade` to update immediately.")
    parser.add_argument("--version", action="version",
                        version=version_text())
    parser.add_argument("--setup", action="store_true", help="run the provider setup wizard (including Nous Portal)")
    parser.add_argument("--upgrade", action="store_true", help="fetch the latest B3 from GitHub and update")
    parser.add_argument("--no-upgrade", action="store_true",
                        help="skip the automatic upgrade check this run")
    parser.add_argument("--ask", metavar="MESSAGE",
                        help="ask the AI one question and exit")
    parser.add_argument("--check", action="store_true",
                        help="run a quick self-test (no API key needed)")
    parser.add_argument("--platform", nargs="?", const=True, default=False, metavar="NAME",
                        help="show detected device and its install steps")
    parser.add_argument("--base-url", metavar="URL",
                        help="custom OpenAI-compatible API base URL")
    parser.add_argument("--lang", metavar="CODE",
        help="interface language code")
    parser.add_argument("--backend", metavar="NAME", help="terminal backend")
    parser.add_argument("--theme", metavar="NAME", help="terminal theme")
    parser.add_argument("--profile", metavar="NAME",
        help="config profile name")
    parser.add_argument("--model", metavar="MODEL", help="model name")
    parser.add_argument("--temperature", type=float, metavar="VALUE")
    parser.add_argument("--system", metavar="PROMPT",
                        help="custom system prompt")
    parser.add_argument("--stream", action="store_true", default=None)
    parser.add_argument("--no-stream", dest="stream", action="store_false")
    parser.add_argument("--continue", dest="continue_session",
                        action="store_true",
                        help="continue the saved session")
    return parser


def self_check():
    info = detect_platform()
    empty_agent = Agent(config=Config(api_key="", memory_enabled=False))
    custom = Config(api_key="test", base_url="https://api.example.com/v1/")
    checks = [
        ("calculator", calculate("2+3*4") == 14),
        ("help command", "/calc" in empty_agent.handle("/help")),
        ("api key required", "API key" in empty_agent.handle("hello")),
        ("tool-capable free default model",
         DEFAULT_MODEL == "meta/muse-ember-1.1:free"),
        ("custom base url", custom.chat_completions_url
         == "https://api.example.com/v1/chat/completions"),
        ("device detected", info.name in
         {"windows", "linux", "termux", "macos"}),
        ("sse parsing", parse_sse_line(
            'data: {"choices": [{"delta": {"content": "hi"}}]}') == "hi"),
        ("slash suggestions",
         [name for name, _ in filter_commands("/mo")] == ["/model"]
         and complete("/mo") == "/model"),
        ("write tool needs approval",
         empty_agent.execute_tool(
             "write_file", {"path": "x.txt", "content": "x"})
         .startswith("Refused")),
        ("built-in skills", len(empty_agent.skills) >= 4),
    ]
    failed = False
    for name, ok in checks:
        print(("PASS" if ok else "FAIL") + " - " + name)
        failed = failed or not ok
    print("B3 self-check " + ("failed." if failed else "passed."))
    return 1 if failed else 0


class Spinner:
    def __init__(self, label="Thinking"):
        self.label = label
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if not sys.stdout.isatty() or self._thread is not None:
            return
        self._stop.clear()

        def spin():
            frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
            index = 0
            while not self._stop.is_set():
                sys.stdout.write("\r" + _paint(
                    frames[index % len(frames)] + " " + self.label + "...", "2"))
                sys.stdout.flush()
                index += 1
                self._stop.wait(0.08)
            sys.stdout.write("\r\x1b[K")
            sys.stdout.flush()

        self._thread = threading.Thread(target=spin, daemon=True)
        self._thread.start()

    def stop(self):
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout=1)
        self._thread = None


def banner(config, info=None, session=None, agent=None):
    info = info or detect_platform()
    host = urlparse(config.base_url).netloc or config.base_url
    usage = session.total_tokens if session else 0
    memories = agent.memory_count if agent is not None else 0
    skill = (agent.active_skill.name
             if agent is not None and agent.active_skill else "none")
    title = "B3 v" + __version__ + " - AI agent for your terminal"
    status = (info.label + "  ·  " + config.model + "  ·  " + host
              + "  ·  " + str(usage) + " tokens")
    status2 = (str(memories) + " memories loaded  ·  skill: " + skill
               + "  ·  auto-upgrade "
               + ("on" if config.auto_upgrade else "off"))
    hint = "Just type. / shows commands. /settings, /setup, /exit"
    width = max(len(title), len(status), len(status2), len(hint)) + 4
    lines = ["╭" + "─" * width + "╮"]
    for line in (title, status, status2, hint):
        lines.append("│  " + line.ljust(width - 2) + "│")
    lines.append("╰" + "─" * width + "╯")
    return _paint("\n".join(lines), "1;36")


def setup_wizard(config, input_fn=input, getpass_fn=getpass.getpass):
    print(_paint("B3 setup", "1;36"))
    print("Choose a provider:")
    print("  1  OpenRouter Muse Ember 1.1 free, tool-capable (default) - https://openrouter.ai/keys")
    print("  2  Custom OpenAI-compatible base URL")
    print("  3  Local Ollama (no API key) - http://localhost:11434/v1")
    print("  4  Nous Portal - https://portal.nousresearch.com")
    print("  5  All providers (full catalogue)")
    try:
        choice = input_fn("Choice [1]: ").strip() or "1"
        if choice in {"4", "nous"}: print(connect_provider(config, "nous", getpass_fn=getpass_fn)); return config.provider == "nous"
        if choice == "5": return _provider_setup(config) == 0
        if choice == "3":
            base, model_default = "http://localhost:11434/v1", "llama3.1"
        elif choice == "2":
            base = input_fn("API base URL: ").strip()
            model_default = DEFAULT_MODEL
            if not base:
                print("No base URL given. Setup cancelled.")
                return False
        else:
            base, model_default = DEFAULT_BASE_URL, DEFAULT_MODEL
        key = "ollama" if choice == "3" else getpass_fn("Paste your API key (hidden): ").strip()
        if not key:
            print(SETUP_TEXT)
            return False
        model = input_fn("Model [Enter for " + model_default + "]: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    config.base_url = base
    config.provider = {"3": "ollama", "2": "custom"}.get(choice, "openrouter")
    config.api_key = key
    config.model = model or model_default
    config.save_env(".env")
    print("Saved to .env (private, never commit it). Testing connection...")
    try:
        print("✓ " + APIClient(config).ping())
    except APIError as error:
        print("✗ Connection test failed: " + str(error))
        print("Settings saved; fix them with /settings or /setup.")
    return True


def ensure_api_key(config, input_fn=input, getpass_fn=getpass.getpass):
    if config.has_api_key:
        return True
    if not sys.stdin.isatty():
        print(SETUP_TEXT)
        return False
    print("Welcome to B3. Let's set up your model (one time).")
    return setup_wizard(config, input_fn, getpass_fn)


def settings_menu(config, agent=None, input_fn=input):
    def on_off(value):
        return "on" if value else "off"
    while True:
        print(_paint("\nB3 settings", "1;36"))
        print("  1  API base URL        " + config.base_url)
        print("  2  Model               " + config.model)
        print("  3  Temperature         " + str(config.temperature))
        print("  4  Streaming           " + on_off(config.stream))
        print("  5  Auto-upgrade        " + on_off(config.auto_upgrade))
        print("  6  Memory              " + on_off(config.memory_enabled))
        print("  7  Skills              " + on_off(config.skills_enabled))
        print("  8  Self-improvement    "
              + on_off(config.self_improve_enabled))
        print("  9  System prompt       " + config.system_prompt[:40] + "...")
        print(" 10  View full config")
        print("  0  Back to chat")
        try:
            choice = input_fn("Choose: ").strip()
            if choice in ("0", ""):
                return
            if choice == "1":
                value = input_fn("API base URL: ").strip()
                if value:
                    config.base_url = value
            elif choice == "2":
                value = input_fn("Model: ").strip()
                if value:
                    config.model = value
            elif choice == "3":
                try:
                    config.temperature = float(
                        input_fn("Temperature (0-2): ").strip())
                except ValueError:
                    print("Not a number; keeping " + str(config.temperature))
                    continue
            elif choice == "4":
                config.stream = not config.stream
            elif choice == "5":
                config.auto_upgrade = not config.auto_upgrade
            elif choice == "6":
                config.memory_enabled = not config.memory_enabled
            elif choice == "7":
                config.skills_enabled = not config.skills_enabled
            elif choice == "8":
                config.self_improve_enabled = not config.self_improve_enabled
            elif choice == "9":
                value = input_fn("System prompt: ").strip()
                if value:
                    config.system_prompt = value
                    if agent is not None:
                        agent._refresh_system_context()
            elif choice == "10":
                print(config.describe())
                continue
            else:
                print("Choose a number from the menu.")
                continue
        except (EOFError, KeyboardInterrupt):
            print()
            return
        config.save_env(".env")
        print("✓ Saved. New settings apply immediately.")


def _print_reply(text, stream):
    if not text:
        return
    print(_paint("B3", "1;32") + "  ", end="")
    if stream and sys.stdout.isatty():
        for index in range(0, len(text), 24):
            print(text[index:index + 24], end="", flush=True)
            time.sleep(0.002)
        print("\n")
    else:
        print(text + "\n")


def chat(config, continue_session=False, no_upgrade=False):
    if not no_upgrade:
        auto_upgrade_check(config=config, restart=True,
                           self_check_fn=self_check)
    if not ensure_api_key(config):
        return 1
    session = Session.load() if continue_session else Session()
    spinner = Spinner()

    def approve(description):
        spinner.stop()
        print(_paint("⚠ B3 wants to: " + description, "33"))
        try:
            answer = input("Allow? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            return False
        return answer.strip().lower() in {"y", "yes"}

    agent = Agent(config=config, session=session, approve_action=approve)
    prompt = Prompt()
    print(banner(config, session=session, agent=agent))
    try:
        from .scheduler import Scheduler
        due = Scheduler().due_summary()
        if due:
            print(due)
    except Exception:
        pass
    print()
    while True:
        try:
            message = prompt.read_line("B3 ❯ ")
        except (EOFError, KeyboardInterrupt):
            message = None
        if message is None:
            print("Bye!")
            return 0
        text = message.strip()
        if not text:
            continue
        if text in {"/exit", "/quit", "exit", "quit"}:
            print("Bye!")
            return 0
        if text == "/settings":
            settings_menu(config, agent=agent)
            print()
            continue
        if text == "/setup" or (text.split()[0] in {"/connect", "/auth"} and len(text.split()) > 1):
            setup_wizard(config) if text == "/setup" else print(connect_provider(config, text.split()[1]))
            print()
            continue
        if text.startswith("/"):
            reply = agent.handle(text)
            if text.startswith("/model "):
                config.save_env(".env")
            _print_reply(reply, stream=False)
        else:
            spinner.start()

            def on_status(line):
                spinner.stop()
                print(_paint(line, "2"))

            try:
                reply = agent.handle(text, on_status=on_status)
            finally:
                spinner.stop()
            _print_reply(reply, stream=config.stream)
        try:
            agent.session.save()
        except OSError:
            pass


def _provider_setup(config):
    try:
        from .providers import PROFILES, apply_profile
    except Exception:
        setup_wizard(config)
        return 0
    print("Choose a provider:")
    for index, profile in enumerate(PROFILES, 1):
        print(str(index) + ". " + profile.label + " (" + profile.auth_type + ")")
    choice = input("Provider number or id: ").strip()
    profile = None
    for index, item in enumerate(PROFILES, 1):
        if choice in (str(index), item.name):
            profile = item
            break
    if profile is None:
        print("Unknown provider.")
        return 2
    print(profile.notes)
    if profile.auth_url:
        print("Get access / connect: " + profile.auth_url)
    key = ""
    if profile.needs_key:
        import getpass
        key = getpass.getpass("Paste API key (hidden): ").strip()
    model = input("Model [" + (profile.default_model or "") + "]: ").strip() or profile.default_model
    apply_profile(config, profile, api_key=key, model=model)
    config.save_env(".env")
    print("Saved provider " + profile.label + " model " + config.model + ". Run B3 and /ping to verify.")
    return 0


def _subcommand(argv):
    name = argv[0]
    rest = argv[1:]
    config = Config.from_env()

    if name == "setup":
        return _provider_setup(config)
    if name == "completion":
        shell = rest[0] if rest else "bash"
        try:
            from .completions import completion_script
            print(completion_script(shell))
        except Exception:
            print("Completion scripts are in scripts/completions/ for bash, zsh, fish, PowerShell.")
        return 0
    if name == "import-hermes":
        try:
            from . import importer
            func = getattr(importer, "import_hermes", None)
            dry = "--apply" not in rest
            print(func(dry_run=dry) if func else "Importer unavailable.")
        except Exception as exc:
            print("Import failed: " + str(exc))
            return 2
        return 0
    if name in ("acp", "lsp", "dashboard"):
        import importlib
        module = importlib.import_module("." + name, __package__)
        return int(module.main(rest) or 0)
    if name == "doctor":
        from .providers import doctor_report
        print(doctor_report(config, ping=(lambda cfg: (True, APIClient(cfg).ping())) if "--ping" in rest else None))
        return 0
    if name == "model":
        if rest:
            config.model = rest[0]
            config.save_env(".env")
            print("Model set to " + config.model)
            return 0
        from .providers import list_models
        models = list_models(config)
        print(chr(10).join(models) if models else "No model list returned. Current model: " + config.model)
        return 0
    if name == "gateway":
        from .gateway import GatewayConfigError, gateway_status, run_telegram_gateway
        if rest and rest[0] == "status":
            from .gateway import gateway_status; print(gateway_status())
            return 0
        try:
            run_telegram_gateway(Agent(config=config))
        except GatewayConfigError as exc:
            print(str(exc))
            return 2
        return 0
    if name in ("cron", "schedule"):
        from .scheduler import Scheduler
        scheduler = Scheduler()
        action = rest[0] if rest else "list"
        if action == "list":
            print(scheduler.describe())
        elif action == "add" and len(rest) >= 3:
            print(scheduler.add(rest[1], " ".join(rest[2:])))
        elif action in ("remove", "pause", "resume") and len(rest) >= 2:
            print(getattr(scheduler, action)(rest[1]))
        elif action == "run-due":
            agent = Agent(config=config)
            print(scheduler.run_due(lambda task: agent.handle(task)))
        else:
            print("Usage: B3 cron list|add <schedule> <task>|remove|pause|resume <id>|run-due")
            return 2
        return 0
    if name in ("backup", "restore", "backup-inspect", "completion", "import-hermes", "acp", "lsp", "dashboard"):
        from . import backup as backup_module
        if name == "backup":
            print("Warning: a backup may contain secrets. Keep it private.")
            if input("Type yes to continue: ").strip().lower() != "yes":
                return 2
            func = getattr(backup_module, "create_backup", None) or getattr(backup_module, "backup", None)
        elif name == "restore":
            func = getattr(backup_module, "restore_backup", None) or getattr(backup_module, "restore", None)
        else:
            func = getattr(backup_module, "inspect_backup", None) or getattr(backup_module, "inspect", None)
        if func is None:
            print("Backup function unavailable.")
            return 2
        print(func(*rest))
        return 0
    if name in {"connect", "auth"} and rest: print(connect_provider(Config.from_env(), rest[0])); return 0
    if name in {"auth", "models", "providers", "provider", "disconnect", "config", "catalog", "plugins", "mcp", "profile", "eval", "batch", "usage", "completion", "import-hermes", "acp", "lsp", "dashboard"}:
        config = Config.from_env()
    
        agent = Agent(config=config, approve_run=_approve, approve_action=_approve)
        print(agent.handle("/" + name + (" " + " ".join(rest) if rest else "")))
        return 0
        return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("upgrade", "update"):
        result = run_upgrade(restart=True, self_check_fn=self_check)
        return 0 if result.get("status") in {
            "updated", "up_to_date", "pip"} else 1
    if argv and argv[0] in {"setup", "doctor", "auth", "connect", "disconnect", "provider", "models", "providers", "config", "backup", "restore", "backup-inspect", "completion", "import-hermes", "acp", "lsp", "dashboard", "cron", "catalog", "plugins", "mcp", "profile", "eval", "batch", "usage"}:
        result = _subcommand(list(argv))
        if result is not None:
            return result
    args = build_parser().parse_args(argv)
    if args.upgrade:
        result = run_upgrade(restart=True, self_check_fn=self_check)
        return 0 if result.get("status") in {
            "updated", "up_to_date", "pip"} else 1
    if args.platform:
        print(describe_platform())
        return 0
    if args.check:
        return self_check()
    config = Config.from_env()
    if args.setup: return 0 if setup_wizard(config) else 1
    if args.base_url:
        config.base_url = args.base_url
    if args.model:
        config.model = args.model
    if args.temperature is not None:
        config.temperature = args.temperature
    if args.system:
        config.system_prompt = args.system
    if getattr(args, "lang", None):
        config.language = args.lang
    if getattr(args, "profile", None):
        config.profile = args.profile
    if getattr(args, "backend", None):
        config.backend = args.backend
    if getattr(args, "theme", None):
        config.theme = args.theme
    if args.stream is not None:
        config.stream = args.stream
    if args.ask:
        if not config.has_api_key:
            print(SETUP_TEXT)
            return 1
        agent = Agent(config=config)
        reply = agent.handle(args.ask)
        print(reply)
        return 1 if reply.startswith("API error") else 0
    return chat(config, continue_session=args.continue_session,
                no_upgrade=args.no_upgrade)


if False:  # main guard moved to end of file
    sys.exit(main())

# Hermes hermes_cli/main.py parity (renamed hermes -> B3, ~/.hermes -> ~/.b3;
# see NOTICE.md): every Hermes subcommand/flag dispatches to the closest
# B3 behaviour instead of argparse "unrecognized" errors.
_build_parser_core = build_parser
_subcommand_core = _subcommand
_main_core = main


def build_parser():
    parser = _build_parser_core()
    pass  # --platform is defined by the core parser
    parser.add_argument("-z", "--oneshot", dest="oneshot", default=None, help="one-shot prompt")
    parser.add_argument("-q", "--query", dest="query", default=None, help="query prompt")
    parser.add_argument("--provider", default=None, help="provider name")
    parser.add_argument("-r", "--resume", dest="resume", nargs="?", const="", default=None, help="resume session")
    parser.add_argument("--yolo", action="store_true", help="auto-approve tools")
    parser.add_argument("--reasoning", default=None, help="reasoning effort")
    parser.add_argument("-t", "--toolsets", dest="toolsets", default=None, help="toolsets to enable")
    parser.add_argument("-s", "--skills", dest="skills", default=None, help="skills to preload")
    parser.add_argument("--ignore-user-config", action="store_true")
    parser.add_argument("--ignore-rules", action="store_true")
    parser.add_argument("--safe-mode", action="store_true")
    parser.add_argument("--tui", action="store_true")
    parser.add_argument("--cli", action="store_true")
    parser.add_argument("-w", "--worktree", action="store_true")
    parser.add_argument("--accept-hooks", action="store_true")
    parser.add_argument("--no-restore-cwd", action="store_true")
    parser.add_argument("--pass-session-id", action="store_true")
    parser.add_argument("--max-turns", type=int, default=None)
    parser.add_argument("--run-budget", type=float, default=None)
    return parser


def _hermes_cli_command(name, rest, config):
    slash = {
        "fallback": "/fallback", "secrets": "/auth", "config": "/config",
        "pairing": "/gateway", "skills": "/skills", "bundles": "/plugins",
        "curator": "/proposals", "memory": "/memory", "tools": "/toolsets",
        "computer-use": "/browser", "mcp": "/mcp", "sessions": "/sessions",
        "insights": "/usage", "usage": "/usage", "profile": "/profile",
        "plugins": "/plugins", "cron": "/schedule", "kanban": "/schedule",
        "hooks": "/plugins", "connectors": "/gateway", "portal": "/providers",
        "peer": "/gateway", "presence": "/gateway", "clawpatch": "/doctor",
        "proxy": "/provider", "console": "/status", "tui": "/status",
    }
    if name == "chat":
        return chat(config)
    if name == "version":
        print(version_text())
        return 0
    if name in ("status", "health"):
        from .providers import doctor_report; print(doctor_report(config))
        return 0
    if name == "login":
        return _subcommand_core(["connect"] + list(rest))
    if name == "logout":
        return _subcommand_core(["disconnect"] + list(rest))
    if name in ("migrate", "import-agent"):
        return _subcommand_core(["import-hermes"] + list(rest))
    if name in ("serve", "desktop", "gui", "dashboard"):
        return _subcommand_core(["dashboard"] + list(rest))
    if name == "update":
        result = run_upgrade(restart=True, self_check_fn=self_check)
        return 0 if result.get("status") in {"updated", "up_to_date", "pip"} else 1
    if name in ("install", "postinstall"):
        print("B3 is installed. Run B3, or B3 setup to configure a provider.")
        return 0
    if name == "uninstall":
        print("Uninstall B3 with your package manager (pip uninstall b3-agent). Config stays in ~/.b3.")
        return 0
    if name in ("whatsapp", "whatsapp-cloud", "slack", "telegram", "discord", "signal", "matrix", "email", "sms"):
        from .gateway import gateway_status; print(gateway_status())
        print("Configure the " + name + " gateway in ~/.b3/config.json, then run: B3 gateway")
        return 0
    if name == "send":
        if not rest:
            print("Usage: B3 send <message>")
            return 2
        if not config.has_api_key:
            print(SETUP_TEXT)
            return 1
        print(Agent(config=config).handle(" ".join(rest)))
        return 0
    if name in slash:
        agent = Agent(config=config)
        print(agent.handle(slash[name] + (" " + " ".join(rest) if rest else "")))
        return 0
    print("B3: '" + name + "' has no direct B3 equivalent yet. Run B3 --help or /help in chat.")
    return 1


def _subcommand(argv):
    name = argv[0].lower() if argv else ""
    if name in ("chat", "model", "fallback", "secrets", "migrate", "gateway", "proxy", "lsp", "setup", "postinstall", "whatsapp", "whatsapp-cloud", "slack", "send", "login", "logout", "auth", "status", "cron", "webhook", "kanban", "peer", "presence", "portal", "hooks", "doctor", "dump", "debug", "backup", "checkpoints", "import", "import-agent", "config", "pairing", "skills", "bundles", "plugins", "curator", "memory", "tools", "computer-use", "mcp", "mcp-server", "sessions", "insights", "usage", "version", "update", "uninstall", "acp", "profile", "completion", "dashboard", "desktop", "gui", "console", "serve", "connectors", "telegram", "discord", "signal", "matrix", "email", "sms", "install", "tui", "clawpatch", "health", "run", "ask", "init", "env", "logs", "restart", "stop", "start", "providers", "connect", "disconnect", "provider", "models", "catalog", "learn", "eval", "batch", "delegate", "schedule", "backup-inspect", "backup-restore", "import-hermes", "resume"):
        result = _subcommand_core(list(argv))
        if result is not None:
            return result
        return _hermes_cli_command(name, list(argv[1:]), Config.from_env())
    return _subcommand_core(list(argv))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].lower() in ("chat", "model", "fallback", "secrets", "migrate", "gateway", "proxy", "lsp", "setup", "postinstall", "whatsapp", "whatsapp-cloud", "slack", "send", "login", "logout", "auth", "status", "cron", "webhook", "kanban", "peer", "presence", "portal", "hooks", "doctor", "dump", "debug", "backup", "checkpoints", "import", "import-agent", "config", "pairing", "skills", "bundles", "plugins", "curator", "memory", "tools", "computer-use", "mcp", "mcp-server", "sessions", "insights", "usage", "version", "update", "uninstall", "acp", "profile", "completion", "dashboard", "desktop", "gui", "console", "serve", "connectors", "telegram", "discord", "signal", "matrix", "email", "sms", "install", "tui", "clawpatch", "health", "run", "ask", "init", "env", "logs", "restart", "stop", "start", "providers", "connect", "disconnect", "provider", "models", "catalog", "learn", "eval", "batch", "delegate", "schedule", "backup-inspect", "backup-restore", "import-hermes", "resume"):
        result = _subcommand(list(argv))
        if result is not None:
            return result
    translated = []
    index = 0
    value_env = {"--provider": "B3_PROVIDER", "--reasoning": "B3_REASONING", "-t": "B3_TOOLSETS", "--toolsets": "B3_TOOLSETS", "-s": "B3_SKILLS", "--skills": "B3_SKILLS", "--max-turns": "B3_MAX_TURNS", "--run-budget": "B3_RUN_BUDGET"}
    bool_env = {"--yolo": "B3_APPROVAL_MODE", "--ignore-user-config": "B3_IGNORE_USER_CONFIG", "--ignore-rules": "B3_IGNORE_RULES", "--safe-mode": "B3_SAFE_MODE", "--tui": "B3_TUI", "--cli": "B3_CLI", "-w": "B3_WORKTREE", "--worktree": "B3_WORKTREE", "--accept-hooks": "B3_ACCEPT_HOOKS", "--no-restore-cwd": "B3_NO_RESTORE_CWD", "--pass-session-id": "B3_PASS_SESSION_ID"}
    while index < len(argv):
        item = argv[index]
        if item in ("-z", "--oneshot", "-q", "--query") and index + 1 < len(argv):
            translated.extend(["--ask", argv[index + 1]])
            index += 2
        elif item in ("-r", "--resume"):
            translated.append("--continue")
            if index + 1 < len(argv) and not argv[index + 1].startswith("-"):
                os.environ["B3_SESSION"] = argv[index + 1]
                index += 2
            else:
                index += 1
        elif item in value_env and index + 1 < len(argv):
            os.environ[value_env[item]] = argv[index + 1]
            index += 2
        elif item in bool_env:
            os.environ[bool_env[item]] = "auto" if item == "--yolo" else "1"
            index += 1
        else:
            translated.append(item)
            index += 1
    return _main_core(translated)



if False:  # main guard moved to end of file
    sys.exit(main())

_subcommand_v1 = _subcommand
_main_v1 = main


def _subcommand(argv):
    name = argv[0].lower() if argv else ""
    if name in ("claw", "logs", "prompt-size", "project", "journey", "skin", "moa", "pets", "approvals", "export", "browser", "clipboard", "cloud", "codex-runtime", "memory-graph", "learning", "tasks", "queue", "goal", "loop", "plan", "review", "agents", "bundles", "curator", "webhook", "kanban", "hooks", "pairing", "send", "connectors", "console", "portal", "peer", "presence", "clawpatch"):
        slash = {"claw": "/status", "logs": "/audit", "prompt-size": "/context", "project": "/status", "journey": "/memory", "skin": "/theme", "moa": "/models", "pets": "/pet", "approvals": "/approval", "export": "/export", "browser": "/browser", "clipboard": "/paste", "cloud": "/providers", "codex-runtime": "/backend", "memory-graph": "/memory", "learning": "/memory", "tasks": "/delegate", "queue": "/queue", "goal": "/goal", "loop": "/loop", "plan": "/plan", "review": "/delegate", "agents": "/delegate"}
        if name in slash:
            print(Agent(config=Config.from_env()).handle(slash[name] + (" " + " ".join(argv[1:]) if len(argv) > 1 else "")))
            return 0
        return _subcommand_v1(list(argv))
    return _subcommand_v1(list(argv))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].lower() in ("claw", "logs", "prompt-size", "project", "journey", "skin", "moa", "pets", "approvals", "export", "browser", "clipboard", "cloud", "codex-runtime", "memory-graph", "learning", "tasks", "queue", "goal", "loop", "plan", "review", "agents", "bundles", "curator", "webhook", "kanban", "hooks", "pairing", "send", "connectors", "console", "portal", "peer", "presence", "clawpatch"):
        return _subcommand(list(argv))
    return _main_v1(argv)




# --- Hermes-parity CLI gate (lane 4/7) -----------------------------------
# Adapted from NousResearch/hermes-agent cli.py / hermes_cli dispatch: every
# subcommand name is gated in main() before its handler runs, so a handler
# can never exist that main() cannot reach. Hermes is MIT; see LICENSE.
# This adds the names the earlier gates missed (egress, monitoring, pause,
# security, vault, verify, webapp, worktree) and re-lists the full set.
_main_parity_prev = main


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].lower() in (
        "chat", "model", "tools", "config", "gateway", "setup", "whatsapp", "login",
        "logout", "status", "cron", "doctor", "dump", "debug", "backup", "checkpoints",
        "skills", "plugins", "curator", "memory", "mcp", "sessions", "insights", "claw",
        "version", "update", "uninstall", "acp", "profile", "completion", "dashboard",
        "logs", "prompt-size", "pairing", "webhook", "kanban", "project", "computer-use",
        "auth", "secrets", "send", "proxy", "lsp", "hooks", "journey", "skin", "moa",
        "fallback", "pets", "approvals", "bundles", "serve", "migrate", "import", "export",
        "browser", "clipboard", "cloud", "codex-runtime", "connectors", "console", "egress",
        "gui", "monitoring", "pause", "peer", "security", "slack", "vault", "verify",
        "webapp", "worktree", "health", "install", "postinstall", "desktop", "import-agent",
        "import-hermes", "schedule", "restore", "backup-inspect", "connect", "providers",
        "provider", "disconnect", "catalog", "tui", "run", "ask", "init", "env", "restart",
        "stop", "start", "learn", "eval", "batch", "delegate", "resume", "presence", "portal",
        "clawpatch", "memory-graph", "learning", "tasks", "queue", "goal", "loop", "plan",
        "review", "agents", "telegram", "discord", "signal", "matrix", "email", "sms",
        "whatsapp-cloud", "upgrade", "usage",
    ):
        name = argv[0].lower()
        if name in ("egress", "monitoring", "pause", "security", "vault", "verify", "webapp", "worktree"):
            slash = {
                "egress": "/status", "monitoring": "/status", "pause": "/stop",
                "security": "/approval", "vault": "/config", "verify": "/doctor",
                "webapp": "/gateway", "worktree": "/status",
            }
            print(Agent(config=Config.from_env()).handle(
                slash[name] + (" " + " ".join(argv[1:]) if len(argv) > 1 else "")))
            return 0
    return _main_parity_prev(argv)


if False:  # main guard moved to end of file (help dispatch below)
    sys.exit(main())


# --- B3 CLI help/dispatch parity ---
# Adapted from Hermes Agent (NousResearch/hermes-agent, MIT License;
# see NOTICE.md) hermes_cli/commands.py, renamed for B3: help is
# derived from the same command registry that dispatch uses, so
# `b3 help`, `b3 h` and `b3 commands` list exactly the slash
# commands that dispatch (including the Hermes /h alias).
_main_help_prev = main


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0].lower() in ("help", "h", "commands"):
        from .agent import help_text

        print(help_text())
        return 0
    return _main_help_prev(argv)


if False:
    sys.exit(main())
# easy-use marker
# --- B3 easy-use first run (Lane 3) ---
# Original B3 wording. Hermes-style UX reference only (slash commands,
# setup/doctor flow; Hermes Agent is MIT, see NOTICE.md); no Hermes
# code or text copied. Wraps main() so help is grouped, setup explains
# itself before prompting, and failures end with a next step.
_GROUPED_HELP = """B3 - start here
  b3                     chat (just type; /help inside, /exit to leave)
  b3 --ask "your question"     one question, then back to your shell
  b3 first-run           2-minute guide for a brand-new install

Setup and health
  b3 setup               choose provider + model (Enter = default;
                         local needs no API key; re-run any time)
  b3 connect <provider>  connect a cloud provider (key stays hidden)
  b3 doctor              check config, key and connection
  b3 config              show current settings (secrets masked)
  b3 model               see or change the model

Everyday
  b3 status              where things stand right now
  b3 sessions            past conversations    b3 memory   saved notes
  b3 skills              installed skills      b3 tools    available tools
  b3 version             version               b3 upgrade  update B3

Inside chat (Hermes-familiar)
  /help  all slash commands   /   slash suggestions as you type
  Ctrl+C cancel a reply       Ctrl+D or /exit leave chat

Stuck? Run `b3 doctor`, then `b3 setup` if it flags provider/key/model.
Full command list:
"""
_FIRST_RUN = """Welcome to B3 - first run in about 2 minutes

1. Connect a model (pick one):
     b3 setup            guided; press Enter to accept each default.
                         Choose local for no API key, or a cloud
                         provider and paste its key when asked
                         (typing is hidden; the key is never printed).
     b3 connect <name>   shortcut for a named cloud provider.
2. Check it worked:  b3 doctor
   Green/ok lines mean you are ready. If a line flags provider, key
   or model, re-run `b3 setup` - it is safe to run again.
3. Say hello:  b3   (then just type), or one-shot:  b3 --ask "hello"

Inside chat: /help lists slash commands, typing / shows suggestions,
Ctrl+C cancels a reply, /exit or Ctrl+D leaves. Stuck at any point:
`b3 doctor` first, then `b3 help` for the grouped command list.
"""
def _error_hint(message):
    text = str(message).lower()
    if any(word in text for word in ("api key", "apikey", "unauthorized", "401", "403", "auth")):
        return "check the key with `b3 doctor`, then re-run `b3 setup` or `b3 connect <provider>`."
    if any(word in text for word in ("model", "404", "not found")):
        return "the model name may be wrong - run `b3 model`, or pick again with `b3 setup`."
    if any(word in text for word in ("connect", "timeout", "timed out", "network", "dns", "refused")):
        return "check your connection / local server, then run `b3 doctor` and try again."
    if any(word in text for word in ("permission", "denied", "read-only")):
        return "check file/folder permissions, then run `b3 doctor`."
    if any(word in text for word in ("config", "provider", "setup")):
        return "run `b3 setup` (Enter accepts defaults), then `b3 doctor`."
    return "run `b3 doctor` for a health check, or `b3 help` for commands."
_main_easy_prev = main
def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    first = args[0].lower() if args else ""
    if first in ("first-run", "welcome", "onboarding", "start-here"):
        print(_FIRST_RUN)
        return 0
    if first in ("help", "h", "commands", "--help", "-h"):
        print(_GROUPED_HELP)
        try:
            return _main_easy_prev(["help"] if first in ("--help", "-h") else args)
        except SystemExit as exc:
            return int(exc.code or 0)
    if first == "setup":
        print("B3 setup - a few quick choices. Press Enter to accept the")
        print("default in [brackets]. Local needs no API key; a cloud key")
        print("is typed hidden and never printed. Ctrl+C cancels, and you")
        print("can safely re-run `b3 setup` any time to change your mind.")
    elif first == "connect":
        print("Connecting a provider - paste the key when asked (hidden).")
        print("No key yet? `b3 setup` and choose local to start without one.")
    elif not args:
        print("New here? `b3 first-run` is a 2-minute guide; /help in chat.")
    try:
        result = _main_easy_prev(args)
    except KeyboardInterrupt:
        print("\nCancelled. Nothing was sent. Run `b3` to chat again.")
        return 130
    except SystemExit as exc:
        code = int(exc.code or 0) if isinstance(exc.code, int) or exc.code is None else 1
        if code:
            print("Next step: " + _error_hint(exc.code))
        return code
    except Exception as exc:
        print("Error: " + str(exc))
        print("Next step: " + _error_hint(exc))
        return 1
    if first == "setup" and not result:
        print("Done. Next: `b3 doctor` to verify, then `b3` to chat")
        print("(or one-shot: b3 --ask \"hello\"). Change anything later: `b3 setup`.")
    elif result:
        print("Next step: " + _error_hint(""))
    return result
if __name__ == "__main__":
    sys.exit(main())
