#!/usr/bin/env python3
"""B3 - a small AI agent for the Linux terminal.

Runs with the Python standard library only, so anyone can clone the
repository and start it right away. Without an API key it works in a
small offline demo mode. With an OpenAI-compatible API key it chats
with a real model.
"""

import argparse
import ast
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
DEFAULT_MODEL = "openai/gpt-4o-mini"

HELP_TEXT = """Commands:
  /help          Show this help
  /time          Show the current date and time
  /calc 2+3*4    Calculate a simple maths expression
  /exit          Quit B3
Anything else is sent to the AI model when an API key is set.
Without an API key, B3 answers in offline demo mode."""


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


def offline_reply(message):
    """Small built-in replies used when no API key is configured."""
    text = message.strip().lower()
    if text in {"hi", "hello", "hey", "assalamu alaikum"}:
        return "Hello! I am B3, a small AI agent for the Linux terminal. Type /help to see what I can do."
    if "your name" in text or text == "who are you":
        return "I am B3, a small terminal AI agent by MD BIPLOB HOSSAIN."
    if text in {"time", "date"}:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return (
        "Offline demo mode: I received your message: "
        + message.strip()
        + "\nSet B3_API_KEY to chat with a real AI model. Type /help for built-in commands."
    )


def ask_model(message, history):
    """Send one message to an OpenAI-compatible chat API."""
    api_key = os.environ.get("B3_API_KEY", "").strip()
    base_url = os.environ.get("B3_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    model = os.environ.get("B3_MODEL", DEFAULT_MODEL)
    payload = {
        "model": model,
        "messages": history + [{"role": "user", "content": message}],
    }
    request = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=60) as response:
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
    if os.environ.get("B3_API_KEY", "").strip():
        try:
            reply = ask_model(text, history)
        except (urllib.error.URLError, KeyError, IndexError, ValueError) as error:
            return "API error: " + str(error)
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": reply})
        return reply
    return offline_reply(text)


def self_check():
    """Run a quick self-test. Returns 0 on success, 1 on failure."""
    checks = [
        ("offline greeting", "B3" in offline_reply("hello")),
        ("calculator", calculate("2+3*4") == 14),
        ("help command", "/calc" in handle_message("/help", [])),
        ("linux terminal", platform.system() == "Linux"),
    ]
    failed = False
    for name, ok in checks:
        print(("PASS" if ok else "FAIL") + " - " + name)
        failed = failed or not ok
    print("B3 self-check " + ("failed." if failed else "passed."))
    return 1 if failed else 0


def chat():
    print("B3 v" + VERSION + " - small AI agent for the Linux terminal")
    if os.environ.get("B3_API_KEY", "").strip():
        print("Model: " + os.environ.get("B3_MODEL", DEFAULT_MODEL))
    else:
        print("Offline demo mode (no B3_API_KEY set). Type /help.")
    print("Type /exit to quit.\n")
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
    parser.add_argument("--demo", metavar="MESSAGE", help="answer one message and exit")
    args = parser.parse_args(argv)
    if platform.system() != "Linux":
        print("B3 runs on Linux only.")
        return 1
    if args.check:
        return self_check()
    if args.demo:
        print(handle_message(args.demo, []))
        return 0
    return chat()


if __name__ == "__main__":
    sys.exit(main())
