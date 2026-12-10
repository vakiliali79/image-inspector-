"""Manual editing, review marks and the audit trail (Plan §21, §6; P10).

Domain services used by the API (P11). Every function:

* is scoped by ``user_key``: every row is loaded and written by ``(id, user_key)``; an ID
  of another user is indistinguishable from a missing one (:class:`NotFoundError`);
* is append-only: a field edit or restore appends a ``field_versions`` row, a
  classification edit appends a ``classifications`` row, every action appends an
  ``audit_events`` row; version 1 (the AI value) is never changed or removed;
* runs in one transaction, so a crash leaves the previous version current;
* never blocks or changes a user value because of a validation finding;
* has **no financial side effect**: nothing here creates, posts, confirms or settles a
  transaction (the public functions are an allow-list, checked by a test).

Content-bearing values (field values, old and new audit values) are sealed with the
image key, the AAD binding (account, image, table, column, row).
"""

import json
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Final, Literal

from image_inspector.crypto import aead
from image_inspector.errors import StorageError
from image_inspector.review.schema import DIMENSIONS, KIND_DIMENSIONS
from image_inspector.review.validate import ascii_digits, iban_ok, luhn_ok
from image_inspector.storage.vault import Vault, content_aad

MAX_VALUE_CHARS: Final[int] = 2_000

Mark = Literal["reviewed", "incorrect", "uncertain", "unreadable"]
MARK_STATES: Final[dict[str, tuple[str, str]]] = {
    "reviewed": ("reviewed", "mark_reviewed"),
    "incorrect": ("flagged_incorrect", "flag_incorrect"),
    "uncertain": ("marked_uncertain", "mark_uncertain"),
    "unreadable": ("marked_unreadable", "mark_unreadable"),
}
DIMENSION_ACTIONS: Final[dict[str, str]] = {
    "receipt_category": "correct_category",
    "transaction_type": "correct_type",
    "card_role": "change_role",
    "account_role": "change_role",
    "account_kind": "correct_kind",
    "card_visibility": "correct_visibility",
    "account_visibility": "correct_visibility",
}

# The public operations of this module. A test asserts this is the complete list and that
# none of them is a financial operation (Plan §13, §21).
PUBLIC_OPERATIONS: Final[tuple[str, ...]] = (
    "field_view", "edit_field", "undo_field", "restore_field", "classifications",
    "set_classification", "restore_ai_classification", "mark", "review_queue",
    "needs_review_count", "audit_trail",
)  # fmt: skip


class NotFoundError(StorageError):
    """No such object for this user (also for another user's object)."""


class ConflictError(StorageError):
    """The field changed since the caller read it (optimistic versioning)."""


class InvalidValueError(StorageError):
    """A value outside the allowed set or size."""


@dataclass(frozen=True)
class Version:
    version: int
    value: str | None
    source: str
    actor: str
    created_at: float
    supersedes: int | None
    restores: int | None


@dataclass(frozen=True)
class FieldView:
    field_id: str
    record_id: str
    image_id: str
    name: str
    status: str
    versions: tuple[Version, ...]
    findings: tuple[str, ...]

    @property
    def current(self) -> Version:
        return self.versions[-1]

    @property
    def ai(self) -> Version:
        return self.versions[0]


@dataclass(frozen=True)
class Classification:
    dimension: str
    value: str
    source: str
    ai_value: str | None


@dataclass(frozen=True)
class AuditEntry:
    id: int
    subject_type: str
    subject_id: str
    action: str
    old_value: str | None
    new_value: str | None
    at: float


def user_value_findings(name: str, value: str | None) -> tuple[str, ...]:
    """The deterministic checks of Plan §4.2 on a user-entered value. Shown, never
    blocking and never changing the value."""
    if not value:
        return ()
    compact = "".join(ch for ch in ascii_digits(value) if not ch.isspace() and ch != "-")
    if "*" in compact:
        return ()
    if name == "card_number" and compact.isdigit():
        if len(compact) != 16:
            return ("digit_count",)
        return () if luhn_ok(compact) else ("luhn_fail",)
    if name == "iban":
        upper = compact.upper()
        if len(upper) != 26 or not upper.startswith("IR") or not upper[2:].isdigit():
            return ("digit_count",)
        return () if iban_ok(upper) else ("iban_fail",)
    return ()


@dataclass
class ReviewService:
    vault: Vault

    # ------------------------------------------------------------------ crypto helpers

    def _key(self, user_key: str, image_id: str) -> tuple[str, bytes]:
        return self.vault.keys.image_key(user_key, image_id)

    @staticmethod
    def _seal(key: tuple[str, bytes], image_id: str, table: str, column: str, row: str,
              value: str | None) -> bytes | None:  # fmt: skip
        if value is None:
            return None
        sealed: bytes = aead.seal(
            key[1], value.encode("utf-8"), content_aad(key[0], image_id, table, column, row)
        )
        return sealed

    @staticmethod
    def _open(key: tuple[str, bytes], image_id: str, table: str, column: str, row: str,
              sealed: bytes | None) -> str | None:  # fmt: skip
        if sealed is None:
            return None
        try:
            plain: bytes = aead.open_sealed(
                key[1], bytes(sealed), content_aad(key[0], image_id, table, column, row)
            )
        except aead.CryptoError:
            raise StorageError("value damaged") from None
        return plain.decode("utf-8")

    # ------------------------------------------------------------------ loading

    def _field_row(self, conn: sqlite3.Connection, user_key: str, field_id: str
                   ) -> tuple[str, str, str, str, str]:  # fmt: skip
        row = conn.execute(
            "SELECT f.record_id, r.image_id, f.name, f.field_status, r.kind"
            " FROM extracted_fields f"
            " JOIN records r ON r.id = f.record_id AND r.user_key = f.user_key"
            " JOIN images i ON i.id = r.image_id AND i.user_key = r.user_key"
            " WHERE f.id = ? AND f.user_key = ? AND i.deleted_at IS NULL AND r.deleted_at IS NULL",
            (field_id, user_key),
        ).fetchone()
        if row is None:
            raise NotFoundError("field not found")
        return str(row[0]), str(row[1]), str(row[2]), str(row[3]), str(row[4])

    def _record_row(self, conn: sqlite3.Connection, user_key: str, record_id: str
                    ) -> tuple[str, str]:  # fmt: skip
        row = conn.execute(
            "SELECT r.image_id, r.kind FROM records r JOIN images i"
            " ON i.id = r.image_id AND i.user_key = r.user_key"
            " WHERE r.id = ? AND r.user_key = ? AND i.deleted_at IS NULL AND r.deleted_at IS NULL",
            (record_id, user_key),
        ).fetchone()
        if row is None:
            raise NotFoundError("record not found")
        return str(row[0]), str(row[1])

    def _image_active(self, conn: sqlite3.Connection, user_key: str, image_id: str) -> None:
        row = conn.execute(
            "SELECT 1 FROM images WHERE id = ? AND user_key = ? AND deleted_at IS NULL",
            (image_id, user_key),
        ).fetchone()
        if row is None:
            raise NotFoundError("image not found")

    def _versions(self, conn: sqlite3.Connection, user_key: str, field_id: str,
                  image_id: str) -> tuple[Version, ...]:  # fmt: skip
        key = self._key(user_key, image_id)
        rows = conn.execute(
            "SELECT version, value, source, actor, created_at, supersedes_version,"
            " restores_version FROM field_versions WHERE field_id = ? AND user_key = ?"
            " ORDER BY version",
            (field_id, user_key),
        ).fetchall()
        return tuple(
            Version(
                version=int(r[0]),
                value=self._open(key, image_id, "field_versions", "value", f"{field_id}:{r[0]}",
                                 r[1]),
                source=str(r[2]), actor=str(r[3]), created_at=float(r[4]),
                supersedes=r[5], restores=r[6],
            )
            for r in rows
        )  # fmt: skip

    def _audit(self, conn: sqlite3.Connection, user_key: str, image_id: str,
               subject_type: str, subject_id: str, action: str, old: str | None,
               new: str | None) -> None:  # fmt: skip
        key = self._key(user_key, image_id)
        next_id = int(conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM audit_events")
                      .fetchone()[0])  # fmt: skip
        row = str(next_id)
        conn.execute(
            "INSERT INTO audit_events (id, user_key, image_id, subject_type, subject_id, action,"
            " old_value, new_value, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (next_id, user_key, image_id, subject_type, subject_id, action,
             self._seal(key, image_id, "audit_events", "old_value", row, old),
             self._seal(key, image_id, "audit_events", "new_value", row, new),
             self.vault.clock.now()),
        )  # fmt: skip

    # ------------------------------------------------------------------ fields

    def field_view(self, user_key: str, field_id: str) -> FieldView:
        conn = self.vault.conn
        record_id, image_id, name, status, _ = self._field_row(conn, user_key, field_id)
        versions = self._versions(conn, user_key, field_id, image_id)
        if not versions:
            raise NotFoundError("field has no versions")
        return FieldView(field_id, record_id, image_id, name, status, versions,
                         user_value_findings(name, versions[-1].value)
                         if versions[-1].source == "user" else ())  # fmt: skip

    def _append(self, user_key: str, field_id: str, *, value: str | None, source: str,
                expected_version: int, restores: int | None, action: str) -> FieldView:  # fmt: skip
        if value is not None and len(value) > MAX_VALUE_CHARS:
            raise InvalidValueError("value too long")
        vault = self.vault
        with vault._tx() as conn:
            record_id, image_id, name, _, _ = self._field_row(conn, user_key, field_id)
            current = conn.execute(
                "SELECT MAX(version) FROM field_versions WHERE field_id = ? AND user_key = ?",
                (field_id, user_key),
            ).fetchone()[0]
            if current is None or int(current) != expected_version:
                raise ConflictError("field changed")
            old = self._versions(conn, user_key, field_id, image_id)[-1].value
            new_version = int(current) + 1
            key = self._key(user_key, image_id)
            conn.execute(
                "INSERT INTO field_versions (field_id, user_key, version, value, source, actor,"
                " created_at, supersedes_version, restores_version)"
                " VALUES (?, ?, ?, ?, ?, 'user', ?, ?, ?)",
                (field_id, user_key, new_version,
                 self._seal(key, image_id, "field_versions", "value",
                            f"{field_id}:{new_version}", value),
                 source, vault.clock.now(), int(current), restores),
            )  # fmt: skip
            vault._fault("edit_after_version")
            self._audit(conn, user_key, image_id, "field", field_id, action, old, value)
            for kind in user_value_findings(name, value) if source == "user" else ():
                conn.execute(
                    "INSERT INTO validation_findings (id, user_key, record_id, field_id, kind)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (secrets.token_hex(16), user_key, record_id, field_id, kind),
                )
        return self.field_view(user_key, field_id)

    def edit_field(self, user_key: str, field_id: str, value: str | None,
                   *, expected_version: int) -> FieldView:  # fmt: skip
        """Append a user version. ``expected_version`` is the version the user edited
        (the second of two concurrent edits gets :class:`ConflictError`)."""
        return self._append(user_key, field_id, value=value, source="user",
                            expected_version=expected_version, restores=None,
                            action="edit_field")  # fmt: skip

    def restore_field(self, user_key: str, field_id: str, version: int,
                      *, expected_version: int) -> FieldView:  # fmt: skip
        """Restore any earlier version (the AI version 1 included) by appending a copy that
        points to it; the restored version keeps its source label."""
        view = self.field_view(user_key, field_id)
        target = next((v for v in view.versions if v.version == version), None)
        if target is None:
            raise NotFoundError("version not found")
        action = "restore_ai" if target.version == 1 else "restore_version"
        return self._append(user_key, field_id, value=target.value, source=target.source,
                            expected_version=expected_version, restores=version,
                            action=action)  # fmt: skip

    def undo_field(self, user_key: str, field_id: str, *, expected_version: int) -> FieldView:
        """Undo the latest change: restore the version it superseded (appended, audited)."""
        view = self.field_view(user_key, field_id)
        previous = view.current.supersedes
        if previous is None:
            raise NotFoundError("nothing to undo")
        return self.restore_field(user_key, field_id, int(previous),
                                  expected_version=expected_version)  # fmt: skip

    # ------------------------------------------------------------------ classifications

    def classifications(self, user_key: str, record_id: str) -> dict[str, Classification]:
        """The current value per dimension (exactly one current row each, Plan §6), with
        the AI value always reported beside it."""
        conn = self.vault.conn
        self._record_row(conn, user_key, record_id)
        rows = conn.execute(
            "SELECT dimension, value, source, is_current FROM classifications"
            " WHERE subject_type = 'record' AND subject_id = ? AND user_key = ? ORDER BY rowid",
            (record_id, user_key),
        ).fetchall()
        ai: dict[str, str] = {}
        current: dict[str, tuple[str, str]] = {}
        for dim, value, source, is_current in rows:
            if source == "ai_pass2" and dim not in ai:
                ai[dim] = str(value)
            if is_current:
                current[str(dim)] = (str(value), str(source))
        return {d: Classification(d, v, s, ai.get(d)) for d, (v, s) in current.items()}

    def set_classification(self, user_key: str, record_id: str, dimension: str,
                           value: str) -> Classification:  # fmt: skip
        vault = self.vault
        with vault._tx() as conn:
            image_id, kind = self._record_row(conn, user_key, record_id)
            if dimension not in KIND_DIMENSIONS.get(kind, ()):
                raise InvalidValueError("dimension not valid for this record")
            if value not in DIMENSIONS[dimension][0]:
                raise InvalidValueError("value not allowed")
            old = self._effective(conn, user_key, record_id, dimension)
            self._insert_class(conn, user_key, image_id, record_id, dimension, value, "user",
                               None)  # fmt: skip
            self._audit(conn, user_key, image_id, "record", record_id,
                        DIMENSION_ACTIONS[dimension], old, value)  # fmt: skip
        return self.classifications(user_key, record_id)[dimension]

    def restore_ai_classification(self, user_key: str, record_id: str,
                                  dimension: str) -> Classification:  # fmt: skip
        vault = self.vault
        with vault._tx() as conn:
            image_id, _ = self._record_row(conn, user_key, record_id)
            row = conn.execute(
                "SELECT id, value FROM classifications WHERE subject_type = 'record'"
                " AND subject_id = ? AND user_key = ? AND dimension = ? AND source = 'ai_pass2'"
                " ORDER BY rowid LIMIT 1",
                (record_id, user_key, dimension),
            ).fetchone()
            if row is None:
                raise NotFoundError("no AI value")
            old = self._effective(conn, user_key, record_id, dimension)
            self._insert_class(conn, user_key, image_id, record_id, dimension, str(row[1]),
                               "ai_pass2", str(row[0]))  # fmt: skip
            self._audit(conn, user_key, image_id, "record", record_id, "restore_ai", old,
                        str(row[1]))  # fmt: skip
        return self.classifications(user_key, record_id)[dimension]

    def _effective(self, conn: sqlite3.Connection, user_key: str, record_id: str,
                   dimension: str) -> str | None:  # fmt: skip
        row = conn.execute(
            "SELECT value FROM classifications WHERE subject_type = 'record' AND subject_id = ?"
            " AND user_key = ? AND dimension = ? AND is_current = 1 ORDER BY rowid DESC LIMIT 1",
            (record_id, user_key, dimension),
        ).fetchone()
        return None if row is None else str(row[0])

    def _insert_class(self, conn: sqlite3.Connection, user_key: str, image_id: str,
                      record_id: str, dimension: str, value: str, source: str,
                      supersedes: str | None) -> None:  # fmt: skip
        """Append the new current row; the earlier rows stay, no longer current."""
        conn.execute(
            "UPDATE classifications SET is_current = 0 WHERE subject_type = 'record'"
            " AND subject_id = ? AND user_key = ? AND dimension = ? AND is_current = 1",
            (record_id, user_key, dimension),
        )
        conn.execute(
            "INSERT INTO classifications (id, user_key, image_id, subject_type, subject_id,"
            " dimension, value, source, confidence, confidence_kind, is_current,"
            " supersedes_id, created_at) VALUES (?, ?, ?, 'record', ?, ?, ?, ?, NULL,"
            " 'unavailable', 1, ?, ?)",
            (secrets.token_hex(16), user_key, image_id, record_id, dimension, value, source,
             supersedes, self.vault.clock.now()),
        )  # fmt: skip

    # ------------------------------------------------------------------ review marks

    def mark(self, user_key: str, subject_type: str, subject_id: str, mark: Mark) -> str:
        """Set the current review mark of an image, record or field; appended to the audit
        trail. Returns the new state."""
        if mark not in MARK_STATES:
            raise InvalidValueError("invalid mark")
        state, action = MARK_STATES[mark]
        vault = self.vault
        with vault._tx() as conn:
            if subject_type == "image":
                self._image_active(conn, user_key, subject_id)
                image_id = subject_id
            elif subject_type == "record":
                image_id, _ = self._record_row(conn, user_key, subject_id)
            elif subject_type == "field":
                _, image_id, _, _, _ = self._field_row(conn, user_key, subject_id)
            else:
                raise InvalidValueError("invalid subject")
            prev = conn.execute(
                "SELECT state FROM review_states WHERE subject_type = ? AND subject_id = ?"
                " AND user_key = ?",
                (subject_type, subject_id, user_key),
            ).fetchone()
            needs = 0 if mark == "reviewed" else 1
            conn.execute(
                "INSERT INTO review_states (subject_type, subject_id, user_key, image_id, state,"
                " manual_review_required, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(subject_type, subject_id) DO UPDATE SET state = excluded.state,"
                " manual_review_required = excluded.manual_review_required,"
                " updated_at = excluded.updated_at WHERE review_states.user_key = ?",
                (subject_type, subject_id, user_key, image_id, state, needs,
                 vault.clock.now(), user_key),
            )  # fmt: skip
            if subject_type != "image" and mark != "reviewed":
                # A new flag re-opens the image for review.
                conn.execute(
                    "UPDATE review_states SET state = 'unreviewed', updated_at = ?"
                    " WHERE subject_type = 'image' AND subject_id = ? AND user_key = ?"
                    " AND state = 'reviewed'",
                    (vault.clock.now(), image_id, user_key),
                )
            self._audit(conn, user_key, image_id, subject_type, subject_id, action,
                        str(prev[0]) if prev else None, state)  # fmt: skip
        return state

    def review_queue(self, user_key: str) -> list[str]:
        """Active images needing review, oldest first: the image is not marked reviewed
        and one of its subjects requires manual review or is marked incorrect, uncertain or
        unreadable. Flagging a field or record re-opens a reviewed image (see ``mark``)."""
        rows = self.vault.conn.execute(
            "SELECT i.id FROM images i WHERE i.user_key = ? AND i.deleted_at IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM review_states r WHERE r.subject_type = 'image'"
            "   AND r.subject_id = i.id AND r.user_key = i.user_key AND r.state = 'reviewed')"
            " AND EXISTS (SELECT 1 FROM review_states s WHERE s.user_key = i.user_key"
            "   AND s.image_id = i.id AND (s.manual_review_required = 1 OR s.state IN"
            "   ('flagged_incorrect', 'marked_uncertain', 'marked_unreadable')))"
            " ORDER BY i.received_at",
            (user_key,),
        ).fetchall()
        return [str(r[0]) for r in rows]

    def needs_review_count(self, user_key: str) -> int:
        return len(self.review_queue(user_key))

    def audit_trail(self, user_key: str, image_id: str) -> list[AuditEntry]:
        conn = self.vault.conn
        self._image_active(conn, user_key, image_id)
        key = self._key(user_key, image_id)
        rows = conn.execute(
            "SELECT id, subject_type, subject_id, action, old_value, new_value, at"
            " FROM audit_events WHERE user_key = ? AND image_id = ? ORDER BY id",
            (user_key, image_id),
        ).fetchall()
        return [
            AuditEntry(int(r[0]), str(r[1]), str(r[2]), str(r[3]),
                       self._open(key, image_id, "audit_events", "old_value", str(r[0]), r[4]),
                       self._open(key, image_id, "audit_events", "new_value", str(r[0]), r[5]),
                       float(r[6]))
            for r in rows
        ]  # fmt: skip


def dumps(entry: AuditEntry) -> str:
    """JSON of an audit entry (for the API and export)."""
    return json.dumps(entry.__dict__, ensure_ascii=False)
