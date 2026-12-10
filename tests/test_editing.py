"""P10: manual editing, review marks and the append-only audit trail (Plan §21, §6).

Runs on the real P7 storage (key holder and KMS emulator processes): every value is
sealed, every action is audited, version 1 (the AI value) is never lost, another user's
IDs behave as missing, and nothing here has a financial side effect.
"""

import inspect
import json
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from image_inspector.review.schema import parse_review
from image_inspector.review.validate import validate
from image_inspector.storage import editing, migrate
from image_inspector.storage.db import Database
from image_inspector.storage.editing import (
    ConflictError,
    InvalidValueError,
    NotFoundError,
    ReviewService,
    user_value_findings,
)
from image_inspector.storage.records import RecordStore
from image_inspector.storage.secure import SecureStorage
from tests.kh_harness import Harness, harness, open_storage

UK_A = "a" * 64
UK_B = "b" * 64
VALID_CARD = "6037991234567893"
AI_AMOUNT = "21125000"
PASS1 = f"amount: {AI_AMOUNT}\ndestination card: {VALID_CARD}\n"
REVIEW = json.dumps(
    {
        "corrected_text": PASS1,
        "records": [
            {"kind": "receipt", "fields": [{"name": "amount", "value": AI_AMOUNT,
                                            "status": "readable", "evidence": AI_AMOUNT}],
             "classification": {"receipt_category": "card_to_card"}},
            {"kind": "card", "fields": [{"name": "card_number", "value": VALID_CARD,
                                         "status": "readable", "evidence": VALID_CARD}],
             "classification": {"card_role": "destination", "card_visibility": "full"},
             "evidence": {"role": "destination card"}},
        ],
        "quality": {"processing_status": "readable", "issues": []},
    },
    ensure_ascii=False,
)  # fmt: skip


class Crash(Exception):  # noqa: N818 - an injected crash
    pass


@dataclass
class World:
    db: Database
    storage: SecureStorage
    svc: ReviewService
    image: str
    receipt: str
    card: str
    amount: str
    card_number: str

    def raw(self, sql: str, *args: object) -> list[tuple[Any, ...]]:
        return list(self.storage.vault.conn.execute(sql, args).fetchall())


def _field_id(st_: SecureStorage, record_id: str) -> str:
    row = st_.vault.conn.execute(
        "SELECT id FROM extracted_fields WHERE record_id = ?", (record_id,)
    ).fetchone()
    return str(row[0])


def _analysed_image(st_: SecureStorage, user_key: str) -> tuple[str, list[str]]:
    vault = st_.vault
    image_id, _ = vault.store_image(
        user_key, source="photo", fmt="JPEG", width=10, height=10,
        original=b"orig", prepared=b"prep", thumb=b"thumb",
    )  # fmt: skip
    job = vault.create_job(user_key, image_id)
    vault.record_extraction(user_key, job, PASS1)
    review = parse_review(REVIEW)
    assert review is not None
    ids = RecordStore(vault).store_review(
        user_key, job, review, validate(PASS1, review), prompt_version="pass2-v1"
    )
    return image_id, ids


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    with harness(tmp_path / "h") as hh:
        hh.start_kh()
        yield from _world(hh)


def _world(hh: Harness) -> Iterator[World]:
    db, storage = open_storage(hh)
    assert isinstance(db, Database)
    assert isinstance(storage, SecureStorage)
    try:
        image, (receipt, card) = _analysed_image(storage, UK_A)
        yield World(db, storage, ReviewService(storage.vault), image, receipt, card,
                    _field_id(storage, receipt), _field_id(storage, card))  # fmt: skip
    finally:
        storage.vault.fault = None
        db.close()


# ------------------------------------------------------------------ fields


def test_edit_appends_a_user_version_and_keeps_the_ai_value(w: World) -> None:
    view = w.svc.field_view(UK_A, w.amount)
    assert [v.version for v in view.versions] == [1]
    assert view.ai.value == AI_AMOUNT
    assert view.ai.source == "ai_pass2"

    after = w.svc.edit_field(UK_A, w.amount, "21126000", expected_version=1)
    assert [(v.version, v.source, v.actor) for v in after.versions] == [
        (1, "ai_pass2", "ai"), (2, "user", "user")]  # fmt: skip
    assert after.current.value == "21126000"
    assert after.current.supersedes == 1
    assert after.ai.value == AI_AMOUNT
    # Sealed at rest: no plaintext in the version or audit rows.
    for (blob,) in w.raw("SELECT value FROM field_versions"):
        assert b"21126000" not in bytes(blob)
    trail = w.svc.audit_trail(UK_A, w.image)
    assert [(e.action, e.old_value, e.new_value) for e in trail] == [
        ("edit_field", AI_AMOUNT, "21126000")]  # fmt: skip
    for old, new in w.raw("SELECT old_value, new_value FROM audit_events"):
        assert b"21126000" not in bytes(new)
        assert AI_AMOUNT.encode() not in bytes(old)


def test_restore_any_version_by_appending_a_copy(w: World) -> None:
    w.svc.edit_field(UK_A, w.amount, "1", expected_version=1)
    w.svc.edit_field(UK_A, w.amount, "2", expected_version=2)
    view = w.svc.restore_field(UK_A, w.amount, 1, expected_version=3)
    assert (view.current.version, view.current.value, view.current.source) == (
        4,
        AI_AMOUNT,
        "ai_pass2",
    )
    assert view.current.restores == 1
    view = w.svc.restore_field(UK_A, w.amount, 2, expected_version=4)
    assert (view.current.version, view.current.value, view.current.restores) == (5, "1", 2)
    actions = [e.action for e in w.svc.audit_trail(UK_A, w.image)]
    assert actions == ["edit_field", "edit_field", "restore_ai", "restore_version"]
    with pytest.raises(NotFoundError):
        w.svc.restore_field(UK_A, w.amount, 99, expected_version=5)


def test_undo_restores_the_superseded_version(w: World) -> None:
    with pytest.raises(NotFoundError):
        w.svc.undo_field(UK_A, w.amount, expected_version=1)  # the AI version: nothing to undo
    w.svc.edit_field(UK_A, w.amount, "a", expected_version=1)
    w.svc.edit_field(UK_A, w.amount, "b", expected_version=2)
    view = w.svc.undo_field(UK_A, w.amount, expected_version=3)
    assert (view.current.version, view.current.value, view.current.restores) == (4, "a", 2)
    view = w.svc.undo_field(UK_A, w.amount, expected_version=4)  # undo the undo
    assert (view.current.value, view.current.restores) == ("b", 3)
    assert [v.value for v in view.versions][:3] == [AI_AMOUNT, "a", "b"]


def test_concurrent_edits_second_gets_conflict(w: World) -> None:
    first = w.svc.field_view(UK_A, w.amount).current.version
    w.svc.edit_field(UK_A, w.amount, "first", expected_version=first)
    with pytest.raises(ConflictError):
        w.svc.edit_field(UK_A, w.amount, "second", expected_version=first)
    view = w.svc.field_view(UK_A, w.amount)
    assert [v.value for v in view.versions] == [AI_AMOUNT, "first"]
    assert len(w.svc.audit_trail(UK_A, w.image)) == 1


def test_crash_mid_edit_leaves_the_previous_version_current(w: World) -> None:
    def crash(point: str) -> None:
        if point == "edit_after_version":
            raise Crash

    w.storage.vault.fault = crash
    with pytest.raises(Crash):
        w.svc.edit_field(UK_A, w.amount, "lost", expected_version=1)
    w.storage.vault.fault = None
    view = w.svc.field_view(UK_A, w.amount)
    assert [v.version for v in view.versions] == [1]
    assert w.svc.audit_trail(UK_A, w.image) == []
    w.svc.edit_field(UK_A, w.amount, "kept", expected_version=1)  # works afterwards


def test_value_size_is_bounded(w: World) -> None:
    with pytest.raises(InvalidValueError):
        w.svc.edit_field(UK_A, w.amount, "x" * (editing.MAX_VALUE_CHARS + 1),
                         expected_version=1)  # fmt: skip


def test_user_values_are_kept_even_when_checks_fail(w: World) -> None:
    bad = VALID_CARD[:-1] + "0"  # wrong Luhn digit
    view = w.svc.edit_field(UK_A, w.card_number, bad, expected_version=1)
    assert view.current.value == bad  # stored exactly as entered, not blocked
    assert view.findings == ("luhn_fail",)
    kinds = [
        str(k)
        for (k,) in w.raw("SELECT kind FROM validation_findings WHERE field_id = ?", w.card_number)
    ]
    assert "luhn_fail" in kinds
    assert w.svc.edit_field(UK_A, w.card_number, None, expected_version=2).current.value is None


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("card_number", VALID_CARD, ()),
        ("card_number", "6037-9912-3456-7893", ()),
        ("card_number", "".join(chr(0x06F0 + int(c)) for c in VALID_CARD), ()),
        ("card_number", VALID_CARD[:-1] + "0", ("luhn_fail",)),
        ("card_number", "123", ("digit_count",)),
        ("card_number", "6037-99**-****-7893", ()),
        ("iban", "IR050170000000123456789012", ()),
        ("iban", "IR060170000000123456789012", ("iban_fail",)),
        ("iban", "IR05", ("digit_count",)),
        ("amount", "abc", ()),
        ("amount", None, ()),
    ],
)
def test_user_value_findings(name: str, value: str | None, expected: tuple[str, ...]) -> None:
    assert user_value_findings(name, value) == expected


# ------------------------------------------------------------------ classifications


def test_classification_edit_and_restore_keep_one_current_row(w: World) -> None:
    before = w.svc.classifications(UK_A, w.card)
    assert before["card_role"].value == "destination"
    assert before["card_role"].source == "ai_pass2"

    after = w.svc.set_classification(UK_A, w.card, "card_role", "source")
    assert (after.value, after.source, after.ai_value) == ("source", "user", "destination")
    after = w.svc.set_classification(UK_A, w.card, "card_visibility", "masked")
    assert after.value == "masked"
    back = w.svc.restore_ai_classification(UK_A, w.card, "card_role")
    assert (back.value, back.source) == ("destination", "ai_pass2")
    current = w.raw(
        "SELECT dimension, COUNT(*) FROM classifications WHERE subject_id = ? AND"
        " is_current = 1 GROUP BY dimension", w.card)  # fmt: skip
    assert dict(current) == {"card_role": 1, "card_visibility": 1}
    assert len(w.raw("SELECT 1 FROM classifications WHERE subject_id = ?", w.card)) == 5
    trail = [(e.action, e.old_value, e.new_value) for e in w.svc.audit_trail(UK_A, w.image)]
    assert trail == [
        ("change_role", "destination", "source"),
        ("correct_visibility", "full", "masked"),
        ("restore_ai", "source", "destination"),
    ]
    w.svc.set_classification(UK_A, w.receipt, "receipt_category", "paya")
    assert w.svc.audit_trail(UK_A, w.image)[-1].action == "correct_category"


@pytest.mark.parametrize(
    ("dimension", "value"),
    [("card_role", "payer"), ("receipt_category", "paya"), ("no_such", "x")],
)
def test_classification_values_are_closed_sets(w: World, dimension: str, value: str) -> None:
    with pytest.raises(InvalidValueError):
        w.svc.set_classification(UK_A, w.card, dimension, value)
    assert w.svc.audit_trail(UK_A, w.image) == []


# ------------------------------------------------------------------ review marks


def test_marks_and_review_queue(w: World) -> None:
    assert w.svc.review_queue(UK_A) == []  # a clean result needs no review
    assert w.svc.mark(UK_A, "field", w.amount, "uncertain") == "marked_uncertain"
    assert w.svc.review_queue(UK_A) == [w.image]
    assert w.svc.needs_review_count(UK_A) == 1
    assert w.svc.mark(UK_A, "image", w.image, "reviewed") == "reviewed"
    assert w.svc.review_queue(UK_A) == []
    # A new flag re-opens a reviewed image.
    assert w.svc.mark(UK_A, "record", w.card, "incorrect") == "flagged_incorrect"
    assert w.svc.review_queue(UK_A) == [w.image]
    assert w.svc.mark(UK_A, "field", w.card_number, "unreadable") == "marked_unreadable"
    actions = [(e.subject_type, e.action, e.old_value, e.new_value)
               for e in w.svc.audit_trail(UK_A, w.image)]  # fmt: skip
    assert actions == [
        ("field", "mark_uncertain", "unreviewed", "marked_uncertain"),
        ("image", "mark_reviewed", "unreviewed", "reviewed"),
        ("record", "flag_incorrect", "unreviewed", "flagged_incorrect"),
        ("field", "mark_unreadable", "unreviewed", "marked_unreadable"),
    ]
    with pytest.raises(InvalidValueError):
        w.svc.mark(UK_A, "field", w.amount, "approved")  # type: ignore[arg-type]
    with pytest.raises(InvalidValueError):
        w.svc.mark(UK_A, "transaction", w.amount, "reviewed")


def test_soft_delete_and_restore_are_audited_and_hide_the_image(w: World) -> None:
    w.svc.mark(UK_A, "field", w.amount, "incorrect")
    assert w.storage.vault.soft_delete(UK_A, [w.image]) == 1
    with pytest.raises(NotFoundError):
        w.svc.field_view(UK_A, w.amount)
    assert w.svc.review_queue(UK_A) == []
    assert w.storage.vault.restore(UK_A, [w.image]) == 1
    assert [e.action for e in w.svc.audit_trail(UK_A, w.image)] == [
        "flag_incorrect", "delete", "restore"]  # fmt: skip


# ------------------------------------------------------------------ append-only


def test_versions_and_audit_rows_cannot_be_updated(w: World) -> None:
    w.svc.edit_field(UK_A, w.amount, "x", expected_version=1)
    conn = w.storage.vault.conn
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE field_versions SET value = NULL WHERE version = 1")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE audit_events SET action = 'restore'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO audit_events (user_key, image_id, subject_type, subject_id, action,"
            " at) VALUES (?, ?, 'image', ?, 'post_transaction', 0)",
            (UK_A, w.image, w.image),
        )


def test_purge_removes_versions_and_audit_with_the_image(w: World) -> None:
    w.svc.edit_field(UK_A, w.amount, "x", expected_version=1)
    w.storage.vault.purge(UK_A, [w.image])
    for table in ("field_versions", "audit_events", "review_states", "classifications"):
        assert w.raw(f"SELECT COUNT(*) FROM {table}")[0][0] == 0, table  # noqa: S608


# ------------------------------------------------------------------ isolation


def test_another_users_ids_are_not_found(w: World) -> None:
    svc = w.svc
    calls: list[Callable[[], object]] = [
        lambda: svc.field_view(UK_B, w.amount),
        lambda: svc.edit_field(UK_B, w.amount, "x", expected_version=1),
        lambda: svc.restore_field(UK_B, w.amount, 1, expected_version=1),
        lambda: svc.undo_field(UK_B, w.amount, expected_version=1),
        lambda: svc.classifications(UK_B, w.card),
        lambda: svc.set_classification(UK_B, w.card, "card_role", "source"),
        lambda: svc.restore_ai_classification(UK_B, w.card, "card_role"),
        lambda: svc.mark(UK_B, "image", w.image, "reviewed"),
        lambda: svc.mark(UK_B, "record", w.card, "incorrect"),
        lambda: svc.mark(UK_B, "field", w.amount, "uncertain"),
        lambda: svc.audit_trail(UK_B, w.image),
    ]
    for call in calls:
        with pytest.raises(NotFoundError):
            call()
    assert svc.review_queue(UK_B) == []
    # Nothing of A changed.
    assert [v.version for v in svc.field_view(UK_A, w.amount).versions] == [1]
    assert svc.audit_trail(UK_A, w.image) == []


def test_two_users_edit_their_own_records(w: World) -> None:
    image_b, (_, card_b) = _analysed_image(w.storage, UK_B)
    field_b = _field_id(w.storage, card_b)
    w.svc.edit_field(UK_B, field_b, "b-value", expected_version=1)
    w.svc.mark(UK_B, "field", field_b, "uncertain")
    assert w.svc.review_queue(UK_B) == [image_b]
    assert w.svc.review_queue(UK_A) == []
    assert w.svc.field_view(UK_A, w.card_number).current.value == VALID_CARD
    with pytest.raises(NotFoundError):
        w.svc.audit_trail(UK_A, image_b)


# ------------------------------------------------------------------ property


@settings(max_examples=25, deadline=None,
          suppress_health_check=[HealthCheck.function_scoped_fixture])  # fmt: skip
@given(st.lists(st.one_of(st.text(max_size=12), st.none(), st.integers(1, 8)), max_size=8))
def test_ai_version_survives_any_sequence(w: World, ops: list[str | int | None]) -> None:
    image, (receipt, _) = _analysed_image(w.storage, UK_A)
    fid = _field_id(w.storage, receipt)
    done = 0
    for op in ops:
        current = w.svc.field_view(UK_A, fid).current.version
        if isinstance(op, int):
            if op > current:
                with pytest.raises(NotFoundError):
                    w.svc.restore_field(UK_A, fid, op, expected_version=current)
                continue
            w.svc.restore_field(UK_A, fid, op, expected_version=current)
        else:
            w.svc.edit_field(UK_A, fid, op, expected_version=current)
        done += 1
    view = w.svc.field_view(UK_A, fid)
    assert view.ai == view.versions[0]
    assert (view.ai.version, view.ai.value, view.ai.source) == (1, AI_AMOUNT, "ai_pass2")
    assert [v.version for v in view.versions] == list(range(1, done + 2))
    assert len(w.svc.audit_trail(UK_A, image)) == done


# ------------------------------------------------------------------ allow-list


FORBIDDEN_WORDS = ("pay", "transfer", "settle", "post", "confirm", "authori", "approve",
                   "transaction", "verify", "authentic")  # fmt: skip


def test_public_operations_are_an_allow_list_without_financial_actions() -> None:
    public = {
        name for name, member in inspect.getmembers(ReviewService)
        if callable(member) and not name.startswith("_")
    }  # fmt: skip
    assert public == set(editing.PUBLIC_OPERATIONS)
    for name in public:
        assert not any(word in name for word in FORBIDDEN_WORDS), name
    actions = Path(editing.__file__).with_name("migrations").joinpath(
        "0004_review_audit.sql").read_text()  # fmt: skip
    for word in ("post_", "pay", "settle", "confirm_", "authori"):
        assert word not in actions


# ------------------------------------------------------------------ migration 0004


def test_migration_0004_keeps_existing_rows(tmp_path: Path) -> None:
    path = tmp_path / "data" / "bot.sqlite3"
    path.parent.mkdir(mode=0o700)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    for migration in migrate.migrations()[:3]:
        for statement in migrate.split_statements(migration.sql):
            conn.execute(statement)
    conn.execute("PRAGMA user_version = 3")
    image = "c" * 32
    conn.execute("INSERT INTO users VALUES (?, ?, 0, 'active')", (UK_A, "d" * 32))
    conn.execute(
        "INSERT INTO images (id, user_key, received_at, source, original_bytes,"
        " prepared_bytes, thumb_bytes, stored_bytes, blob_original, blob_prepared, blob_thumb)"
        " VALUES (?, ?, 0, 'photo', 1, 1, 1, 3, ?, ?, ?)",
        (image, UK_A, "1" * 32, "2" * 32, "3" * 32),
    )
    conn.execute(
        "INSERT INTO review_states VALUES ('image', ?, ?, ?, 'flagged_incorrect', 1, 5)",
        (image, UK_A, image),
    )
    conn.execute(
        "INSERT INTO audit_events (id, user_key, image_id, subject_type, subject_id, action,"
        " new_value, at) VALUES (7, ?, ?, 'image', ?, 'flag_incorrect', x'00', 5)",
        (UK_A, image, image),
    )
    conn.close()

    db = Database(path, backup_dir=tmp_path / "pre")
    db.open()
    try:
        assert db.migration is not None
        assert (db.migration.from_version, db.migration.to_version) == (
            3, migrate.target_version())  # fmt: skip
        c = db.connection
        assert c.execute("SELECT state, manual_review_required FROM review_states").fetchall() == [
            ("flagged_incorrect", 1)]  # fmt: skip
        assert c.execute("SELECT id, action, new_value FROM audit_events").fetchall() == [
            (7, "flag_incorrect", b"\x00")]  # fmt: skip
        c.execute("UPDATE review_states SET state = 'marked_uncertain'")  # new state allowed
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            c.execute("UPDATE audit_events SET at = 6")
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        db.close()
