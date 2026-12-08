# Phase 1 — Project Foundation: Implementation Notes

Status: implemented (2026-12-07), with logging privacy corrections on 2026-12-08 (§9: fail-closed events; §10: third-party omission and field schemas). Awaiting owner review.

Phase 1 creates the foundation modules only. There is **no Telegram handling, no image
processing, no OCR, no quality analysis, no classification, no report generation, no
storage and no worker supervision** in this phase. The entry point
(`python -m image_inspector`) validates the configuration, prepares temporary storage,
logs a startup line and exits. It is a placeholder, not a bot.

## 1. What is implemented

| Module | Purpose |
|---|---|
| `image_inspector/config.py` | `Settings` (pydantic-settings): env vars plus an optional secrets directory, range checks, combination rules, production rules. Errors list field names and reasons, never values. See [CONFIGURATION.md](../CONFIGURATION.md). |
| `image_inspector/errors.py` | `ErrorCode` and the exception hierarchy (`ConfigError`, `TempStorageError`, `PathRejectedError`). Not in ARCHITECTURE §4; added so error codes are stable. |
| `image_inspector/logging_setup.py` | Structured logging (JSON or console), correlation IDs, declared events, fail-closed message and field handling (§2). |
| `image_inspector/log_fields.py` | Strict field specs for event schemas (§2, §10). |
| `image_inspector/security/pseudonym.py` | HMAC-SHA256 user keys (§3). |
| `image_inspector/security/tempfiles.py` | `TempStorage`: job and worker-scratch directories under one root, safe cleanup, stale sweep (§4). |
| `image_inspector/report/digits.py` | `normalize_digits`: the 20 Persian and Arabic-Indic digits map to ASCII; every other code point is unchanged. |
| `image_inspector/__main__.py` | Placeholder entry point. Exit codes: `0` ok, `2` invalid configuration, `3` temp storage unusable. |
| `docker/Dockerfile`, `compose.yaml` | Hardened container foundation (§5). |

## 2. Logging and redaction (implemented behaviour)

Logs are an allow-list design, not a best-effort filter. Logging **fails closed**: only
declared event identifiers are emitted as message text, and only schema-validated values
are emitted as fields. This is the state after the corrections in §9 and §10.

**Event identifiers**
- Project code logs `log_event(logger, level, "event_name", field=value)`. An event is emitted only if:
  1. it is a `str` that fully matches `^[a-z][a-z0-9_.-]{0,63}$`;
  2. it was **declared** with `declare_event("event_name", field=FieldSpec, ...)`, a module-level call with constants;
  3. it contains no registered secret.
- Declaration is required because the format alone cannot tell an identifier from data. For example, a lowercase filename such as `scan_01.jpg`, or a `token_hex` key, matches the pattern.
- `log_event()` raises `InvalidEventNameError` **before any log record is created**. Its message is fixed (`log event name must match ^[a-z][a-z0-9_.-]{0,63}$ and be declared`) and never includes the rejected value.
- **Direct project-logger calls** (`image_inspector.*`) get no trust from the logger name. An f-string, a pre-built string or a non-string object is emitted as `[non-event project message omitted]`. printf arguments are dropped, never rendered.

**Third-party loggers**
- **Every** message from a logger outside `image_inspector.*` is emitted as the fixed marker `[third-party message omitted]`. This applies with or without arguments, positional or mapping style.
- No part of the template is kept, and the arguments are never rendered or even inspected. Only the level, logger name, correlation ID and a message-free exception summary remain.

**Structured fields (event-specific schemas)**
- Each declared event lists its allowed fields, and each field has a `FieldSpec` (`image_inspector/log_fields.py`):

  | Spec | Accepts |
  |---|---|
  | `IntField(min, max)` | an `int` (not `bool`) within inclusive bounds |
  | `FloatField(min, max)` | a finite `int` or `float` (not `bool`) within inclusive bounds |
  | `BoolField()` | a `bool` |
  | `EnumField({...})` | exactly one of a fixed set of code constants |
  | `VERSION_FIELD` | `\d{1,4}\.\d{1,4}\.\d{1,4}` |
  | `USER_KEY_FIELD` | the pseudonymous key, 64 lowercase hex |
  | `SOURCE_LOCATION_FIELD` | `<module>.py:<line>` |
  | `ERROR_CODE_FIELD` | the `ErrorCode` values |
  | `EXCEPTION_TYPE_FIELD` | built-in exception class names plus project error class names |
  | `WARNING_CATEGORY_FIELD` | built-in warning class names |

- **There is no free-text string type.** Being short does not make a string safe.
- **Unknown fields, and values that fail their spec, are omitted.**
  - Only their **count** is emitted, as `ii_omitted_fields`; never their names or values.
  - Values are also omitted if they contain a registered secret.
  - Validation happens in `log_event()`, so rejected values never enter the `LogRecord`. The formatter validates again, and a record that is not an emittable project event keeps no fields.
- **`user_key` vs raw Telegram IDs.**
  - `user_key` may be declared only with `USER_KEY_FIELD`.
  - There is no field type for raw Telegram IDs: `telegram_id`, `user_id` and `chat_id` cannot be declared.
  - An ID passed under `user_key` fails the 64-hex format.
  - An ID passed under a metric fails the metric's bounds.
- **Sensitive-looking field names cannot be declared at all.** This is a defence-in-depth check, not the primary control. It covers `text`, `result`, `caption`, `filename`, `path`, `user_id`, `chat_id`, `telegram_id`, names ending in `_key` except `user_key`, and names containing token, secret, password, telegram, …. Declaration errors are fixed messages.
- Redeclaring an event with a different schema is an error.

**Declared application events**

| Event | Fields |
|---|---|
| `startup` | `version` (VERSION); `app_env`, `log_level`, `log_format` (enums of the `Settings` literals); `job_timeout_seconds`, `worker_count`, `queue_max_size`, `max_file_size_mb`, `max_image_pixels`, `stale_dir_max_age_seconds` (`IntField` with the `Settings` bounds; a test checks they match) |
| `foundation_ready` | `phase` (`IntField(1, 1)`). This replaces the earlier free-text `note` field. |
| `temp_storage_unavailable` | `error_code` (ERROR_CODE) |
| `temp_sweep_done` | `removed`, `errors` (`IntField(0, 10_000_000)`) |
| `temp_sweep_entry_failed`, `temp_cleanup_failed` | `error_type` (EXCEPTION_TYPE) |
| `python_warning` | `category` (WARNING_CATEGORY); `location` (SOURCE_LOCATION). A custom warning class or a non-`.py` file name is omitted. |

**Other channels**
- **Correlation IDs** come only from the context variable. A record attribute set through `extra=` is ignored. `correlation_scope(id)` accepts only 16 lowercase hex characters.
- **Logger names** that are not plain dotted names are replaced by `[invalid logger name]`.
- **Exceptions** are logged as type names, frame locations (file, line, function) and the cause-chain types. Exception messages are never logged.
- **Python warnings** are logged as category and location only (`warnings.showwarning` is replaced).
- **Registered secrets** (`BOT_TOKEN`, `PSEUDONYM_KEY`) and Telegram-token-shaped strings are scrubbed from frame paths, and can never be part of an emitted event or field value.
- **Formatter failures** print a fixed line instead of logging's default dump of the record.

**Tests**
- `tests/test_logging_fail_closed.py` logs to the real `sys.stderr`, in both JSON and console format, and checks stdout and stderr at the file-descriptor level.
- `tests/test_log_schemas.py` covers the specs, the declaration rules and the application schemas.
- `tests/test_logging.py` covers record shape, correlation IDs, exceptions, warnings and handler behaviour.

## 3. Pseudonymisation

`Pseudonymizer.user_key(user_id)` returns `HMAC-SHA256(PSEUDONYM_KEY, "image-inspector:user:v1:" + str(user_id))` as 64 hex characters.

**This is pseudonymous, not anonymous.** Anyone who holds the key can recompute the key for a known Telegram ID and so link the records. The key must stay secret. Rotating it breaks the link to all earlier records.

The test suite includes a known-answer test, determinism, key separation, the absence of the raw ID in the output, input rejection (`bool`, non-`int`, `≤ 0`), a repr that hides the key, and a check that the object cannot be pickled.

## 4. Temporary storage

- Layout: `<TEMP_ROOT>/jobs/<32 hex>` and `<TEMP_ROOT>/workers/<worker id>`. Directories are mode `0700`, files `0600`.
- The root must be absolute, must not be a system directory, must contain no symlinks, must be owned by the running user, and is set to `0700`.
- Names are checked against strict patterns, and every resolved path must stay inside its parent. Path-escape attempts (`..`, absolute paths, separators, NUL, symlinks) raise `PathRejectedError`.
- Files are created with `O_CREAT|O_EXCL|O_NOFOLLOW`. Removal uses `shutil.rmtree`, and every removal checks `shutil.rmtree.avoids_symlink_attacks`. If the platform's `rmtree` is not symlink-attack safe, the removal is refused with `TempStorageError`.
- `TempStorage.job()` is a context manager that removes the job directory on success and on any exception, including `KeyboardInterrupt`.
- `sweep_stale(now, active=...)` removes entries older than `STALE_DIR_MAX_AGE_SECONDS`. **Phase 1 limitation:** it cannot know by itself which directories are in use. The future worker supervisor (Phase 2) must pass the active set. Startup is safe because nothing runs yet. The `STALE ≥ 2 × JOB_TIMEOUT` rule is the margin.

## 5. Docker foundation

The Dockerfile has these stages: `base`, `deps`, `runtime` and `test`.
- Base image pinned by digest.
- Dependencies installed with `pip --require-hashes --no-deps --only-binary=:all:` from `requirements.lock`.
- A virtualenv is copied into the runtime stage, which has no build tools and no dev dependencies.
- The container runs as non-root uid/gid `10001`.
- `ENTRYPOINT python -m image_inspector`.

`compose.yaml` (service `bot`):

| Setting | Value |
|---|---|
| `init` | `true` |
| `read_only` | `true` |
| tmpfs `/app/tmp` | `noexec,nosuid,nodev,mode=0700,uid=10001` |
| `user` | `10001:10001` |
| `cap_drop` | `ALL` |
| `security_opt` | `no-new-privileges:true` |
| `pids_limit` | `${PIDS_LIMIT:-64}` |
| `mem_limit` | `${MEM_LIMIT:-1g}` |
| `cpus` | `${CPUS:-1.0}` |
| `pid:` key | none (the container keeps its own private PID namespace) |
| `restart` | `"no"` |
| logs | json-file with rotation |

The limits are **placeholders, not measurements**. They are sized in Phase 7 from real data.

**Not implemented:** worker containment. L2 (process-group and parent-death handling in the supervisor) and L3 (the container as last line of containment, verified by the bot-kill test) are Phase 2 deliverables. `init: true` and the private PID namespace are prerequisites, not proof. No containment test exists yet.

## 6. Results actually obtained (2026-12-07, in the development sandbox)

| Check | Command | Result |
|---|---|---|
| Lock files | `make lock-check` | in sync |
| Lint | `ruff check .` / `ruff format --check .` | all checks passed / all files formatted |
| Types | `mypy` (strict, package + tests) | no issues in 19 source files |
| Tests (host, Python 3.12.3, **run as root**) | `pytest --cov` | **218 passed, 1 skipped**: `test_root_without_write_permission_is_rejected` skipped because root bypasses directory permissions. Coverage: 96% statements+branches. |
| Tests (container, Python 3.12.16, **uid 10001**, read-only rootfs) | `docker run --rm --read-only --tmpfs /tmp ... image-inspector:phase1-test -q` | **189 passed, 1 skipped**: the owner-mismatch test skipped because it needs root to `chown`. The 29 repo-hygiene tests are host-only (repo files are not in the image). |
| Image build | `docker build --target runtime` / `--target test` | succeeded: runtime 219 MB, test 376 MB |
| Non-root | `docker run --entrypoint id` | `uid=10001(app) gid=10001(app)` |
| Missing config | run without secrets | exit 2, both `Field required`, no values printed |
| Hardened run | `--init --read-only --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 64 --memory 512m --tmpfs /app/tmp…` with fake secrets | exit 0, three JSON log lines, 0 occurrences of either secret |
| No tmpfs | read-only rootfs without `/app/tmp` tmpfs | exit 3 (`temp_storage_unavailable`) |
| Image hygiene | image `Env` and `docker history` | only expected variables; no proxy, CA or secret values in config or history |
| Compose | `docker compose config --quiet`; `docker compose create` + `docker inspect` | valid; `ReadonlyRootfs=true Init=true PidsLimit=64 PidMode="" CapDrop=[ALL] SecurityOpt=[no-new-privileges:true]`, tmpfs as configured, `User=10001:10001`, `Restart=no`. The container was created only, never started, then removed. |

Environmental notes:
- The sandbox reaches PyPI through a TLS-intercepting proxy. The Docker build therefore used `--network host`, a proxy build arg and an **optional** BuildKit secret `build_ca` holding the proxy CA. The secret is mounted only for the `pip install` step and is absent from the image (verified). Normal builds (`make docker-build`) need none of this. TLS verification was never disabled.
- These results come from this sandbox, not from the target VPS. Nothing was measured on, deployed to or connected to any VPS.

## 7. Deviations from the Phase 0 plan

1. **Flat package** (`image_inspector/` at the repo root, no `src/`), as in ARCHITECTURE §4. Only the Phase 1 modules exist. `errors.py` is an addition.
2. **`compose.yaml` is at the repo root**, not under `docker/` as sketched in §4, so that `docker compose` works without `-f`. `compose.prod.yaml` belongs to Phase 8.
3. **No pre-commit hooks.** `make check` is the single gate (lock-check, lint, typecheck, test).
4. **No implicit `.env` loading** by the application. Only env vars and the secrets dir are read. `make run` and Compose supply `.env`. This prevents a stray `.env` from being used silently.
5. **Logging is stricter than "redaction filter"** (§2): printf arguments are always redacted, prebuilt third-party messages are omitted, and warnings are logged as category and location only. Debugging data must be added as explicit, non-sensitive structured fields.
6. **Extra `TempStorage` helpers**: `child_path` and `open_new_file`, so later phases never build paths by hand.
7. **Compose `restart: "no"`** for Phase 1, because there is no long-running process yet. The restart policy is decided in Phase 8.
8. **Optional `build_ca` build secret** (§6). It is a sandbox and corporate-proxy aid, not a requirement.
9. **Hygiene tests are host-only**. They check the repository and are excluded from the image via `.dockerignore`.
10. **Privilege-dependent tests skip** with an explicit reason: one test skips on the host (root) and a different one in the container (non-root). Each behaviour is exercised in one of the two runs.

## 8. Known limitations and open items

- The target VPS CPU architecture is unknown. On aarch64, PaddlePaddle has no cp312 wheel on PyPI (see `THIRD_PARTY_LICENSES.md`). This affects the Phase 3 OCR benchmark scope.
- The `sweep_stale` active-set contract (§4) must be honoured by the Phase 2 supervisor.
- The container's resource limits are unmeasured placeholders.
- Worker containment (L2/L3) and its acceptance tests are not implemented (Phase 2).
- uv printed a deprecation warning about the sandbox's `UV_NATIVE_TLS` variable. It is environment-only and does not affect the project.

## 9. Security correction: fail-closed logging (2026-12-08)

**Issue found in review.** In the original Phase 1 commit (`b0d6b2b`), `_safe_message()`
emitted any message from an `image_inspector.*` logger if it had no printf arguments.
It only scrubbed secrets and applied the 200-character limit. So
`logger.info(f"OCR result: {user_ocr_text}")` would have logged private content.
`log_event()` also accepted any string as its event. No current code path logged user
content (Phase 1 has none), but the safeguard depended on developer discipline instead
of failing closed.

**Correction** (`image_inspector/logging_setup.py`). §10 replaces some of these rules: `declare_events()` became `declare_event()` with schemas, third-party templates are no longer kept, and the field-name handling changed. §2 describes the current behaviour.
- `EVENT_NAME_PATTERN = ^[a-z][a-z0-9_.-]{0,63}$`, plus `declare_events()` (a registry of declared identifiers), `is_valid_event_name()` (format only) and `is_emittable_event()` (format, declared and no secret).
- `log_event()` raises `InvalidEventNameError` (fixed message) before a record is created.
- `_safe_message()` no longer trusts project loggers. Non-emittable messages become `[non-event project message omitted]`, and printf arguments to project loggers are dropped.
- Field names that are not identifiers are dropped and counted. Invalid logger names are replaced.
- Unchanged:
  - sensitive-field redaction, the scalar-only rule and the length limits
  - exception-message suppression
  - `SafeStreamHandler`'s fixed error line
  - warning handling
  - third-party omission and argument redaction
- `__main__.py` and `security/tempfiles.py` declare the events they emit. `python_warning` is declared in `logging_setup.py`.

**Regression tests** (`tests/test_logging_fail_closed.py`, 48 test cases). Every one asserts that no private value appears in captured stdout or stderr. They cover:
1. a project f-string containing private text;
2. pre-built OCR-like, filename, caption and user-ID messages, plus non-string message objects, through a project logger;
3. `log_event()` with private text as the event;
4. `log_event()` with invalid identifiers (empty, uppercase, leading digit, spaces, newline, `%`, 65 characters, ZWNJ, a non-ASCII lookalike, non-`str`, and well-formed but undeclared names), checked to create no `LogRecord` and to give an error message without the value;
5. a valid event with sensitive fields and non-identifier field names;
6. a valid event with printf arguments;
7. third-party pre-built private messages;
8. exceptions whose messages and causes contain private data;
9. a lowercase-hex secret that matches the identifier format;
10. invalid logger names;
11. every legitimate application event, and an end-to-end entry-point run emitting `startup`, `temp_sweep_done` and `foundation_ready`.

Three existing tests in `tests/test_logging.py` were adjusted. They had asserted the old
behaviour (scrubbed or length-limited project prose). They now assert the marker, or
test the same scrubbing on the third-party template path.

**Negative control (executed):** with the old `_safe_message()` and `log_event()`
behaviour temporarily restored, 32 of the 48 new tests failed. With the correction they
pass.

### 9.1 Results after the correction (2026-12-08, development sandbox)

| Check | Result |
|---|---|
| `make check`: lock-check, ruff lint and format, mypy strict (20 files) | lock files in sync; all checks passed; no issues |
| Host tests (Python 3.12.3, **run as root**) | **268 passed, 1 skipped** (`requires_non_root`: root bypasses directory permissions); coverage 96%, `logging_setup.py` 98% |
| Container tests (uid 10001, read-only rootfs) | **238 passed, 1 skipped** (`requires_root`: chown to another uid). The 30 repo-hygiene tests are host-only. |
| Image rebuild (runtime and test targets) | succeeded (219 MB / 376 MB) |
| Runtime smoke: `id` | `uid=10001(app)` |
| Runtime smoke: no config | exit 2, field names only |
| Runtime smoke: hardened run with fake secrets | exit 0; events `startup`, `temp_sweep_done`, `foundation_ready`; 0 secret occurrences; 0 omission markers (all application events are declared) |
| Runtime smoke: read-only rootfs without tmpfs | exit 3; events `startup`, `temp_storage_unavailable` |
| Image config and history | user `10001:10001`; no proxy, CA or secret values |
| Compose: `config --quiet`; `create` + `inspect`, never started, then removed | valid; `ReadonlyRootfs=true Init=true PidsLimit=64 PidMode="" CapDrop=[ALL] SecurityOpt=[no-new-privileges:true]`, tmpfs `0700` uid 10001, `Restart=no` |

Environment note: the Docker daemon was not running in the new sandbox instance, so it
was started locally (`dockerd`) before these checks. The build used the same sandbox-only
proxy flags described in §6.

## 10. Final logging privacy hardening (2026-12-08)

**Issues found in review of `fe69bcc`:**
1. Third-party messages *with* printf arguments kept their template text. A library calling `log.warning(f"Document content: {text} %s", v)` would have logged `text`.
2. `safe_fields()` accepted any identifier-shaped field name with any short scalar string. So `result=<OCR text>` or `telegram_id=123456789` would have been logged, because protection relied on name denylists.

**Correction:**
- **Third-party messages:** every non-project message is the fixed marker. The template is not kept, and the arguments are never rendered or inspected (a test uses arguments whose `__str__` and `__repr__` raise).
- **Field schemas:** `declare_event(name, **fields)` with explicit `FieldSpec`s (§2), in a new module `image_inspector/log_fields.py`. Unknown fields and invalid values are omitted before the record is created, with only the count emitted. There is no free-text field type. Sensitive names and raw-ID names cannot be declared. `user_key` must use `USER_KEY_FIELD`.
- **Call sites and declarations:**
  - All seven application events were given schemas (table in §2).
  - `foundation_ready` lost its free-text `note` field; it is now `phase=1`.
  - `python_warning` now passes the raw basename and line number, which its schema validates.
- **Additions, same class of channel:**
  - Correlation IDs are taken only from the context variable and must be 16 lowercase hex characters. Before this, a library could set `extra={"correlation_id": ...}`.
  - Fields attached to non-event or third-party records are dropped.

**Regression tests.** Every privacy test runs in **both JSON and console format** and asserts on stdout and stderr together.

| Case | Test |
|---|---|
| Third-party f-string templates with printf arguments | `test_third_party_fstring_template_with_printf_args` |
| Third-party mapping-style arguments | `test_third_party_mapping_style_args` |
| Arguments never inspected | `test_third_party_args_are_never_inspected` |
| OCR text under `result` | `test_ocr_text_under_result_is_omitted` |
| Raw Telegram IDs under `telegram_id`, `user_id`, `chat_id`, `user_key` and a metric | `test_raw_telegram_id_is_omitted` |
| Filenames under innocuous names (`status`, `user_key`, `name`, `label`, `source`, `kind`) | `test_filename_under_innocuous_field_names` |
| Unknown fields, including private text as field names | `test_unknown_fields_are_omitted_without_names` |
| Invalid strings for allowed fields | `test_invalid_string_values_for_allowed_fields` |
| Invalid numeric values and out-of-range metrics (bool-as-int, NaN, inf, strings, bounds) | `test_invalid_numeric_values_and_out_of_range_metrics` |
| Secrets in otherwise valid fields | `test_secret_values_in_allowed_fields_are_omitted` |
| Every legitimate application event with valid fields | `test_legitimate_events_are_emitted` |
| Real entry-point run with no omissions | `test_application_entrypoint_events` |
| Event validation and secret rejection | carried over from §9 |
| Schema unit tests (specs, declaration rules, `startup` schema matches `Settings` constraints, no free-text application field) | `tests/test_log_schemas.py` |

**Negative controls (executed):**
- With third-party templates kept as before, 8 of the 10 third-party tests failed. The 2 that passed send messages without arguments, which the old code already omitted.
- With permissive field handling restored (any short scalar), 68 of the 76 selected tests failed. Of the 8 that passed, 4 are event-name tests selected by the keyword filter, 2 pass `None`, which the permissive control also dropped, and 2 test secrets, which the separate secret check handles.

### 10.1 Results (2026-12-08, development sandbox)

| Check | Result |
|---|---|
| `make check`: lock-check, ruff lint and format, mypy strict (22 files) | lock files in sync; all checks passed; no issues |
| Host tests (Python 3.12.3, **run as root**) | **441 passed, 1 skipped** (`requires_non_root`); coverage 96% (`logging_setup.py` 99%, `log_fields.py` 92%). The three logging test files hold 247 tests. |
| Container tests (uid 10001, read-only rootfs) | **409 passed, 1 skipped** (`requires_root`). The 32 repo-hygiene tests are host-only. |
| Image rebuild (runtime and test targets) | succeeded (219 MB / 376 MB) |
| Runtime smoke: `id` | `uid=10001(app)` |
| Runtime smoke: no config | exit 2, field names only |
| Runtime smoke: hardened run, `LOG_FORMAT=json` and `console` | exit 0 in both; events `startup` (all ten schema fields present), `temp_sweep_done` (`removed=0 errors=0`), `foundation_ready` (`phase=1`); 0 secret occurrences; 0 `omitted` markers |
| Runtime smoke: read-only rootfs without tmpfs | exit 3; `temp_storage_unavailable` with `error_code=E_TEMP_STORAGE` |
| Image config and history | user `10001:10001`; no proxy, CA or secret values |
| Compose: `config --quiet`; `create` + `inspect`, never started, then removed | valid; `ReadonlyRootfs=true Init=true PidsLimit=64 PidMode="" CapDrop=[ALL] SecurityOpt=[no-new-privileges:true]`, tmpfs `0700` uid 10001, `Restart=no` |

The Docker daemon was not running in the sandbox again and was started locally
(`dockerd`). The build used the sandbox-only proxy flags from §6.

**Remaining limitations**
- An enum or fixed-format field can only be as safe as its declaration. A developer could declare an `EnumField` containing private constants, which is not plausible for code constants. Review of `declare_event()` calls remains part of code review.
- Field-name sensitivity checks are a denylist, used only at declaration time as defence in depth. The schemas are the control.
- Exception summaries keep frame file paths (scrubbed of secrets) and function names. These come from code, not user input.
- Third-party diagnostics are now invisible except for level, logger name and exception type. Debugging a library in Phase 2+ will need explicit, schema-declared project events around library calls.
