"""Command-line interface for B3."""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from . import __version__
from .agent import HELP_TEXT, Agent
from .client import parse_sse_line
from .config import DEFAULT_BASE_URL, DEFAULT_MODEL, SETUP_TEXT, Config
from .platform_detect import describe as describe_platform
from .platform_detect import detect_platform
from .session import Session
from .tools import calculate


def build_parser():
    parser = argparse.ArgumentParser(
        prog="b3", description="B3 - a professional AI agent for terminals")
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
    parser.add_argument("--stream", action="store_true",
                        help="stream replies token by token")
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
    ]
    failed = False
    for name, ok in checks:
        print(("PASS" if ok else "FAIL") + " - " + name)
        failed = failed or not ok
    print("B3 self-check " + ("failed." if failed else "passed."))
    return 1 if failed else 0


def ensure_api_key(config, input_fn=input, getpass_fn=getpass.getpass):
    """First-run setup: ask for base URL, hidden key, and model."""
    if config.has_api_key:
        return True
    if not sys.stdin.isatty():
        print(SETUP_TEXT)
        return False
    print("B3 needs an API key. Free default: OpenRouter, "
          "https://openrouter.ai/keys")
    print("Any OpenAI-compatible custom API base URL also works.")
    try:
        base = input_fn(
            "API base URL [Enter for " + DEFAULT_BASE_URL + "]: ").strip()
        key = getpass_fn("Paste your API key (hidden): ").strip()
        model = input_fn(
            "Model [Enter for " + DEFAULT_MODEL + "]: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if not key:
        print(SETUP_TEXT)
        return False
    config.base_url = base or DEFAULT_BASE_URL
    config.api_key = key
    config.model = model or DEFAULT_MODEL
    config.save_env(".env")
    print("Saved to .env (keep this file private, never commit it).\n")
    return True


def banner(config, info=None):
    info = info or detect_platform()
    lines = [
        "B3 v" + __version__ + " - AI agent for terminals",
        "Device: " + info.label,
        "API: " + config.base_url,
        "Model: " + config.model,
        "Type /help for commands, /exit to quit.",
    ]
    text = "\n".join(lines)
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        return "\033[1;36m" + text + "\033[0m"
    return text


def _approve(command):
    try:
        answer = input("Run this command? " + command + " [y/N] ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in {"y", "yes"}


def chat(config, stream=False, continue_session=False):
    if not ensure_api_key(config):
        return 1
    session = Session.load() if continue_session else Session()
    agent = Agent(config=config, session=session, approve_run=_approve)
    print(banner(config))
    print()
    while True:
        try:
            message = input("You: ")
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            return 0
        if message.strip() in {"/exit", "/quit", "exit", "quit"}:
            print("Bye!")
            return 0
        if stream and not message.strip().startswith("/"):
            print("B3: ", end="", flush=True)
            for piece in agent.stream(message):
                print(piece, end="", flush=True)
            print("\n")
        else:
            reply = agent.handle(message)
            if reply:
                print("B3: " + reply + "\n")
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
    if args.ask:
        if not config.has_api_key:
            print(SETUP_TEXT)
            return 1
        agent = Agent(config=config)
        if args.stream:
            for piece in agent.stream(args.ask):
                print(piece, end="", flush=True)
            print()
            return 0
        reply = agent.handle(args.ask)
        print(reply)
        return 1 if reply.startswith("API error") else 0
    return chat(config, stream=args.stream,
                continue_session=args.continue_session)


if __name__ == "__main__":
    sys.exit(main())
