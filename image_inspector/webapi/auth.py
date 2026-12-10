"""Mini App authentication (Plan §11, Q10).

* ``initData`` is validated with Telegram's documented algorithm:
  ``secret = HMAC_SHA256(key="WebAppData", msg=bot_token)``, then
  ``HMAC_SHA256(secret, data_check_string)`` must equal ``hash`` (constant-time compare).
  The API process receives only the derived ``secret`` (``WEBAPP_SECRET``), never the bot
  token, so it cannot act as the bot.
* ``auth_date`` must be at most one hour old (and not in the future beyond a small skew).
* The Telegram user ID is read from the validated ``user`` field only, turned into the
  pseudonymous ``user_key`` by the caller and then discarded: it is never stored or logged.
* Sessions are opaque random tokens, kept only as SHA-256 hashes in memory: 15-minute idle
  timeout, 12-hour absolute lifetime; expiry always needs a new, validated ``initData``.
"""

import hashlib
import hmac
import json
import secrets
from collections import OrderedDict
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import parse_qsl

from image_inspector.clock import Clock

INIT_DATA_MAX_AGE: Final[float] = 3_600.0  # Q10
FUTURE_SKEW: Final[float] = 60.0
SESSION_IDLE: Final[float] = 15 * 60.0  # Q10
SESSION_ABSOLUTE: Final[float] = 12 * 3_600.0  # Q10
MAX_INIT_DATA_BYTES: Final[int] = 4_096
MAX_SESSIONS: Final[int] = 10_000
MAX_SESSIONS_PER_USER: Final[int] = 5

AuthFailure = Literal["missing", "malformed", "bad_signature", "expired", "no_user"]


class AuthError(Exception):
    """``initData`` refused. ``reason`` is a fixed identifier, safe to log."""

    def __init__(self, reason: AuthFailure) -> None:
        super().__init__(reason)
        self.reason: AuthFailure = reason


def derive_webapp_secret(bot_token: str) -> bytes:
    """The secret the API process receives instead of the bot token (owner tool only)."""
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()


def validate_init_data(
    init_data: str, secret: bytes, *, now: float, max_age: float = INIT_DATA_MAX_AGE
) -> int:
    """Validate ``Telegram.WebApp.initData``; return the Telegram user ID."""
    if not init_data:
        raise AuthError("missing")
    if len(init_data.encode("utf-8")) > MAX_INIT_DATA_BYTES:
        raise AuthError("malformed")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise AuthError("malformed") from None
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)) or keys.count("hash") != 1:
        raise AuthError("malformed")
    fields = dict(pairs)
    received = fields.pop("hash")
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    expected = hmac.new(secret, check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received.lower()):
        raise AuthError("bad_signature")
    # Only after the signature holds are the contents trusted.
    try:
        auth_date = int(fields.get("auth_date", ""))
    except ValueError:
        raise AuthError("malformed") from None
    if now - auth_date > max_age or auth_date - now > FUTURE_SKEW:
        raise AuthError("expired")
    try:
        user = json.loads(fields.get("user", ""))
    except ValueError:
        raise AuthError("no_user") from None
    user_id = user.get("id") if isinstance(user, dict) else None
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise AuthError("no_user")
    return user_id


@dataclass
class _Session:
    user_key: str
    created: float
    last_seen: float


class SessionStore:
    """In-memory sessions keyed by the SHA-256 of the token (the token itself is never
    kept). Bounded; an API restart ends every session (the Mini App signs in again)."""

    def __init__(
        self,
        clock: Clock,
        *,
        idle: float = SESSION_IDLE,
        absolute: float = SESSION_ABSOLUTE,
        max_sessions: int = MAX_SESSIONS,
        per_user: int = MAX_SESSIONS_PER_USER,
    ) -> None:
        self._clock = clock
        self._idle = idle
        self._absolute = absolute
        self._max = max_sessions
        self._per_user = per_user
        self._sessions: OrderedDict[str, _Session] = OrderedDict()

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def __len__(self) -> int:
        return len(self._sessions)

    def _expired(self, session: _Session, now: float) -> bool:
        return now - session.last_seen > self._idle or now - session.created > self._absolute

    def create(self, user_key: str) -> tuple[str, float]:
        """A new session; returns (token, absolute expiry)."""
        now = self._clock.now()
        self.sweep()
        own = [d for d, s in self._sessions.items() if s.user_key == user_key]
        for digest in own[: max(0, len(own) - self._per_user + 1)]:
            del self._sessions[digest]
        while len(self._sessions) >= self._max:
            self._sessions.popitem(last=False)
        token = secrets.token_urlsafe(32)
        self._sessions[self._digest(token)] = _Session(user_key, now, now)
        return token, now + self._absolute

    def resolve(self, token: str) -> str | None:
        """The session's ``user_key``, refreshing the idle timer; None if unknown or
        expired (an expired session is removed)."""
        digest = self._digest(token)
        session = self._sessions.get(digest)
        if session is None:
            return None
        now = self._clock.now()
        if self._expired(session, now):
            del self._sessions[digest]
            return None
        session.last_seen = now
        self._sessions.move_to_end(digest)
        return session.user_key

    def end(self, token: str) -> None:
        self._sessions.pop(self._digest(token), None)

    def end_user(self, user_key: str) -> int:
        doomed = [d for d, s in self._sessions.items() if s.user_key == user_key]
        for digest in doomed:
            del self._sessions[digest]
        return len(doomed)

    def sweep(self) -> int:
        now = self._clock.now()
        doomed = [d for d, s in self._sessions.items() if self._expired(s, now)]
        for digest in doomed:
            del self._sessions[digest]
        return len(doomed)
