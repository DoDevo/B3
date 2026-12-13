"""Internationalisation for B3 core user-interface messages.

B3 ships English (``en``) and Bangla (``bn``) string tables.  The tables
live in ``locales/<code>.json`` at the repository root so translators can
edit them without touching Python, and a small built-in copy of the core
messages is kept here so an installed package still speaks even when the
JSON files are not packaged alongside it.

Lookup order for a key, most specific first:

1. ``locales/<locale>.json`` on disk,
2. the built-in table for that locale,
3. ``locales/en.json`` on disk,
4. the built-in English table,
5. the caller's ``default``, or the key itself.

That chain means a partial translation degrades gracefully: untranslated
keys fall back to English instead of crashing or showing blanks.

Typical use::

    from b3_agent.i18n import get_translator

    t = get_translator()
    print(t("app.ready"))
    print(t("catalog.found", count=3, kind="skills"))

Integration note for the CLI/config owners: honour a ``B3_LOCALE``
environment variable (already read here) and, when convenient, a
``language`` config key / ``--lang`` flag that passes its value to
:func:`get_translator`.  No other module needs to change.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping, Optional

__all__ = [
    "DEFAULT_LOCALE",
    "SUPPORTED_LOCALES",
    "Translator",
    "available_locales",
    "detect_locale",
    "get_translator",
    "load_locale",
    "normalize_locale",
    "translate",
]

DEFAULT_LOCALE = "en"
SUPPORTED_LOCALES = ("en", "bn")

_ALIASES = {
    "english": "en",
    "bangla": "bn",
    "bengali": "bn",
    "bn-bd": "bn",
    "bn-in": "bn",
    "en-us": "en",
    "en-gb": "en",
}

_BUILTIN: dict[str, dict[str, str]] = {
    "en": {
        "app.ready": "B3 is ready. Type a request, or /help for commands.",
        "app.goodbye": "Goodbye.",
        "app.thinking": "Thinking...",
        "prompt.ask": "What would you like B3 to do?",
        "help.title": "Available commands",
        "help.commands": "Use /help, /new, /resume, /model, /skills, /plugins and /quit.",
        "error.generic": "Something went wrong: {error}",
        "error.no_api_key": "No API key found. Set one in your environment or config, then try again.",
        "error.unknown_command": "Unknown command: {command}. Type /help to see what B3 understands.",
        "session.new": "Started a new session.",
        "session.resumed": "Resumed session {session_id}.",
        "session.saved": "Session saved.",
        "approval.ask": "B3 wants to run: {action}. Allow it? [y/N]",
        "approval.approved": "Approved.",
        "approval.denied": "Denied. B3 will not run that.",
        "tool.running": "Running {tool}...",
        "tool.done": "{tool} finished.",
        "tool.failed": "{tool} failed: {error}",
        "config.saved": "Settings saved to {path}.",
        "language.current": "Interface language: {language}.",
        "language.changed": "Interface language set to {language}.",
        "catalog.empty": "No {kind} found in the catalog.",
        "catalog.found": "Found {count} {kind} in the catalog.",
        "update.available": "A newer B3 ({version}) is available.",
    },
    "bn": {
        "app.ready": "B3 প্রস্তুত। একটি অনুরোধ লিখুন, অথবা কমান্ডের জন্য /help লিখুন।",
        "app.goodbye": "বিদায়।",
        "app.thinking": "ভাবছি...",
        "prompt.ask": "আপনি B3 দিয়ে কী করাতে চান?",
        "help.title": "উপলব্ধ কমান্ডসমূহ",
        "help.commands": "/help, /new, /resume, /model, /skills, /plugins এবং /quit ব্যবহার করুন।",
        "error.generic": "কিছু একটা ভুল হয়েছে: {error}",
        "error.no_api_key": "কোনো API কী পাওয়া যায়নি। আপনার এনভায়রনমেন্ট বা কনফিগে একটি সেট করে আবার চেষ্টা করুন।",
        "error.unknown_command": "অজানা কমান্ড: {command}। B3 কী বোঝে তা দেখতে /help লিখুন।",
        "session.new": "নতুন সেশন শুরু হয়েছে।",
        "session.resumed": "সেশন {session_id} আবার শুরু হয়েছে।",
        "session.saved": "সেশন সংরক্ষিত হয়েছে।",
        "approval.ask": "B3 চালাতে চায়: {action}। অনুমতি দেবেন? [y/N]",
        "approval.approved": "অনুমোদিত।",
        "approval.denied": "প্রত্যাখ্যাত। B3 এটি চালাবে না।",
        "tool.running": "{tool} চলছে...",
        "tool.done": "{tool} শেষ হয়েছে।",
        "tool.failed": "{tool} ব্যর্থ হয়েছে: {error}",
        "config.saved": "সেটিংস {path}-এ সংরক্ষিত হয়েছে।",
        "language.current": "ইন্টারফেসের ভাষা: {language}।",
        "language.changed": "ইন্টারফেসের ভাষা {language}-এ সেট করা হয়েছে।",
        "catalog.empty": "ক্যাটালগে কোনো {kind} পাওয়া যায়নি।",
        "catalog.found": "ক্যাটালগে {count}টি {kind} পাওয়া গেছে।",
        "update.available": "B3-এর নতুন সংস্করণ ({version}) উপলব্ধ।",
    },
}


def normalize_locale(value: Optional[str]) -> str:
    """Return a supported locale code for *value*, else the default.

    Accepts forms such as ``bn_BD.UTF-8``, ``bn-BD``, ``Bangla`` and
    ``en_US``.  Anything unrecognised falls back to English rather than
    raising, because a typo in an environment variable should never stop
    B3 from starting.
    """
    if not value:
        return DEFAULT_LOCALE
    cleaned = str(value).strip().lower().replace("_", "-")
    cleaned = cleaned.split(".", 1)[0].split("@", 1)[0]
    if cleaned in _ALIASES:
        return _ALIASES[cleaned]
    base = cleaned.split("-", 1)[0]
    if base in SUPPORTED_LOCALES:
        return base
    return DEFAULT_LOCALE


def detect_locale(env: Optional[Mapping[str, str]] = None) -> str:
    """Pick a locale from *env* (defaults to ``os.environ``).

    ``B3_LOCALE`` and ``B3_LANG`` win over the POSIX ``LC_ALL``/``LANG``
    variables so a user can run B3 in Bangla inside an English shell.
    """
    source = os.environ if env is None else env
    for name in ("B3_LOCALE", "B3_LANG", "LC_ALL", "LANG"):
        value = source.get(name)
        if value:
            return normalize_locale(value)
    return DEFAULT_LOCALE


def _locale_dirs(directory: Optional[Path] = None) -> list[Path]:
    if directory is not None:
        return [Path(directory)]
    dirs: list[Path] = []
    override = os.environ.get("B3_LOCALES_DIR")
    if override:
        dirs.append(Path(override).expanduser())
    dirs.append(Path(__file__).resolve().parent.parent / "locales")
    dirs.append(Path.cwd() / "locales")
    return dirs


def _flatten(data: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    """Flatten nested JSON objects into dotted keys, keeping strings."""
    flat: dict[str, str] = {}
    for key, value in data.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, Mapping):
            flat.update(_flatten(value, prefix=f"{dotted}."))
        elif isinstance(value, str):
            flat[dotted] = value
    return flat


def _read_locale_file(code: str, directory: Optional[Path]) -> dict[str, str]:
    for folder in _locale_dirs(directory):
        path = folder / f"{code}.json"
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, Mapping):
            return _flatten(data)
    return {}


def load_locale(locale: Optional[str] = None, directory: Optional[Path] = None) -> dict[str, str]:
    """Return the merged message table for *locale* with English fallback."""
    code = normalize_locale(locale) if locale else detect_locale()
    messages: dict[str, str] = {}
    messages.update(_BUILTIN[DEFAULT_LOCALE])
    messages.update(_read_locale_file(DEFAULT_LOCALE, directory))
    if code != DEFAULT_LOCALE:
        messages.update(_BUILTIN.get(code, {}))
        messages.update(_read_locale_file(code, directory))
    return messages


def available_locales(directory: Optional[Path] = None) -> list[str]:
    """List locale codes B3 can serve, built-in plus any JSON on disk."""
    codes = set(SUPPORTED_LOCALES)
    for folder in _locale_dirs(directory):
        try:
            codes.update(p.stem for p in folder.glob("*.json"))
        except OSError:
            continue
    return sorted(codes)


class Translator:
    """Callable message lookup bound to one locale."""

    def __init__(self, locale: Optional[str] = None, directory: Optional[Path] = None) -> None:
        self.locale = normalize_locale(locale) if locale else detect_locale()
        self.messages = load_locale(self.locale, directory=directory)

    def t(self, key: str, default: Optional[str] = None, **fields: Any) -> str:
        template = self.messages.get(key, default if default is not None else key)
        if not fields:
            return template
        try:
            return template.format(**fields)
        except (KeyError, IndexError, ValueError):
            return template

    __call__ = t

    def get(self, key: str, default: Optional[str] = None, **fields: Any) -> str:
        return self.t(key, default=default, **fields)


def get_translator(locale: Optional[str] = None, directory: Optional[Path] = None) -> Translator:
    return Translator(locale=locale, directory=directory)


def translate(key: str, locale: Optional[str] = None, default: Optional[str] = None, **fields: Any) -> str:
    """One-shot translation without keeping a Translator around."""
    return get_translator(locale).t(key, default=default, **fields)

