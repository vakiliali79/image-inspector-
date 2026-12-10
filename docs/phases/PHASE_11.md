# Phase P11 — Mini App backend API and authentication

Status: **implemented, not accepted.** Started under the owner's recorded waiver of gate
rule 1 (`PHASE_7.md` §5). The manual acceptances of P7–P10 and Closure C remain open.
Nothing was deployed or exposed: the API binds to `127.0.0.1` by default and refuses a
non-loopback address outside `development` and `APP_ENV=production` before P15.

Specification: `DELIVERY_PLAN.md` P11; `CATEGORIZATION_PLAN.md` §7.4, §11, §12.4, §14.1.

## 1. Implementation plan

1. Separate process `python -m image_inspector.webapi` with its own settings and least
   privilege (derived WebApp secret only).
2. `initData` validation and in-memory hashed sessions (Q10).
3. Read models scoped by `user_key`; image derivatives streamed after decryption.
4. Routes of §12.4 except export (P12), in one allow-list; middlewares for headers, logs,
   errors, rate limits and authentication.
5. Cross-process actions: purge, delete-all, cancel and retry are recorded by the API and
   carried out by the bot.
6. Tests (auth, sessions, IDOR, headers, rate limits, logs, failure cases, performance),
   API reference, configuration, threat model §10.

## 2. Specification conflicts and decisions

| Item | Plan says | Done | Why |
|---|---|---|---|
| Purges from the API | "go through the same purge module, serialised by a lock" | The API marks the image due for purge (inaccessible at once); the bot purges it at its next tick (every minute) through the same purge module | Each process holds the ledger chain in memory; two writers would need a cross-process lock and chain reload around every append. One writer keeps the ledger simple and verifiable. The user-visible effect (immediately inaccessible) is the same. |
| Delete-all from the API | — | `users.deletion_state = 'deleting'`, every image inaccessible at once, sessions ended; the bot completes it at its next tick; new sessions are refused (409) meanwhile | Same reason (ledger). |
| Cancel and retry | Routes listed | Recorded in the database; the bot polls every 2 seconds (`sync_api_jobs`) and acts within its queue and limits | The API never calls the processor (§14.1). |
| `POST {subject}/review-state` and `POST {subject}/marks` | Two routes | One route, `POST /{images\|records\|fields}/{id}/marks` | The four marks of §21 cover the review state. |
| Undo | — | `POST /fields/{id}/undo` added | §21 asks for undo; P10 service function. |
| Recently Deleted list | Implied by §12.3 | `GET /trash` | Needed by the screen. |
| Sessions storage | "stored hashed on the server" | In the API's memory (SHA-256 of the token) | No new table; restart signs out (documented). |
| `auth_date` in the future | — | Refused beyond 60 s skew | Defence in depth. |
| Query search | `query` parameter | Decrypts the newest 2,000 records' current values | Values are encrypted; bounded work. |

## 3. What was built

- `image_inspector/webapi/`:
  - `config.py`: `ApiSettings` (least privilege; refuses bot token, processor key, KMS credential;
  loopback only before P15);
  - `auth.py`: `initData` validation, `SessionStore`, `derive_webapp_secret`;
  - `ratelimit.py`;
  - `queries.py`: read models, all scoped by `user_key`;
  - `app.py`: routes, middlewares, error mapping;
  - `help_fa.py`;
  - `__main__.py`: process entry, `derive-secret` owner tool writing a 0600 file.
- Storage:
  - migration `0005_api.sql` (`processing_jobs.requested_by`, list indexes);
  - `Database(owner=False)` (no migration, refuses a version mismatch);
  - `SecureStorage.attach()` (API start: no bootstrap, roll, backup, replay or ledger write);
  - vault `request_purge`, `request_delete_all`, `complete_deletions`, `api_jobs`,
    `cancel_requests`, `cancel_queued`, `create_job(requested_by=)`;
  - the maintenance tick now runs due purges and pending deletions every minute.
- Bot: `sync_api_jobs` (every 2 s) runs API retries and honours API cancels.

## 4. Tests and evidence

| Plan test | Where (`tests/test_webapi.py` unless noted) |
|---|---|
| `initData` valid, tampered, expired, missing | `test_init_data_valid`, `test_init_data_refused` (10 cases), `test_init_data_bool_user_id_is_refused`, `test_session_route` |
| Session idle and absolute expiry | `test_session_idle_and_absolute_expiry`, `test_harness_clock_drives_auth`, `test_sessions_are_bounded_and_stored_hashed` |
| IDOR suite (every route with a foreign ID → 404, image bytes included) | `test_idor_every_route_with_a_foreign_id_is_404`, `test_lists_never_contain_another_users_data`, `test_malformed_ids_and_unknown_paths_are_404` |
| Route allow-list (no financial route, no admin content route) | `test_route_allow_list`, `test_every_private_route_needs_a_session` |
| Rate limits | `test_rate_limits` |
| Headers and CSP | `test_security_headers_and_csp` |
| No content in request logs | `test_logs_carry_no_content` |
| Metadata never in responses | `test_metadata_and_identifiers_never_in_responses`, `test_image_routes_stream_derivatives_only` |
| Least privilege | `test_api_settings_refuse_bot_secrets`, `test_api_refuses_to_start_with_bot_secrets`, `test_api_settings_profile_rules`, `test_derive_secret_tool_writes_0600_and_prints_nothing_secret` |
| Editing, review, deletion, jobs, usage, settings routes | `test_editing_routes`, `test_lists_filters_and_cursors`, `test_delete_restore_purge_and_empty_trash`, `test_delete_all`, `test_jobs_cancel_and_retry`, `test_usage_limits_storage_settings_dashboard_help`, `test_image_detail_content` |
| Bot carries out API retries and cancels | `tests/test_bot_storage.py::test_bot_runs_retries_and_cancels_recorded_by_the_api` |
| Failure: database busy | `test_database_busy_returns_503` |
| Failure: bot restart during API use | `test_bot_restart_during_api_use` |
| Failure: purge while a client is reading | `test_purge_while_client_reads` |
| Schema version mismatch refused | `test_migration_mismatch_is_refused` |
| Performance: 10,000 records per user | `test_list_performance_10000_records`, `test_concurrent_requests_are_serialised_safely` |

Performance measured in this session (container, not the VPS; median of 10 requests,
10,000 records of one user, page of 50): `GET /records` 7.2 ms, `GET /images` 0.7 ms,
`GET /records?kind=card` 2.3 ms; search over the newest 2,000 records 32 ms. These are
development-container numbers, not a capacity claim for the VPS.

### 4.1 Gate

`make check` (lock check, ruff, ruff format, mypy strict, pytest with coverage), run twice:

1. **Failed**, exit 2: 1102 passed, 1 failed, 2 skipped; coverage 77%. The failure was
   `test_repo_hygiene::test_no_literal_invisible_or_bidi_characters[image_inspector/webapi/help_fa.py]`.
   The Persian help text contained literal zero-width non-joiners. Fix: they are written as
   `\u200c` escapes, and the lines are re-wrapped to stay within 100 columns. The text is unchanged.
2. **Passed**, exit 0: 1103 passed, 2 skipped in 293 s; coverage 77% (9935 statements);
   ruff, format and mypy clean.

## 5. Manual acceptance — pending

The plan asks the owner to open a local test Mini App shell (no public exposure) and call
routes through a test client. The shell is P13; the routes can be exercised now with
`uv run --frozen pytest -v tests/test_webapi.py`. Not run by the owner; not accepted.

## 6. Limitations

- Sessions are in memory: an API restart signs everyone out; one API instance only.
- Purge and delete-all requested in the API complete at the bot's next tick (≤ 1 minute);
  until then the data is inaccessible but still on disk (encrypted).
- Cancel and retry depend on the bot running; a retry with the bot stopped stays queued
  and is run when the bot starts (start-up recovery).
- The API and the bot share the data volume as the same user (container users are a P15
  decision).
- No export routes (P12) and no frontend (P13).
