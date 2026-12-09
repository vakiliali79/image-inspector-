# Image Inspector — Roadmap

> **Superseded in part (2026-12-09): DeepSeek migration.** The local OCR system (Tesseract,
> image-quality analysis, rule-based classification, the OCR report) is **retired** and has been
> removed from the code. Every image is now analysed by the external DeepSeek vision API
> (`deepseek-flash`), with no OCR and no fallback. Wherever this document describes local-only
> processing, "no paid AI APIs", OCR engines, OCR models or OCR settings, that text is
> history only. The current design is in
> [phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md).

## Governance (applies to every phase)

1. Phases run strictly in order. None is skipped or started early.
2. Each phase is self-contained, with its own automated tests and its own documentation (`docs/phases/PHASE_N.md`).
3. Each phase is committed separately on the development branch, with real test output in the phase doc.
4. A test is reported as passed only if it was actually executed in that phase.
5. **The next phase starts only after explicit approval from the owner.**
6. No deployment and no change to the VPS without explicit authorisation. Unrelated VPS services are never touched.
7. No paid AI APIs. Persian OCR requirements are never compromised. ASCII digits in all numeric output.
8. Since the DeepSeek migration, item 7's "No paid AI APIs" is superseded: the configured external image processor is a paid API, and its usage and estimated cost are tracked and shown to users (CATEGORIZATION_PLAN.md §9). ASCII digits in all numeric output still applies.
9. No phase is marked complete without recorded evidence (real test output and the owner's acceptance).

Effort estimates are rough working-session sizes, not calendar promises.

---

## Phase 0 — Vision and technical planning ✅ (this phase)

Deliverables: `PROJECT_VISION.md`, `REQUIREMENTS.md`, `ARCHITECTURE.md`, `ROADMAP.md`, `TECHNICAL_DECISIONS.md`, `RISK_REGISTER.md`, `ACCEPTANCE_CRITERIA.md`, `VPS_REQUIREMENTS.md`.
Revision 1 (documentation only) corrected: the worker timeout/termination design, bidirectional text handling, OCR model claims (now hypotheses to benchmark), classifier weight licensing, raw vs normalised text, and pseudonymous statistics with retention.

Revision 2 (documentation only) corrected the parent-death signal start-up race and defined helper subprocess containment (ARCHITECTURE §11.2–11.3).

Revision 3 (documentation only) aligned the cleanup requirements with the documented `D`-state limitation, separated immediate containment (L2/L3) from startup recovery (L4), and defined process-cleanup test rules.

Exit: owner reviews the documents, answers the open questions, and approves Phase 1.

## Phase 1 — Project foundation (size: S)

Scope:
- Repository layout (`image_inspector/` package skeleton per ARCHITECTURE §4), `pyproject.toml`, lockfile, ruff/mypy/pytest config, pre-commit.
- `config.py` (pydantic-settings) with all limits and defaults. `.env.example`, `.gitignore`, secrets handling.
- `logging_setup.py`: JSON logs, correlation IDs, redaction filter. `security/pseudonym.py`: HMAC-SHA256 user key (pseudonymous).
- `security/tempfiles.py`: job and worker-scratch directories under a fixed root, safe path resolution, cleanup on both success and exception paths, sweeper.
- `report/digits.py`: the digit normaliser. It is foundational, so it is built and tested here even though the report engine comes in Phase 6.
- Dockerfile (multi-stage skeleton, non-root) and `compose.yaml` for local development. No models yet.
- `THIRD_PARTY_LICENSES.md`, plus verification of cp312 wheel availability for the chosen OCR runtime on the target architecture.
- CI-style local script (`make check`: lint, type-check, test).

Out of scope: Telegram handlers, OCR, models.

## Phase 2 — Telegram bot core (size: M)

Scope:
- aiogram app, long polling, graceful shutdown.
- `/start`, `/help`, `/settings` (inline keyboard), `/stats`, all with Persian strings in `messages_fa.py`.
- Access control (allow-list/admins), rate limiting, per-user single job, bounded queue with position feedback.
- Photo and image-document reception, size pre-check, streamed download, `security/validation.py` (magic bytes, decode, pixel limits, EXIF transpose, metadata strip).
- `WorkerSupervisor` with dedicated `spawn` worker processes (process groups, race-safe parent-death signal, helper wrapper and exec launcher, startup recovery sweep, deadline → SIGTERM/SIGKILL of the group → confirmed exit → cleanup → replacement, RSS cap, recycling), running a **stub pipeline** that returns basic image metadata, to prove the end-to-end flow, timeouts, crash handling and cleanup.
- SQLite storage for settings and pseudonymous counters, retention pruning, and the "delete my data" action.
- Error boundary with Persian messages and correlation IDs.

## Phase 3 — Persian and English OCR (size: L) — implemented; owner decisions recorded 2026-12-08

Implementation notes, benchmark, owner decisions and limitations: `docs/phases/PHASE_3.md`. Outstanding: the exact-text accuracy criterion (9/12). Not done from the scope below: basic table detection (could-have).

Scope:
- Build the labelled synthetic + small real benchmark set (Persian, English, mixed; clean and degraded).
- Complete and verify model registry entries (TD-17) for every candidate model. Inspect recognition dictionaries for Persian letters and digits (the Arabic-script-for-Persian hypothesis).
- Benchmark RapidOCR/ONNX, PaddleOCR and Tesseract (TD-03) on Persian CER/WER, English CER/WER, mixed CER, latency and peak RSS. Pick the engine from the measurements and record the decision with owner approval.
- Output-order verification fixtures per engine (logical order; no generic reversal).
- `ocr/` engine adapter(s), orientation handling, script detection, geometric segment ordering, `text_raw` preservation.
- Layout: line → block grouping, RTL/LTR reading order, basic table grid detection (could-have).
- Confidence tiers, low-confidence and unreadable region identification.
- Model files pinned with checksums, fetched in the Docker build stage.

## Phase 4 — Image quality analysis (size: M) — accepted by the owner 2026-12-09

Implementation notes, schema, synthetic benchmark, limitations, deferred checks and the owner's decisions: `docs/phases/PHASE_4.md` (§9). Pure Pillow (TD-04, owner-approved). Synthetic benchmark accepted as synthetic evidence only. Deferred (documented): motion blur, noise, perspective, uneven lighting. Phase 5 starts only on the owner's explicit authorisation.

Scope:
- All checks in ARCHITECTURE §7 as pure functions returning `QualityIssue`.
- Region-aware checks (glare regions, cropped text using OCR boxes, text-region blur).
- Threshold configuration and a first calibration on synthetic degradations, with known ground truth.
- Persian suggestion texts for each issue (keys only; final wording in Phase 6).

## Phase 5 — Image classification (size: M) — accepted by the owner 2026-12-09

Implementation, CLIP-family licence evaluation, synthetic evaluation, limitations and acceptance status: `docs/phases/PHASE_5.md`. Rules-only classifier (Pillow, no model, no ML runtime) for the owner's eight categories, with an `unknown` fallback; advisory only. No ML checkpoint shipped: three candidates rejected on licence (deployed use out of scope or research-only), SigLIP-base passes the licence screen but is not adopted (TD-05) and remains a separate future decision. Accepted with its documented limitations (PHASE_5.md §9): synthetic evaluation only, no real-world accuracy claimed; real Tesseract OCR 73/96 correct (76 %), 15 `unknown`, 8 wrong class; posters with unreadable text may be classified as natural photos; advisory only, never approves or posts financial transactions. Real-world accuracy is not measured (Phase 7). Phase 6 starts only on the owner's explicit authorisation.

Scope:
- Rule-based classifier with documented features and lexicons (fa/en).
- Optional zero-shot ML classifier behind a flag, **only** for a checkpoint whose code licence, weight licence, usage restrictions and redistribution terms are verified and approved. Otherwise ML mode is not shipped.
- The rules classifier is tested with no ML runtime installed.
- Fusion logic, uncertainty threshold, fallback when the model is missing.
- Evaluation on a labelled category set: confusion matrix, latency, RAM. Decision on the default mode per VPS tier.

## Phase 6 — Intelligent report engine (size: M) — superseded by the DeepSeek migration (owner decision Q12, 2026-12-09)

Implementation, scores, layout, splitting, TXT, tests and open items: `docs/phases/PHASE_6.md`. A typed report (`report/`) built from the unchanged OCR, quality and classification results, with a quality score and a readability score (heuristic estimates with factors, built from the accepted Phase 4 severities), Persian short and full templates, ASCII digits, Telegram HTML escaping, deterministic splitting, and a UTF-8 `.txt` when the report needs more than 3 messages or the user asks for it. If report generation fails, the bot falls back to the Phase 5 reply. Open: the manual Telegram rendering test on real clients (so no directional marks are inserted yet); the score weights are not calibrated on real images (Phase 7); the TXT ends with verbatim `text_norm` and `text_raw` sections (owner decision, 2026-12-09). Phase 7 starts only on the owner's explicit authorisation.


Scope:
- Quality score and readability score (ARCHITECTURE §9) with factor explanations.
- Persian report templates (short/full), bidi handling, HTML escaping, message splitting, TXT attachment.
- `text_norm` builder (rules N1–N4; N4 optional), final digit pass over the report, raw/normalised separation tests (TD-12/TD-13).
- Presentation-only directional marks, chosen from a manual rendering test on several Telegram clients (TD-16).
- Uncertain-text marking and the "OCR confidence ≠ accuracy" wording.
- Snapshot tests of rendered reports.

> **Status (2026-12-09, owner decision Q12):** Phase 6 is superseded by the DeepSeek migration; its
> OCR report code no longer exists. Final acceptance of the migration depends on the owner's
> documented real Telegram test ([phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md) §8).

## Inserted phases: secure history, two-pass correction, categorisation, review, Mini App (plan revision 3, 2026-12-09)

Full architecture, decision table D1–D8, conflicts with existing requirements, risks, open
questions (Q1–Q12) and acceptance criteria:
[phases/CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md). **Nothing below has started.**
D2 (encrypted storage) is approved as architecture only; D6 retention, D5 (hosting
deferred) and the owner's answers Q1–Q12 are approved; the remaining design of D1, D3, D4,
D7 and the order D8 are pending approval. The phase numbers are final once the owner
records the migration test result and approves Phase 7.

- **Closure (before Phase 7)**: Phase 6 is recorded as superseded (done). Exit: the owner
  records the real Telegram test of the DeepSeek migration against its checklist.
- **Phase 7 — Secure storage, encryption and the deletion lifecycle** (size: L): normalised
  schema and forward-only migrations; envelope encryption (AES-256-GCM, per-user and
  per-image keys); encrypted private blob store (exact original with metadata, stripped
  display image and thumbnail); pass-1 text stored byte-exact with presentation-only display
  transforms; per-pass token usage and versioned USD pricing; 2 GB quota; Recently Deleted
  (30 days), backend purge, immediate delete-all; deletion ledger, per-backup keys expiring at
  7 days and a restore that cannot resurrect deleted data; privacy docs and `/help` updated in
  the same change. Exit: plan §15.8.
- **Phase 8 — Pass 2: contextual correction, structured extraction, categorisation** (size:
  L): one extra request per image; Section 2 «نتیجه بازبینی و اصلاح هوشمند» at the end of the
  report; Section 1 never modified; deterministic digit-preservation checks; categories A–E;
  technical failures kept separate from image quality; confidence `unavailable` unless
  validated. Exit: plan §15.2.
- **Phase 9 — Manual review and audit trail** (size: M). Exit: plan §15.3.
- **Phase 10 — Mini App backend and authentication** (size: L): `initData` validation,
  sessions, per-user authorisation, IDOR tests, no financial-operation routes. Exit: plan §15.4.
- **Phase 11 — Mini App frontend** (size: L): Persian RTL iOS-style glassmorphism, dashboard,
  history, financial records, review queue, Recently Deleted, help. Exit: plan §15.5.
- The former Phases 7 and 8 below become **Phase 12** (integration, now including cost per
  image over both passes and storage growth) and **Phase 13** (deployment, now including
  domain, TLS, reverse proxy and one authorised HTTPS port; no VPS change before then).

## Phase 7 — Integration and testing (size: L) → renumbered Phase 12

Scope:
- Replace the stub with the full pipeline. End-to-end tests through mocked Telegram.
- Real-world image test campaign across all image categories (owner-supplied, non-sensitive).
- Performance profiling: per-stage timings, peak RSS, throughput at the configured concurrency, cold start time.
- Memory optimisation (working resolution, thread counts, worker recycling, model choice per tier).
- Threshold recalibration, bug fixing, privacy audit (logs contain no content; temp dir empty after N jobs, including failure paths).

## Phase 8 — Production deployment (size: M), requires explicit authorisation → renumbered Phase 13

Scope:
- `compose.prod.yaml`: resource limits, read-only rootfs, tmpfs, health check, restart policy, log rotation.
- VPS pre-flight: inspect existing services and ports (read-only), confirm free resources, and agree on the install path with the owner.
- Deploy, smoke test, verify security (non-root, no open ports, secrets not in the image or logs), run an image vulnerability scan.
- Monitoring (health check, optional alert to the admin chat), a SQLite backup job with rotation matching the retention policy, log rotation, `init: true` and `pids_limit`.
- Final documentation: `DEPLOYMENT.md`, `OPERATIONS.md` (update, rollback, backup and restore), `USER_GUIDE_FA.md`.

---

## Dependency map

Current plan (2026-12-09; P3–P5 retired by the DeepSeek migration):

```
P6 closure ─► P7 storage ─► P8 categorisation ─► P9 review ─► P10 Mini App API ─► P11 Mini App UI ─► P12 integration ─► P13 deploy
```

Original plan (history):

```
P1 foundation ─► P2 bot core ─► P3 OCR ─► P4 quality ─► P5 classify ─► P6 report ─► P7 integration ─► P8 deploy
                       │             └────── OCR boxes feed P4 region checks and P5 features
                       └── stub pipeline replaced in P7
```
