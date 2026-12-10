"""Export package builder (Plan §22.1; P12).

:func:`collect` reads one user's selected data (inside the database thread) and returns an
:class:`ExportData`; :func:`package` turns it into the ZIP bytes (no database access).

* ``records.json`` carries every stored string exactly (raw pass-1 text is never changed);
  IDs are export-local (``img-1``, ``rec-1`` …) and every value names its ``source``.
* CSV files are UTF-8 with a BOM and CRLF line ends. A cell that a spreadsheet would run as
  a formula is prefixed with ``'`` **in the CSV only**.
* AI and user values are separate (``ai_value``, ``user_value``, ``effective_value``,
  ``source``), never merged.
* Card, account and IBAN numbers in structured columns are masked unless the user chose
  full numbers; masking chooses a representation and never alters a stored value.
"""

import csv
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from image_inspector.errors import StorageError
from image_inspector.export.readme_fa import README_FA
from image_inspector.storage.editing import ReviewService
from image_inspector.storage.vault import Vault
from image_inspector.webapi.queries import Reader, _iso, job_state

SCHEMA_VERSION: Final[int] = 1

# Selectable parts (Plan §22.1). "records" is always included.
PARTS: Final[tuple[str, ...]] = (
    "records", "raw", "corrected", "versions", "review", "processing", "usage", "images",
    "originals",
)  # fmt: skip
PART_BITS: Final[dict[str, int]] = {name: 1 << i for i, name in enumerate(PARTS)}

IDENTIFIER_FIELDS: Final[frozenset[str]] = frozenset({"card_number", "account_number", "iban"})
_IDENTIFIER_HINTS: Final[tuple[str, ...]] = ("card", "account", "iban", "sheba", "shaba")
_FORMULA_START: Final[tuple[str, ...]] = ("=", "+", "@", "\t", "\r")
_DIGIT: Final[re.Pattern[str]] = re.compile(r"\d")
_IMAGE_EXT: Final[dict[str, str]] = {"jpeg": "jpg", "jpg": "jpg", "png": "png", "webp": "webp"}

Json = dict[str, Any]


def parts_mask(parts: Iterable[str]) -> int:
    return sum(PART_BITS[p] for p in set(parts))


def parts_of(mask: int) -> list[str]:
    return [p for p in PARTS if mask & PART_BITS[p]]


def is_identifier(name: str) -> bool:
    lowered = name.casefold()
    return name in IDENTIFIER_FIELDS or any(h in lowered for h in _IDENTIFIER_HINTS)


def mask_identifier(value: str | None) -> str | None:
    """Every digit but the last four becomes ``*`` (any script's digits). Other characters
    (spaces, dashes, ``IR``) stay, so the form of the number remains recognisable."""
    if value is None:
        return None
    positions = [m.start() for m in _DIGIT.finditer(value)]
    hide = set(positions[:-4]) if len(positions) > 4 else set(positions)
    return "".join("*" if i in hide else c for i, c in enumerate(value))


def neutralise(cell: object) -> str:
    """CSV-only formula neutralisation (Plan §22.1)."""
    if cell is None:
        return ""
    if isinstance(cell, bool):
        return "true" if cell else "false"
    text = str(cell)
    if text.startswith(_FORMULA_START) or (
        text.startswith("-") and not (len(text) > 1 and text[1].isdigit())
    ):
        return "'" + text
    return text


def csv_bytes(header: Sequence[str], rows: Iterable[Sequence[object]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(header)
    for row in rows:
        writer.writerow([neutralise(c) for c in row])
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


@dataclass
class Selection:
    """What to export, already resolved and checked against the user: image IDs in order,
    and per image the record IDs to include (``None``: every record of the image)."""

    image_ids: list[str]
    records: dict[str, set[str] | None]


@dataclass
class ExportData:
    document: Json
    tables: dict[str, tuple[tuple[str, ...], list[list[object]]]]
    images: list[tuple[str, str, str]]  # (real image ID, blob kind, path in the ZIP)
    counts: dict[str, int] = field(default_factory=dict)


class _Ids:
    """Export-local identifiers: the same real ID always maps to the same local ID."""

    def __init__(self) -> None:
        self._map: dict[tuple[str, str], str] = {}
        self._next: dict[str, int] = {}

    def __call__(self, prefix: str, real: str) -> str:
        key = (prefix, real)
        if key not in self._map:
            self._next[prefix] = self._next.get(prefix, 0) + 1
            self._map[key] = f"{prefix}-{self._next[prefix]}"
        return self._map[key]

    def known(self, prefix: str, real: str) -> str | None:
        return self._map.get((prefix, real))


_TABLE_HEADERS: Final[dict[str, tuple[str, ...]]] = {
    "images.csv": ("image_id", "received_at", "source", "format", "width", "height",
                   "categories", "review_state", "job_state", "image_file", "original_file"),
    "receipts.csv": ("record_id", "image_id", "ordinal", "receipt_category", "category_source",
                     "category_ai_value", "review_state"),
    "transactions.csv": ("record_id", "image_id", "ordinal", "transaction_type", "type_source",
                         "type_ai_value", "review_state"),
    "cards.csv": ("record_id", "image_id", "ordinal", "card_number", "card_role", "role_source",
                  "card_visibility", "identifier_form", "review_state"),
    "accounts.csv": ("record_id", "image_id", "ordinal", "account_number", "iban",
                     "account_kind", "account_role", "role_source", "account_visibility",
                     "identifier_form", "review_state"),
    "fields.csv": ("field_id", "record_id", "image_id", "record_kind", "name", "status",
                   "ai_value", "user_value", "effective_value", "source", "version",
                   "findings", "review_state", "identifier_form"),
    "usage.csv": ("image_id", "job_id", "pass", "attempt", "outcome", "input_tokens",
                  "output_tokens", "total_tokens", "estimated_cost_usd", "currency",
                  "usage_available"),
}  # fmt: skip


def _decrypt_json(reader: Reader, image_id: str, column: str, job_id: str, sealed: object) -> Any:
    text = reader.open(image_id, "correction_results", column, job_id, sealed)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        raise StorageError("value damaged") from None


def _review_state(conn: sqlite3.Connection, user_key: str, kind: str, subject: str) -> str:
    row = conn.execute(
        "SELECT state FROM review_states WHERE subject_type = ? AND subject_id = ?"
        " AND user_key = ?",
        (kind, subject, user_key),
    ).fetchone()
    return str(row[0]) if row else "unreviewed"


def collect(
    vault: Vault,
    user_key: str,
    selection: Selection,
    *,
    parts: Sequence[str],
    full_numbers: bool,
    exported_at: float,
) -> ExportData:
    conn = vault.conn
    reader = Reader(vault, user_key)
    service = ReviewService(vault)
    ids = _Ids()
    want = set(parts) | {"records"}
    tables: dict[str, list[list[object]]] = {name: [] for name in _TABLE_HEADERS}
    images_out: list[Json] = []
    files: list[tuple[str, str, str]] = []

    def ident(name: str, value: str | None) -> tuple[str | None, bool]:
        if value is None or full_numbers or not is_identifier(name):
            return value, False
        return mask_identifier(value), True

    for image_id in selection.image_ids:
        row = conn.execute(
            "SELECT id, received_at, source, format, width, height FROM images"
            " WHERE id = ? AND user_key = ? AND deleted_at IS NULL",
            (image_id, user_key),
        ).fetchone()
        if row is None:
            raise StorageError("selected image no longer available")
        img = ids("img", image_id)
        ext = _IMAGE_EXT.get(str(row[3] or "").casefold(), "bin")
        image_file = original_file = None
        if "images" in want:
            image_file = f"images/{img}.{ext}"
            files.append((image_id, "prepared", image_file))
        if "originals" in want:
            original_file = f"images/original/{img}.{ext}"
            files.append((image_id, "original", original_file))
        jobs = conn.execute(
            "SELECT j.id, j.stage, j.status, j.pass1_state, j.pass2_state, j.technical_reason,"
            " j.queued_at, j.finished_at, j.requested_by, c.prompt_version FROM processing_jobs j"
            " LEFT JOIN correction_results c ON c.job_id = j.id AND c.user_key = j.user_key"
            " WHERE j.image_id = ? AND j.user_key = ? ORDER BY j.queued_at, j.id",
            (image_id, user_key),
        ).fetchall()
        latest_state = job_state(str(jobs[-1][1]), str(jobs[-1][2])) if jobs else None
        categories = sorted({
            str(r[0]) for r in conn.execute(
                "SELECT value FROM classifications WHERE image_id = ? AND user_key = ?"
                " AND dimension = 'receipt_category' AND is_current = 1",
                (image_id, user_key)).fetchall()})  # fmt: skip
        image_review = _review_state(conn, user_key, "image", image_id)
        entry: Json = {
            "id": img, "received_at": _iso(row[1]), "source": row[2], "format": row[3],
            "width": row[4], "height": row[5], "categories": categories,
            "review_state": image_review, "image_file": image_file,
            "original_file": original_file,
        }  # fmt: skip
        tables["images.csv"].append([img, _iso(row[1]), row[2], row[3], row[4], row[5],
                                     ";".join(categories), image_review, latest_state,
                                     image_file, original_file])  # fmt: skip
        if "processing" in want:
            entry["jobs"] = [
                {"id": ids("job", str(j[0])), "state": job_state(str(j[1]), str(j[2])),
                 "pass1": j[3], "pass2": j[4], "technical_reason": j[5],
                 "queued_at": _iso(j[6]), "finished_at": _iso(j[7]), "requested_by": j[8],
                 "prompt_version": j[9]}
                for j in jobs
            ]  # fmt: skip
        text_row = conn.execute(
            "SELECT t.job_id, t.raw_text FROM extraction_texts t JOIN processing_jobs j"
            " ON j.id = t.job_id AND j.user_key = t.user_key WHERE j.image_id = ?"
            " AND t.user_key = ? ORDER BY t.received_at DESC LIMIT 1",
            (image_id, user_key),
        ).fetchone()
        if "raw" in want:
            entry["pass1"] = None if text_row is None else {
                "job_id": ids("job", str(text_row[0])), "source": "ai_pass1",
                "raw_text": reader.open(image_id, "extraction_texts", "raw_text",
                                        str(text_row[0]), text_row[1]),
            }  # fmt: skip
        if "corrected" in want:
            entry["pass2"] = None
            if text_row is not None:
                job = str(text_row[0])
                corr = conn.execute(
                    "SELECT corrected_text, corrections_json, uncertain_json, suspicious_json,"
                    " status, prompt_version FROM correction_results WHERE job_id = ?"
                    " AND user_key = ?",
                    (job, user_key),
                ).fetchone()
                if corr is not None:
                    entry["pass2"] = {
                        "job_id": ids("job", job), "source": "ai_pass2", "status": corr[4],
                        "prompt_version": corr[5],
                        "corrected_text": reader.open(image_id, "correction_results",
                                                      "corrected_text", job, corr[0]),
                        "corrections": _decrypt_json(reader, image_id, "corrections_json",
                                                     job, corr[1]),
                        "uncertain": _decrypt_json(reader, image_id, "uncertain_json", job,
                                                   corr[2]),
                        "suspicious_numbers": _decrypt_json(reader, image_id,
                                                            "suspicious_json", job, corr[3]),
                    }  # fmt: skip
        wanted = selection.records.get(image_id)
        records_out: list[Json] = []
        field_names: dict[str, str] = {}
        for rid, kind, ordinal in conn.execute(
            "SELECT id, kind, ordinal FROM records WHERE image_id = ? AND user_key = ?"
            " AND deleted_at IS NULL ORDER BY ordinal, id",
            (image_id, user_key),
        ).fetchall():
            if wanted is not None and rid not in wanted:
                continue
            rec = ids("rec", str(rid))
            classes = service.classifications(user_key, str(rid))
            cls = {d: {"value": c.value, "source": c.source, "ai_value": c.ai_value}
                   for d, c in sorted(classes.items())}  # fmt: skip
            rec_review = _review_state(conn, user_key, "record", str(rid))
            fields_out: list[Json] = []
            values: dict[str, str | None] = {}
            masked_any = False
            for fid, name, status in conn.execute(
                "SELECT id, name, field_status FROM extracted_fields WHERE record_id = ?"
                " AND user_key = ? ORDER BY rowid",
                (rid, user_key),
            ).fetchall():
                view = service.field_view(user_key, str(fid))
                fld = ids("fld", str(fid))
                field_names[str(fid)] = str(name)
                current, ai = view.current, view.ai
                ai_value, masked = ident(name, ai.value)
                user_value = ident(name, current.value)[0] if current.source == "user" else None
                effective = ident(name, current.value)[0]
                masked_any = masked_any or masked
                values[str(name)] = effective
                stored = conn.execute(
                    "SELECT kind FROM validation_findings WHERE field_id = ? AND user_key = ?",
                    (fid, user_key),
                ).fetchall()
                findings = sorted({str(k) for (k,) in stored} | set(view.findings))
                review_state = _review_state(conn, user_key, "field", str(fid))
                form = "masked" if masked else ("full" if is_identifier(name) else "")
                item: Json = {
                    "id": fld, "name": name, "status": status, "ai_value": ai_value,
                    "user_value": user_value, "effective_value": effective,
                    "source": current.source, "version": current.version,
                    "findings": findings, "review_state": review_state,
                }  # fmt: skip
                if form:
                    item["identifier_form"] = form
                if "versions" in want:
                    item["versions"] = [
                        {"version": v.version, "value": ident(name, v.value)[0],
                         "source": v.source, "actor": v.actor,
                         "created_at": _iso(v.created_at), "supersedes": v.supersedes,
                         "restores": v.restores}
                        for v in view.versions
                    ]  # fmt: skip
                fields_out.append(item)
                tables["fields.csv"].append([
                    fld, rec, img, kind, name, status, ai_value, user_value, effective,
                    current.source, current.version, ";".join(findings), review_state, form,
                ])  # fmt: skip
            form = "masked" if masked_any else "full"
            c = {d: v for d, v in cls.items()}
            if kind == "receipt":
                rc = c.get("receipt_category", {})
                tables["receipts.csv"].append([rec, img, ordinal, rc.get("value"),
                                               rc.get("source"), rc.get("ai_value"),
                                               rec_review])  # fmt: skip
            elif kind == "transaction":
                tc = c.get("transaction_type", {})
                tables["transactions.csv"].append([rec, img, ordinal, tc.get("value"),
                                                   tc.get("source"), tc.get("ai_value"),
                                                   rec_review])  # fmt: skip
            elif kind == "card":
                role = c.get("card_role", {})
                tables["cards.csv"].append([
                    rec, img, ordinal, values.get("card_number"), role.get("value"),
                    role.get("source"), c.get("card_visibility", {}).get("value"), form,
                    rec_review,
                ])  # fmt: skip
            elif kind == "account":
                role = c.get("account_role", {})
                tables["accounts.csv"].append([
                    rec, img, ordinal, values.get("account_number"), values.get("iban"),
                    c.get("account_kind", {}).get("value"), role.get("value"),
                    role.get("source"), c.get("account_visibility", {}).get("value"), form,
                    rec_review,
                ])  # fmt: skip
            records_out.append({"id": rec, "kind": kind, "ordinal": ordinal,
                                "classifications": cls, "review_state": rec_review,
                                "fields": fields_out})  # fmt: skip
        entry["records"] = records_out
        if "review" in want:
            audit = []
            for e in service.audit_trail(user_key, image_id):
                name = field_names.get(e.subject_id) if e.subject_type == "field" else None
                old, new = e.old_value, e.new_value
                if name is not None:
                    old, new = ident(name, old)[0], ident(name, new)[0]
                elif e.subject_type == "field":
                    continue  # a field outside the selection
                prefix = {"image": "img", "record": "rec", "field": "fld"}.get(e.subject_type)
                subject = ids.known(prefix, e.subject_id) if prefix else None
                if subject is None:
                    continue  # a subject outside the selection
                audit.append({"subject_type": e.subject_type, "subject_id": subject,
                              "action": e.action, "old_value": old, "new_value": new,
                              "at": _iso(e.at)})  # fmt: skip
            entry["review"] = {"state": image_review, "audit": audit}
        if "usage" in want:
            usage = []
            for u in conn.execute(
                "SELECT u.job_id, u.pass, u.attempt, u.outcome, u.input_tokens,"
                " u.output_tokens, u.total_tokens, u.estimated_cost_micro, u.currency,"
                " u.usage_available FROM token_usage u JOIN processing_jobs j ON j.id = u.job_id"
                " AND j.user_key = u.user_key WHERE j.image_id = ? AND u.user_key = ?"
                " ORDER BY u.created_at, u.attempt",
                (image_id, user_key),
            ).fetchall():
                cost = None if u[7] is None else u[7] / 1_000_000
                job = ids("job", str(u[0]))
                usage.append({"job_id": job, "pass": u[1], "attempt": u[2], "outcome": u[3],
                              "input_tokens": u[4], "output_tokens": u[5],
                              "total_tokens": u[6], "estimated_cost_usd": cost,
                              "currency": u[8], "usage_available": bool(u[9])})  # fmt: skip
                tables["usage.csv"].append([img, job, u[1], u[2], u[3], u[4], u[5], u[6],
                                            None if cost is None else f"{cost:.6f}", u[8],
                                            bool(u[9])])  # fmt: skip
            entry["usage"] = usage
        images_out.append(entry)
    counts = {
        "images": len(images_out),
        "records": sum(len(i["records"]) for i in images_out),
        "fields": len(tables["fields.csv"]),
        "image_files": len(files),
    }
    document = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": _iso(exported_at),
        "identifiers": "full" if full_numbers else "masked",
        "images": images_out,
    }
    included = {n: (_TABLE_HEADERS[n], rows) for n, rows in tables.items()
                if n != "usage.csv" or "usage" in want}  # fmt: skip
    return ExportData(document, included, files, counts)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def package(
    data: ExportData,
    image_bytes: dict[str, bytes],
    *,
    manifest_extra: Json,
    max_bytes: int,
) -> bytes:
    """The ZIP file. ``image_bytes`` maps a ZIP path to the decrypted image. Raises
    :class:`ExportTooLargeError` when the package would exceed ``max_bytes``."""
    entries: list[tuple[str, bytes]] = [
        ("records.json", json.dumps(data.document, ensure_ascii=False, indent=2).encode("utf-8")),
    ]
    for name, (header, rows) in data.tables.items():
        entries.append((name, csv_bytes(header, rows)))
    for _, _, path in data.images:
        entries.append((path, image_bytes[path]))
    entries.append(("README_FA.txt", README_FA.encode("utf-8")))
    manifest = {
        **manifest_extra,
        "schema_version": SCHEMA_VERSION,
        "exported_at": data.document["exported_at"],
        "identifiers": data.document["identifiers"],
        "counts": data.counts,
        "csv": {
            "encoding": "UTF-8 with BOM", "line_end": "CRLF",
            "formula_neutralisation": "cells starting with = + @ tab, carriage return or -"
            " not followed by a digit are prefixed with ' in CSV files only;"
            " records.json is exact",
        },
        "files": {name: {"sha256": sha256(body), "bytes": len(body)} for name, body in entries},
    }  # fmt: skip
    manifest_body = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    entries.append(("manifest.json", manifest_body))
    if sum(len(b) for _, b in entries) > max_bytes:
        raise ExportTooLargeError("export too large")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, body in entries:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = (zipfile.ZIP_STORED if name.startswith("images/")
                                  else zipfile.ZIP_DEFLATED)  # fmt: skip
            info.external_attr = 0o600 << 16
            zf.writestr(info, body)
    if out.tell() > max_bytes:
        raise ExportTooLargeError("export too large")
    return out.getvalue()


class ExportTooLargeError(StorageError):
    """The package exceeds the size cap."""
