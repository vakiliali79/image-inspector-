# Phase P10 — Manual editing, review and the audit trail

Status: **implemented, not accepted.** Started under the owner's recorded waiver of gate
rule 1 (`PHASE_7.md` §5). The P7, P8 and P9 manual acceptances and Closure C remain open.
Nothing was deployed.

Specification: `DELIVERY_PLAN.md` P10; `CATEGORIZATION_PLAN.md` §6, §21.

## 1. Implementation plan

1. Migration `0004_review_audit.sql`: widen the closed value lists of `audit_events`
   (actions) and `review_states` (the "uncertain" mark); add lookup indexes.
2. Domain service `image_inspector/storage/editing.py` (`ReviewService`), used by the API
   in P11: field view, edit, undo, restore any version, classifications, review marks,
   review queue, audit trail.
3. Delete and restore of an image write content-free audit rows (`vault.py`).
4. Bot: no editing UI; `/stats` shows the "needs review" count.
5. Tests, threat model §9, this document.

## 2. Specification conflicts and decisions

| Item | Plan says | Done | Why |
|---|---|---|---|
| Effective classification | user > validation > AI | Exactly one current row per dimension (`is_current = 1`); an edit appends a `user` row and clears the flag on the older rows; restoring the AI value appends a copy labelled `ai_pass2` that points to the AI row (`supersedes_id`) | Same model as P9 (validation override); the history stays complete and the "current" question has one answer. |
| Restore label | — | A restored field version keeps the source of the version it copies (`ai_pass2` when restoring version 1) and records `restores_version` | The user can tell an AI value from their own. |
| Undo | "undo and restore" | `undo_field` restores the version the current one superseded (appended, audited); undo of an undo redoes | One mechanism, no deletion. |
| Audit action list | P7 schema | Adds `edit_field`, `restore_version`, `mark_uncertain`, `correct_visibility`; `subject_type` constrained to image, record, field | SQLite cannot alter a CHECK; the table is rebuilt with rows copied unchanged and the append-only trigger recreated. |
| Audit of delete and restore | Plan §21 | Added in `vault.soft_delete` and `vault.restore`, without values; purge deletes the image's audit rows with it | Deletion wins over history (Plan §8). |
| Manual-acceptance harness | "a test harness" | `tests/test_editing.py` is the scripted harness (real key holder and KMS emulator processes) | No separate tool needed; see §5. |

## 3. What was built

- `storage/migrations/0004_review_audit.sql` — see §2; indexes `audit_events_image`,
  `review_states_image`, `field_versions_field`.
- `storage/editing.py` — `ReviewService`:
  - `field_view` (all versions decrypted, AI version 1 first, findings on a user value),
    `edit_field(expected_version)`, `undo_field`, `restore_field(version)`;
  - `classifications`, `set_classification` (closed value sets per record kind),
    `restore_ai_classification`;
  - `mark` (reviewed, incorrect, uncertain, unreadable for image, record or field; a new
    flag on a field or record re-opens a reviewed image), `review_queue`,
    `needs_review_count`;
  - `audit_trail` (decrypted old and new values).
  - Errors: `NotFoundError` (also for another user's IDs), `ConflictError`,
    `InvalidValueError`. `PUBLIC_OPERATIONS` is the allow-list.
- `storage/vault.py` — content-free `delete` / `restore` audit rows.
- Bot — `/stats` adds «تصاویر نیازمند بازبینی: N» (`messages_fa.needs_review`,
  `StorageBridge.needs_review_count`).

### Migration inventory after P10

| # | File | Phase | Content |
|---|---|---|---|
| 1 | `0001_initial.sql` | P2 | settings and usage |
| 2 | `0002_secure_storage.sql` | P7 | encrypted storage, records, versions, audit |
| 3 | `0003_queue_limits.sql` | P8 | queue state, limits, idempotency |
| 4 | `0004_review_audit.sql` | P10 | audit and review value lists, indexes |

Forward-only; a pre-migration backup is written before each upgrade (`migrate.py`).

## 4. Tests and evidence

| Plan test | Where (`tests/test_editing.py` unless noted) |
|---|---|
| One test per action | `test_edit_appends_a_user_version_and_keeps_the_ai_value`, `test_undo_restores_the_superseded_version`, `test_restore_any_version_by_appending_a_copy`, `test_classification_edit_and_restore_keep_one_current_row`, `test_marks_and_review_queue`, `test_soft_delete_and_restore_are_audited_and_hide_the_image` |
| Versions append-only (triggers) | `test_versions_and_audit_rows_cannot_be_updated` |
| Restore appends | `test_restore_any_version_by_appending_a_copy` |
| AI version 1 survives any sequence (property test) | `test_ai_version_survives_any_sequence` (Hypothesis, 25 sequences) |
| Findings on user values never block or change them | `test_user_values_are_kept_even_when_checks_fail`, `test_user_value_findings` |
| Isolation for every action | `test_another_users_ids_are_not_found` (every operation), `test_two_users_edit_their_own_records` |
| No financial operation (static allow-list) | `test_public_operations_are_an_allow_list_without_financial_actions` |
| Concurrent edits: the second gets a conflict | `test_concurrent_edits_second_gets_conflict` |
| Crash mid-edit leaves the previous version current | `test_crash_mid_edit_leaves_the_previous_version_current` |
| Migration keeps rows | `test_migration_0004_keeps_existing_rows` |
| Bot "needs review" count | `tests/test_bot_storage.py::test_stats_shows_the_needs_review_count` |

### 4.1 Gate

`make check` (lock check, ruff, ruff format, mypy strict, pytest with coverage):
**exit 0 — 1049 passed, 2 skipped, total coverage 76 %** (`tests/test_editing.py`: 31
tests).

## 5. Manual acceptance — pending

The owner is to run the scripted edit, undo and restore sequences and read the audit
trail: `uv run --frozen pytest -v tests/test_editing.py` (synthetic values only, real
key-holder and KMS-emulator processes, nothing leaves the machine). Not run by the owner;
not accepted.

## 6. Limitations

- No editing UI until P13; the bot only shows the count.
- The audit trail is append-only against the application, not against someone with
  write access to the database file (threat model §9).
- Validation findings recorded for user values accumulate per edit (one row per finding
  per edit); the API presents the findings of the current value only.
