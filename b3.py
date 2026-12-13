#!/usr/bin/env python3
"""B3 - a small AI agent for the Linux terminal.

B3 talks to a real AI model through any OpenAI-compatible API. The
default is OpenRouter with its free model router, but any custom API
base URL, API key and model can be used. It uses only the Python
standard library, so anyone can clone the repository, add their own
API key, and run it right away.
"""

import argparse
import ast
import getpass
import json
import operator
import os
import platform
import sys
import urllib.error
import urllib.request
from datetime import datetime

VERSION = "0.1.0"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openrouter/free"

HELP_TEXT = """Commands:
  /help          Show this help
  /time          Show the current date and time
  /calc 2+3*4    Calculate a simple maths expression
  /exit          Quit B3
Anything else is sent to the AI model through the configured API."""

SETUP_TEXT = """B3 needs an API key to work. There is no demo mode.

Default (free): get an OpenRouter key at https://openrouter.ai/keys
Custom API: any OpenAI-compatible base URL works.

1. Copy the example file:  cp .env.example .env
2. Edit .env:
     B3_API_KEY=your-api-key-here
     B3_BASE_URL=https://openrouter.ai/api/v1
     B3_MODEL=openrouter/free
   For a custom API, change B3_BASE_URL and B3_MODEL to that
   provider's base URL and model name.
3. Run again:              python3 b3.py"""


def load_dotenv(path=".env"):
    """Load simple KEY=value lines from a local .env file, if present."""
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


def api_key():
    return (
        os.environ.get("B3_API_KEY", "").strip()
        or os.environ.get("OPENAI_API_KEY", "").strip()
    )


def base_url():
    return (
        os.environ.get("B3_BASE_URL", "").strip()
        or os.environ.get("OPENAI_BASE_URL", "").strip()
        or DEFAULT_BASE_URL
    ).rstrip("/")


def model_name():
    return os.environ.get("B3_MODEL", "").strip() or DEFAULT_MODEL


def chat_completions_url():
    """Build the chat endpoint from any custom base URL.

    Accepts a base like https://api.example.com/v1, with or without a
    trailing slash, or a full .../chat/completions endpoint.
    """
    url = base_url()
    if url.endswith("/chat/completions"):
        return url
    return url + "/chat/completions"


def ensure_api_key():
    """Make sure an API key exists, asking once on first interactive run."""
    if api_key():
        return True
    if not sys.stdin.isatty():
        print(SETUP_TEXT)
        return False
    print("B3 needs an API key. Free default: OpenRouter, https://openrouter.ai/keys")
    print("Any OpenAI-compatible custom API base URL also works.")
    try:
        custom_base = input(
            "API base URL [Enter for " + DEFAULT_BASE_URL + "]: "
        ).strip()
        key = getpass.getpass("Paste your API key (hidden): ").strip()
        custom_model = input(
            "Model [Enter for " + DEFAULT_MODEL + "]: "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if not key:
        print(SETUP_TEXT)
        return False
    chosen_base = custom_base or DEFAULT_BASE_URL
    chosen_model = custom_model or DEFAULT_MODEL
    with open(".env", "a", encoding="utf-8") as handle:
        handle.write("B3_API_KEY=" + key + "\n")
        handle.write("B3_BASE_URL=" + chosen_base + "\n")
        handle.write("B3_MODEL=" + chosen_model + "\n")
    try:
        os.chmod(".env", 0o600)
    except OSError:
        pass
    os.environ["B3_API_KEY"] = key
    os.environ["B3_BASE_URL"] = chosen_base
    os.environ["B3_MODEL"] = chosen_model
    print("Saved to .env (keep this file private, never commit it).\n")
    return True


_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_node(node):
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        return _OPERATORS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
        return _OPERATORS[type(node.op)](_eval_node(node.operand))
    raise ValueError("unsupported expression")


def calculate(expression):
    """Safely calculate a simple maths expression like 2+3*4."""
    result = _eval_node(ast.parse(expression, mode="eval"))
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return result


def ask_model(message, history):
    """Send one message to the configured chat API and return the reply."""
    payload = {
        "model": model_name(),
        "messages": history + [{"role": "user", "content": message}],
    }
    request = urllib.request.Request(
        chat_completions_url(),
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key(),
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/DoDevo/B3",
            "X-Title": "B3",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def handle_message(message, history):
    """Return B3's reply for one user message."""
    text = message.strip()
    if not text:
        return ""
    if text == "/help":
        return HELP_TEXT
    if text == "/time":
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if text.startswith("/calc "):
        try:
            return str(calculate(text[6:].strip()))
        except Exception:
            return "Sorry, I could not calculate that. Example: /calc 2+3*4"
    if not api_key():
        return SETUP_TEXT
    try:
        reply = ask_model(text, history)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:300]
        return "API error " + str(error.code) + ": " + detail
    except (urllib.error.URLError, KeyError, IndexError, ValueError) as error:
        return "API error: " + str(error)
    history.append({"role": "user", "content": text})
    history.append({"role": "assistant", "content": reply})
    return reply


def self_check():
    """Run a quick self-test without calling the API. 0 = pass, 1 = fail."""
    saved = os.environ.pop("B3_API_KEY", None)
    try:
        checks = [
            ("calculator", calculate("2+3*4") == 14),
            ("help command", "/calc" in handle_message("/help", [])),
            ("api key required", "API key" in handle_message("hello", [])),
            ("free default model", DEFAULT_MODEL == "openrouter/free"),
            ("linux terminal", platform.system() == "Linux"),
        ]
    finally:
        if saved is not None:
            os.environ["B3_API_KEY"] = saved
    failed = False
    for name, ok in checks:
        print(("PASS" if ok else "FAIL") + " - " + name)
        failed = failed or not ok
    print("B3 self-check " + ("failed." if failed else "passed."))
    return 1 if failed else 0


def chat():
    if not ensure_api_key():
        return 1
    print("B3 v" + VERSION + " - small AI agent for the Linux terminal")
    print("API: " + base_url())
    print("Model: " + model_name())
    print("Type /help for commands, /exit to quit.\n")
    history = [
        {"role": "system", "content": "You are B3, a helpful AI agent running in a Linux terminal. Keep answers clear and practical."}
    ]
    while True:
        try:
            message = input("You: ")
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            return 0
        if message.strip() in {"/exit", "/quit", "exit", "quit"}:
            print("Bye!")
            return 0
        reply = handle_message(message, history)
        if reply:
            print("B3: " + reply + "\n")


def main(argv=None):
    load_dotenv()
    parser = argparse.ArgumentParser(prog="b3", description="B3 - a small AI agent for the Linux terminal")
    parser.add_argument("--version", action="version", version="B3 " + VERSION)
    parser.add_argument("--check", action="store_true", help="run a quick self-test and exit")
    parser.add_argument("--ask", metavar="MESSAGE", help="ask the AI one question and exit")
    parser.add_argument("--base-url", metavar="URL", help="custom OpenAI-compatible API base URL")
    parser.add_argument("--model", metavar="MODEL", help="model name to use")
    args = parser.parse_args(argv)
    if args.base_url:
        os.environ["B3_BASE_URL"] = args.base_url
    if args.model:
        os.environ["B3_MODEL"] = args.model
    if platform.system() != "Linux":
        print("B3 runs on Linux only.")
        return 1
    if args.check:
        return self_check()
    if args.ask:
        if not api_key():
            print(SETUP_TEXT)
            return 1
        print(handle_message(args.ask, []))
        return 0
    return chat()


if __name__ == "__main__":
    sys.exit(main())
