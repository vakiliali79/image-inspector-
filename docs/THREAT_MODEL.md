# Threat Model

Version 1, written in Phase P7 (2026-12-09). Updated in every later phase
([phases/DELIVERY_PLAN.md](phases/DELIVERY_PLAN.md), rule 7). The authoritative design is
[phases/CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) §7–§8; this document lists
what is protected, from whom, where the trust boundaries are, and which control and which
test cover each abuse case. Status of P7: implemented on the development branch, **not
accepted, not deployed**; production refuses to enable storage until a production KMS
adapter exists (P15).

## 1. Assets

| # | Asset | Where it lives | Protection |
|---|---|---|---|
| A1 | Exact original images (with EXIF, GPS, device tags) | encrypted blobs in the data volume | AES-256-GCM per image key; never displayed; never in columns, logs or output |
| A2 | Pass-1 raw extraction text (byte-exact) | encrypted column | per-image key, immutability trigger, AAD binding |
| A3 | Prepared image and thumbnail (metadata stripped) | encrypted blobs | per-image key |
| A4 | Per-image keys `K_i` | wrapped by the user's generation key | never stored unwrapped |
| A5 | Per-user generation keys | derived inside the key holder from the epoch key | bot caches with TTL and a hard lifetime limit |
| A6 | Epoch keys `E_e` | plaintext only in the key-holder process; wrapped by KMS version `v_e` in `epoch_keys` | non-dumpable process, no export operation, hard lifetime limit, KMS destruction |
| A7 | KMS credential | key-holder and restore-tool settings only | the bot refuses `KMS_CREDENTIAL`; test and production credentials are mutually refused |
| A8 | Deletion ledger and its MAC key | two ledger copies plus one in every backup set; MAC key wrapped in `ledger_head` | HMAC chain; fail-closed on missing, broken, truncated or forged ledgers |
| A9 | Backup sets | local backup volume and the off-site target | encrypted stream, set key wrapped by `E_e`, expiry from the epoch (never from the header) |
| A10 | Pseudonymous identifiers, usage and cost rows | database | HMAC pseudonyms; no content; aggregates removed by delete-all |
| A11 | Telegram bot token, `PSEUDONYM_KEY`, provider API key | bot settings | unchanged from earlier phases |

## 2. Actors

| Actor | Capability assumed | Goal |
|---|---|---|
| T1 Other Telegram user | sends any update, guesses IDs | read, count, delete, restore or purge another user's items |
| T2 Former user / user who deleted data | — | (the user's interest) deleted data must not come back |
| T3 Attacker with a copy of the data volume or a backup (stolen disk, leaked backup, old snapshot) | offline, unlimited time, no running process | recover content, especially deleted content |
| T4 Local unprivileged process on the host | runs as another Unix user | read keys from the key holder's memory or socket |
| T5 Attacker with root on the host, *after* the fact | dumps memory, reads disks | recover content deleted more than 7 days earlier |
| T6 Operator error | restores an old backup, runs the wrong profile | resurrect deleted data or use test keys in production |
| T7 KMS provider fault | does not destroy on time, outage | extend the life of key material |

Out of scope (documented, not defended): a root attacker on the live host *while* data is
still live (they can read what the service can read); compromise of the KMS provider itself;
the external image processor's own retention (stated to users, Plan §16).

## 3. Trust boundaries

```text
Telegram ──(HTTPS)── bot process ──(Unix socket, SO_PEERCRED)── key holder ──(KMS API)── KMS
                       │                                           │
                       │ read/write                                │ read-only connection
                       ▼                                           ▼
                 SQLite + blobs (data volume) ◄────────────────────┘
                       │
                       └── backup sets ──► local backup volume ──► off-site target
```

- **B1 Telegram → bot:** every update is untrusted; every storage call is scoped by the
  sender's pseudonym (`account_id` derived server-side), never by an ID from the update.
- **B2 bot → key holder:** the socket is 0600 and peers are checked by user ID; the bot can
  only ask for wrap/unwrap under live epochs and roll operations; no operation returns an
  epoch key.
- **B3 key holder → KMS:** only the key holder and the short-lived restore tool hold the
  credential; the master key never leaves the KMS. With the self-hosted OpenBao backend
  (KMS steps 1–3, [OPENBAO_FA.md](OPENBAO_FA.md)) the "KMS" is a container on the same
  host, reached over a Unix socket whose group admits only the key holder and the reaper.
  Scheduled destruction is done by the reaper (own uid, own token that can only list key
  names and delete `ii-e-*` keys; the key holder marks its keys deletable at creation). T7 then becomes a local fault (reaper stopped, OpenBao sealed), and an attacker
  with root on the live host is out of scope as before; see SECURITY_REVIEW §5 (K-1…K-9).
- **B4 data at rest:** everything sensitive on disk is sealed with AES-256-GCM and an AAD
  that names table, column, row and owner, so moving ciphertext between rows or users fails.
- **B5 backups:** a set is useful only while its KMS version exists (≤ `S_e + 7 days`).

## 4. Abuse cases, controls and evidence

| # | Abuse case | Control | Test evidence |
|---|---|---|---|
| X1 | T1 lists, reads, deletes, restores or purges another user's image by ID | all vault queries are filtered by the caller's account; composite foreign keys; cross-user references rejected | `test_secure_storage.py` isolation tests and random-ID property test; `test_bot_storage.py` foreign-ID callbacks |
| X2 | T3 reads content from a copied volume, WAL, backup or KMS state | everything sealed; plaintext scans | `test_secure_storage.py` plaintext scans (data, WAL, backup, off-site, KMS state, logs) |
| X3 | T3 swaps ciphertext between rows/users | AAD binding | tamper and swap-AAD tests |
| X4 | T2/T6 restores a backup taken before a deletion | ledger applied before re-key; restore refused without a live ledger | restore-does-not-resurrect tests; AC-K10 |
| X5 | T3 recovers purged content from residue (free pages, WAL, old backup) | keys deleted in the purge transaction, `secure_delete`, checkpoint; epoch roll re-wraps survivors; KMS destroys `v_e` by `S_e + 7 days` | G1 tests (no wrapped key in DB/WAL); AC-K5; KMS schedule tests |
| X6 | Crash mid-purge leaves data readable or the ledger behind | ledger append first; start-up replay completes purges | crash-at-each-step tests |
| X7 | Forged or truncated ledger hides a deletion | HMAC chain, head in DB, two copies, fail-closed | ledger fail-closed tests; one-copy repair |
| X8 | T4 reads keys from key-holder memory | `RLIMIT_CORE=0`, `PR_SET_DUMPABLE=0`, `MADV_DONTDUMP`, `mlock` best effort | AC-K6 (no core on SIGABRT; non-root ptrace gets EPERM) |
| X9 | T5 dumps memory long after deletion | hard lifetime limits on key holder and bot caches, daily recycling, old epochs refused even if the KMS still unwraps | AC-K4, AC-K5 (memory dumps contain no older keys) |
| X10 | KMS outage used to keep old keys alive (T7) | deadlines fixed at version creation; key holder exits at the hard limit; restart during outage = maintenance | AC-K1, AC-K3, AC-K11 |
| X11 | KMS does not destroy (T7) | verifier checks destruction state, alerts and repeats the request | `test_failure_cases.py` fail-destroy test |
| X12 | Interrupted roll leaves keys under a retired epoch | rewrap in one transaction; confirmation reads committed state | AC-K7, AC-K8, AC-K9 |
| X13 | T6 runs test keys in production or the emulator in production | profile checks in bot, key holder, emulator | `test_profiles.py` |
| X14 | Keys or content in logs | declared content-free log events only | log scans, `test_log_schemas.py` |
| X15 | Storage exhaustion by one user | per-user quota, refusal, nothing auto-deleted | quota tests |

## 5. Residual risks (P7)

- Copies of key bytes made inside the `cryptography` library cannot be wiped from Python;
  they are removed only at process exit (hence daily recycling and hard lifetime limits).
- `mlock` may fail without `CAP_IPC_LOCK`; this is reported, not assumed.
- The off-site target is a local directory stand-in; the real target and its lifecycle
  rules are chosen in P15.
- Container separation (own Unix user, read-only database mount for the key holder) is a
  P15 deployment task; in P7 the separation is by process and socket peer check.
- A root attacker on the live host can read live data; this is outside the model.

## 6. Security checklist (P7)

- [x] No secrets, keys or `.env` files committed; `.env.example` holds placeholders only.
- [x] Key material never logged; plaintext and key scans over files and logs.
- [x] Production refuses the emulator, test credentials and enabling storage.
- [x] New dependency (`cryptography`, with `cffi`, `pycparser`) licence-reviewed and hash-pinned.
- [x] Deletion deadlines never extended by any failure path (AC-K1, AC-K3, AC-K11).
- [x] `pip-audit`: no known vulnerabilities (runtime and dev locks; `PHASE_7.md` §4.1).
- [ ] Owner manual acceptance (test bot) — pending.

## 7. P8 additions: queue, retries, idempotency and cost controls

| Abuse case | Control | Evidence |
|---|---|---|
| One user floods the bot to starve others or run up cost | Per-user queue capacity (10), per-user provider concurrency (1), fair round-robin grant order, intake rate limit, daily/monthly request-job limits, optional per-user cost ceiling | `tests/test_queue.py` (fairness with 100 jobs, capacity), `tests/test_bot.py` (bounded queue, provider queue position) |
| Many users together exhaust the provider budget | Global queue capacity, global provider concurrency and request pacing, optional global daily/monthly cost ceilings with worst-case reservations; a ceiling without pricing refuses (fail closed) | `tests/test_queue.py` (cost ceilings, fail closed) |
| Telegram redelivers an update, or a client retries the upload | Keyed source hash of (chat ID, message ID) claimed once in memory and stored in `job_sources` (unique) in the job-creating transaction; raw IDs never stored | `tests/test_bot_storage.py` (redelivered update, also after a restart) |
| Identical image sent again | Per-user keyed content HMAC (not linkable across users); the stored result is shown with no request and no charge; re-analysis only on an explicit button | `tests/test_bot_storage.py` (reuse, re-analyse, simultaneous duplicates) |
| A retried request is billed twice | Only `before_send`, 429 and 500/502/503 answers are retried; a timeout or broken connection after sending, 504 and 408 are uncertain and never retried; each attempt's usage is recorded | `tests/test_vision.py` |
| A crash re-sends a request that may already have been billed | Recovery re-queues only `queued` jobs (nothing sent); jobs past `pass1` become `interrupted` and are never re-sent | `tests/test_bot_storage.py` (crash recovery) |
| A provider outage turns into a retry storm | Circuit breaker (persisted across restarts with storage on), `Retry-After` honoured, per-pass deadline | `tests/test_queue.py`, `tests/test_vision.py` |

Residual risks (P8):

- Without secure storage, source dedupe is in memory only (bounded at 10,000 keys) and is
  lost on restart; duplicate-result reuse needs storage.
- Jobs recovered after a restart cannot reply in Telegram (no chat ID is stored by
  design); their results appear in the user's history once the Mini App exists (P13).
- Jobs in `received`/`validating` at a crash are lost (no `file_id` or temp file is kept);
  the user must resend.
- The provider offers no idempotency key; an uncertain request may be billed without a
  result. This is shown as an error and counted at its worst-case reservation.

## 8. P9 additions: pass 2, structured records and validation

| Abuse case | Control | Evidence |
|---|---|---|
| Text in the image or in the pass-1 answer tries to instruct pass 2 (prompt injection) | The pass-1 text is sent as delimited, untrusted data; the delimiter cannot be closed from inside it; the system prompt says instructions inside it are data | `tests/test_review.py::test_review_request_marks_pass1_as_untrusted` |
| Pass 2 "corrects" an amount, card number, IBAN, date, code or quantity | Deterministic comparison against pass 1 flags every new or changed number and code; the value is shown as returned next to the finding, never accepted silently; manual review is set | `tests/test_review.py` (changed numbers, decimal point, code, mask) |
| Pass 2 invents hidden card digits | A value without a mask where pass 1 printed a mask is `mask_changed` | `tests/test_review.py::test_mask_disappearing_is_flagged` |
| A transfer direction or a source/destination role is asserted without evidence | Without a quote found in pass 1 the effective value becomes `unknown` (source `validation`); the AI value is kept | `tests/test_review.py` (direction, role) |
| Pass 1 is overwritten or edited | Pass 2 writes only its own tables; `extraction_texts` and `correction_results` reject `UPDATE` (triggers); rendering works on copies | `tests/test_bot_storage.py::test_two_sections_and_pass2_persisted_separately`, `tests/test_review.py::test_render_never_changes_stored_text` |
| Malformed or hostile JSON exhausts resources | Bounded lists (200 items), bounded strings (20,000 characters), deep nesting rejected, response size capped by the client | `tests/test_review.py::test_parser_rejects_unusable_answers` |
| A technical failure is reported as poor image quality | Technical reasons (`api_*`) are stored only with `processing_failed`, never as quality issues | `tests/test_bot_storage.py::test_pass2_failure_keeps_section1` |

Residual risks (P9):

- Pass 2 sends the image and the pass-1 text to the processor a second time. This is no
  new data category (the same content was already sent), but it doubles the exposure
  window and the cost per image. `REVIEW_PASS_ENABLED=false` turns it off.
- The validation cannot prove a value is right; it only shows where pass 2 differs from
  pass 1. Both passes can be wrong the same way.
- Table row associations are not modelled in the pass-2 schema; a value moved between
  rows without changing is not detected.
- No confidence score is stored (`confidence_kind = unavailable`); the logprob spike was
  not run (it needs real images and real requests).

## 9. P10 additions: manual editing, review marks and the audit trail

| Abuse case | Control | Evidence |
|---|---|---|
| A user reads or edits another user's field, record or image by guessing or reusing an ID | Every service call loads the row by `(id, user_key)` joined to an active image; another user's ID raises the same `NotFoundError` as a missing one; nothing is written | `tests/test_editing.py::test_another_users_ids_are_not_found`, `test_two_users_edit_their_own_records` |
| The AI value is lost or rewritten by edits | `field_versions` is append-only (trigger); version 1 (`ai_pass2`) is never changed; restore and undo append a copy | `tests/test_editing.py::test_ai_version_survives_any_sequence` (property test), `test_versions_and_audit_rows_cannot_be_updated` |
| The audit trail is altered to hide an edit | `audit_events` rejects `UPDATE` (trigger, recreated by migration 0004); the action is a closed list; rows go only with a purge of the whole image | `tests/test_editing.py::test_versions_and_audit_rows_cannot_be_updated`, `test_purge_removes_versions_and_audit_with_the_image` |
| Edited values or audit values are readable at rest | Values, old and new audit values are sealed with the image key, the AAD binding account, image, table, column and row | `tests/test_editing.py::test_edit_appends_a_user_version_and_keeps_the_ai_value` |
| Two clients edit the same field and one change is silently lost | Optimistic versioning: an edit names the version it edited; the second gets `ConflictError` | `tests/test_editing.py::test_concurrent_edits_second_gets_conflict` |
| A crash during an edit leaves a half-written state | One transaction per action (version, audit, findings) | `tests/test_editing.py::test_crash_mid_edit_leaves_the_previous_version_current` |
| A user value is "corrected" or blocked by the checks | Luhn, IBAN and digit-count checks on user values are recorded as findings only; the value is stored as entered | `tests/test_editing.py::test_user_values_are_kept_even_when_checks_fail` |
| Editing becomes a financial action (confirm, post, settle a transaction) | The service's public operations are a fixed allow-list checked by a test; none creates, posts, confirms or settles anything | `tests/test_editing.py::test_public_operations_are_an_allow_list_without_financial_actions` |
| Classification set to a value outside the schema | Closed value sets per record kind (`KIND_DIMENSIONS`, `DIMENSIONS`) | `tests/test_editing.py::test_classification_values_are_closed_sets` |

Residual risks (P10):

- The audit trail is tamper-evident only against the application (triggers). Someone
  with write access to the database file can drop a trigger; the threat model of §5
  (host compromise) applies.
- Audit rows of an image are deleted with the image on purge (Plan §8: deletion wins over
  history). The deletion ledger keeps the purge fact, not the edits.
- Delete and restore audit rows carry no value (content-free).

## 10. P11 additions: the Mini App API process

| Abuse case | Control | Evidence |
|---|---|---|
| IDOR: a user reads or changes another user's image, record, field or job by ID (the main risk) | Every query is scoped by `user_key` from the session; objects are loaded by `(id, user_key)`; a foreign, unknown or malformed ID is 404 with the same body | `tests/test_webapi.py::test_idor_every_route_with_a_foreign_id_is_404` (all 18 ID routes, image bytes included), `test_lists_never_contain_another_users_data`, `test_malformed_ids_and_unknown_paths_are_404` |
| Forged, replayed or old `initData` | HMAC validation with constant-time compare; one `hash`; duplicate keys refused; `auth_date` at most 1 hour old, not in the future; user ID from the validated `user` field only | `test_init_data_valid`, `test_init_data_refused` (10 cases), `test_init_data_bool_user_id_is_refused` |
| Stolen session token used for long | Opaque random token, stored hashed in memory; 15-minute idle, 12-hour absolute; delete-all ends every session; no cookies (no CSRF) | `test_session_idle_and_absolute_expiry`, `test_sessions_are_bounded_and_stored_hashed`, `test_delete_all`, `test_harness_clock_drives_auth` |
| A compromised API process acts as the bot, calls the processor or reaches the KMS | The API gets only the derived WebApp secret, `PSEUDONYM_KEY` and the key-holder socket; it refuses to start when it sees the bot token, the processor key or the KMS credential; it never writes the deletion ledger | `test_api_settings_refuse_bot_secrets`, `test_api_refuses_to_start_with_bot_secrets`, `test_delete_restore_purge_and_empty_trash` (the API vault cannot purge) |
| A route that performs a financial action or an admin content view | Route allow-list compared with the router; forbidden words checked | `test_route_allow_list` |
| Original upload or embedded metadata (EXIF, GPS) leaks | Only the prepared derivative and the thumbnail are served; detail responses carry no EXIF, blob IDs, paths or `user_key` | `test_image_routes_stream_derivatives_only`, `test_metadata_and_identifiers_never_in_responses` |
| Content or tokens in logs | One declared, content-free event per request (route name, method, status, duration); no path, ID, query, body or token | `test_logs_carry_no_content` |
| Brute force and floods | Per-IP, per-user and per-user write limits; session starts per IP; 64 KiB body limit; JSON only | `test_rate_limits`, `test_editing_routes` (413, 400, 422) |
| Clickjacking, MIME sniffing, referrer leaks, caching | CSP `default-src 'none'` with frame ancestors limited to Telegram's web origins; `nosniff`; `no-referrer`; `no-store` on every response | `test_security_headers_and_csp` |

Residual risks (P11):

- Sessions live in the API's memory: an API restart signs everyone out (by design), and
  more than one API instance would need shared session storage.
- The API runs as the same user as the bot on the shared data volume (P15 decides the
  container users); the least-privilege boundary is the secrets it holds, not the
  filesystem.
- Searching encrypted values decrypts up to 2,000 recent records per request (bounded).
- Public exposure (TLS, reverse proxy, firewall) is out of scope until P15.

## 11. Data export (P12)

| Threat | Mitigation | Test (`tests/test_export.py`) |
|---|---|---|
| Exporting another user's data (IDOR, injected filters, a `user_key` field) | The request is resolved server-side against the session's `user_key`. Every ID is checked by `(id, user_key)`, and one foreign ID gives 404 for the whole request. Filter keys and values come from allow-lists. Dates must fall in the 400-day window. There is no field that names a user. | `test_idor_and_filter_manipulation` |
| Download link leaked or replayed | The token has 256 random bits and is kept only as a SHA-256, in memory. It is single use (consumed before the file is read) and valid for 10 minutes. It is never logged: the request log has route names only, and the access log is off. Responses carry `no-store` and `attachment`. | `test_link_is_single_use_and_expires_after_ten_minutes`, `test_nothing_in_logs` |
| Export file read from disk or a backup | The file is sealed with a per-export AES-GCM key held only in the API's memory. It is mode 0600 under a 0700 directory, with a random name. The plaintext ZIP is built in memory and never written. A restart deletes every file. | `test_export_file_is_encrypted_and_private`, `test_restart_removes_files_and_closes_rows` |
| Export outlives a deletion | The file and key are deleted when the user deletes or purges an included image through the API (at once), and when the bot does so (sweeper every 30 s, and a check before issuing a link and before every download). They are also deleted at delete-all, on cancel, at link expiry and after 1 hour. | `test_file_and_key_deleted_when_an_item_is_deleted`, `test_item_deleted_by_the_bot_is_caught_by_the_sweeper`, `test_delete_all_removes_exports_and_history`, `test_sweeper_removes_unlinked_exports_after_an_hour` |
| Location and device metadata leaving with an image | The cleaned derivative is the default. Exact originals need the `originals` part plus the confirmation token, which the frontend sends only after showing the warning (D16). | `test_images_cleaned_by_default_originals_only_after_confirmation` |
| Full card, account and IBAN numbers in the export | Structured columns are masked (last 4 digits shown) unless the user chooses full numbers. Raw text is excluded unless selected. Masking never changes a stored value. | `test_identifiers_masked_unless_full_numbers_chosen` |
| CSV formula injection | Cells starting with `=`, `+`, `@`, a tab, a carriage return, or `-` not followed by a digit get a `'` prefix in the CSV only. JSON stays exact. | `test_csv_persian_text_formula_neutralisation_and_ai_user_columns`, `test_neutralise_rules` |
| Search text stored at rest | The history row records only `has_query: true`. | `test_search_query_is_not_stored_in_history` |
| Resource exhaustion | One open export per user, an image cap, a size cap (checked before and after building), and the general rate limits. | `test_caps_and_one_export_at_a_time` |
| Partial or corrupt files after a crash or a full disk | The package is written to a `.part` file and renamed only when complete. On failure the partial file is removed and the row becomes `failed` with a code. | `test_crash_during_generation`, `test_disk_full`, `test_cancel_while_building` |

Residual risks:
- After download, the file is outside the application's control. The dialog, `README_FA.txt` and the help say so.
- The token sits in a URL, so a proxy that logs URLs would record it. Mitigations: single use, a 10-minute life, and no reverse proxy before P15. Configuring the P15 proxy not to log query paths is an owner step.

## 12. The Mini App frontend (P13)

| Threat | Mitigation | Test |
|---|---|---|
| Script injection through stored values (extracted text, edited values, file-derived strings) | Every value is set with `textContent`; there is no `innerHTML`, `insertAdjacentHTML`, `eval`, `new Function` or string timer in the code. The CSP allows only same-origin scripts and no inline script or style. | `test_webapp_ui.py::test_stored_values_are_text_not_markup`, `test_csp_blocks_inline_script`; `test_webapp_static.py::test_no_unsafe_dom_or_storage_api`, `test_html_has_no_inline_script_or_style`, `test_shell_csp_is_strict` |
| Session token theft from storage or URLs | The token lives in a module variable only: no `localStorage`, `sessionStorage`, IndexedDB, cookie or URL. Requests use `credentials: 'omit'` and `no-referrer`. The launch data stays in memory. | `test_no_token_in_storage_url_or_cookies`, the end-to-end test's storage check, `test_no_unsafe_dom_or_storage_api` |
| Data sent to third parties | No external runtime request: no CDN, analytics, web font service or Telegram script. CSP `connect-src`, `img-src`, `font-src` are `'self'` (images also `blob:`). | `test_only_same_origin_requests`, `test_no_external_urls`, `test_telegram_script_is_not_vendored_or_loaded` |
| Shoulder-surfing and screenshots of identifiers | Card, account and sheba numbers are masked by default (last 4 digits), in fields and in free text (digit runs of 10 or more); showing them needs a tap. | `test_identifiers_masked_by_default`, `test_extracted_text_masked_by_default`, end-to-end test |
| Clickjacking | `frame-ancestors` only Telegram's web origins. | `test_webapi.py::test_shell_is_served_with_its_own_csp` |
| Path traversal or file disclosure through the static route | Files are an in-memory allow-list keyed by exact relative path; nothing is read from disk per request. | `test_shell_serves_only_listed_files` |
| Forged events from other frames | The bridge accepts `postMessage` events only from `https://web.telegram.org`, parses JSON and uses the data only for colours, insets and button IDs. | code review (`js/tg.js`); behaviour in real clients is part of the owner's manual acceptance |
| Accidental destructive actions | Delete, purge, empty trash, delete-all, cancel and export of originals need a confirmation (Telegram's native popup, else an accessible dialog). Delete-all needs a checkbox and two confirmations. | `test_delete_all_needs_two_confirmations`, `test_export_requires_acknowledgement_and_confirms_originals`, `test_dialog_fallback_is_accessible` |
| Provider name shown to users | The UI says «پردازشگر تصویر». | `test_no_provider_name` (every file), `test_provider_name_not_rendered` |

Residual risks:
- A compromised Telegram client or web origin can still read what it displays; the app
  cannot protect against its own host.
- After «نمایش», a full number is on screen until hidden or the screen changes.
- The bridge is tested against the documented protocol, not inside real Telegram clients;
  that is the owner's manual acceptance.


## 13. Consolidated status (P14)

The consolidated review of §1–§12 is [SECURITY_REVIEW.md](SECURITY_REVIEW.md); the data
inventory and privacy audit are [PRIVACY.md](PRIVACY.md); the recovery procedures are
[RECOVERY.md](RECOVERY.md).

| Abuse case | Control | Evidence (P14) |
|---|---|---|
| Hostile or malformed images (bombs, truncation, polyglots, random bytes) | Header-first validation, pixel limits before decoding, re-encoding to a stripped derivative, worker limits | `tests/test_adversarial_images.py` (property-based), with the earlier corpus; found and fixed F-10 (Pillow warnings escaping the decoder) |
| Plaintext left at rest anywhere along the whole flow | Encryption of every content column and blob; temporary files removed; exports removed after download | `tests/test_integration_e2e.py` (scan of all roots after each step, with a planted-leak self-check) |
| Cross-user access under load | `user_key` scoping | `scripts/load_api.py`: 0 foreign IDs in 11,702 responses |
| Loss of the data disk | Off-site set plus a surviving ledger copy; tombstones applied first | `tests/test_dr_drill.py::test_data_disk_loss_restore_from_offsite` |
| Loss of the whole server | **Refused** (fail-closed) | `test_total_server_loss_is_refused_fail_closed`; finding **F-1 (high, open)** |
| Vulnerable dependencies | Hash-pinned locks; `pip-audit` | No known vulnerabilities (2026-12-10) |
| Vulnerable OS packages in the image | Image scan | **Not done** (F-2) |

Residual risks (consolidated): F-1 to F-9 (F-10 fixed) in SECURITY_REVIEW.md §2, plus the residual
risks of §5 and §7–§12, which are unchanged.
