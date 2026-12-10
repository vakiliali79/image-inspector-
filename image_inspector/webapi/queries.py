"""Read models for the Mini App API (Plan §12.3, §12.4). Synchronous; run on the database
thread. Every query is scoped by ``user_key``; an object of another user is reported as
missing (:class:`~image_inspector.storage.editing.NotFoundError`).

Responses never carry the Telegram ID, the ``user_key``, the original image, EXIF or other
embedded metadata, storage paths, blob IDs or key material.
"""

import base64
import binascii
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from image_inspector.crypto import aead
from image_inspector.errors import StorageError
from image_inspector.storage.editing import NotFoundError, ReviewService
from image_inspector.storage.vault import Vault, content_aad

PAGE_SIZE: Final[int] = 50
MAX_PAGE_SIZE: Final[int] = 100
SEARCH_SCAN_LIMIT: Final[int] = 2_000  # records decrypted per search request (bounded work)
MAX_RANGE_DAYS: Final[int] = 400
JOB_STATES: Final[frozenset[str]] = frozenset(
    {"queued", "running", "done", "failed", "cancelled", "interrupted"}
)
_RUNNING_STAGES: Final[tuple[str, ...]] = ("pass1", "pass2", "persisting", "processing")

Json = dict[str, Any]


class BadQueryError(ValueError):
    """A query parameter outside its allowed form (HTTP 400)."""


# ------------------------------------------------------------------ parameters


def parse_day(value: str | None) -> float | None:
    """``YYYY-MM-DD`` (UTC) → Unix seconds at the start of that day."""
    if not value:
        return None
    try:
        day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        raise BadQueryError("date") from None
    return day.timestamp()


def day_range(start: str | None, end: str | None, *, now: float) -> tuple[float, float]:
    """[from, to) in Unix seconds; default the last 30 days; at most 400 days."""
    to = parse_day(end)
    to = (to + 86_400.0) if to is not None else now + 1.0
    frm = parse_day(start)
    frm = frm if frm is not None else to - 30 * 86_400.0
    if frm >= to or to - frm > MAX_RANGE_DAYS * 86_400.0:
        raise BadQueryError("range")
    return frm, to


def preset_range(name: str | None, *, now: float) -> tuple[float, float]:
    presets = {"today": 1, "7d": 7, "30d": 30, "90d": 90, "365d": 365}
    days = presets.get(name or "30d")
    if days is None:
        raise BadQueryError("range")
    today = datetime.fromtimestamp(now, UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return (today - timedelta(days=days - 1)).timestamp(), now + 1.0


def page_size(value: str | None) -> int:
    if value is None:
        return PAGE_SIZE
    if not value.isdigit() or not 1 <= int(value) <= MAX_PAGE_SIZE:
        raise BadQueryError("limit")
    return int(value)


def encode_cursor(at: float, ident: str) -> str:
    raw = json.dumps([at, ident], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(value: str | None) -> tuple[float, str] | None:
    if not value:
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        at, ident = json.loads(raw)
    except (ValueError, binascii.Error, TypeError):
        raise BadQueryError("cursor") from None
    if not isinstance(at, int | float) or not isinstance(ident, str) or len(ident) != 32:
        raise BadQueryError("cursor")
    return float(at), ident


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# ------------------------------------------------------------------ decryption


@dataclass
class Reader:
    """Decrypts content of one user, caching image keys for one request."""

    vault: Vault
    user_key: str
    _keys: dict[str, tuple[str, bytes]] = field(default_factory=dict)

    def key(self, image_id: str) -> tuple[str, bytes]:
        if image_id not in self._keys:
            self._keys[image_id] = self.vault.keys.image_key(self.user_key, image_id)
        return self._keys[image_id]

    def open(self, image_id: str, table: str, column: str, row: str, sealed: object) -> str | None:
        if sealed is None:
            return None
        account, key = self.key(image_id)
        try:
            plain: bytes = aead.open_sealed(
                key, bytes(sealed),  # type: ignore[call-overload]
                content_aad(account, image_id, table, column, row),
            )  # fmt: skip
        except aead.CryptoError:
            raise StorageError("value damaged") from None
        return plain.decode("utf-8")


# ------------------------------------------------------------------ images


def _active_image(conn: sqlite3.Connection, user_key: str, image_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, received_at, source, format, width, height, stored_bytes FROM images"
        " WHERE id = ? AND user_key = ? AND deleted_at IS NULL",
        (image_id, user_key),
    ).fetchone()
    if row is None:
        raise NotFoundError("image not found")
    return row  # type: ignore[no-any-return]


def _latest_job(conn: sqlite3.Connection, user_key: str, image_id: str) -> Json | None:
    row = conn.execute(
        "SELECT id, stage, status, pass1_state, pass2_state, technical_reason, queued_at,"
        " finished_at FROM processing_jobs WHERE image_id = ? AND user_key = ?"
        " ORDER BY queued_at DESC, id DESC LIMIT 1",
        (image_id, user_key),
    ).fetchone()
    return None if row is None else _job_json(row)


def job_state(stage: str, status: str) -> str:
    if stage == "queued":
        return "queued"
    if stage in _RUNNING_STAGES and status == "pending":
        return "running"
    if status == "ok":
        return "done"
    if status in ("cancelled", "interrupted"):
        return status
    return "failed"


def _job_json(row: Any) -> Json:
    return {
        "id": row[0],
        "state": job_state(str(row[1]), str(row[2])),
        "pass1": row[3],
        "pass2": row[4],
        "reason": row[5],
        "queued_at": _iso(row[6]),
        "finished_at": _iso(row[7]),
    }


def _image_categories(conn: sqlite3.Connection, user_key: str, image_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT value FROM classifications WHERE image_id = ? AND user_key = ?"
        " AND dimension = 'receipt_category' AND is_current = 1 ORDER BY value",
        (image_id, user_key),
    ).fetchall()
    return [str(r[0]) for r in rows]


def _review_state(conn: sqlite3.Connection, user_key: str, image_id: str) -> Json:
    image = conn.execute(
        "SELECT state FROM review_states WHERE subject_type = 'image' AND subject_id = ?"
        " AND user_key = ?",
        (image_id, user_key),
    ).fetchone()
    needs = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM review_states WHERE image_id = ? AND user_key = ?"
        " AND (manual_review_required = 1 OR state IN"
        " ('flagged_incorrect', 'marked_uncertain', 'marked_unreadable')))",
        (image_id, user_key),
    ).fetchone()[0]
    state = str(image[0]) if image else "unreviewed"
    return {"state": state, "needs_review": bool(needs) and state != "reviewed"}


def _image_quality(conn: sqlite3.Connection, user_key: str, image_id: str) -> Json | None:
    """Quality of the newest assessed job: processing status and issue chips."""
    row = conn.execute(
        "SELECT q.job_id, q.processing_status FROM quality_assessments q JOIN processing_jobs j"
        " ON j.id = q.job_id AND j.user_key = q.user_key WHERE j.image_id = ? AND q.user_key = ?"
        " ORDER BY j.queued_at DESC LIMIT 1",
        (image_id, user_key),
    ).fetchone()
    if row is None:
        return None
    issues = conn.execute(
        "SELECT issue FROM quality_issues WHERE job_id = ? AND user_key = ? ORDER BY issue",
        (row[0], user_key),
    ).fetchall()
    return {"processing_status": row[1], "issues": [str(i[0]) for i in issues]}


def _image_usage(conn: sqlite3.Connection, user_key: str, image_id: str) -> Json:
    row = conn.execute(
        "SELECT COALESCE(SUM(u.total_tokens), 0), SUM(u.estimated_cost_micro),"
        " SUM(u.usage_available = 0) FROM token_usage u JOIN processing_jobs j"
        " ON j.id = u.job_id AND j.user_key = u.user_key WHERE j.image_id = ? AND u.user_key = ?",
        (image_id, user_key),
    ).fetchone()
    return {
        "total_tokens": int(row[0]),
        "estimated_cost_usd": None if row[1] is None else row[1] / 1_000_000,
        "usage_unknown": int(row[2] or 0),
    }


def image_summary(conn: sqlite3.Connection, user_key: str, row: Any) -> Json:
    image_id = str(row[0])
    return {
        "id": image_id,
        "received_at": _iso(row[1]),
        "source": row[2],
        "format": row[3],
        "width": row[4],
        "height": row[5],
        "stored_bytes": row[6],
        "job": _latest_job(conn, user_key, image_id),
        "categories": _image_categories(conn, user_key, image_id),
        "review": _review_state(conn, user_key, image_id),
        "quality": _image_quality(conn, user_key, image_id),
        "usage": _image_usage(conn, user_key, image_id),
    }


def list_images(
    vault: Vault,
    user_key: str,
    *,
    frm: float | None,
    to: float | None,
    category: str | None,
    status: str | None,
    query: str | None,
    cursor: tuple[float, str] | None,
    limit: int,
    deleted: bool = False,
) -> Json:
    conn = vault.conn
    sql = [
        "SELECT i.id, i.received_at, i.source, i.format, i.width, i.height, i.stored_bytes"
        " FROM images i WHERE i.user_key = ?"
    ]
    args: list[object] = [user_key]
    if deleted:
        # Pending permanent deletion (purge requested) is no longer listed.
        sql.append(" AND i.deleted_at IS NOT NULL AND i.purge_after > ?")
        args.append(vault.clock.now())
    else:
        sql.append(" AND i.deleted_at IS NULL")
    if frm is not None:
        sql.append(" AND i.received_at >= ?")
        args.append(frm)
    if to is not None:
        sql.append(" AND i.received_at < ?")
        args.append(to)
    if category:
        sql.append(
            " AND EXISTS (SELECT 1 FROM classifications c WHERE c.image_id = i.id"
            " AND c.user_key = i.user_key AND c.dimension = 'receipt_category'"
            " AND c.is_current = 1 AND c.value = ?)"
        )
        args.append(category)
    if status == "needs_review":
        sql.append(
            " AND NOT EXISTS (SELECT 1 FROM review_states r WHERE r.subject_type = 'image'"
            " AND r.subject_id = i.id AND r.user_key = i.user_key AND r.state = 'reviewed')"
            " AND EXISTS (SELECT 1 FROM review_states s WHERE s.image_id = i.id"
            " AND s.user_key = i.user_key AND (s.manual_review_required = 1 OR s.state IN"
            " ('flagged_incorrect', 'marked_uncertain', 'marked_unreadable')))"
        )
    elif status == "reviewed":
        sql.append(
            " AND EXISTS (SELECT 1 FROM review_states r WHERE r.subject_type = 'image'"
            " AND r.subject_id = i.id AND r.user_key = i.user_key AND r.state = 'reviewed')"
        )
    elif status is not None:
        raise BadQueryError("status")
    if query:
        ids = _images_matching(vault, user_key, query)
        if not ids:
            return {"items": [], "next_cursor": None}
        sql.append(f" AND i.id IN ({','.join('?' * len(ids))})")
        args.extend(ids)
    if cursor is not None:
        sql.append(" AND (i.received_at < ? OR (i.received_at = ? AND i.id < ?))")
        args.extend([cursor[0], cursor[0], cursor[1]])
    sql.append(" ORDER BY i.received_at DESC, i.id DESC LIMIT ?")
    args.append(limit + 1)
    rows = conn.execute("".join(sql), args).fetchall()
    items = [image_summary(conn, user_key, r) for r in rows[:limit]]
    if deleted:
        for item in items:
            when = conn.execute(
                "SELECT deleted_at, purge_after FROM images WHERE id = ? AND user_key = ?",
                (item["id"], user_key),
            ).fetchone()
            item["deleted_at"], item["purge_after"] = _iso(when[0]), _iso(when[1])
    nxt = encode_cursor(float(rows[limit - 1][1]), str(rows[limit - 1][0])) if len(
        rows) > limit else None  # fmt: skip
    return {"items": items, "next_cursor": nxt}


def _images_matching(vault: Vault, user_key: str, query: str) -> list[str]:
    """Search the decrypted current field values of the newest records (bounded scan:
    values are encrypted, so SQL cannot search them)."""
    needle = query.strip().casefold()
    if not needle or len(needle) > 100:
        raise BadQueryError("query")
    reader = Reader(vault, user_key)
    found: list[str] = []
    for image_id, field_id, version, sealed in _current_values(vault.conn, user_key):
        value = reader.open(image_id, "field_versions", "value", f"{field_id}:{version}", sealed)
        if value is not None and needle in value.casefold() and image_id not in found:
            found.append(image_id)
    return found


def _current_values(conn: sqlite3.Connection, user_key: str) -> list[tuple[str, str, int, object]]:
    rows = conn.execute(
        "SELECT r.image_id, f.id, v.version, v.value FROM records r"
        " JOIN images i ON i.id = r.image_id AND i.user_key = r.user_key"
        " JOIN extracted_fields f ON f.record_id = r.id AND f.user_key = r.user_key"
        " JOIN field_versions v ON v.field_id = f.id AND v.user_key = f.user_key"
        " AND v.version = (SELECT MAX(version) FROM field_versions w WHERE w.field_id = f.id)"
        " WHERE r.user_key = ? AND i.deleted_at IS NULL AND r.deleted_at IS NULL"
        " ORDER BY i.received_at DESC LIMIT ?",
        (user_key, SEARCH_SCAN_LIMIT),
    ).fetchall()
    return [(str(r[0]), str(r[1]), int(r[2]), r[3]) for r in rows]


def image_detail(vault: Vault, user_key: str, image_id: str) -> Json:
    conn = vault.conn
    row = _active_image(conn, user_key, image_id)
    out = image_summary(conn, user_key, row)
    reader = Reader(vault, user_key)
    jobs = conn.execute(
        "SELECT id, stage, status, pass1_state, pass2_state, technical_reason, queued_at,"
        " finished_at FROM processing_jobs WHERE image_id = ? AND user_key = ?"
        " ORDER BY queued_at DESC, id DESC",
        (image_id, user_key),
    ).fetchall()
    out["jobs"] = [_job_json(j) for j in jobs]
    # The newest job with a stored pass-1 text: Section 1 and Section 2 sources.
    text_row = conn.execute(
        "SELECT t.job_id, t.raw_text FROM extraction_texts t JOIN processing_jobs j"
        " ON j.id = t.job_id AND j.user_key = t.user_key WHERE j.image_id = ?"
        " AND t.user_key = ? ORDER BY t.received_at DESC LIMIT 1",
        (image_id, user_key),
    ).fetchone()
    out["section1"] = None
    out["section2"] = None
    if text_row is not None:
        job_id = str(text_row[0])
        out["section1"] = {
            "job_id": job_id,
            "raw_text": reader.open(image_id, "extraction_texts", "raw_text", job_id,
                                    text_row[1]),
        }  # fmt: skip
        corr = conn.execute(
            "SELECT corrected_text, status, corrections_json, uncertain_json, suspicious_json"
            " FROM correction_results WHERE job_id = ? AND user_key = ?",
            (job_id, user_key),
        ).fetchone()
        if corr is not None:

            def listed(column: str, sealed: object) -> list[Any]:
                text = reader.open(image_id, "correction_results", column, job_id, sealed)
                try:
                    value = json.loads(text) if text else []
                except ValueError:
                    raise StorageError("value damaged") from None
                return value if isinstance(value, list) else []

            out["section2"] = {
                "status": corr[1],
                "corrected_text": reader.open(image_id, "correction_results",
                                              "corrected_text", job_id, corr[0]),
                "corrections": listed("corrections_json", corr[2]),
                "uncertain": listed("uncertain_json", corr[3]),
                "suspicious_numbers": listed("suspicious_json", corr[4]),
            }  # fmt: skip
    quality = conn.execute(
        "SELECT q.processing_status, q.technical_reason FROM quality_assessments q"
        " JOIN processing_jobs j ON j.id = q.job_id AND j.user_key = q.user_key"
        " WHERE j.image_id = ? AND q.user_key = ? ORDER BY j.queued_at DESC LIMIT 1",
        (image_id, user_key),
    ).fetchone()
    issues = (out["quality"] or {}).get("issues", [])
    out["quality"] = None if quality is None else {
        "processing_status": quality[0], "technical_reason": quality[1], "issues": issues,
    }  # fmt: skip
    record_ids = [
        str(r[0])
        for r in conn.execute(
            "SELECT id FROM records WHERE image_id = ? AND user_key = ? AND deleted_at IS NULL"
            " ORDER BY ordinal",
            (image_id, user_key),
        ).fetchall()
    ]
    out["records"] = [record_detail(vault, user_key, rid, reader=reader) for rid in record_ids]
    out["usage"] = usage_of_image(conn, user_key, image_id)
    return out


def usage_of_image(conn: sqlite3.Connection, user_key: str, image_id: str) -> list[Json]:
    rows = conn.execute(
        "SELECT u.job_id, u.pass, u.attempt, u.outcome, u.input_tokens, u.output_tokens,"
        " u.total_tokens, u.estimated_cost_micro, u.currency, u.usage_available"
        " FROM token_usage u JOIN processing_jobs j ON j.id = u.job_id AND j.user_key = u.user_key"
        " WHERE j.image_id = ? AND u.user_key = ? ORDER BY u.created_at, u.attempt",
        (image_id, user_key),
    ).fetchall()
    return [
        {
            "job_id": r[0], "pass": r[1], "attempt": r[2], "outcome": r[3],
            "input_tokens": r[4], "output_tokens": r[5], "total_tokens": r[6],
            "estimated_cost_usd": None if r[7] is None else r[7] / 1_000_000,
            "currency": r[8], "usage_available": bool(r[9]),
        }
        for r in rows
    ]  # fmt: skip


def image_bytes_allowed(conn: sqlite3.Connection, user_key: str, image_id: str) -> None:
    _active_image(conn, user_key, image_id)


# ------------------------------------------------------------------ records


def record_detail(
    vault: Vault, user_key: str, record_id: str, *, reader: Reader | None = None
) -> Json:
    conn = vault.conn
    row = conn.execute(
        "SELECT r.id, r.image_id, r.kind, r.ordinal, i.received_at FROM records r"
        " JOIN images i ON i.id = r.image_id AND i.user_key = r.user_key"
        " WHERE r.id = ? AND r.user_key = ? AND r.deleted_at IS NULL AND i.deleted_at IS NULL",
        (record_id, user_key),
    ).fetchone()
    if row is None:
        raise NotFoundError("record not found")
    reader = reader or Reader(vault, user_key)
    image_id = str(row[1])
    service = ReviewService(vault)
    fields = []
    for fid, name, status in conn.execute(
        "SELECT id, name, field_status FROM extracted_fields WHERE record_id = ?"
        " AND user_key = ? ORDER BY rowid",
        (record_id, user_key),
    ).fetchall():
        versions = conn.execute(
            "SELECT version, value, source FROM field_versions WHERE field_id = ?"
            " AND user_key = ? ORDER BY version",
            (fid, user_key),
        ).fetchall()
        if not versions:
            continue
        first, last = versions[0], versions[-1]
        current = reader.open(image_id, "field_versions", "value", f"{fid}:{last[0]}", last[1])
        ai = reader.open(image_id, "field_versions", "value", f"{fid}:{first[0]}", first[1])
        findings = sorted({
            str(k) for (k,) in conn.execute(
                "SELECT kind FROM validation_findings WHERE field_id = ? AND user_key = ?",
                (fid, user_key)).fetchall()})  # fmt: skip
        state = conn.execute(
            "SELECT state FROM review_states WHERE subject_type = 'field' AND subject_id = ?"
            " AND user_key = ?",
            (fid, user_key),
        ).fetchone()
        fields.append({
            "id": fid, "name": name, "status": status, "value": current, "source": last[2],
            "version": int(last[0]), "ai_value": ai, "edited": int(last[0]) > 1,
            "findings": findings, "review_state": str(state[0]) if state else "unreviewed",
        })  # fmt: skip
    classes = service.classifications(user_key, record_id)
    state = conn.execute(
        "SELECT state, manual_review_required FROM review_states WHERE subject_type = 'record'"
        " AND subject_id = ? AND user_key = ?",
        (record_id, user_key),
    ).fetchone()
    return {
        "id": record_id,
        "image_id": image_id,
        "kind": row[2],
        "ordinal": row[3],
        "received_at": _iso(row[4]),
        "fields": fields,
        "classifications": {
            d: {"value": c.value, "source": c.source, "ai_value": c.ai_value}
            for d, c in sorted(classes.items())
        },
        "review_state": str(state[0]) if state else "unreviewed",
        "manual_review": bool(state[1]) if state else False,
    }


_DIMENSION_FILTERS: Final[dict[str, str]] = {
    "category": "receipt_category",
    "type": "transaction_type",
}


def list_records(
    vault: Vault,
    user_key: str,
    *,
    kind: str | None,
    category: str | None,
    role: str | None,
    frm: float | None,
    to: float | None,
    query: str | None,
    cursor: tuple[float, str] | None,
    limit: int,
) -> Json:
    conn = vault.conn
    sql = [
        "SELECT r.id, i.received_at FROM records r JOIN images i ON i.id = r.image_id"
        " AND i.user_key = r.user_key WHERE r.user_key = ? AND r.deleted_at IS NULL"
        " AND i.deleted_at IS NULL"
    ]
    args: list[object] = [user_key]
    if kind is not None:
        if kind not in ("receipt", "transaction", "card", "account"):
            raise BadQueryError("kind")
        sql.append(" AND r.kind = ?")
        args.append(kind)
    for value, dims in ((category, ("receipt_category",)),
                        (role, ("card_role", "account_role"))):  # fmt: skip
        if value:
            marks = ",".join("?" * len(dims))
            sql.append(
                " AND EXISTS (SELECT 1 FROM classifications c WHERE c.subject_type = 'record'"  # noqa: S608 - placeholders only
                " AND c.subject_id = r.id AND c.user_key = r.user_key AND c.is_current = 1"
                f" AND c.dimension IN ({marks}) AND c.value = ?)"
            )
            args.extend([*dims, value])
    if frm is not None:
        sql.append(" AND i.received_at >= ?")
        args.append(frm)
    if to is not None:
        sql.append(" AND i.received_at < ?")
        args.append(to)
    if query:
        ids = _records_matching(vault, user_key, query)
        if not ids:
            return {"items": [], "next_cursor": None}
        sql.append(f" AND r.id IN ({','.join('?' * len(ids))})")
        args.extend(ids)
    if cursor is not None:
        sql.append(" AND (i.received_at < ? OR (i.received_at = ? AND r.id < ?))")
        args.extend([cursor[0], cursor[0], cursor[1]])
    sql.append(" ORDER BY i.received_at DESC, r.id DESC LIMIT ?")
    args.append(limit + 1)
    rows = conn.execute("".join(sql), args).fetchall()
    reader = Reader(vault, user_key)
    items = [record_detail(vault, user_key, str(r[0]), reader=reader) for r in rows[:limit]]
    nxt = encode_cursor(float(rows[limit - 1][1]), str(rows[limit - 1][0])) if len(
        rows) > limit else None  # fmt: skip
    return {"items": items, "next_cursor": nxt}


def _records_matching(vault: Vault, user_key: str, query: str) -> list[str]:
    needle = query.strip().casefold()
    if not needle or len(needle) > 100:
        raise BadQueryError("query")
    reader = Reader(vault, user_key)
    rows = vault.conn.execute(
        "SELECT r.id, r.image_id, f.id, v.version, v.value FROM records r"
        " JOIN images i ON i.id = r.image_id AND i.user_key = r.user_key"
        " JOIN extracted_fields f ON f.record_id = r.id AND f.user_key = r.user_key"
        " JOIN field_versions v ON v.field_id = f.id AND v.user_key = f.user_key"
        " AND v.version = (SELECT MAX(version) FROM field_versions w WHERE w.field_id = f.id)"
        " WHERE r.user_key = ? AND i.deleted_at IS NULL AND r.deleted_at IS NULL"
        " ORDER BY i.received_at DESC LIMIT ?",
        (user_key, SEARCH_SCAN_LIMIT),
    ).fetchall()
    found: list[str] = []
    for rid, image_id, fid, version, sealed in rows:
        value = reader.open(str(image_id), "field_versions", "value", f"{fid}:{version}", sealed)
        if value is not None and needle in value.casefold() and rid not in found:
            found.append(str(rid))
    return found


# ------------------------------------------------------------------ fields and audit


def field_versions(service: ReviewService, user_key: str, field_id: str) -> Json:
    view = service.field_view(user_key, field_id)
    return {
        "id": view.field_id,
        "record_id": view.record_id,
        "image_id": view.image_id,
        "name": view.name,
        "status": view.status,
        "findings": list(view.findings),
        "versions": [
            {"version": v.version, "value": v.value, "source": v.source, "actor": v.actor,
             "created_at": _iso(v.created_at), "supersedes": v.supersedes,
             "restores": v.restores}
            for v in view.versions
        ],
    }  # fmt: skip


def audit(service: ReviewService, user_key: str, image_id: str) -> list[Json]:
    return [
        {"id": e.id, "subject_type": e.subject_type, "subject_id": e.subject_id,
         "action": e.action, "old_value": e.old_value, "new_value": e.new_value,
         "at": _iso(e.at)}
        for e in service.audit_trail(user_key, image_id)
    ]  # fmt: skip


# ------------------------------------------------------------------ jobs, usage, dashboard


def list_jobs(conn: sqlite3.Connection, user_key: str, state: str | None) -> list[Json]:
    if state is not None and state not in JOB_STATES:
        raise BadQueryError("state")
    rows = conn.execute(
        "SELECT j.id, j.stage, j.status, j.pass1_state, j.pass2_state, j.technical_reason,"
        " j.queued_at, j.finished_at, j.image_id FROM processing_jobs j JOIN images i"
        " ON i.id = j.image_id AND i.user_key = j.user_key WHERE j.user_key = ?"
        " AND i.deleted_at IS NULL ORDER BY j.queued_at DESC, j.id DESC LIMIT 200",
        (user_key,),
    ).fetchall()
    out = []
    for r in rows:
        job = _job_json(r)
        if state is None or job["state"] == state:
            job["image_id"] = r[8]
            out.append(job)
    return out


def usage(conn: sqlite3.Connection, user_key: str, frm: float, to: float) -> Json:
    rows = conn.execute(
        "SELECT date(created_at, 'unixepoch') AS day, pass, COUNT(*),"
        " COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0),"
        " COALESCE(SUM(total_tokens), 0), COALESCE(SUM(estimated_cost_micro), 0),"
        " SUM(usage_available = 0) FROM token_usage WHERE user_key = ?"
        " AND created_at >= ? AND created_at < ? GROUP BY day, pass ORDER BY day, pass",
        (user_key, frm, to),
    ).fetchall()
    days = [
        {"day": r[0], "pass": r[1], "requests": r[2], "input_tokens": r[3],
         "output_tokens": r[4], "total_tokens": r[5], "estimated_cost_usd": r[6] / 1_000_000,
         "usage_unknown": r[7]}
        for r in rows
    ]  # fmt: skip
    totals = {
        "requests": sum(d["requests"] for d in days),
        "input_tokens": sum(d["input_tokens"] for d in days),
        "output_tokens": sum(d["output_tokens"] for d in days),
        "total_tokens": sum(d["total_tokens"] for d in days),
        "estimated_cost_usd": round(sum(d["estimated_cost_usd"] for d in days), 6),
        "usage_unknown": sum(d["usage_unknown"] for d in days),
    }
    return {"from": _iso(frm), "to": _iso(to), "days": days, "totals": totals,
            "cost_is_estimate": True}  # fmt: skip


def dashboard(vault: Vault, user_key: str, frm: float, to: float) -> Json:
    conn = vault.conn
    images = conn.execute(
        "SELECT COUNT(*) FROM images WHERE user_key = ? AND deleted_at IS NULL"
        " AND received_at >= ? AND received_at < ?",
        (user_key, frm, to),
    ).fetchone()[0]
    kinds = dict(
        conn.execute(
            "SELECT r.kind, COUNT(*) FROM records r JOIN images i ON i.id = r.image_id"
            " AND i.user_key = r.user_key WHERE r.user_key = ? AND i.deleted_at IS NULL"
            " AND r.deleted_at IS NULL AND i.received_at >= ? AND i.received_at < ?"
            " GROUP BY r.kind",
            (user_key, frm, to),
        ).fetchall()
    )
    categories = dict(
        conn.execute(
            "SELECT c.value, COUNT(*) FROM classifications c JOIN images i ON i.id = c.image_id"
            " AND i.user_key = c.user_key WHERE c.user_key = ? AND i.deleted_at IS NULL"
            " AND c.dimension = 'receipt_category' AND c.is_current = 1"
            " AND i.received_at >= ? AND i.received_at < ? GROUP BY c.value",
            (user_key, frm, to),
        ).fetchall()
    )
    jobs = list_jobs(conn, user_key, None)
    quality = dict(
        conn.execute(
            "SELECT q.processing_status, COUNT(*) FROM quality_assessments q JOIN processing_jobs j"
            " ON j.id = q.job_id AND j.user_key = q.user_key JOIN images i ON i.id = j.image_id"
            " AND i.user_key = j.user_key WHERE q.user_key = ? AND i.deleted_at IS NULL"
            " AND i.received_at >= ? AND i.received_at < ? GROUP BY q.processing_status",
            (user_key, frm, to),
        ).fetchall()
    )
    duration = conn.execute(
        "SELECT AVG(j.finished_at - j.started_at) FROM processing_jobs j JOIN images i"
        " ON i.id = j.image_id AND i.user_key = j.user_key WHERE j.user_key = ?"
        " AND j.status = 'ok' AND j.started_at IS NOT NULL AND j.finished_at IS NOT NULL"
        " AND i.received_at >= ? AND i.received_at < ?",
        (user_key, frm, to),
    ).fetchone()[0]
    return {
        "from": _iso(frm),
        "to": _iso(to),
        "images": images,
        "records": {k: kinds.get(k, 0) for k in ("receipt", "transaction", "card", "account")},
        "categories": categories,
        "needs_review": ReviewService(vault).needs_review_count(user_key),
        "jobs": {s: sum(1 for j in jobs if j["state"] == s) for s in sorted(JOB_STATES)},
        "usage": usage(conn, user_key, frm, to)["totals"],
        "quality": quality,
        "average_seconds": None if duration is None else round(float(duration), 1),
    }
