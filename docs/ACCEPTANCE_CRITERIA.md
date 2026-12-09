# Image Inspector — Acceptance Criteria

> **Superseded in part (2026-12-09): DeepSeek migration.** The local OCR system (Tesseract,
> image-quality analysis, rule-based classification, the OCR report) is **retired** and has been
> removed from the code. Every image is now analysed by the external DeepSeek vision API
> (`deepseek-flash`), with no OCR and no fallback. Wherever this document describes local-only
> processing, "no paid AI APIs", OCR engines, OCR models or OCR settings, that text is
> history only. The current design is in
> [phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md).

Status: Phase 0 (revision 3).

General criteria for **every** phase (G):

- G-1: All automated tests for the phase are executed. The real command and output summary are recorded in `docs/phases/PHASE_N.md`.
- G-2: `ruff` and `mypy` pass on the changed code (when relevant tooling exists, from Phase 1 on).
- G-3: The phase documentation is written: scope delivered, decisions, deviations, known limitations, how to run its tests.
- G-4: One separate commit (or a clearly grouped set) per phase on the development branch. No secrets in git.
- G-5: No paid AI API, no AGPL/GPL runtime dependency, no runtime model download introduced. No dependency or model added without a verified licence entry (TD-17).
- G-6: Any user-visible numbers produced in the phase use ASCII digits only.
- G-7: The owner explicitly approves before the next phase starts.

---

## Process-cleanup test rules (apply to Phase 2, 3, 7 and 8)

- **Termination bound `T_KILL` = 5 s**, measured from the triggering event (deadline overrun, worker `SIGKILL`, bot `SIGKILL`) to the moment the process no longer exists (or, for container tests, the container has exited and no process from it remains). The bound is a test constant recorded in the phase doc. It allows for scheduling and reaping, not for slow cleanup.
- **Strict assertions for ordinary killable processes.** Every worker and compliant helper must be gone within `T_KILL`. Liveness is checked through `/proc`, against the PID start time to rule out reuse.
- **`D`-state exclusion.** The immediate-termination guarantee excludes processes *deliberately* placed in uninterruptible kernel `D` state, because Linux cannot guarantee their immediate death. Regular cleanup tests use only killable stub or real processes. A survivor found during a regular test is a failure, and its `/proc` state is recorded, even if that state is `D`. `D`-state handling is covered by a separate test of supervisor behaviour (Phase 2).
- **Failures are failures.** A failed containment test (L1, L2 or L3) is recorded as a failure in the phase doc with its output. It is never skipped on Linux, never retried until it passes without recording the failure, and never counted as passed because the L4 startup recovery sweep later removed the survivor. Bot-kill tests assert within `T_KILL` **before** any new bot instance (and thus any startup sweep) is started.
- **Platform.** These tests run on Linux. On other platforms they report an explicit "not supported" result, which does not count towards phase acceptance. Phase acceptance requires Linux results.

---

## Phases C and P7–P15 (planned 2026-12-09)

The acceptance criteria for the closure step and Phases P7–P15 are defined **only** in
[phases/DELIVERY_PLAN.md](phases/DELIVERY_PLAN.md) (gate rules and per-phase exit criteria),
so they are not duplicated here. The "Phase 7 — Integration and testing" and "Phase 8 —
Production deployment" sections below are the original plan; their criteria carry over into
P14 and P15 respectively, extended by DELIVERY_PLAN.md. Phases 3–6 are retired or superseded
by the DeepSeek migration.

## Phase 0 — Planning

- [ ] The 8 documents exist in `docs/` and are consistent with each other.
- [ ] Open questions are listed for the owner.
- [ ] No code, no dependency installation, no model download, no VPS changes.
- [ ] Revision 1 corrections applied: worker timeout/termination design, logical-order bidi handling, OCR model claims treated as hypotheses, classifier weight licensing, raw vs normalised text, pseudonymous statistics with retention.
- [ ] Revision 2 corrections applied: race-safe parent-death signal set-up, and helper subprocess containment with an honest statement of what is guaranteed (ARCHITECTURE §11.2–11.3).
- [ ] Revision 3 corrections applied: the `D`-state residual limitation is reflected in NFR-PERF-08/09; immediate containment (L2/L3) is distinguished from startup recovery (L4); test rules and time bounds for process-cleanup tests are defined.

## Phase 1 — Foundation

- [ ] The package skeleton matches ARCHITECTURE §4 (or the deviations are documented).
- [ ] `config.py` loads from env, rejects invalid values with clear errors, and the tests cover defaults and validation failures.
- [ ] `BOT_TOKEN` and `PSEUDONYM_KEY` are read from env/secret and never printed. A test asserts that neither value appears in log output.
- [ ] `pseudonym.py`: HMAC-SHA256 user key. The same ID gives the same key, different keys give different results, and the raw ID never appears in the output (tested). The documentation calls it pseudonymous, not anonymous.
- [ ] The logging redaction filter is tested: message text, captions, filenames, OCR text and raw user IDs do not appear in logs.
- [ ] Temp file manager: job and worker-scratch dirs are created only under the configured root. Path-escape attempts are rejected (tested). Cleanup runs on both success and exception (tested). The sweeper removes stale dirs (tested).
- [ ] `normalize_digits`: all 20 Persian/Arabic-Indic digits map to ASCII. A property test shows every non-digit code point is unchanged (including ZWNJ, ZWJ, `ي`, `ك`, `٫`, `٪`) and the function is idempotent.
- [ ] `docker build` succeeds. The container runs as non-root and starts a placeholder entrypoint that validates the config.
- [ ] `THIRD_PARTY_LICENSES.md` exists with exact versions and licences. Wheel availability for Python 3.12 + each candidate OCR runtime on the target CPU architecture is verified and recorded.

## Phase 2 — Bot core

- [ ] `/start`, `/help`, `/settings`, `/stats` respond in Persian (tested with mocked Telegram).
- [ ] Settings persist in SQLite (keyed by `user_key`) and survive a restart.
- [ ] Photo and image-document messages are accepted. Non-image content is rejected politely.
- [ ] Oversized files are rejected *before* download (tested via `file_size`).
- [ ] Invalid, corrupt and decompression-bomb files are rejected with the correct Persian message (fixtures tested).
- [ ] EXIF orientation is applied and metadata is stripped (tested with a fixture that carries orientation and GPS tags).
- [ ] Per-user rate limit and single active job are enforced. The global queue is bounded and overflow is rejected with a message (tested).
- [ ] **Worker supervision** (tested with stub workers):
  - [ ] Workers are started with the `spawn` context and each leads its own process group.
  - [ ] A job that blocks inside native code (not interruptible from Python) is terminated at its deadline. Within `T_KILL`, the worker PID **and every PID in its process group, including a child process the stub started**, no longer exist.
  - [ ] After termination, the job dir and the worker scratch dir are deleted, and a replacement worker reaches `READY`. The replacement starts only after the old worker is confirmed dead.
  - [ ] A job running on another worker at the same time completes normally (no pool-wide failure).
  - [ ] A worker crash (abrupt exit) fails only its own job, is cleaned up and is replaced.
  - [ ] Exceeding the RSS cap triggers the termination sequence.
  - [ ] **Linux only**: all items below follow the process-cleanup test rules above (`T_KILL`, `D`-state exclusion, failures recorded as failures).
  - [ ] **Parent-death race test**: a test hook delays the worker entry *before* `PR_SET_PDEATHSIG` is installed, and the parent (a test harness standing in for the bot) exits during that delay. The worker detects `os.getppid() != expected_parent_pid` right after installing the signal and exits immediately without loading models. A harness acting as subreaper confirms the worker is reaped promptly instead of continuing.
  - [ ] **Helper launcher race test**: the same scenario one level down. The worker dies before the helper launcher has installed its parent-death signal, and the launcher exits without executing the helper binary.
  - [ ] **Bot-kill test without a container**: while a worker is running a job *and* a stub helper subprocess (a long-running allow-listed stub program started through `workers/helpers.py`), the bot process gets `SIGKILL`. Within `T_KILL`, and **before any new bot instance or startup sweep runs**, neither the worker PID nor the helper PID exists (checked through `/proc`, against PID start times to rule out reuse). This verifies L2 alone. A survivor is an L2 containment failure.
  - [ ] **Bot-kill test in the container**: the same scenario in the Docker container built from the Phase 1 foundation (`init: true`, private PID namespace). Within `T_KILL` of the bot being killed, the container has exited and neither the worker nor the helper is left running (checked from the host, before any restart). A survivor is an L2/L3 containment failure.
  - [ ] **Worker-crash test with helper**: killing only the worker (`SIGKILL`) while its helper runs leaves no helper alive within `T_KILL`. The supervisor's post-mortem finds the process group empty before the replacement starts.
  - [ ] Helpers run in the worker's process group (PGID check). A source scan finds no subprocess call outside `workers/helpers.py`, and no `start_new_session`, `process_group`, `preexec_fn` or `shell=True` in it.
  - [ ] **Startup sweep test**: stale `pgid` records with a live, matching stub process are cleaned up at start-up. A record whose PGID now belongs to an unrelated process (start time mismatch) is ignored, and that process is left untouched. This test verifies **recovery only**. It is separate from, and never substitutes for, the bot-kill containment tests.
  - [ ] **`D`-state supervisor behaviour** (simulated: the process-state reading is injected as `D`, so no real process is put in `D` state): the supervisor keeps the worker slot out of service, does not delete or reuse the job dir, logs an alert, and completes cleanup and replacement only after the exit is confirmed.
  - [ ] Graceful shutdown leaves no worker or helper processes (within the shutdown grace period plus `T_KILL`) and empty temp dirs.
- [ ] After N success, failure, timeout and crash jobs, the temp root is empty (tested).
- [ ] **Storage privacy**: a schema test asserts that no table has columns for image data, OCR text, message text, filenames, Telegram file IDs or raw user IDs, and that `events` has no image class.
- [ ] **Retention**: pruning deletes rows older than the configured retention for each table (tested with a fake clock). The "delete my data" action removes the user's settings, daily usage and events rows (tested).
  - *Planned change (2026-12-09; effective when Phase 7 is accepted):* the storage-privacy and retention criteria above are extended, not removed, by the P7 exit criteria in [phases/DELIVERY_PLAN.md](phases/DELIVERY_PLAN.md) (encryption, byte-exact raw text, deletion ledger, backup and key lifecycle, quota).
- [ ] Users never see stack traces. A correlation ID is shown on errors.

## Phase 3 — OCR

- [ ] **Model registry**: every benchmarked model has a complete `MANIFEST.json` entry (exact name, version, source, SHA-256, code licence, weight licence, usage restrictions, redistribution terms, conversion provenance). The build verifies checksums.
- [ ] **Persian capability check**: for each candidate recognition model, the dictionary inspection result (Persian-specific letters, Persian digits, ZWNJ handling) is recorded. The Arabic-script-for-Persian hypothesis is confirmed or rejected by data.
- [ ] **Benchmark report** comparing RapidOCR/ONNX, PaddleOCR and Tesseract (any of them may be excluded only with a recorded reason, for example an unavailable model or a licence problem). It reports Persian CER and WER, English CER and WER, mixed-text CER, p50/p95 latency and peak RSS, on clean and degraded sets. The selected engine is justified from these numbers and approved by the owner.
- [ ] **Quantitative targets on the clean printed synthetic set** (text rendered at ≥ 24 px height): Persian CER ≤ 5%, English CER ≤ 3%. On the degraded set the results are reported, with no hard gate. If the benchmark shows a target is unrealistic, a change requires owner approval.
- Phase 3 status (owner, 2026-12-08): reading order **accepted, 12/12**; exact text **not accepted, 9/12**, kept as the separate outstanding criterion below. Details: `docs/phases/PHASE_3.md` §7.
- [ ] **Exact text** (separate criterion, outstanding): every output-order fixture matches its ground truth code point by code point after `text_norm` rules. Phase 3 result: 9/12.
- [x] **Output order** (reading order accepted 12/12; exact text is the separate criterion above): for the selected engine, the output-order fixture suite (pure Persian, Persian + ASCII/Persian digits, Persian + English words, punctuation, ZWNJ) matches the ground truth code point by code point. The code base contains no generic string or character reversal (review checklist item, plus a test of the layout stage on mixed lines).
- [ ] **Raw text preservation**: a test confirms that `text_raw` equals the engine output exactly (no substitution, digit conversion, Unicode normalisation or inserted control characters).
- [ ] Reading order: on multi-line and two-column Persian fixtures, the extracted line/block order matches the expected order.
- [ ] Each line has a bounding box and a confidence. Low-confidence and unreadable regions are produced on degraded fixtures.
- [ ] An image without text produces "no text detected" (not an error).
- [ ] Rotated (90/180/270) fixtures are corrected before recognition.
- [ ] If the selected engine uses a helper executable (for example the Tesseract CLI): the binary is verified not to be set-ID or capability-bearing, not to daemonise and not to change its process group. The Phase 2 bot-kill, worker-crash and timeout tests are repeated with the real helper under the same process-cleanup test rules (`T_KILL`, no startup sweep before the assertion), and no helper process survives.
- [ ] No runtime network access is needed (tested with the network disabled in the container).

## Phase 4 — Quality analysis

- [x] Every check listed in REQUIREMENTS §1.4 is implemented or explicitly deferred with a reason.
- [x] On synthetic degradations with known parameters: the blur, dark, overexposed, low-contrast, rotation, skew (±2° accuracy for 3-15° skew), crop and JPEG-quality checks detect the degradation at medium or high severity in ≥ 90% of cases, and do not fire at medium or high on clean controls in ≥ 90% of cases.
- [x] Glare and cropped-text issues include regions.
- [x] Each issue has a severity, a confidence, metric values and a suggestion key.
- [x] Runtime for all checks on a 12 MP image is ≤ 1.5 s on the dev machine (measured and reported).

Status (2026-12-09): met on synthetic evidence; **accepted by the owner** as synthetic evidence only, not as proof of real-world accuracy. Results, caveats and decisions: `docs/phases/PHASE_4.md` §5, §8 and §9.

## Phase 5 — Classification

Status (2026-12-09): **accepted by the owner**, including all documented limitations. Rules-only; no ML shipped. Evaluation is synthetic only (real Tesseract: 73/96 correct, 15 `unknown`, 8 wrong class); no real-world accuracy is claimed. Evidence and standing limitations: `docs/phases/PHASE_5.md` §8 and §9.

- [x] The rule-based classifier passes its tests in an environment **without any ML model or ML runtime installed**.
- [x] Evaluation on a labelled set (≥ 10 images per class where feasible, synthetic or real): confusion matrix and per-class accuracy are reported for rules mode (and ML mode, if a checkpoint was cleared). *(Synthetic only, 12 per class.)*
- [x] Low-confidence results return "other/uncertain" (tested).
- [ ] If the ML model fails to load, the classifier falls back to rules automatically (tested). **Not applicable**: no ML model shipped; fallback designed only (PHASE_5.md §3.3).
- [x] **If an ML checkpoint is proposed**: its code licence, weight licence, usage restrictions (model card/AUP), redistribution terms and conversion provenance are verified from primary sources, recorded in `MANIFEST.json`, and approved by the owner *before* it is included in the image. Otherwise ML mode is not shipped, and this is recorded. *(ML not shipped; recorded in PHASE_5.md §3 and TD-05.)*
- [ ] The RAM and latency added by ML mode (if shipped) are measured and recorded. **Not applicable** (not shipped); rules mode measured in PHASE_5.md §5.4.

## Phase 6 — Report engine

Status (2026-12-09): **implemented, awaiting the owner's review**; not accepted. Evidence: `docs/phases/PHASE_6.md` §5 and §8. The manual rendering test is open.

- [x] Quality and readability scores are deterministic for given metrics, bounded to 0-100, and monotonic in each penalty (property tests). *(`tests/test_report_scores.py`; the scores use the Phase 4 issue severities, PHASE_6.md §2.)*
- [x] Readability is N/A when no text exists.
- [x] Every score lists its top contributing factors.
- [x] **No Persian or Arabic-Indic digit appears in any rendered report or in `text_norm`** (tested across all snapshot fixtures, including OCR text containing Persian digits).
- [x] **Text representations** *(Phase 3 builder, `tests/test_ocr_text.py`; reused unchanged)*:
  - [x] `text_norm` differs from `text_raw` only at positions covered by enabled rules N1–N4 (a character-level diff test).
  - [x] N4 (Yeh/Kaf) fires only when enabled.
  - [x] `text_raw` is never modified. *(Also checked after rendering: `test_report_does_not_modify_stage_results`.)*
  - [x] ZWNJ and all uncovered characters are preserved (property test).
- **Bidi**:
  - [x] Tests assert that no directional control characters (U+200E, U+200F, U+202A–U+202E, U+2066–U+2069) appear in `text_raw`, `text_norm`, the extracted-text section of the report or the TXT attachment. *(The report's presentation copy strips them; `text_raw` keeps what OCR returned, so the assertion is made on the messages, the report part of the TXT and its `text_norm` section. By the owner's decision of 2026-12-09, the TXT ends with a labelled `Raw OCR Text (text_raw)` section that holds `text_raw` verbatim, including any such characters and Persian digits: it is the one deliberate exception, PHASE_6.md §3.)*
  - [ ] Template text contains only the marks chosen from the rendering test. **Open**: no marks are inserted until the rendering test is done.
  - [x] Logical order of extracted text is unchanged from the OCR stage to the delivered message and the TXT (code-point equality test).
- [ ] **Telegram rendering test** (manual, documented with screenshots): Telegram Android, iOS, Desktop and Web (at least those available to the owner/dev, minimum 2), covering Persian with ASCII numbers, percentages, scores like `87/100`, dates like `1405/09/15`, embedded English words, and lines starting with a number or a Latin word. Problems found are fixed or recorded. **Not done**: it needs the owner's real Telegram clients (PHASE_6.md §6).
- [x] HTML escaping: OCR text containing `<`, `>`, `&` renders safely (tested).
- [x] Messages ≤ 4096 characters each. Long text produces a `.txt` attachment (tested at the threshold boundaries).
- [x] Uncertain text is visibly marked. The "OCR confidence is not accuracy" wording is present.
- [x] Snapshot tests for short and full reports, for a document, a photo without text, and a severely degraded image.

## Phase 7 — Integration and testing

- [ ] End-to-end tests (mocked Telegram → real supervised workers → report) pass for every image category.
- [ ] A real-image campaign across all categories (owner-supplied, non-sensitive) has its results documented, including failures.
- [ ] Performance measured on a machine matching the target VPS tier: p50/p95 latency, peak RSS per worker, cold start and worker-replacement time. Targets from NFR-PERF are met, or the deviations are documented and approved.
- [ ] A soak test of ≥ 200 sequential jobs, including induced timeouts and crashes, shows no unbounded RSS growth, **no surviving orphan processes** (after each of at least 10 induced bot-process kills, the worker and helper process count returns to baseline within `T_KILL`, before the bot is restarted, so a startup sweep cannot mask a containment failure), and an empty temp dir afterwards. Any survivor is recorded as a containment failure.
- [ ] Privacy audit: a log scan finds no OCR text, message content or filenames. A database scan finds only allowed fields. Failure-path tests leave no files.
- [ ] Every known bug is fixed or tracked with severity.

## Phase 8 — Production deployment (only with explicit authorisation)

- [ ] Pre-flight report of the VPS (read-only inspection) is approved by the owner before any change.
- [ ] Deployed as an isolated Compose project with `init: true`, `mem_limit`, `cpus`, `pids_limit`. No other service's config, ports or volumes are modified.
- [ ] Container: non-root, read-only rootfs (except the data/tmp volumes), `no-new-privileges`, no published ports.
- [ ] Secrets do not appear in the image layers (`docker history` / scan checked) or in the logs.
- [ ] Image vulnerability scan results are recorded, with no unaddressed critical findings.
- [ ] Health check is green. A restart-on-failure test passes. A backup and restore of SQLite is tested. Backup rotation matches the documented retention.
- [ ] Production smoke test: `/start` plus 3 image types processed successfully on the live bot. After the test, no worker or helper processes beyond the configured count exist.
- [ ] With the owner's authorisation, in the production container configuration on the VPS (before go-live, or in an agreed window), the bot process is killed during a job that runs a helper. Within `T_KILL`, the old container instance has exited and no worker or helper process from it remains (host `ps`, checked before the restarted instance runs its startup sweep). A survivor is recorded as a containment failure, not resolved by the restart. The container is confirmed to use a private PID namespace (not `pid: host`).
- [ ] `DEPLOYMENT.md`, `OPERATIONS.md` and `USER_GUIDE_FA.md` are complete. The user guide states the privacy and retention policy (pseudonymous statistics, retention periods, how to delete one's data).
