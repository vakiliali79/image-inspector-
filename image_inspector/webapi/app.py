"""The Mini App HTTP API (Plan §11, §12.4, §14.1; P11).

All routes live under ``/api/v1`` and are listed once in :data:`ROUTES` (a test compares
the router with this allow-list: no route creates, posts, confirms, approves or settles a
financial operation, and no route reads another user's or an admin view of content).

Middlewares, outermost first:

1. security headers on every response (strict CSP, ``nosniff``, ``no-referrer``,
   ``no-store``, frame ancestors limited to Telegram's web origins);
2. a content-free request log (route name, method, status, duration; never a path, an ID,
   a query, a body or a token);
3. JSON errors with fixed codes (no stack traces, no internal messages);
4. per-IP rate limit; session authentication (``Authorization: Bearer``) and per-user
   rate limits (stricter for writes).

Every handler resolves the session to a ``user_key`` and loads objects by
``(id, user_key)``: a foreign or unknown ID is answered with **404**. Image routes stream
only the metadata-free derivatives (prepared copy, thumbnail), decrypted in memory, with
``Cache-Control: no-store``; the original upload is never served.
"""

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from aiohttp import web

from image_inspector.clock import Clock
from image_inspector.errors import StorageError
from image_inspector.export.manager import (
    SWEEP_SECONDS,
    ExportManager,
    ExportTooLargeRequestError,
)
from image_inspector.export.spec import (
    NothingToExportError,
    SpecError,
    TooManyItemsError,
    parse_spec,
)
from image_inspector.keyholder.client import KeyHolderRefusedError, KeyHolderUnavailableError
from image_inspector.log_fields import BoolField, EnumField, IntField
from image_inspector.logging_setup import declare_event, log_event
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.storage.db import AsyncDatabase, UserSettings
from image_inspector.storage.editing import (
    ConflictError,
    InvalidValueError,
    NotFoundError,
    ReviewService,
)
from image_inspector.storage.secure import SecureStorage
from image_inspector.webapi import queries
from image_inspector.webapi.auth import AuthError, SessionStore, validate_init_data
from image_inspector.webapi.help_fa import HELP
from image_inspector.webapi.ratelimit import RateLimiter
from image_inspector.webapi.static import PREFIX as APP_PREFIX
from image_inspector.webapi.static import TELEGRAM_FRAME_ANCESTORS, StaticFile
from image_inspector.webapi.static import load as load_static
from image_inspector.webapi.static import respond as static_response

logger = logging.getLogger(__name__)

API: Final[str] = "/api/v1"
MAX_BODY_BYTES: Final[int] = 64 * 1024
MAX_BATCH: Final[int] = 100
CSP: Final[str] = (
    "default-src 'none'; frame-ancestors " + TELEGRAM_FRAME_ANCESTORS + "; base-uri 'none';"
    " form-action 'none'"
)
SECURITY_HEADERS: Final[dict[str, str]] = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}
DELETE_ALL_CONFIRMATION: Final[str] = "DELETE_ALL"
RETRYABLE_STATES: Final[frozenset[str]] = frozenset({"failed", "interrupted", "cancelled"})
CANCELLABLE_STATES: Final[frozenset[str]] = frozenset({"queued", "running"})

# (method, path, handler name). The complete route allow-list (Plan §12.4).
ROUTES: Final[tuple[tuple[str, str, str], ...]] = (
    ("GET", "/health", "health"),
    ("POST", "/session", "session_start"),
    ("DELETE", "/session", "session_end"),
    ("GET", "/help", "help"),
    ("GET", "/dashboard", "dashboard"),
    ("GET", "/images", "images"),
    ("GET", "/images/{id}", "image"),
    ("GET", "/images/{id}/thumb", "image_thumb"),
    ("GET", "/images/{id}/image", "image_prepared"),
    ("GET", "/images/{id}/audit", "image_audit"),
    ("POST", "/images/{id}/delete", "image_delete"),
    ("POST", "/images/{id}/purge", "image_purge"),
    ("POST", "/images/restore", "images_restore"),
    ("GET", "/trash", "trash"),
    ("POST", "/trash/empty", "trash_empty"),
    ("GET", "/records", "records"),
    ("GET", "/records/{id}", "record"),
    ("POST", "/records/{id}/classifications", "record_classification"),
    ("POST", "/records/{id}/restore-ai", "record_restore_ai"),
    ("GET", "/review-queue", "review_queue"),
    ("POST", "/{subject}/{id}/marks", "marks"),
    ("PATCH", "/fields/{id}", "field_edit"),
    ("GET", "/fields/{id}/versions", "field_versions"),
    ("POST", "/fields/{id}/restore", "field_restore"),
    ("POST", "/fields/{id}/undo", "field_undo"),
    ("GET", "/jobs", "jobs"),
    ("POST", "/jobs/{id}/cancel", "job_cancel"),
    ("POST", "/jobs/{id}/retry", "job_retry"),
    ("GET", "/usage", "usage"),
    ("GET", "/limits", "limits"),
    ("GET", "/me/storage", "me_storage"),
    ("GET", "/me/settings", "settings_get"),
    ("POST", "/me/settings", "settings_set"),
    ("POST", "/me/delete-all", "delete_all"),
    ("GET", "/exports", "exports"),
    ("POST", "/exports", "export_create"),
    ("GET", "/exports/{id}", "export"),
    ("POST", "/exports/{id}/link", "export_link"),
    ("POST", "/exports/{id}/cancel", "export_cancel"),
    ("GET", "/exports/download/{token}", "export_download"),
)
# export_download is authenticated by its single-use token alone (Plan §22.2): a download
# started by Telegram's client cannot carry the session header.
PUBLIC_ROUTES: Final[frozenset[str]] = frozenset({"health", "session_start", "export_download"})
# Authenticated routes that need no storage keys (served while storage is unavailable).
STORAGE_FREE_ROUTES: Final[frozenset[str]] = frozenset({"session_end", "help", "limits"})
# The Mini App shell (P13): outside /api/v1, public (static files only, no data).
STATIC_ROUTES: Final[tuple[tuple[str, str, str], ...]] = (
    ("GET", APP_PREFIX, "webapp_root"),
    ("GET", APP_PREFIX + "/", "webapp_index"),
    ("GET", APP_PREFIX + "/{path:.+}", "webapp_file"),
)
STATIC_ROUTE_NAMES: Final[frozenset[str]] = frozenset(n for _, _, n in STATIC_ROUTES)
ROUTE_NAMES: Final[frozenset[str]] = frozenset(name for _, _, name in ROUTES)
SUBJECTS: Final[dict[str, str]] = {"images": "image", "records": "record", "fields": "field"}

declare_event(
    "api_request",
    route=EnumField(ROUTE_NAMES | STATIC_ROUTE_NAMES | {"unknown"}),
    method=EnumField({"GET", "POST", "PATCH", "DELETE", "PUT", "HEAD", "OPTIONS", "OTHER"}),
    status=IntField(100, 599),
    duration_ms=IntField(0, 3_600_000),
)
declare_event(
    "api_auth_failed",
    reason=EnumField({"missing", "malformed", "bad_signature", "expired", "no_user",
                      "not_allowed", "no_session", "deleting"}),
)  # fmt: skip
declare_event("api_rate_limited", scope=EnumField({"ip", "user", "write", "session"}))
declare_event("api_error", error_type=EnumField({"storage", "keys", "busy", "internal"}))
declare_event("api_started", loopback=BoolField())


@dataclass
class ApiContext:
    db: AsyncDatabase
    storage: SecureStorage
    sessions: SessionStore
    pseudonymizer: Pseudonymizer
    webapp_key: bytes
    is_allowed: Callable[[int], bool]
    clock: Clock
    quota_bytes: int
    limits: dict[str, Any]
    ip_limiter: RateLimiter
    user_limiter: RateLimiter
    write_limiter: RateLimiter
    session_limiter: RateLimiter
    exports: ExportManager
    trust_forwarded_for: bool = False
    epoch: int | None = field(default=None)

    @property
    def service(self) -> ReviewService:
        return ReviewService(self.storage.vault)


CTX: Final[web.AppKey[ApiContext]] = web.AppKey("ctx", ApiContext)
STATIC: Final[web.AppKey[dict[str, StaticFile]]] = web.AppKey("static", dict[str, StaticFile])
USER_KEY: Final[web.RequestKey[str]] = web.RequestKey("user_key", str)
TOKEN: Final[web.RequestKey[str]] = web.RequestKey("token", str)


class ApiError(web.HTTPException):
    """A JSON error with a fixed code."""

    def __init__(self, status: int, code: str, *, retry_after: float | None = None) -> None:
        self.status_code = status
        headers = {"Retry-After": str(int(retry_after))} if retry_after is not None else None
        super().__init__(
            text=json.dumps({"error": code}), content_type="application/json", headers=headers
        )


def _json(data: object, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda d: json.dumps(d, ensure_ascii=False))


def _route_name(request: web.Request) -> str:
    name = request.match_info.route.name
    return name if name in ROUTE_NAMES or name in STATIC_ROUTE_NAMES else "unknown"


def _client_ip(request: web.Request, ctx: ApiContext) -> str:
    if ctx.trust_forwarded_for:
        forwarded = request.headers.get("X-Forwarded-For", "")
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return request.remote or "unknown"


# ------------------------------------------------------------------ middlewares

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


@web.middleware
async def headers_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        response = exc
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if isinstance(response, web.HTTPException):
        raise response
    return response


@web.middleware
async def log_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    started = time.monotonic()
    status = 500
    try:
        response = await handler(request)
        status = response.status
        return response
    except web.HTTPException as exc:
        status = exc.status
        raise
    finally:
        method = request.method if request.method in (
            "GET", "POST", "PATCH", "DELETE", "PUT", "HEAD", "OPTIONS") else "OTHER"  # fmt: skip
        log_event(
            logger, logging.INFO, "api_request", route=_route_name(request), method=method,
            status=status, duration_ms=int((time.monotonic() - started) * 1000),
        )  # fmt: skip


@web.middleware
async def error_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    try:
        return await handler(request)
    except ApiError:
        raise
    except web.HTTPException as exc:
        codes = {404: "not_found", 405: "method_not_allowed", 413: "too_large"}
        raise ApiError(exc.status, codes.get(exc.status, "http_error")) from None
    except NotFoundError:
        raise ApiError(404, "not_found") from None
    except SpecError as exc:
        raise ApiError(422, exc.code) from None
    except TooManyItemsError:
        raise ApiError(422, "too_many_items") from None
    except NothingToExportError:
        raise ApiError(422, "nothing_to_export") from None
    except ExportTooLargeRequestError:
        raise ApiError(413, "export_too_large") from None
    except ConflictError:
        raise ApiError(409, "conflict") from None
    except InvalidValueError:
        raise ApiError(422, "invalid_value") from None
    except queries.BadQueryError:
        raise ApiError(400, "bad_query") from None
    except sqlite3.OperationalError:
        log_event(logger, logging.WARNING, "api_error", error_type="busy")
        raise ApiError(503, "busy", retry_after=2) from None
    except (KeyHolderUnavailableError, KeyHolderRefusedError):
        log_event(logger, logging.WARNING, "api_error", error_type="keys")
        raise ApiError(503, "storage_unavailable", retry_after=30) from None
    except StorageError:
        log_event(logger, logging.WARNING, "api_error", error_type="storage")
        raise ApiError(503, "storage_unavailable", retry_after=30) from None
    except Exception:
        log_event(logger, logging.ERROR, "api_error", error_type="internal")
        raise ApiError(500, "internal") from None


@web.middleware
async def auth_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    ctx = request.app[CTX]
    wait = ctx.ip_limiter.hit(_client_ip(request, ctx))
    if wait is not None:
        log_event(logger, logging.WARNING, "api_rate_limited", scope="ip")
        raise ApiError(429, "rate_limited", retry_after=wait)
    name = _route_name(request)
    if name in PUBLIC_ROUTES or name in STATIC_ROUTE_NAMES or name == "unknown":
        return await handler(request)
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header[:7].lower() == "bearer " else ""
    user_key = ctx.sessions.resolve(token) if token else None
    if user_key is None:
        log_event(logger, logging.INFO, "api_auth_failed", reason="no_session")
        raise ApiError(401, "unauthenticated")
    for limiter, scope in ((ctx.user_limiter, "user"),) + (
        ((ctx.write_limiter, "write"),) if request.method != "GET" else ()
    ):  # fmt: skip
        wait = limiter.hit(user_key)
        if wait is not None:
            log_event(logger, logging.WARNING, "api_rate_limited", scope=scope)
            raise ApiError(429, "rate_limited", retry_after=wait)
    if not ctx.storage.started and name not in STORAGE_FREE_ROUTES:
        # Storage disabled (no KMS yet) or the key holder unreachable: the Mini App still
        # opens and shows its "storage unavailable" state; no data route runs without keys.
        raise ApiError(503, "storage_unavailable", retry_after=30)
    request[USER_KEY] = user_key
    request[TOKEN] = token
    return await handler(request)


# ------------------------------------------------------------------ helpers


def _uk(request: web.Request) -> str:
    return request[USER_KEY]


def _id(request: web.Request, name: str = "id") -> str:
    value = request.match_info.get(name, "")
    if len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
        raise ApiError(404, "not_found")  # malformed IDs are indistinguishable from unknown
    return value


async def _body(request: web.Request) -> dict[str, Any]:
    if request.content_type != "application/json":
        raise ApiError(415, "json_required")
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "bad_json") from None
    if not isinstance(data, dict):
        raise ApiError(400, "bad_json")
    return data


def _int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ApiError(422, "invalid_value")
    return value


def _str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ApiError(422, "invalid_value")
    return value


async def _run(request: web.Request, func: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    return await request.app[CTX].db.run(func, *args, **kw)


def _image_type(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


# ------------------------------------------------------------------ session and static


async def health(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    ok = ctx.storage.started and await ctx.db.run(ctx.storage.keys.available)
    return _json({"status": "ok" if ok else "unavailable"}, 200 if ok else 503)


async def session_start(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    wait = ctx.session_limiter.hit(_client_ip(request, ctx))
    if wait is not None:
        log_event(logger, logging.WARNING, "api_rate_limited", scope="session")
        raise ApiError(429, "rate_limited", retry_after=wait)
    data = await _body(request)
    init_data = data.get("init_data")
    try:
        user_id = validate_init_data(
            init_data if isinstance(init_data, str) else "", ctx.webapp_key, now=ctx.clock.now()
        )
    except AuthError as exc:
        log_event(logger, logging.INFO, "api_auth_failed", reason=exc.reason)
        raise ApiError(401, "unauthenticated") from None
    if not ctx.is_allowed(user_id):
        log_event(logger, logging.INFO, "api_auth_failed", reason="not_allowed")
        raise ApiError(403, "not_allowed")
    user_key = ctx.pseudonymizer.user_key(user_id)
    del user_id  # never stored or logged
    deleting = await ctx.db.run(
        lambda: ctx.storage.conn.execute(
            "SELECT 1 FROM users WHERE user_key = ? AND deletion_state = 'deleting'", (user_key,)
        ).fetchone()
    )
    if deleting:
        log_event(logger, logging.INFO, "api_auth_failed", reason="deleting")
        raise ApiError(409, "deletion_in_progress")
    token, expires = ctx.sessions.create(user_key)
    return _json({
        "token": token,
        "expires_at": datetime.fromtimestamp(expires, UTC).isoformat(timespec="seconds"),
        "idle_timeout_seconds": 900,
    })  # fmt: skip


async def session_end(request: web.Request) -> web.Response:
    request.app[CTX].sessions.end(request[TOKEN])
    return _json({"ok": True})


async def help_page(request: web.Request) -> web.Response:
    return _json(HELP)


# ------------------------------------------------------------------ dashboard and lists


async def dashboard(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    frm, to = queries.preset_range(request.query.get("range"), now=ctx.clock.now())
    return _json(await _run(request, queries.dashboard, ctx.storage.vault, _uk(request), frm, to))


def _list_args(request: web.Request) -> dict[str, Any]:
    q = request.query
    has_dates = "from" in q or "to" in q
    frm, to = (
        queries.day_range(q.get("from"), q.get("to"), now=request.app[CTX].clock.now())
        if has_dates else (None, None)
    )  # fmt: skip
    return {
        "frm": frm, "to": to, "query": q.get("query") or None,
        "cursor": queries.decode_cursor(q.get("cursor")),
        "limit": queries.page_size(q.get("limit")),
    }  # fmt: skip


async def images(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    q = request.query
    result = await _run(
        request, queries.list_images, ctx.storage.vault, _uk(request),
        category=q.get("category") or None, status=q.get("status") or None, **_list_args(request),
    )  # fmt: skip
    return _json(result)


async def image(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return _json(await _run(request, queries.image_detail, ctx.storage.vault, _uk(request),
                            _id(request)))  # fmt: skip


async def _image_bytes(request: web.Request, kind: str) -> web.Response:
    ctx = request.app[CTX]
    image_id, user_key = _id(request), _uk(request)

    def work() -> bytes:
        queries.image_bytes_allowed(ctx.storage.conn, user_key, image_id)
        return ctx.storage.vault.read_blob(user_key, image_id, kind)  # type: ignore[arg-type]

    try:
        data: bytes = await ctx.db.run(work)
    except StorageError as exc:
        if isinstance(exc, NotFoundError) or str(exc) == "image not found":
            raise ApiError(404, "not_found") from None
        raise
    headers = {"Cache-Control": "no-store", "Content-Disposition": "inline"}
    return web.Response(body=data, content_type=_image_type(data), headers=headers)


async def image_thumb(request: web.Request) -> web.Response:
    return await _image_bytes(request, "thumb")


async def image_prepared(request: web.Request) -> web.Response:
    return await _image_bytes(request, "prepared")


async def image_audit(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    entries = await _run(request, queries.audit, ctx.service, _uk(request), _id(request))
    return _json({"items": entries})


async def records(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    q = request.query
    result = await _run(
        request, queries.list_records, ctx.storage.vault, _uk(request),
        kind=q.get("kind") or None, category=q.get("category") or None,
        role=q.get("role") or None, **_list_args(request),
    )  # fmt: skip
    return _json(result)


async def record(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return _json(await _run(request, queries.record_detail, ctx.storage.vault, _uk(request),
                            _id(request)))  # fmt: skip


async def review_queue(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    user_key = _uk(request)

    def work() -> list[dict[str, Any]]:
        ids = ctx.service.review_queue(user_key)[:200]
        conn = ctx.storage.conn
        out = []
        for image_id in ids:
            row = conn.execute(
                "SELECT id, received_at, source, format, width, height, stored_bytes FROM images"
                " WHERE id = ? AND user_key = ?",
                (image_id, user_key),
            ).fetchone()
            out.append(queries.image_summary(conn, user_key, row))
        return out

    return _json({"items": await ctx.db.run(work)})


# ------------------------------------------------------------------ review and editing


async def record_classification(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    data = await _body(request)
    c = await _run(request, ctx.service.set_classification, _uk(request), _id(request),
                   _str(data, "dimension"), _str(data, "value"))  # fmt: skip
    return _json({"dimension": c.dimension, "value": c.value, "source": c.source,
                  "ai_value": c.ai_value})  # fmt: skip


async def record_restore_ai(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    data = await _body(request)
    c = await _run(request, ctx.service.restore_ai_classification, _uk(request), _id(request),
                   _str(data, "dimension"))  # fmt: skip
    return _json({"dimension": c.dimension, "value": c.value, "source": c.source,
                  "ai_value": c.ai_value})  # fmt: skip


async def marks(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    subject = SUBJECTS.get(request.match_info.get("subject", ""))
    if subject is None:
        raise ApiError(404, "not_found")
    data = await _body(request)
    mark = _str(data, "mark")
    state = await _run(request, ctx.service.mark, _uk(request), subject, _id(request), mark)
    return _json({"state": state})


async def field_edit(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    data = await _body(request)
    value = data.get("value")
    if value is not None and not isinstance(value, str):
        raise ApiError(422, "invalid_value")
    await _run(request, ctx.service.edit_field, _uk(request), _id(request), value,
               expected_version=_int(data, "expected_version"))  # fmt: skip
    return _json(await _run(request, queries.field_versions, ctx.service, _uk(request),
                            _id(request)))  # fmt: skip


async def field_versions(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return _json(await _run(request, queries.field_versions, ctx.service, _uk(request),
                            _id(request)))  # fmt: skip


async def field_restore(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    data = await _body(request)
    await _run(request, ctx.service.restore_field, _uk(request), _id(request),
               _int(data, "version"), expected_version=_int(data, "expected_version"))  # fmt: skip
    return _json(await _run(request, queries.field_versions, ctx.service, _uk(request),
                            _id(request)))  # fmt: skip


async def field_undo(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    data = await _body(request)
    await _run(request, ctx.service.undo_field, _uk(request), _id(request),
               expected_version=_int(data, "expected_version"))  # fmt: skip
    return _json(await _run(request, queries.field_versions, ctx.service, _uk(request),
                            _id(request)))  # fmt: skip


# ------------------------------------------------------------------ deletion lifecycle


async def image_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    if not await _run(request, ctx.storage.vault.soft_delete, _uk(request), [_id(request)]):
        raise ApiError(404, "not_found")
    await ctx.exports.reconcile(_uk(request))
    return _json({"state": "deleted"})


async def image_purge(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    if not await _run(request, ctx.storage.vault.request_purge, _uk(request), [_id(request)]):
        raise ApiError(404, "not_found")
    await ctx.exports.reconcile(_uk(request))
    return _json({"state": "purge_pending"}, 202)


def _ids(data: dict[str, Any]) -> list[str]:
    ids = data.get("ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_BATCH:
        raise ApiError(422, "invalid_value")
    out = []
    for value in ids:
        if not isinstance(value, str) or len(value) != 32:
            raise ApiError(422, "invalid_value")
        out.append(value)
    return out


async def images_restore(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    data = await _body(request)
    user_key, ids = _uk(request), _ids(data)

    def work() -> int:
        now = ctx.clock.now()
        live = [
            i for i in ids
            if ctx.storage.conn.execute(
                "SELECT 1 FROM images WHERE id = ? AND user_key = ? AND purge_after > ?",
                (i, user_key, now)).fetchone()
        ]  # fmt: skip
        return ctx.storage.vault.restore(user_key, live) if live else 0

    return _json({"restored": await ctx.db.run(work)})


async def trash(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    args = _list_args(request)
    result = await _run(
        request, queries.list_images, ctx.storage.vault, _uk(request),
        category=None, status=None, deleted=True, **args,
    )  # fmt: skip
    return _json(result)


async def trash_empty(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    user_key = _uk(request)

    def work() -> int:
        ids = [i.id for i in ctx.storage.vault.list_images(user_key, deleted=True)]
        return ctx.storage.vault.request_purge(user_key, ids) if ids else 0

    count = await ctx.db.run(work)
    await ctx.exports.reconcile(user_key)
    return _json({"purge_pending": count}, 202)


async def delete_all(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    data = await _body(request)
    if data.get("confirm") != DELETE_ALL_CONFIRMATION:
        raise ApiError(422, "confirmation_required")
    user_key = _uk(request)
    await ctx.exports.drop_user(user_key)
    pending = await _run(request, ctx.storage.vault.request_delete_all, user_key)
    ctx.sessions.end_user(user_key)
    return _json({"state": "deletion_pending" if pending else "deleted"}, 202)


# ------------------------------------------------------------------ jobs, usage, me


async def jobs(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    items = await _run(request, queries.list_jobs, ctx.storage.conn, _uk(request),
                       request.query.get("state") or None)  # fmt: skip
    return _json({"items": items})


async def _job(request: web.Request) -> tuple[str, str, str, str]:
    ctx = request.app[CTX]
    user_key, job_id = _uk(request), _id(request)
    row = await ctx.db.run(
        lambda: ctx.storage.conn.execute(
            "SELECT j.stage, j.status, j.image_id FROM processing_jobs j JOIN images i"
            " ON i.id = j.image_id AND i.user_key = j.user_key WHERE j.id = ? AND j.user_key = ?"
            " AND i.deleted_at IS NULL",
            (job_id, user_key),
        ).fetchone()
    )
    if row is None:
        raise ApiError(404, "not_found")
    return job_id, queries.job_state(str(row[0]), str(row[1])), str(row[2]), user_key


async def job_cancel(request: web.Request) -> web.Response:
    """Records the request; the bot, which runs the job, honours it (D15: a stage that
    already started finishes; no later stage starts)."""
    ctx = request.app[CTX]
    job_id, state, _, user_key = await _job(request)
    if state not in CANCELLABLE_STATES:
        raise ApiError(409, "not_cancellable")
    await _run(request, ctx.storage.vault.request_cancel, user_key, job_id)
    return _json({"state": "cancel_requested"}, 202)


async def job_retry(request: web.Request) -> web.Response:
    """A new, charged job for the same image (D14), run by the bot within the limits."""
    ctx = request.app[CTX]
    _, state, image_id, user_key = await _job(request)
    if state not in RETRYABLE_STATES:
        raise ApiError(409, "not_retryable")

    def work() -> str:
        waiting = ctx.storage.conn.execute(
            "SELECT 1 FROM processing_jobs WHERE image_id = ? AND user_key = ?"
            " AND stage = 'queued'",
            (image_id, user_key),
        ).fetchone()
        if waiting:
            raise ConflictError("already queued")
        return ctx.storage.vault.create_job(user_key, image_id, requested_by="api")

    return _json({"job_id": await ctx.db.run(work), "state": "queued"}, 202)


def _month_bounds(today: datetime) -> tuple[str, str]:
    first = today.replace(day=1)
    return first.strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")


async def usage(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    q = request.query
    now = ctx.clock.now()
    if "from" in q or "to" in q:
        frm, to = queries.day_range(q.get("from"), q.get("to"), now=now)
    else:
        frm, to = queries.preset_range(q.get("range"), now=now)
    return _json(await _run(request, queries.usage, ctx.storage.conn, _uk(request), frm, to))


async def limits(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    user_key = _uk(request)
    today = datetime.fromtimestamp(ctx.clock.now(), UTC)
    day = today.strftime("%Y-%m-%d")
    first, last = _month_bounds(today)
    db = ctx.db.sync
    daily = await ctx.db.run(db.usage_window, user_key, day, day)
    monthly = await ctx.db.run(db.usage_window, user_key, first, last)
    return _json({
        **ctx.limits,
        "today": {"images": daily[0]},
        "this_month": {"images": monthly[0], "cost_usd_including_reserved": monthly[1] / 1e6},
        "cost_is_estimate": True,
    })  # fmt: skip


async def me_storage(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    user_key = _uk(request)
    used = await _run(request, ctx.storage.vault.quota_used, user_key)
    active, deleted = await _run(request, ctx.storage.vault.count_images, user_key)
    return _json({"used_bytes": used, "quota_bytes": ctx.quota_bytes,
                  "images": active, "recently_deleted": deleted})  # fmt: skip


def _settings_json(s: UserSettings) -> dict[str, Any]:
    return {"detail": s.detail, "attach_txt": s.attach_txt, "low_conf_list": s.low_conf_list}


async def settings_get(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return _json(_settings_json(await ctx.db.get_settings(_uk(request))))


async def settings_set(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    data = await _body(request)
    if set(data) - {"detail", "attach_txt", "low_conf_list"}:
        raise ApiError(422, "invalid_value")
    current = await ctx.db.get_settings(_uk(request))
    detail = data.get("detail", current.detail)
    attach = data.get("attach_txt", current.attach_txt)
    low = data.get("low_conf_list", current.low_conf_list)
    if detail not in ("short", "full") or not isinstance(attach, bool) or not isinstance(low, bool):
        raise ApiError(422, "invalid_value")
    new = UserSettings(detail=detail, attach_txt=attach, low_conf_list=low)
    await ctx.db.set_settings(_uk(request), new)
    return _json(_settings_json(new))


# ------------------------------------------------------------------ export (P12)

_TOKEN_CHARS: Final[frozenset[str]] = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)


async def exports(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return _json({"items": await ctx.exports.history(_uk(request))})


async def export_create(request: web.Request) -> web.Response:
    """Builds the export in the background; the request never names a user."""
    ctx = request.app[CTX]
    spec = parse_spec(await _body(request), now=ctx.clock.now())
    export_id = await ctx.exports.create(_uk(request), spec)
    return _json({"id": export_id, "status": "queued"}, 202)


async def export(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return _json(await ctx.exports.detail(_uk(request), _id(request)))


async def export_link(request: web.Request) -> web.Response:
    """The single-use download link (valid 10 minutes); shown once."""
    ctx = request.app[CTX]
    token, expires = await ctx.exports.issue_link(_uk(request), _id(request))
    return _json({"url": f"{API}/exports/download/{token}",
                  "expires_at": queries._iso(expires)})  # fmt: skip


async def export_cancel(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    await ctx.exports.cancel(_uk(request), _id(request))
    return _json({"status": "cancelled"})


async def export_download(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    token = request.match_info.get("token", "")
    if len(token) != 43 or not set(token) <= _TOKEN_CHARS:
        raise ApiError(404, "not_found")
    data = await ctx.exports.download(token)
    stamp = datetime.fromtimestamp(ctx.clock.now(), UTC).strftime("%Y%m%d-%H%M")
    headers = {
        "Cache-Control": "no-store",
        "Content-Disposition": f'attachment; filename="image-inspector-export-{stamp}.zip"',
    }
    return web.Response(body=data, content_type="application/zip", headers=headers)


# ------------------------------------------------------------------ application

_HANDLERS: Final[dict[str, Handler]] = {
    "health": health, "session_start": session_start, "session_end": session_end,
    "help": help_page, "dashboard": dashboard, "images": images, "image": image,
    "image_thumb": image_thumb, "image_prepared": image_prepared, "image_audit": image_audit,
    "image_delete": image_delete, "image_purge": image_purge,
    "images_restore": images_restore, "trash": trash, "trash_empty": trash_empty,
    "records": records, "record": record, "record_classification": record_classification,
    "record_restore_ai": record_restore_ai, "review_queue": review_queue, "marks": marks,
    "field_edit": field_edit, "field_versions": field_versions,
    "field_restore": field_restore, "field_undo": field_undo, "jobs": jobs,
    "job_cancel": job_cancel, "job_retry": job_retry, "usage": usage, "limits": limits,
    "me_storage": me_storage, "settings_get": settings_get, "settings_set": settings_set,
    "delete_all": delete_all, "exports": exports, "export_create": export_create,
    "export": export, "export_link": export_link, "export_cancel": export_cancel,
    "export_download": export_download,
}  # fmt: skip


async def _refresh_keys(app: web.Application) -> None:
    """Drop cached image keys when the bot rolled the epoch (Plan §7.3)."""
    ctx = app[CTX]
    while True:
        await asyncio.sleep(60)
        try:
            current = await ctx.db.run(ctx.storage.keys.current_epoch)
            if ctx.epoch is not None and current != ctx.epoch:
                await ctx.db.run(ctx.storage.keys.clear_cache)
            ctx.epoch = current
            ctx.sessions.sweep()
        except Exception:  # keep serving; the next request reports the state
            log_event(logger, logging.WARNING, "api_error", error_type="keys")


async def _sweep_exports(app: web.Application) -> None:
    ctx = app[CTX]
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            await ctx.exports.sweep()
        except Exception:  # keep serving; the next sweep tries again
            log_event(logger, logging.WARNING, "api_error", error_type="storage")


async def _background(app: web.Application) -> Any:
    await app[CTX].exports.start()
    tasks = [asyncio.create_task(_refresh_keys(app)), asyncio.create_task(_sweep_exports(app))]
    yield
    for task in tasks:
        task.cancel()
    await app[CTX].exports.stop()


async def webapp_root(request: web.Request) -> web.Response:
    return web.Response(status=302, headers={"Location": APP_PREFIX + "/"})


async def webapp_index(request: web.Request) -> web.Response:
    return static_response(request, request.app[STATIC]["index.html"])


async def webapp_file(request: web.Request) -> web.Response:
    item = request.app[STATIC].get(request.match_info["path"])
    if item is None:
        raise ApiError(404, "not_found")
    return static_response(request, item)


_STATIC_HANDLERS: Final[dict[str, Callable[[web.Request], Awaitable[web.Response]]]] = {
    "webapp_root": webapp_root, "webapp_index": webapp_index, "webapp_file": webapp_file,
}  # fmt: skip


def create_app(ctx: ApiContext, *, background: bool = True) -> web.Application:
    app = web.Application(
        client_max_size=MAX_BODY_BYTES,
        middlewares=[headers_middleware, log_middleware, error_middleware, auth_middleware],
    )
    app[CTX] = ctx
    for method, path, name in ROUTES:
        app.router.add_route(method, API + path, _HANDLERS[name], name=name)
    app[STATIC] = load_static()
    for method, path, name in STATIC_ROUTES:
        app.router.add_route(method, path, _STATIC_HANDLERS[name], name=name)
    if background:
        app.cleanup_ctx.append(_background)
    return app
