"""Command-line interface for B3.

Open a terminal, type `b3`, and everything happens in that one
screen: setup, settings, slash suggestions, tool activity, results.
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
from .config import DEFAULT_BASE_URL, DEFAULT_MODEL, SETUP_TEXT, Config
from .platform_detect import describe as describe_platform
from .platform_detect import detect_platform
from .prompt import Prompt, complete, filter_commands
from .session import Session
from .tools import calculate


def _color_enabled():
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def _paint(text, code):
    if _color_enabled():
        return "\x1b[" + code + "m" + text + "\x1b[0m"
    return text


def build_parser():
    parser = argparse.ArgumentParser(
        prog="b3", description="B3 - AI agent for your terminal. Just type b3.")
    parser.add_argument("--version", action="version",
                        version="B3 " + __version__)
    parser.add_argument("--ask", metavar="MESSAGE",
                        help="ask the AI one question and exit")
    parser.add_argument("--check", action="store_true",
                        help="run a quick self-test (no API key needed)")
    parser.add_argument("--platform", action="store_true",
                        help="show detected device and its install steps")
    parser.add_argument("--base-url", metavar="URL",
                        help="custom OpenAI-compatible API base URL")
    parser.add_argument("--model", metavar="MODEL", help="model name")
    parser.add_argument("--temperature", type=float, metavar="VALUE")
    parser.add_argument("--system", metavar="PROMPT",
                        help="custom system prompt")
    parser.add_argument("--stream", action="store_true", default=None,
                        help="stream replies (default on in chat)")
    parser.add_argument("--no-stream", dest="stream", action="store_false",
                        help="do not stream replies")
    parser.add_argument("--continue", dest="continue_session",
                        action="store_true",
                        help="continue the saved session")
    return parser


def self_check():
    """Quick checks that need no API key. Returns 0 on success."""
    info = detect_platform()
    empty_agent = Agent(config=Config(api_key=""))
    custom = Config(api_key="test", base_url="https://api.example.com/v1/")
    checks = [
        ("calculator", calculate("2+3*4") == 14),
        ("help command", "/calc" in empty_agent.handle("/help")),
        ("api key required", "API key" in empty_agent.handle("hello")),
        ("free default model", DEFAULT_MODEL == "openrouter/free"),
        ("custom base url",
         custom.chat_completions_url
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
    ]
    failed = False
    for name, ok in checks:
        print(("PASS" if ok else "FAIL") + " - " + name)
        failed = failed or not ok
    print("B3 self-check " + ("failed." if failed else "passed."))
    return 1 if failed else 0


class Spinner:
    """Small thinking spinner; plain and silent when not a TTY."""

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
                frame = frames[index % len(frames)]
                sys.stdout.write(
                    "\r" + _paint(frame + " " + self.label + "...", "2"))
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


def banner(config, info=None, session=None):
    info = info or detect_platform()
    host = urlparse(config.base_url).netloc or config.base_url
    usage = session.total_tokens if session else 0
    title = "B3 v" + __version__ + " - AI agent for your terminal"
    status = (info.label + "  ·  " + config.model + "  ·  " + host
              + "  ·  " + str(usage) + " tokens")
    hint = "Just type. / shows commands. /settings, /setup, /exit"
    width = max(len(title), len(status), len(hint)) + 4
    lines = [
        "╭" + "─" * width + "╮",
        "│  " + title.ljust(width - 2) + "│",
        "│  " + status.ljust(width - 2) + "│",
        "│  " + hint.ljust(width - 2) + "│",
        "╰" + "─" * width + "╯",
    ]
    return _paint("\n".join(lines), "1;36")


def setup_wizard(config, input_fn=input, getpass_fn=getpass.getpass):
    """Model setup inside the terminal, with a connection test."""
    print(_paint("B3 setup", "1;36"))
    print("Choose a provider:")
    print("  1  OpenRouter free (default) - https://openrouter.ai/keys")
    print("  2  Custom OpenAI-compatible base URL")
    print("  3  Local Ollama - http://localhost:11434/v1")
    try:
        choice = input_fn("Choice [1]: ").strip() or "1"
        if choice == "3":
            base = "http://localhost:11434/v1"
            model_default = "llama3.1"
        elif choice == "2":
            base = input_fn("API base URL: ").strip()
            model_default = DEFAULT_MODEL
        else:
            base = DEFAULT_BASE_URL
            model_default = DEFAULT_MODEL
        if choice == "2" and not base:
            print("No base URL given. Setup cancelled.")
            return False
        key = getpass_fn("Paste your API key (hidden): ").strip()
        if not key and choice == "3":
            key = "ollama"
        if not key:
            print(SETUP_TEXT)
            return False
        model = input_fn(
            "Model [Enter for " + model_default + "]: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    config.base_url = base
    config.api_key = key
    config.model = model or model_default
    config.save_env(".env")
    print("Saved to .env (private, never commit it). Testing connection...")
    try:
        print("✓ " + APIClient(config).ping())
    except APIError as error:
        print("✗ Connection test failed: " + str(error))
        print("Settings were saved; fix them anytime with /settings or /setup.")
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
    """Basic settings inside the terminal; changes apply at once."""
    while True:
        print(_paint("\nB3 settings", "1;36"))
        print("  1  API base URL   " + config.base_url)
        print("  2  Model          " + config.model)
        print("  3  Temperature    " + str(config.temperature))
        print("  4  Streaming      " + ("on" if config.stream else "off"))
        print("  5  System prompt  " + config.system_prompt[:50] + "...")
        print("  6  View full config")
        print("  0  Back to chat")
        try:
            choice = input_fn("Choose: ").strip()
            if choice == "0" or choice == "":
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
                value = input_fn("Temperature (0-2): ").strip()
                try:
                    config.temperature = float(value)
                except ValueError:
                    print("Not a number; keeping " + str(config.temperature))
                    continue
            elif choice == "4":
                config.stream = not config.stream
            elif choice == "5":
                value = input_fn("System prompt: ").strip()
                if value:
                    config.system_prompt = value
                    if agent is not None:
                        for message in agent.session.messages:
                            if message.get("role") == "system":
                                message["content"] = value
                                break
            elif choice == "6":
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


def chat(config, continue_session=False):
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
    print(banner(config, session=session))
    print()
    while True:
        message = prompt.read_line("❯ ")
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
        if text == "/setup":
            setup_wizard(config)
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


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.platform:
        print(describe_platform())
        return 0
    if args.check:
        return self_check()
    config = Config.from_env()
    if args.base_url:
        config.base_url = args.base_url
    if args.model:
        config.model = args.model
    if args.temperature is not None:
        config.temperature = args.temperature
    if args.system:
        config.system_prompt = args.system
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
    return chat(config, continue_session=args.continue_session)


if __name__ == "__main__":
    sys.exit(main())
