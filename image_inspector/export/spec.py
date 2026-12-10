"""Export requests: validation and server-side resolution (Plan §22.1, §22.2).

A request names *what* to export (image IDs, record IDs or filters) and *which parts*. It
never names a user: the account is always the session's. Every ID is checked by
``(id, user_key)``; a foreign or unknown ID is indistinguishable from a missing one
(:class:`~image_inspector.storage.editing.NotFoundError`, answered with 404). Filter values
are checked against the allowed sets; dates against the 400-day window.
"""

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Final

from image_inspector.errors import StorageError
from image_inspector.export.builder import PARTS, Selection
from image_inspector.review.schema import DIMENSIONS, RECORD_KINDS
from image_inspector.storage.editing import NotFoundError
from image_inspector.storage.vault import Vault
from image_inspector.webapi.queries import (
    BadQueryError,
    _records_matching,
    day_range,
    preset_range,
)

ORIGINALS_CONFIRMATION: Final[str] = "ORIGINALS_WITH_METADATA"
OUTSIDE_CONTROL_ACK: Final[str] = "OUTSIDE_CONTROL"
MAX_IDS: Final[int] = 500
FILTER_KEYS: Final[frozenset[str]] = frozenset(
    {"from", "to", "range", "kind", "category", "type", "role", "status", "query"}
)
REVIEW_STATUSES: Final[frozenset[str]] = frozenset({"needs_review", "reviewed"})
CATEGORIES: Final[frozenset[str]] = DIMENSIONS["receipt_category"][0]
TYPES: Final[frozenset[str]] = DIMENSIONS["transaction_type"][0]
ROLES: Final[frozenset[str]] = DIMENSIONS["card_role"][0] | DIMENSIONS["account_role"][0]
_HEX: Final[frozenset[str]] = frozenset("0123456789abcdef")


class SpecError(ValueError):
    """An invalid export request; ``code`` is the fixed API error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class TooManyItemsError(StorageError):
    """More images than the per-export cap."""


class NothingToExportError(StorageError):
    """The selection is empty."""


@dataclass(frozen=True)
class Filters:
    frm: float | None = None
    to: float | None = None
    kind: str | None = None
    category: str | None = None
    type: str | None = None
    role: str | None = None
    status: str | None = None
    query: str | None = None

    @property
    def record_level(self) -> bool:
        return any((self.kind, self.category, self.type, self.role, self.query))

    def describe(self) -> dict[str, object]:
        """For the export history and the manifest of the database row: no free text (the
        search query is content; only its presence is recorded)."""
        out: dict[str, object] = {
            k: v for k, v in (("from", self.frm), ("to", self.to), ("kind", self.kind),
                              ("category", self.category), ("type", self.type),
                              ("role", self.role), ("status", self.status)) if v is not None
        }  # fmt: skip
        if self.query:
            out["has_query"] = True
        return out


@dataclass(frozen=True)
class ExportSpec:
    image_ids: tuple[str, ...] | None
    record_ids: tuple[str, ...] | None
    filters: Filters | None
    parts: tuple[str, ...]
    full_numbers: bool
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def mode(self) -> str:
        return "images" if self.image_ids else "records" if self.record_ids else "filters"

    def describe(self) -> dict[str, object]:
        out: dict[str, object] = {"selection": self.mode}
        if self.image_ids:
            out["count"] = len(self.image_ids)
        elif self.record_ids:
            out["count"] = len(self.record_ids)
        elif self.filters is not None:
            out["filters"] = self.filters.describe()
        return out


def _ids(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_IDS:
        raise SpecError("invalid_value")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or len(item) != 32 or not set(item) <= _HEX:
            raise SpecError("invalid_value")
        if item not in out:
            out.append(item)
    return tuple(out)


def _choice(data: dict[str, Any], key: str, allowed: frozenset[str]) -> str | None:
    value = data.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value not in allowed:
        raise SpecError("invalid_filter")
    return value


def parse_filters(data: object, *, now: float) -> Filters:
    if not isinstance(data, dict) or set(data) - FILTER_KEYS:
        raise SpecError("invalid_filter")
    for key in data:
        if data[key] is not None and not isinstance(data[key], str):
            raise SpecError("invalid_filter")
    frm: float | None
    to: float | None
    try:
        if data.get("from") or data.get("to"):
            frm, to = day_range(data.get("from"), data.get("to"), now=now)
        elif data.get("range"):
            frm, to = preset_range(data.get("range"), now=now)
        else:
            frm = to = None
    except BadQueryError:
        raise SpecError("invalid_filter") from None
    query = data.get("query") or None
    if query is not None and (not query.strip() or len(query) > 100):
        raise SpecError("invalid_filter")
    return Filters(
        frm=frm, to=to, kind=_choice(data, "kind", RECORD_KINDS),
        category=_choice(data, "category", CATEGORIES), type=_choice(data, "type", TYPES),
        role=_choice(data, "role", ROLES), status=_choice(data, "status", REVIEW_STATUSES),
        query=query,
    )  # fmt: skip


def parse_spec(data: dict[str, Any], *, now: float) -> ExportSpec:
    allowed = {"image_ids", "record_ids", "filters", "parts", "full_numbers",
               "originals_confirm", "acknowledge"}  # fmt: skip
    if set(data) - allowed:
        raise SpecError("invalid_value")
    if data.get("acknowledge") != OUTSIDE_CONTROL_ACK:
        raise SpecError("acknowledgement_required")
    chosen = [k for k in ("image_ids", "record_ids", "filters") if data.get(k) is not None]
    if len(chosen) != 1:
        raise SpecError("invalid_selection")
    parts = data.get("parts", ["records"])
    if not isinstance(parts, list) or not parts or any(p not in PARTS for p in parts):
        raise SpecError("invalid_parts")
    if "originals" in parts and data.get("originals_confirm") != ORIGINALS_CONFIRMATION:
        raise SpecError("originals_confirmation_required")
    full = data.get("full_numbers", False)
    if not isinstance(full, bool):
        raise SpecError("invalid_value")
    ordered = tuple(p for p in PARTS if p in parts or p == "records")
    return ExportSpec(
        image_ids=_ids(data["image_ids"]) if chosen[0] == "image_ids" else None,
        record_ids=_ids(data["record_ids"]) if chosen[0] == "record_ids" else None,
        filters=parse_filters(data["filters"], now=now) if chosen[0] == "filters" else None,
        parts=ordered,
        full_numbers=full,
    )


# ------------------------------------------------------------------ resolution


def _active_images(conn: sqlite3.Connection, user_key: str, ids: tuple[str, ...]) -> list[str]:
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT id FROM images WHERE user_key = ? AND deleted_at IS NULL AND id IN ({marks})"  # noqa: S608 - placeholders only
        " ORDER BY received_at, id",
        (user_key, *ids),
    ).fetchall()
    if len(rows) != len(ids):
        raise NotFoundError("image not found")
    return [str(r[0]) for r in rows]


_STATUS_SQL: Final[dict[str, str]] = {
    "needs_review": (
        " AND NOT EXISTS (SELECT 1 FROM review_states r WHERE r.subject_type = 'image'"
        " AND r.subject_id = i.id AND r.user_key = i.user_key AND r.state = 'reviewed')"
        " AND EXISTS (SELECT 1 FROM review_states s WHERE s.image_id = i.id"
        " AND s.user_key = i.user_key AND (s.manual_review_required = 1 OR s.state IN"
        " ('flagged_incorrect', 'marked_uncertain', 'marked_unreadable')))"
    ),
    "reviewed": (
        " AND EXISTS (SELECT 1 FROM review_states r WHERE r.subject_type = 'image'"
        " AND r.subject_id = i.id AND r.user_key = i.user_key AND r.state = 'reviewed')"
    ),
}


def _filtered(vault: Vault, user_key: str, f: Filters) -> Selection:
    conn = vault.conn
    cond: list[str] = []
    args: list[object] = [user_key]
    if f.frm is not None:
        cond.append(" AND i.received_at >= ?")
        args.append(f.frm)
    if f.to is not None:
        cond.append(" AND i.received_at < ?")
        args.append(f.to)
    if f.status is not None:
        cond.append(_STATUS_SQL[f.status])
    where = " WHERE i.user_key = ? AND i.deleted_at IS NULL" + "".join(cond)
    if not f.record_level:
        rows = conn.execute(
            "SELECT i.id FROM images i" + where + " ORDER BY i.received_at, i.id",  # noqa: S608 - fixed fragments
            args,
        )
        ids = [str(r[0]) for r in rows.fetchall()]
        return Selection(ids, dict.fromkeys(ids))
    sql = [
        "SELECT r.id, i.id FROM records r JOIN images i ON i.id = r.image_id"  # noqa: S608 - fixed fragments
        " AND i.user_key = r.user_key" + where + " AND r.deleted_at IS NULL"
    ]
    rargs = list(args)
    if f.kind is not None:
        sql.append(" AND r.kind = ?")
        rargs.append(f.kind)
    for value, dims in ((f.category, ("receipt_category",)),
                        (f.type, ("transaction_type",)),
                        (f.role, ("card_role", "account_role"))):  # fmt: skip
        if value is not None:
            marks = ",".join("?" * len(dims))
            sql.append(
                " AND EXISTS (SELECT 1 FROM classifications c WHERE c.subject_type = 'record'"  # noqa: S608 - placeholders only
                " AND c.subject_id = r.id AND c.user_key = r.user_key AND c.is_current = 1"
                f" AND c.dimension IN ({marks}) AND c.value = ?)"
            )
            rargs.extend([*dims, value])
    if f.query is not None:
        try:
            matched = _records_matching(vault, user_key, f.query)
        except BadQueryError:
            raise SpecError("invalid_filter") from None
        if not matched:
            return Selection([], {})
        sql.append(f" AND r.id IN ({','.join('?' * len(matched))})")
        rargs.extend(matched)
    sql.append(" ORDER BY i.received_at, i.id, r.ordinal")
    order: list[str] = []
    records: dict[str, set[str] | None] = {}
    for rid, image_id in conn.execute("".join(sql), rargs).fetchall():
        if image_id not in records:
            order.append(str(image_id))
            records[str(image_id)] = set()
        recs = records[str(image_id)]
        if recs is not None:
            recs.add(str(rid))
    return Selection(order, records)


def resolve(vault: Vault, user_key: str, spec: ExportSpec, *, max_images: int) -> Selection:
    """The selection as image IDs and per-image record sets, all owned by ``user_key`` and
    active. Raises NotFoundError (foreign or unknown ID), TooManyItemsError,
    NothingToExportError."""
    conn = vault.conn
    if spec.image_ids is not None:
        ids = _active_images(conn, user_key, spec.image_ids)
        selection = Selection(ids, dict.fromkeys(ids))
    elif spec.record_ids is not None:
        marks = ",".join("?" * len(spec.record_ids))
        rows = conn.execute(
            "SELECT r.id, r.image_id FROM records r JOIN images i ON i.id = r.image_id"  # noqa: S608 - placeholders only
            " AND i.user_key = r.user_key WHERE r.user_key = ? AND r.deleted_at IS NULL"
            f" AND i.deleted_at IS NULL AND r.id IN ({marks}) ORDER BY i.received_at, i.id",
            (user_key, *spec.record_ids),
        ).fetchall()
        if len(rows) != len(spec.record_ids):
            raise NotFoundError("record not found")
        order: list[str] = []
        records: dict[str, set[str] | None] = {}
        for rid, image_id in rows:
            if image_id not in records:
                order.append(str(image_id))
                records[str(image_id)] = set()
            recs = records[str(image_id)]
            if recs is not None:
                recs.add(str(rid))
        selection = Selection(order, records)
    else:
        selection = _filtered(vault, user_key, spec.filters or Filters())
    if not selection.image_ids:
        raise NothingToExportError("nothing to export")
    if len(selection.image_ids) > max_images:
        raise TooManyItemsError("too many items")
    return selection


def estimated_image_bytes(vault: Vault, user_key: str, selection: Selection,
                          parts: tuple[str, ...]) -> int:  # fmt: skip
    """The decrypted size of the image files the export would contain."""
    total = 0
    for start in range(0, len(selection.image_ids), 500):
        chunk = selection.image_ids[start : start + 500]
        marks = ",".join("?" * len(chunk))
        row = vault.conn.execute(
            "SELECT COALESCE(SUM(prepared_bytes), 0), COALESCE(SUM(original_bytes), 0)"  # noqa: S608 - placeholders only
            f" FROM images WHERE user_key = ? AND id IN ({marks})",
            (user_key, *chunk),
        ).fetchone()
        total += (int(row[0]) if "images" in parts else 0) + (
            int(row[1]) if "originals" in parts else 0)  # fmt: skip
    return total
