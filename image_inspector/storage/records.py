"""Persistence of pass-2 results (Plan §10; P9).

Everything for one job is written in **one transaction**: the correction result, the
records with their subtypes, the extracted fields with version 1 in ``field_versions``,
the AI and validation classifications, the quality assessment, the validation findings
and the review states. Content columns are AES-GCM sealed under the image key with an
AAD that binds (account, image, table, column, row) like the pass-1 text. Nothing here
updates the pass-1 text or any earlier row (``correction_results`` is immutable).
"""

import json
import secrets
from dataclasses import dataclass
from typing import Final

from image_inspector.crypto import aead
from image_inspector.errors import ErrorCode, StorageError
from image_inspector.review.schema import ReviewOutput
from image_inspector.review.validate import Validation
from image_inspector.storage.vault import Vault, content_aad

ACTOR_AI: Final[str] = "ai"

# Technical failure reasons (Plan §5.5); never reported as image quality.
TECHNICAL_REASONS: Final[dict[ErrorCode, str]] = {
    ErrorCode.VISION_AUTH: "api_auth",
    ErrorCode.VISION_BALANCE: "api_balance",
    ErrorCode.VISION_RATE_LIMITED: "api_rate_limit",
    ErrorCode.VISION_TIMEOUT: "api_timeout",
    ErrorCode.VISION_NETWORK: "api_network",
    ErrorCode.VISION_UNAVAILABLE: "api_unavailable",
    ErrorCode.PROVIDER_PAUSED: "api_unavailable",
    ErrorCode.VISION_REFUSED: "api_refused",
    ErrorCode.VISION_REJECTED: "api_refused",
    ErrorCode.VISION_IMAGE_TOO_LARGE: "api_refused",
    ErrorCode.VISION_BAD_RESPONSE: "api_bad_response",
    ErrorCode.VISION_NOT_CONFIGURED: "api_not_configured",
}


def technical_reason(code: ErrorCode) -> str:
    return TECHNICAL_REASONS.get(code, "api_unavailable")


@dataclass
class RecordStore:
    vault: Vault

    def _seal(self, account: str, key: bytes, image_id: str, table: str, column: str,
              row_id: str, value: str | None) -> bytes | None:  # fmt: skip
        if value is None:
            return None
        sealed: bytes = aead.seal(
            key, value.encode("utf-8"), content_aad(account, image_id, table, column, row_id)
        )
        return sealed

    def _open(self, account: str, key: bytes, image_id: str, table: str, column: str,
              row_id: str, sealed: bytes | None) -> str | None:  # fmt: skip
        if sealed is None:
            return None
        try:
            plain: bytes = aead.open_sealed(
                key, bytes(sealed), content_aad(account, image_id, table, column, row_id)
            )
        except aead.CryptoError:
            raise StorageError("record damaged") from None
        return plain.decode("utf-8")

    def store_review(
        self, user_key: str, job_id: str, review: ReviewOutput, check: Validation,
        *, prompt_version: str,
    ) -> list[str]:  # fmt: skip
        """Persist a usable pass-2 result. Returns the record IDs in ordinal order."""
        vault = self.vault
        image_id = vault._job_image(user_key, job_id)
        account, key = vault.keys.image_key(user_key, image_id)
        now = vault.clock.now()

        def seal(table: str, column: str, row_id: str, value: str | None) -> bytes | None:
            return self._seal(account, key, image_id, table, column, row_id, value)

        corrections = json.dumps(
            [{"original": c.original, "corrected": c.corrected, "kind": c.kind,
              "reason": c.reason} for c in review.corrections],
            ensure_ascii=False,
        )  # fmt: skip
        uncertain = json.dumps(list(review.uncertain), ensure_ascii=False)
        suspicious = json.dumps(
            [{"value": s.value, "reason": s.reason} for s in review.suspicious]
            + [{"value": f.value, "reason": f.kind} for f in check.findings if f.value],
            ensure_ascii=False,
        )
        record_ids = [secrets.token_hex(16) for _ in review.records]
        with vault._tx() as conn:
            conn.execute(
                "INSERT INTO correction_results (job_id, user_key, corrected_text,"
                " corrections_json, uncertain_json, suspicious_json, prompt_version, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'ok')",
                (job_id, user_key,
                 seal("correction_results", "corrected_text", job_id, review.corrected_text),
                 seal("correction_results", "corrections_json", job_id, corrections),
                 seal("correction_results", "uncertain_json", job_id, uncertain),
                 seal("correction_results", "suspicious_json", job_id, suspicious),
                 prompt_version),
            )  # fmt: skip
            receipt_id = next(
                (rid for rid, r in zip(record_ids, review.records, strict=True)
                 if r.kind == "receipt"), None,
            )  # fmt: skip
            transaction_id = next(
                (rid for rid, r in zip(record_ids, review.records, strict=True)
                 if r.kind == "transaction"), None,
            )  # fmt: skip
            for rid, record in zip(record_ids, review.records, strict=True):
                conn.execute(
                    "INSERT INTO records (id, user_key, image_id, job_id, kind, ordinal)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (rid, user_key, image_id, job_id, record.kind, record.ordinal),
                )
                self._subtype(conn, rid, user_key, record, receipt_id, transaction_id, seal)
                for f in record.fields:
                    fid = secrets.token_hex(16)
                    normal = None
                    if f.value is not None:
                        from image_inspector.review.validate import ascii_digits

                        normal = ascii_digits(f.value)  # digits to ASCII, masks kept
                    conn.execute(
                        "INSERT INTO extracted_fields (id, user_key, record_id, name, raw_value,"
                        " normalized_value, field_status, source_check, evidence)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (fid, user_key, rid, f.name,
                         seal("extracted_fields", "raw_value", fid, f.value),
                         seal("extracted_fields", "normalized_value", fid, normal),
                         f.status, check.source_checks.get((record.ordinal, f.name)),
                         seal("extracted_fields", "evidence", fid, f.evidence)),
                    )  # fmt: skip
                    conn.execute(
                        "INSERT INTO field_versions (field_id, user_key, version, value, source,"
                        " actor, created_at) VALUES (?, ?, 1, ?, 'ai_pass2', ?, ?)",
                        (fid, user_key, seal("field_versions", "value", f"{fid}:1", f.value),
                         ACTOR_AI, now),
                    )  # fmt: skip
                    for kind in check.field_findings(record.ordinal, f.name):
                        conn.execute(
                            "INSERT INTO validation_findings (id, user_key, record_id,"
                            " field_id, kind) VALUES (?, ?, ?, ?, ?)",
                            (secrets.token_hex(16), user_key, rid, fid, kind),
                        )
                    needs = f.status in ("partial", "unreadable") or bool(
                        check.field_findings(record.ordinal, f.name)
                    )
                    self._review_state(conn, "field", fid, user_key, image_id, needs, now)
                for finding in check.findings:
                    if finding.record == record.ordinal and finding.field is None:
                        conn.execute(
                            "INSERT INTO validation_findings (id, user_key, record_id,"
                            " field_id, kind) VALUES (?, ?, ?, NULL, ?)",
                            (secrets.token_hex(16), user_key, rid, finding.kind),
                        )
                for dim, value in record.classification.items():
                    # The AI value is kept; a validation override becomes the current one.
                    override = check.overrides.get((record.ordinal, dim))
                    ai_id = self._classify(conn, user_key, image_id, rid, dim, value,
                                           "ai_pass2", now, current=override is None)  # fmt: skip
                    if override is not None:
                        self._classify(conn, user_key, image_id, rid, dim, override, "validation",
                                       now, current=True, supersedes=ai_id)  # fmt: skip
                record_needs = any(f.record == record.ordinal for f in check.findings) or any(
                    f.status in ("partial", "unreadable") for f in record.fields
                )
                self._review_state(conn, "record", rid, user_key, image_id, record_needs, now)
            conn.execute(
                "INSERT INTO quality_assessments (job_id, user_key, processing_status,"
                " technical_reason) VALUES (?, ?, ?, NULL)",
                (job_id, user_key, review.quality.processing_status),
            )
            for issue in review.quality.issues:
                conn.execute(
                    "INSERT INTO quality_issues (job_id, user_key, issue, source)"
                    " VALUES (?, ?, ?, 'ai_pass2')",
                    (job_id, user_key, issue),
                )
            for finding in check.findings:
                if finding.record is None:  # findings on the corrected text
                    pass  # kept in suspicious_json (no record to attach to)
            self._review_state(conn, "image", image_id, user_key, image_id,
                               check.manual_review, now)  # fmt: skip
        return record_ids

    @staticmethod
    def _subtype(conn: object, rid: str, user_key: str, record: object, receipt_id: str | None,
                 transaction_id: str | None, seal: object) -> None:  # fmt: skip
        from image_inspector.review.schema import Record

        assert isinstance(record, Record)  # noqa: S101 - internal call
        execute = conn.execute  # type: ignore[attr-defined]
        if record.kind == "receipt":
            execute("INSERT INTO receipts (record_id, user_key) VALUES (?, ?)", (rid, user_key))
        elif record.kind == "transaction":
            execute(
                "INSERT INTO transactions (record_id, user_key, receipt_id) VALUES (?, ?, ?)",
                (rid, user_key, receipt_id),
            )
        elif record.kind == "card":
            card = record.field("card_number")
            execute(
                "INSERT INTO cards (record_id, user_key, card_number, receipt_id, transaction_id)"
                " VALUES (?, ?, ?, ?, ?)",
                (rid, user_key, seal("cards", "card_number", rid, card.value if card else None),  # type: ignore[operator]
                 receipt_id, transaction_id),
            )  # fmt: skip
        else:
            number, iban = record.field("account_number"), record.field("iban")
            execute(
                "INSERT INTO accounts (record_id, user_key, account_number, iban, receipt_id,"
                " transaction_id) VALUES (?, ?, ?, ?, ?, ?)",
                (rid, user_key,
                 seal("accounts", "account_number", rid, number.value if number else None),  # type: ignore[operator]
                 seal("accounts", "iban", rid, iban.value if iban else None),  # type: ignore[operator]
                 receipt_id, transaction_id),
            )  # fmt: skip

    @staticmethod
    def _classify(conn: object, user_key: str, image_id: str, rid: str, dim: str, value: str,
                  source: str, now: float, *, current: bool,
                  supersedes: str | None = None) -> str:  # fmt: skip
        cid = secrets.token_hex(16)
        conn.execute(  # type: ignore[attr-defined]
            "INSERT INTO classifications (id, user_key, image_id, subject_type, subject_id,"
            " dimension, value, source, confidence, confidence_kind, is_current, supersedes_id,"
            " created_at) VALUES (?, ?, ?, 'record', ?, ?, ?, ?, NULL, 'unavailable', ?, ?, ?)",
            (cid, user_key, image_id, rid, dim, value, source, int(current), supersedes, now),
        )
        return cid

    @staticmethod
    def _review_state(conn: object, subject_type: str, subject_id: str, user_key: str,
                      image_id: str, needs: bool, now: float) -> None:  # fmt: skip
        conn.execute(  # type: ignore[attr-defined]
            "INSERT INTO review_states (subject_type, subject_id, user_key, image_id, state,"
            " manual_review_required, updated_at) VALUES (?, ?, ?, ?, 'unreviewed', ?, ?)"
            " ON CONFLICT(subject_type, subject_id) DO UPDATE SET"
            " manual_review_required ="
            " MAX(manual_review_required, excluded.manual_review_required),"
            " updated_at = excluded.updated_at",
            (subject_type, subject_id, user_key, image_id, int(needs), now),
        )

    def store_review_failure(
        self, user_key: str, job_id: str, *, status: str, reason: str, prompt_version: str
    ) -> None:
        """Pass 2 failed or was unusable (Plan §3.4): Section 1 stays; no categories are
        invented; the image is flagged for manual review with a technical reason."""
        vault = self.vault
        image_id = vault._job_image(user_key, job_id)
        account, key = vault.keys.image_key(user_key, image_id)
        empty = {
            col: self._seal(account, key, image_id, "correction_results", col, job_id, val)
            for col, val in (("corrected_text", ""), ("corrections_json", "[]"),
                             ("uncertain_json", "[]"), ("suspicious_json", "[]"))
        }  # fmt: skip
        now = vault.clock.now()
        with vault._tx() as conn:
            conn.execute(
                "INSERT INTO correction_results (job_id, user_key, corrected_text,"
                " corrections_json, uncertain_json, suspicious_json, prompt_version, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, user_key, empty["corrected_text"], empty["corrections_json"],
                 empty["uncertain_json"], empty["suspicious_json"], prompt_version, status),
            )  # fmt: skip
            conn.execute(
                "INSERT INTO quality_assessments (job_id, user_key, processing_status,"
                " technical_reason) VALUES (?, ?, 'processing_failed', ?)",
                (job_id, user_key, reason),
            )
            self._review_state(conn, "image", image_id, user_key, image_id, True, now)

    def read_correction(self, user_key: str, job_id: str) -> tuple[str, str] | None:
        """(status, corrected text) of a job's pass 2, or None if it never ran."""
        vault = self.vault
        image_id = vault._job_image(user_key, job_id)
        row = vault.conn.execute(
            "SELECT status, corrected_text FROM correction_results"
            " WHERE job_id = ? AND user_key = ?",
            (job_id, user_key),
        ).fetchone()
        if row is None:
            return None
        account, key = vault.keys.image_key(user_key, image_id)
        text = self._open(account, key, image_id, "correction_results", "corrected_text",
                          job_id, row[1])  # fmt: skip
        return str(row[0]), text or ""
