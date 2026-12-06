# Image Inspector — Acceptance Criteria

General criteria for **every** phase (G):

- G-1: All automated tests for the phase are executed. The real command and output summary are recorded in `docs/phases/PHASE_N.md`.
- G-2: `ruff` and `mypy` pass on the changed code (when relevant tooling exists, from Phase 1 on).
- G-3: The phase documentation is written: scope delivered, decisions, deviations, known limitations, how to run its tests.
- G-4: One separate commit (or a clearly grouped set) per phase on the development branch. No secrets in git.
- G-5: No paid AI API, no AGPL/GPL runtime dependency, no runtime model download introduced.
- G-6: Any user-visible numbers produced in the phase use ASCII digits only.
- G-7: The owner explicitly approves before the next phase starts.

---

## Phase 0 — Planning

- [ ] The 8 documents exist in `docs/` and are consistent with each other.
- [ ] Open questions are listed for the owner.
- [ ] No code, no dependency installation, no model download, no VPS changes.

## Phase 1 — Foundation

- [ ] The package skeleton matches ARCHITECTURE §4 (or the deviations are documented).
- [ ] `config.py` loads from env, rejects invalid values with clear errors, and the tests cover defaults and validation failures.
- [ ] The bot token is read from env/secret, never printed. A test asserts the token value never appears in log output.
- [ ] The logging redaction filter is tested: message text, OCR text and raw user IDs do not appear in logs.
- [ ] Temp file manager: job dirs are created only under the configured root. Path-escape attempts are rejected (tested). Cleanup runs on both success and exception (tested). The sweeper removes stale dirs (tested).
- [ ] `normalize_digits`: all 20 Persian/Arabic-Indic digits map to ASCII. A property test shows every non-digit code point is unchanged, the function is idempotent, and Persian words with ZWNJ are preserved.
- [ ] `docker build` succeeds. The container runs as non-root and starts a placeholder entrypoint that validates the config.
- [ ] `THIRD_PARTY_LICENSES.md` exists. Wheel availability for Python 3.12 + the OCR runtime on the target CPU architecture is verified and recorded.

## Phase 2 — Bot core

- [ ] `/start`, `/help`, `/settings`, `/stats` respond in Persian (tested with mocked Telegram).
- [ ] Settings persist in SQLite and survive a restart.
- [ ] Photo and image-document messages are accepted. Non-image content is rejected politely.
- [ ] Oversized files are rejected *before* download (tested via `file_size`).
- [ ] Invalid, corrupt and decompression-bomb files are rejected with the correct Persian message (fixtures tested).
- [ ] EXIF orientation is applied and metadata is stripped (tested with a fixture that carries orientation and GPS tags).
- [ ] Per-user rate limit and single active job are enforced. The global queue is bounded and overflow is rejected with a message (tested).
- [ ] The stub pipeline runs in the process pool. A timeout kills and replaces the worker and cleans the temp dir (tested).
- [ ] After N success and failure jobs the temp root is empty (tested).
- [ ] Users never see stack traces. A correlation ID is shown on errors.

## Phase 3 — OCR

- [ ] A benchmark report exists comparing the candidate engines: CER and WER for Persian, English and mixed sets, p50/p95 latency, peak RSS. The primary engine choice is justified.
- [ ] **Quantitative targets on the clean printed synthetic set** (rendered at ≥ 24 px text height): Persian CER ≤ 5%, English CER ≤ 3%. On the moderately degraded set the results are reported, with no hard gate. The targets will be revisited if the benchmark shows them unrealistic, with owner approval.
- [ ] Output text is in Unicode logical order: tests with known Persian, English and mixed strings pass.
- [ ] Reading order: on multi-line and two-column Persian fixtures, the extracted order matches the expected order.
- [ ] Each line has a bounding box and a confidence. Low-confidence and unreadable regions are produced on degraded fixtures.
- [ ] An image without text produces "no text detected" (not an error).
- [ ] Rotated (90/180/270) fixtures are corrected before recognition.
- [ ] No post-correction or dictionary substitution is applied. A test confirms the engine output passes through unchanged except for the documented normalisations.
- [ ] Model files are pinned, their checksums verified at build time, and no network access is needed at runtime (tested with the network disabled in the container).

## Phase 4 — Quality analysis

- [ ] Every check listed in REQUIREMENTS §1.4 is implemented or explicitly deferred with a reason.
- [ ] On synthetic degradations with known parameters: the blur, dark, overexposed, low-contrast, rotation, skew (±2° accuracy for 3-15° skew), crop and JPEG-quality checks detect the degradation at medium or high severity in ≥ 90% of cases, and do not fire at medium or high on clean controls in ≥ 90% of cases.
- [ ] Glare and cropped-text issues include regions.
- [ ] Each issue has a severity, a confidence, metric values and a suggestion key.
- [ ] Runtime for all checks on a 12 MP image is ≤ 1.5 s on the dev machine (measured and reported).

## Phase 5 — Classification

- [ ] The rule-based classifier works with no ML model present.
- [ ] Evaluation on a labelled set (≥ 10 images per class where feasible, synthetic or real): confusion matrix and per-class accuracy are reported. Top-1 accuracy is reported for the rules mode and the ML mode.
- [ ] Low-confidence results return "other/uncertain" (tested).
- [ ] If the ML model fails to load, the classifier falls back to rules automatically (tested).
- [ ] The RAM and latency added by ML mode are measured and recorded.

## Phase 6 — Report engine

- [ ] Quality and readability scores are deterministic for given metrics, bounded to 0-100, and monotonic in each penalty (property tests).
- [ ] Readability is N/A when no text exists.
- [ ] Every score lists its top contributing factors.
- [ ] **No Persian or Arabic-Indic digit appears in any rendered report** (tested across all snapshot fixtures, including OCR text containing Persian digits).
- [ ] HTML escaping: OCR text containing `<`, `>`, `&` renders safely (tested).
- [ ] Messages ≤ 4096 characters each. Long text produces a `.txt` attachment (tested at the threshold boundaries).
- [ ] Uncertain text is visibly marked. The "OCR confidence is not accuracy" wording is present.
- [ ] Snapshot tests for short and full reports, for a document, a photo without text, and a severely degraded image.
- [ ] Manual check on at least 2 Telegram clients that the RTL layout and the numbers display correctly (screenshots in the phase doc).

## Phase 7 — Integration and testing

- [ ] End-to-end tests (mocked Telegram → real pipeline → report) pass for every image category.
- [ ] A real-image campaign across all categories (owner-supplied, non-sensitive) has its results documented, including failures.
- [ ] Performance measured on a machine matching the target VPS tier: p50/p95 latency, peak RSS per worker, cold start time. Targets from NFR-PERF are met, or the deviations are documented and approved.
- [ ] A soak test of ≥ 200 sequential jobs shows no unbounded RSS growth, and the temp dir is empty afterwards.
- [ ] Privacy audit: a log scan finds no OCR text or message content. Failure-path tests leave no files.
- [ ] Every known bug is fixed or tracked with severity.

## Phase 8 — Production deployment (only with explicit authorisation)

- [ ] Pre-flight report of the VPS (read-only inspection) is approved by the owner before any change.
- [ ] Deployed as an isolated Compose project with resource limits. No other service's config, ports or volumes are modified.
- [ ] Container: non-root, read-only rootfs (except the data/tmp volumes), `no-new-privileges`, no published ports.
- [ ] The secret does not appear in the image layers (`docker history` / scan checked) or in the logs.
- [ ] Image vulnerability scan results are recorded, with no unaddressed critical findings.
- [ ] Health check is green. A restart-on-failure test passes. A backup and restore of SQLite is tested.
- [ ] Production smoke test: `/start` plus 3 image types processed successfully on the live bot.
- [ ] `DEPLOYMENT.md`, `OPERATIONS.md` and `USER_GUIDE_FA.md` are complete.
