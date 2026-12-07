# Phase 1 — Project Foundation: Implementation Notes

Status: implemented, awaiting owner review. Date: 2026-12-07.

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
| `image_inspector/logging_setup.py` | Structured logging (JSON or console), correlation IDs, redaction (§2). |
| `image_inspector/security/pseudonym.py` | HMAC-SHA256 user keys (§3). |
| `image_inspector/security/tempfiles.py` | `TempStorage`: job and worker-scratch directories under one root, safe cleanup, stale sweep (§4). |
| `image_inspector/report/digits.py` | `normalize_digits`: the 20 Persian and Arabic-Indic digits map to ASCII; every other code point is unchanged. |
| `image_inspector/__main__.py` | Placeholder entry point. Exit codes: `0` ok, `2` invalid configuration, `3` temp storage unusable. |
| `docker/Dockerfile`, `compose.yaml` | Hardened container foundation (§5). |

## 2. Logging and redaction (implemented behaviour)

Logs are an allow-list design, not a best-effort filter:

- Project code logs a fixed **event name** plus structured fields (`log_event(logger, level, "event_name", key=value)`).
- **printf arguments are never rendered.** In `log.info("x %s", value)` the `%s` becomes `[REDACTED]`, whatever the value.
- **Field keys** that look sensitive (names containing token, secret, password, credential, …; names ending in `_key`; and exact names such as text, caption, filename, file_id, user_id, chat_id, username, image, exif, …) are redacted. `user_key` (the pseudonym) is allowed. Only scalar values are kept. Strings over 200 characters are replaced by `[OMITTED len=N]`.
- **Registered secrets** (`BOT_TOKEN`, `PSEUDONYM_KEY`) are scrubbed from every string that is output, and anything shaped like a Telegram token is replaced.
- **Third-party loggers** (outside `image_inspector.*`): messages are omitted entirely unless they are templates with arguments (whose arguments are then redacted).
- **Exceptions** are logged as type names, frame locations (file, line, function) and the cause chain types. Exception messages are never logged, because they can contain data.
- **Python warnings** are logged as category and location only (`warnings.showwarning` is replaced). This was added after the container test run found a short warning text passed through verbatim (see §7).
- A formatter failure prints a fixed line instead of logging's default dump of the record.

Tests feed the real secrets, message text, captions, filenames, OCR-like text and raw user IDs through every path above, then assert that none of them appear in the output.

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
