# Phase P12 — Data export

Status: **implemented, not accepted.** Started under the owner's recorded waiver of gate
rule 1 (`PHASE_7.md` §5). The manual acceptances of P7–P11 and Closure C remain open. The
owner's spreadsheet check (the P12 manual acceptance) has **not** been done. Nothing was
deployed.

Specification: `DELIVERY_PLAN.md` P12; `CATEGORIZATION_PLAN.md` §22 (decisions D12, D16).

## 1. Acceptance criteria and dependencies

- Dependency: P11 (API process, sessions, `(id, user_key)` access, rate limits), committed
  as `c3f3b2f`.
- Criteria, from the plan's automated tests:
  - JSON round-trip: raw text byte for byte, all relationships;
  - CSV as UTF-8 with BOM and Persian text;
  - formula neutralisation in CSV only;
  - AI and user columns kept separate;
  - filters and caps;
  - IDOR and filter manipulation;
  - links: 10-minute expiry, single use, replay refused;
  - originals only after the warning and confirmation;
  - file and key deleted at expiry, at item deletion and at delete-all;
  - nothing in logs;
  - crash during generation, disk full, a token used after expiry.

## 2. Implementation plan

1. `image_inspector/export/`:
   - `builder.py`: collect, CSV, masking, ZIP;
   - `spec.py`: request validation and server-side resolution;
   - `manager.py`: lifecycle, tokens, sweeper;
   - `readme_fa.py`.
2. Migration `0006_exports.sql`:
   - new `exports` columns `full_numbers`, `finished_at`, `failure`, `link_expires_at`;
   - new table `export_items`.
3. Six routes in the P11 allow-list. Error codes; immediate reconciliation after deletions
   made through the API; `drop_user` at delete-all.
4. Settings `EXPORT_MAX_IMAGES` and `EXPORT_MAX_BYTES`.
5. Tests, the export format reference, API, configuration, threat model §11, and the help
   section.

## 3. Specification conflicts and decisions

| Item | Plan says | Done | Why |
|---|---|---|---|
| Working directory | "streaming into a tmpfs working directory" | The ZIP is built in the API's memory (bounded by `EXPORT_MAX_BYTES`). Only the sealed file is written, through a `.part` file that is renamed when complete. | Plaintext never reaches any filesystem, tmpfs included, and no extra mount is needed. Cost: memory of about twice the cap during a generation (documented in `CONFIGURATION.md`). |
| Where the key lives | "per-export key", deleted with the file | Only in the API process's memory, never in the database | Nothing on disk can decrypt an export. A restart makes every file unreadable, so `start()` deletes them and closes the rows (`failed`/`restart` or `expired`). |
| Download authentication | "bound to the account" | The link is issued only to the owning session. The download route is public and its single-use token is the credential. | A download started through Telegram's client cannot send the session header. The token has 256 bits, lives 10 minutes, is used once and is never logged. |
| One link per export | "single-use download links" | One link per export. A second request is `409`. When the link expires, the file goes. | The simplest reading of single use. A new export can be requested afterwards. |
| Item deletion done by the bot | "deleted when any included item is deleted" | Deletions made through the API are reconciled at once. Those made by the bot are caught by the 30-second sweeper and by the check before issuing a link and before each download. | The bot does not hold export keys. The file cannot be downloaded after the deletion in either case. |
| Search text in the history | "filters" in history | Stored as `has_query: true` only | The text is content, and the history is not encrypted. |
| Image derivative | "cleaned full-resolution copy" | The stored metadata-free "prepared" derivative, as stored | It is the only cleaned copy kept (P7). If it was downscaled at preparation, the export carries that size. |
| Unit of selection | Record or image, or filters | Images, with an optional per-image record set (record IDs, or record-level filters such as kind, category, type, role or query) | Keeps image → job → records → fields together. |

## 4. What was built

- `image_inspector/export/builder.py`:
  - `collect` reads, decrypts and maps to export-local IDs in one pass, within the
    database thread;
  - `package` builds the ZIP, the manifest with SHA-256s, the README and the size caps;
  - helpers `neutralise`, `csv_bytes`, `mask_identifier` and `is_identifier`.
- `image_inspector/export/spec.py`:
  - `parse_spec` and `parse_filters`: allow-lists, the 400-day window, the acknowledgement
    and the originals confirmation;
  - `resolve`: every ID checked by `(id, user_key)` and the image cap;
  - `estimated_image_bytes`.
- `image_inspector/export/manager.py`: `ExportManager` with `start`, `create`, background
  build, `issue_link`, `download`, `cancel`, `reconcile`, `drop_user`, `sweep`, `join` and
  `stop`, plus the `export_finished` and `export_swept` events (content-free).
- `image_inspector/export/readme_fa.py`.
- Migration `0006_exports.sql`. `delete_user_rows` now also removes `export_items`.
- API routes:
  - `GET /exports`, `POST /exports`, `GET /exports/{id}`;
  - `POST /exports/{id}/link`, `POST /exports/{id}/cancel`;
  - `GET /exports/download/{token}` (public).
- Help section «خروجی گرفتن از داده‌ها», with the "outside the application's control" notice.

## 5. Tests and evidence (`tests/test_export.py`, 21 tests)

| Plan test | Test |
|---|---|
| JSON round-trip, raw text exact, relationships, export-local IDs, manifest hashes | `test_json_round_trip_and_relationships` |
| CSV UTF-8 BOM, CRLF, Persian text; formula neutralisation only in CSV; AI vs user columns | `test_csv_persian_text_formula_neutralisation_and_ai_user_columns`, `test_neutralise_rules` |
| Sensitive-data option | `test_identifiers_masked_unless_full_numbers_chosen`, `test_mask_identifier` |
| Filters and caps; one export at a time | `test_filters_and_record_selection`, `test_caps_and_one_export_at_a_time`, `test_search_query_is_not_stored_in_history` |
| IDOR and filter manipulation | `test_idor_and_filter_manipulation`. Also `tests/test_webapi.py::test_idor_every_route_with_a_foreign_id_is_404`, which now covers 21 routes. |
| Link expiry at 10 minutes, single use, replay rejected, token used after expiry | `test_link_is_single_use_and_expires_after_ten_minutes` |
| Originals only after warning and confirmation | `test_images_cleaned_by_default_originals_only_after_confirmation` |
| File and key deleted at expiry, item deletion, delete-all, cancel | `test_sweeper_removes_unlinked_exports_after_an_hour`, `test_file_and_key_deleted_when_an_item_is_deleted`, `test_item_deleted_by_the_bot_is_caught_by_the_sweeper`, `test_delete_all_removes_exports_and_history`, `test_cancel_while_building` |
| Nothing in logs | `test_nothing_in_logs` |
| Crash during generation; disk full; restart | `test_crash_during_generation`, `test_disk_full`, `test_restart_removes_files_and_closes_rows` |
| File encrypted, 0600, random name | `test_export_file_is_encrypted_and_private` |

### 5.1 Gate

`make check` (lock check, ruff, ruff format, mypy strict, pytest with coverage), run twice:

1. Exit 0: 1130 passed, 2 skipped in 319 s; coverage 78% (10729 statements). The help text
   gained its export section while this run was in progress, so it does not count as
   final.
2. **Final, on the committed tree**: exit 0, 1130 passed, 2 skipped in 315 s; coverage 78%;
   ruff, format and mypy clean.

## 6. Manual acceptance — pending

The owner opens a CSV export in a spreadsheet application, checks that Persian text and
digits are correct, and inspects a JSON export. This needs the Mini App (P13) or a test
client. **Not done by the owner; not accepted.**

## 7. Limitations

- Generation holds the whole package in memory, up to `EXPORT_MAX_BYTES` (200 MiB by
  default). There is one API process.
- An API restart loses every export and link, by design (keys in memory).
- Item deletions made by the bot are caught within 30 seconds; no download is possible
  after them.
- The "prepared" derivative is exported as stored. It may be smaller than the original.
- The plan's "processing metadata" includes the pass-2 prompt version and technical
  reasons. Pass-1 prompt versions are not stored separately, so they are not exported.
- Masking relies on field names (`card_number`, `account_number`, `iban` and names with
  card, account, iban, sheba or shaba). A number embedded in another field's value, such as
  a receipt description, is not masked. Raw and corrected text are exported only when
  selected.
- No frontend export centre yet (P13).

## 8. Owner actions

- Spreadsheet check of a CSV and inspection of a JSON export (manual acceptance).
- Before P15: configure the reverse proxy so that it does not log request paths (the
  download token is in the path).
