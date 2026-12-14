"""Optional messaging gateway for B3 (off by default).

Original B3 implementation. A small platform-neutral router sits between a
messaging adapter and B3 itself: adapters turn platform updates into
``GatewayMessage`` objects, the router checks the allowlist and gateway
commands, then a callback hands the text to the same agent (with its memory,
skills and approval rules) that the terminal uses.

The first adapter is Telegram long polling, standard library only. The bot
token is read from the environment only and is never logged or shown in
status output. A chat-ID allowlist is required: with no allowlist the
gateway refuses to run, and messages from chats outside it are ignored
silently. Nothing here starts unless a caller explicitly runs it.

Environment:
    B3_GATEWAY=1                  enable (aliases: B3_GATEWAY_ENABLED,
                                  B3_TELEGRAM_ENABLED)
    B3_TELEGRAM_TOKEN=...         bot token (alias: B3_TELEGRAM_BOT_TOKEN)
    B3_TELEGRAM_ALLOWLIST=123,456 allowed chat IDs (alias:
                                  B3_TELEGRAM_ALLOWED_CHAT_IDS)
    B3_TELEGRAM_ALLOWED_USER_IDS  optional extra sender allowlist
    B3_TELEGRAM_POLL_TIMEOUT=25   long-poll seconds (1-50)
"""

from __future__ import annotations

import inspect
import json
import os
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple

__all__ = [
    "AgentHandler",
    "GatewayConfig",
    "GatewayConfigError",
    "GatewayError",
    "GatewayMessage",
    "GatewayReply",
    "GatewayRouter",
    "GatewaySession",
    "MessagingAdapter",
    "TelegramGateway",
    "gateway_status",
    "run_telegram_gateway",
]

_TRUE = {"1", "on", "true", "yes"}
_TELEGRAM_LIMIT = 4096


class GatewayError(RuntimeError):
    """A messaging-platform call failed. Messages never contain the token."""


class GatewayConfigError(GatewayError):
    """The gateway is not configured well enough to run safely."""


def _split_ids(value: str) -> FrozenSet[str]:
    return frozenset(part.strip() for part in value.replace(";", ",").split(",") if part.strip())


@dataclass(frozen=True)
class GatewayConfig:
    """Gateway settings. ``token`` is hidden from ``repr`` on purpose."""

    enabled: bool = False
    token: str = field(default="", repr=False)
    allowed_chat_ids: FrozenSet[str] = frozenset()
    allowed_user_ids: FrozenSet[str] = frozenset()
    poll_timeout: int = 25
    api_base: str = "https://api.telegram.org"

    # Older B3 code used these names; keep them readable.
    @property
    def allowlist(self) -> FrozenSet[str]:
        return self.allowed_chat_ids

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "GatewayConfig":
        env = os.environ if env is None else env
        enabled = any(
            env.get(name, "").strip().lower() in _TRUE
            for name in ("B3_GATEWAY", "B3_GATEWAY_ENABLED", "B3_TELEGRAM_ENABLED")
        )
        token = ""
        for name in ("B3_TELEGRAM_TOKEN", "B3_TELEGRAM_BOT_TOKEN"):
            if env.get(name, "").strip():
                token = env[name].strip()
                break
        chats = _split_ids(env.get("B3_TELEGRAM_ALLOWLIST", "")) | _split_ids(
            env.get("B3_TELEGRAM_ALLOWED_CHAT_IDS", "")
        )
        users = _split_ids(env.get("B3_TELEGRAM_ALLOWED_USER_IDS", ""))
        try:
            timeout = int(env.get("B3_TELEGRAM_POLL_TIMEOUT", "25"))
        except ValueError:
            timeout = 25
        return cls(
            enabled=enabled,
            token=token,
            allowed_chat_ids=chats,
            allowed_user_ids=users,
            poll_timeout=max(1, min(50, timeout)),
        )

    def problems(self) -> List[str]:
        found = []
        if not self.enabled:
            found.append("gateway is disabled (set B3_GATEWAY=1 to enable it)")
        if not self.token:
            found.append("no bot token (set B3_TELEGRAM_TOKEN in the environment)")
        if not self.allowed_chat_ids:
            found.append(
                "no chat allowlist (set B3_TELEGRAM_ALLOWLIST to comma-separated chat IDs)"
            )
        return found

    def require_ready(self) -> None:
        problems = self.problems()
        if problems:
            raise GatewayConfigError("; ".join(problems))

    def is_authorized(self, chat_id: Any, user_id: Any = None) -> bool:
        if str(chat_id) not in self.allowed_chat_ids:
            return False
        if self.allowed_user_ids and str(user_id) not in self.allowed_user_ids:
            return False
        return True


@dataclass(frozen=True)
class GatewayMessage:
    """One inbound text message, whatever platform it came from."""

    platform: str
    chat_id: str
    text: str
    user_id: str = ""
    username: str = ""
    message_id: str = ""
    chat_type: str = "private"
    session_key_override: str = field(default="", repr=False)

    @property
    def session_key(self) -> str:
        if self.session_key_override:
            return self.session_key_override
        # In a group each sender gets their own B3 session; a private chat
        # is already one person, so the chat alone identifies it.
        if self.chat_type == "private" or not self.user_id:
            return "%s:%s" % (self.platform, self.chat_id)
        return "%s:%s:%s" % (self.platform, self.chat_id, self.user_id)

    @property
    def command(self) -> Tuple[str, str]:
        """Return ``(name, args)`` for ``/name@bot args``, else ``('', '')``."""
        text = self.text.strip()
        if not text.startswith("/"):
            return "", ""
        head, _, args = text[1:].partition(" ")
        return head.split("@", 1)[0].lower(), args.strip()


@dataclass(frozen=True)
class GatewayReply:
    text: str
    reply_to_message_id: str = ""


@dataclass
class GatewaySession:
    key: str
    generation: int = 0
    message_count: int = 0
    last_seen: float = 0.0

    @property
    def effective_key(self) -> str:
        return self.key if not self.generation else "%s#%d" % (self.key, self.generation)


class AgentHandler:
    """Adapt a B3 agent object to the router's callback interface.

    The agent keeps owning memory, skills and approvals; the gateway only
    passes text plus, when the agent accepts them, a source label and the
    per-chat session key so conversations stay separate.
    """

    def __init__(self, agent: Any) -> None:
        self.agent = agent

    def __call__(self, message: GatewayMessage) -> Any:
        handle = getattr(self.agent, "handle", None)
        if handle is None:
            if callable(self.agent):
                return self.agent(message.text)
            raise GatewayError("agent object has no handle() method")
        try:
            params = inspect.signature(handle).parameters
        except (TypeError, ValueError):
            params = {}
        kwargs: Dict[str, Any] = {}
        accepts_any = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        if accepts_any or "session_key" in params:
            kwargs["session_key"] = message.session_key
        if accepts_any or "source" in params:
            kwargs["source"] = message.platform
        return handle(message.text, **kwargs)

    def reset_session(self, session_key: str) -> None:
        reset = getattr(self.agent, "reset_session", None)
        if callable(reset):
            reset(session_key)


Handler = Callable[[GatewayMessage], Any]
Hook = Callable[..., None]


class GatewayRouter:
    """Allowlist, gateway commands, sessions and dispatch to B3.

    ``handler`` is a callable taking a ``GatewayMessage`` and returning a
    string, a ``GatewayReply`` or ``None``. ``on_message`` / ``on_reply`` /
    ``on_reset`` are optional hooks (for example memory or skills logging);
    a failing hook never breaks messaging. Slash commands other than the
    gateway's own (``/start``, ``/new``, ``/reset``, ``/gateway``) pass
    through to B3, so terminal commands keep working from chat.
    """

    def __init__(
        self,
        config: GatewayConfig,
        handler: Optional[Handler] = None,
        agent: Any = None,
        on_message: Optional[Hook] = None,
        on_reply: Optional[Hook] = None,
        on_reset: Optional[Hook] = None,
        commands: Optional[Dict[str, Handler]] = None,
        status_text: Optional[Callable[[], str]] = None,
    ) -> None:
        if handler is None and agent is not None:
            handler = AgentHandler(agent)
        if handler is None:
            raise GatewayConfigError("gateway needs a handler or an agent")
        self.config = config
        self.handler = handler
        self.on_message = on_message
        self.on_reply = on_reply
        self.on_reset = on_reset
        self.commands = {name.lower().lstrip("/"): fn for name, fn in (commands or {}).items()}
        self.status_text = status_text
        self.sessions: Dict[str, GatewaySession] = {}
        self._lock = threading.Lock()

    def _session_for(self, message: GatewayMessage) -> GatewaySession:
        with self._lock:
            session = self.sessions.get(message.session_key)
            if session is None:
                session = GatewaySession(key=message.session_key)
                self.sessions[message.session_key] = session
            session.message_count += 1
            session.last_seen = time.time()
            return session

    @staticmethod
    def _run_hook(hook: Optional[Hook], *args: Any) -> None:
        if hook is not None:
            try:
                hook(*args)
            except Exception:
                pass  # Hooks observe; they must not break the conversation.

    def _reset(self, session: GatewaySession) -> None:
        old_key = session.effective_key
        with self._lock:
            session.generation += 1
            session.message_count = 0
        reset = getattr(self.handler, "reset_session", None)
        if callable(reset):
            try:
                reset(old_key)
            except Exception:
                pass
        self._run_hook(self.on_reset, old_key)

    def dispatch(self, message: GatewayMessage) -> Optional[GatewayReply]:
        """Route one message. ``None`` means: send nothing back."""
        if not self.config.is_authorized(message.chat_id, message.user_id):
            return None  # Silent: do not confirm the bot to strangers.
        if not message.text.strip():
            return None
        session = self._session_for(message)
        routed = replace(message, session_key_override=session.effective_key)
        self._run_hook(self.on_message, routed, session)
        name, args = routed.command
        try:
            if name in ("start",):
                result: Any = (
                    "B3 is listening in this chat. Send a message, or use "
                    "/new for a fresh session and /gateway status for gateway info."
                )
            elif name in ("new", "reset"):
                self._reset(session)
                result = "Started a fresh B3 session for this chat."
            elif name == "gateway":
                result = self.status_text() if self.status_text else gateway_status_from(self.config)
            elif name in self.commands:
                result = self.commands[name](routed)
            else:
                result = self.handler(routed)
        except Exception:
            result = "Sorry, B3 hit an error handling that message. Please try again."
        if result is None:
            return None
        reply = result if isinstance(result, GatewayReply) else GatewayReply(text=str(result))
        if not reply.text.strip():
            return None
        self._run_hook(self.on_reply, routed, reply, session)
        return reply


class MessagingAdapter(ABC):
    """What a platform adapter must provide for the router."""

    name = "messaging"

    @abstractmethod
    def poll_once(self, router: GatewayRouter) -> int:
        """Fetch one batch, dispatch it, send replies; return batch size."""

    @abstractmethod
    def send(self, chat_id: str, text: str, reply_to_message_id: str = "") -> int:
        """Send text (chunking if needed); return messages sent."""


class _UrllibHttp:
    """Default JSON-over-HTTPS client. Errors never echo the request URL."""

    def post_json(self, url: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = str(json.loads(exc.read().decode("utf-8")).get("description", ""))
            except Exception:
                pass
            raise GatewayError("Telegram API error %s%s" % (exc.code, ": " + detail if detail else ""))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise GatewayError("could not reach the Telegram API")


class TelegramGateway(MessagingAdapter):
    """Telegram long-polling adapter.

    ``TelegramGateway(agent)`` keeps working for existing callers; new code
    can pass ``handler=`` (a callback) and/or ``config=``. ``http_client``
    is injectable so tests mock HTTP and never need a real token.
    """

    name = "telegram"

    def __init__(
        self,
        agent: Any = None,
        handler: Optional[Handler] = None,
        config: Optional[GatewayConfig] = None,
        http_client: Any = None,
        environ: Optional[Mapping[str, str]] = None,
        router: Optional[GatewayRouter] = None,
    ) -> None:
        self.config = config if config is not None else GatewayConfig.from_env(environ)
        self.http = http_client if http_client is not None else _UrllibHttp()
        self.offset = 0
        if router is not None:
            self.router = router
        else:
            self.router = GatewayRouter(
                self.config,
                handler=handler,
                agent=agent,
                status_text=lambda: gateway_status_from(self.config),
            )

    # -- Telegram API -----------------------------------------------------
    def _call(self, method: str, payload: Dict[str, Any], timeout: Optional[float] = None) -> Any:
        url = "%s/bot%s/%s" % (self.config.api_base.rstrip("/"), self.config.token, method)
        data = self.http.post_json(url, payload, timeout or self.config.poll_timeout + 10)
        if not isinstance(data, dict) or not data.get("ok"):
            detail = str(data.get("description", "")) if isinstance(data, dict) else ""
            raise GatewayError("Telegram API error%s" % ((": " + detail) if detail else ""))
        return data.get("result")

    def get_updates(self) -> List[Dict[str, Any]]:
        result = self._call(
            "getUpdates",
            {
                "offset": self.offset,
                "timeout": self.config.poll_timeout,
                "allowed_updates": ["message"],
            },
        )
        return result if isinstance(result, list) else []

    @staticmethod
    def parse_update(update: Any) -> Optional[GatewayMessage]:
        """Turn one Telegram update into a message, or ``None`` to skip it."""
        if not isinstance(update, dict):
            return None
        raw = update.get("message")
        if not isinstance(raw, dict):
            return None  # Edits, channel posts, callbacks: not handled yet.
        sender = raw.get("from") or {}
        chat = raw.get("chat") or {}
        text = raw.get("text")
        if sender.get("is_bot") or not isinstance(text, str) or not text.strip():
            return None
        if chat.get("id") is None:
            return None
        return GatewayMessage(
            platform="telegram",
            chat_id=str(chat["id"]),
            user_id=str(sender.get("id", "")),
            username=str(sender.get("username", "")),
            message_id=str(raw.get("message_id", "")),
            chat_type=str(chat.get("type", "private")),
            text=text.strip(),
        )

    @staticmethod
    def split_text(text: str, limit: int = _TELEGRAM_LIMIT) -> List[str]:
        chunks = []
        rest = text.strip()
        while len(rest) > limit:
            cut = rest.rfind("\n", 0, limit)
            if cut < limit // 2:
                cut = rest.rfind(" ", 0, limit)
            if cut < limit // 2:
                cut = limit
            chunks.append(rest[:cut].rstrip())
            rest = rest[cut:].lstrip("\n ")
        if rest:
            chunks.append(rest)
        return chunks

    def send(self, chat_id: str, text: str, reply_to_message_id: str = "") -> int:
        sent = 0
        for index, chunk in enumerate(self.split_text(text)):
            payload: Dict[str, Any] = {"chat_id": chat_id, "text": chunk}
            if reply_to_message_id and index == 0:
                payload["reply_to_message_id"] = int(reply_to_message_id) if str(reply_to_message_id).isdigit() else reply_to_message_id
            self._call("sendMessage", payload, timeout=30)
            sent += 1
        return sent

    # Compatibility alias.
    def send_message(self, chat_id: Any, text: str) -> int:
        return self.send(str(chat_id), text)

    # -- Polling ----------------------------------------------------------
    def poll_once(self, router: Optional[GatewayRouter] = None) -> int:
        router = router or self.router
        updates = self.get_updates()
        for update in updates:
            if isinstance(update, dict) and isinstance(update.get("update_id"), int):
                # Acknowledge first so one bad update cannot loop forever.
                self.offset = max(self.offset, update["update_id"] + 1)
            message = self.parse_update(update)
            if message is None:
                continue
            reply = router.dispatch(message)
            if reply is not None:
                self.send(message.chat_id, reply.text, reply.reply_to_message_id)
        return len(updates)

    def run_polling(
        self,
        stop_event: Optional[threading.Event] = None,
        max_polls: Optional[int] = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> int:
        """Poll until stopped. Refuses to start unless fully configured."""
        self.config.require_ready()
        delay = 1.0
        polls = 0
        while max_polls is None or polls < max_polls:
            if stop_event is not None and stop_event.is_set():
                break
            try:
                self.poll_once()
                delay = 1.0
            except GatewayError:
                if stop_event is not None and stop_event.wait(delay):
                    break
                if stop_event is None:
                    sleep(delay)
                delay = min(delay * 2, 30.0)
            except KeyboardInterrupt:
                break
            polls += 1
        return polls


def gateway_status_from(config: GatewayConfig) -> str:
    lines = [
        "Telegram gateway: %s" % ("enabled" if config.enabled else "disabled"),
        "Bot token: %s" % ("set (from environment)" if config.token else "not set"),
        "Allowed chats: %d" % len(config.allowed_chat_ids),
    ]
    if config.allowed_user_ids:
        lines.append("Allowed users: %d" % len(config.allowed_user_ids))
    problems = config.problems()
    lines.append("Ready: %s" % ("yes" if not problems else "no - " + "; ".join(problems)))
    return "\n".join(lines)


def gateway_status(env: Optional[Mapping[str, str]] = None) -> str:
    return gateway_status_from(GatewayConfig.from_env(env))


def run_telegram_gateway(
    agent: Any = None,
    handler: Optional[Handler] = None,
    environ: Optional[Mapping[str, str]] = None,
    http_client: Any = None,
) -> int:
    """Entry point for a future ``B3 gateway`` subcommand. Blocks polling."""
    gateway = TelegramGateway(agent=agent, handler=handler, environ=environ, http_client=http_client)
    gateway.run_polling()
    return 0


# --- Hermes-parity additions (original B3 code): DM pairing, home
# channel, silence tokens, platform registry, generic webhook inbound.
# Native adapters beyond Telegram are honestly marked adapted/skipped
# in PLATFORMS; the webhook bridge lets Discord/Slack/etc. relays and
# automation tools reach the same router without new dependencies.
import hashlib as _hl
import hmac as _hm
import secrets as _sec
SILENCE_TOKENS = ('[SILENT]', 'NO_REPLY', '[NO_REPLY]')
def is_silent(text):
    t = str(text or '').strip()
    return any(t == tok or t.startswith(tok + '\n') for tok in SILENCE_TOKENS)
def _state_dir():
    root = os.environ.get('B3_HOME') or os.path.join(os.path.expanduser('~'), '.b3')
    os.makedirs(root, exist_ok=True)
    return root
def _load_json(name, default):
    try:
        with open(os.path.join(_state_dir(), name), encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, type(default)) else default
    except Exception:
        return default
def _save_json(name, data):
    path = os.path.join(_state_dir(), name)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
class PairingStore:
    """DM pairing: unknown user gets an 8-char code (1h, rate-limited
    by reuse); owner approves out-of-band; approval is persistent."""
    FILE = 'gateway_pairing.json'
    def __init__(self, ttl=3600):
        self.ttl = ttl
    def _data(self):
        d = _load_json(self.FILE, {})
        d.setdefault('pending', {}); d.setdefault('approved', [])
        return d
    def request(self, platform, user_id, chat_id=''):
        d = self._data(); now = time.time()
        key = '%s:%s' % (platform, user_id)
        for code, rec in list(d['pending'].items()):
            if rec.get('key') == key and rec.get('expires', 0) > now:
                return code
            if rec.get('expires', 0) <= now:
                del d['pending'][code]
        code = ''.join(_sec.choice('ABCDEFGHJKMNPQRSTUVWXYZ23456789') for _ in range(8))
        d['pending'][code] = {'key': key, 'platform': platform,
            'user_id': str(user_id), 'chat_id': str(chat_id),
            'created': now, 'expires': now + self.ttl}
        _save_json(self.FILE, d)
        return code
    def approve(self, code):
        d = self._data(); rec = d['pending'].pop(str(code).strip().upper(), None)
        if not rec or rec.get('expires', 0) <= time.time():
            _save_json(self.FILE, d); return None
        if rec['key'] not in d['approved']:
            d['approved'].append(rec['key'])
        _save_json(self.FILE, d); return rec
    def revoke(self, platform, user_id):
        d = self._data(); key = '%s:%s' % (platform, user_id)
        d['approved'] = [k for k in d['approved'] if k != key]
        _save_json(self.FILE, d)
    def is_approved(self, platform, user_id):
        return '%s:%s' % (platform, user_id) in self._data()['approved']
    def pending(self):
        now = time.time()
        return [dict(v, code=k) for k, v in self._data()['pending'].items()
                if v.get('expires', 0) > now]
def pairing_message(code):
    return ('Pairing required. Ask the owner to approve code %s '
            '(valid 1 hour), then message again.' % code)
def set_home_channel(platform, chat_id, thread_id=''):
    d = _load_json('gateway_home.json', {})
    d[platform] = {'chat_id': str(chat_id), 'thread_id': str(thread_id)}
    _save_json('gateway_home.json', d); return d[platform]
def home_channel(platform='telegram'):
    return _load_json('gateway_home.json', {}).get(platform)
PLATFORMS = {
 'telegram': 'implemented (long polling)',
 'webhook': 'implemented (generic signed JSON bridge)',
 'discord': 'adapted via webhook bridge; no native gateway socket',
 'slack': 'adapted via webhook bridge; no native Socket Mode',
 'whatsapp': 'skipped: needs WhatsApp Business/Baileys session stack',
 'signal': 'skipped: needs signal-cli daemon',
 'matrix': 'adapted via webhook bridge; no native sync loop',
 'email': 'skipped in gateway; mail tools live outside this lane',
 'sms': 'skipped: needs a paid SMS provider account',
 'mattermost': 'adapted via webhook bridge',
 'feishu': 'skipped: region-specific app credentials',
 'wecom': 'skipped: region-specific app credentials',
 'dingtalk': 'skipped: region-specific app credentials',
 'qqbot': 'skipped: region-specific bot platform',
 'yuanbao': 'skipped: region-specific bot platform',
 'bluebubbles': 'skipped: needs a macOS relay host',
 'teams': 'adapted via webhook bridge; no native Bot Framework',
 'google_chat': 'adapted via webhook bridge',
 'irc': 'skipped: no IRC adapter yet',
 'line': 'skipped: needs LINE channel credentials',
 'ntfy': 'adapted via webhook bridge (outbound alerts)',
 'simplex': 'skipped: needs SimpleX daemon',
 'raft': 'skipped: no public adapter API used',
 'api_server': 'adapted: dashboard APIs are read-only; see dashboard.py',
}
def verify_webhook_signature(body, signature, secret):
    if not secret:
        return False
    mac = _hm.new(str(secret).encode(), body if isinstance(body, bytes)
                  else str(body).encode(), _hl.sha256).hexdigest()
    given = str(signature or '').removeprefix('sha256=')
    return _hm.compare_digest(mac, given)
def normalize_webhook(payload):
    """Accept {platform,chat_id,user_id,text,thread_id} or nested
    Slack/Discord-like shapes; return a plain dict or None."""
    if not isinstance(payload, dict):
        return None
    text = payload.get('text') or payload.get('content') or ''
    if not str(text).strip():
        return None
    return {'platform': str(payload.get('platform') or 'webhook'),
        'chat_id': str(payload.get('chat_id') or payload.get('channel_id') or ''),
        'user_id': str(payload.get('user_id') or payload.get('author_id') or ''),
        'thread_id': str(payload.get('thread_id') or ''),
        'text': str(text)}
__all__ += ['PairingStore', 'PLATFORMS', 'SILENCE_TOKENS', 'home_channel',
    'is_silent', 'normalize_webhook', 'pairing_message', 'set_home_channel',
    'verify_webhook_signature']
