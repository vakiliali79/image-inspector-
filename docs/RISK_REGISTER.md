# Image Inspector — Risk Register

> **Superseded in part (2026-12-09): DeepSeek migration.** The local OCR system (Tesseract,
> image-quality analysis, rule-based classification, the OCR report) is **retired** and has been
> removed from the code. Every image is now analysed by the external DeepSeek vision API
> (`deepseek-flash`), with no OCR and no fallback. Wherever this document describes local-only
> processing, "no paid AI APIs", OCR engines, OCR models or OCR settings, that text is
> history only. The current design is in
> [phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md).

Status: Phase 0 (revision 3).
Scales: Likelihood (L) and Impact (I) are rated 1-5. Score = L × I. Owner is "dev" (development) or "PO" (product owner) unless stated.

| ID | Risk | L | I | Score | Mitigation | Phase |
|---|---|---|---|---|---|---|
| R-01 | **Persian OCR accuracy is lower than expected** with free CPU models, especially on photos (vs scans), small fonts and stylised poster fonts. | 4 | 5 | 20 | Benchmark RapidOCR/ONNX, PaddleOCR and Tesseract on a labelled Persian set before choosing (TD-03). Consider a two-engine mode if the measurements justify it. Preprocessing (deskew, contrast/CLAHE, upscaling small text). Honest confidence marking. Set user expectations in `/help`. | 3, 7 |
| R-02 | **Text-order errors**: an engine emits Arabic-script text in a non-logical order, or mixed fa/en/digit lines come out jumbled. A naive "reverse the string" fix would corrupt numbers and Latin words. | 4 | 4 | 16 | Never reverse generically (TD-16). Code-point-level output-order fixtures per engine. Engines that fail are not selected unless a verified, owner-approved conversion (rule N0) passes all fixtures. Geometric segment ordering only. | 3 |
| R-03 | **Handwritten Persian** is essentially unsupported by free CPU models. | 5 | 3 | 15 | Declare it best effort. Classify handwriting and report low confidence. Never present it as verified. PO to accept (open question 6). | 3, 5 |
| R-04 | **Unknown VPS resources**: too little RAM or CPU, no AVX, or an ARM CPU without compatible wheels. | 3 | 5 | 15 | Tiered configuration (`VPS_REQUIREMENTS.md`). Verify wheels in Phase 1 before writing OCR code. PO to provide specs. | 0, 1 |
| R-05 | **Telegram reachability**: if the VPS is in a network where Telegram is filtered, the bot cannot reach `api.telegram.org`. | ? | 5 | — | Ask the PO (open question 2). Options: a VPS outside the filtered network, or a configured outbound proxy (a proxy library would need licence verification). | 0, 8 |
| R-06 | **Model/package hosts blocked or unstable** from the VPS. | 3 | 3 | 9 | Build images where the network allows, then transfer them. Pin checksums. Models are baked into the image. | 1, 8 |
| R-07 | **OCR framework API churn** across major versions, and a heavy runtime. | 3 | 3 | 9 | Pin exact versions. Wrap behind the `OcrEngine` interface. Decide by benchmark. | 3 |
| R-08 | **Telegram photo compression** reduces OCR quality. | 5 | 3 | 15 | Detect compressed photos and recommend sending as a file (FR-BOT-06). The resolution check reports low text height. | 2, 4 |
| R-09 | **20 MB download limit** of the cloud Bot API. | 2 | 2 | 4 | Clear error message. A self-hosted Bot API server is an optional later step. | 2 |
| R-10 | **CPU contention and latency** under concurrent use, starving other VPS services. | 3 | 4 | 12 | Bounded queue, worker count, thread caps, Compose `cpus`/`mem_limit`/`pids_limit`, per-user rate limits, supervisor-enforced deadlines. | 2, 7, 8 |
| R-11 | **Memory growth / leaks** in native libraries over long uptime. | 3 | 3 | 9 | Supervisor recycling after N jobs or at an idle-RSS threshold, an RSS hard cap with kill, soak tests in Phase 7, container memory limit. | 2, 7 |
| R-12 | **Quality metrics misfire** (dark-themed screenshots flagged as underexposed, white pages as overexposed, bokeh as blur). | 4 | 3 | 12 | Context-aware thresholds, blur evaluated on text regions, wording as estimates, calibration in Phase 7. | 4, 7 |
| R-13 | **Classification confusions** (invoice vs receipt vs document; poster vs advertisement). | 4 | 2 | 8 | Keyword evidence, show alternatives, "uncertain" fallback. Phase 5: invoice/receipt and poster/advertisement merged into one class each; `unknown` on low evidence or close candidates; classification depends on OCR, so pages OCR misses become `unknown` and text-less posters can look like photos (PHASE_5.md §6). Real-photo evaluation pending (Phase 7). | 5, 7 |
| R-14 | **Privacy leakage via logs, crash dumps or temp files** (ID documents are sensitive). | 2 | 5 | 10 | Redaction filter, no content logging, supervisor-owned cleanup plus a sweeper, tmpfs, tests that scan logs and temp dirs after the failure, timeout and crash paths. | 1, 2, 7 |
| R-15 | **Malicious files** (decompression bombs, malformed images exploiting decoders). | 2 | 4 | 8 | Pixel/size limits, decoding inside the worker (crash isolation; the supervisor replaces a crashed worker), patched Pillow/OpenCV, non-root read-only container. | 2, 8 |
| R-16 | **Secret leak** (bot token or `PSEUDONYM_KEY`). | 2 | 5 | 10 | Env/secret file only, `.gitignore`, never logged. Rotate the token via BotFather. Rotating `PSEUDONYM_KEY` unlinks pseudonymous rows. | 1 |
| R-17 | **Licence non-compliance**: a transitive AGPL dependency, or model weights whose licence, use restrictions or redistribution terms differ from the code licence (for example CLIP-family checkpoints with model-card restrictions). | 3 | 4 | 12 | Model registry with code licence, weight licence, usage restrictions and redistribution terms verified per exact file (TD-17). The ML classifier stays optional and is dropped if no checkpoint passes. Dependency licence inventory. | 1, 3, 5 |
| R-18 | **Bidi rendering in Telegram clients** differs across platforms: numbers or English words misplaced in Persian lines. | 4 | 2 | 8 | Presentation-only directional marks in template text. A manual rendering matrix on Android, iOS, Desktop and Web in Phase 6, with screenshots. | 6 |
| R-19 | **Digit normalisation corrupts text** (touching non-digit code points). | 1 | 4 | 4 | Translate-table only for the 20 digit code points. Property tests: every non-digit character is unchanged, the function is idempotent, `text_raw` is untouched. | 1, 6 |
| R-20 | **Arabic vs Persian letter forms** (ي/ی, ك/ک) in OCR output confuse users and search. | 4 | 2 | 8 | Optional rule N4, default off, `text_norm` only. PO decision. | 6 |
| R-21 | **Over-claiming**: users read scores or OCR confidence as guarantees. | 3 | 3 | 9 | "Estimate" labels, explicit disclaimer lines, factor explanations. | 6 |
| R-22 | **Scope creep** (PDF, translation, ID verification). | 3 | 3 | 9 | Non-goals in the vision document. New requests go to the backlog after Phase 8. | all |
| R-23 | **Test data scarcity** for real Persian documents. | 4 | 3 | 12 | Synthetic generation with Persian fonts. The PO supplies anonymised samples. Never commit sensitive images. | 3, 7 |
| R-24 | **Docker image size** on a small disk. | 3 | 2 | 6 | Slim base, headless OpenCV, only the selected engine's runtime, multi-stage build, prune old images. | 1, 8 |
| R-25 | **The Arabic-script-model-for-Persian hypothesis is false**: the dictionary lacks `پ چ ژ گ` or Persian digits, or accuracy on Persian is poor. | 3 | 5 | 15 | Inspect dictionaries before benchmarking. Measure Persian CER/WER. Tesseract `fas` and other Persian-specific models are equal candidates. Do not select on reputation. | 3 |
| R-26 | **Runaway or orphaned worker processes** after a timeout, crash or bot death (native code ignoring cancellation), consuming CPU/RAM and holding temp files. | 3 | 4 | 12 | Supervisor with process groups, `SIGTERM`→`SIGKILL` of the group, confirmed exit before cleanup and replacement, race-safe parent-death signal (expected-PID check), `init: true` with a private PID namespace, `pids_limit`. Linux tests that kill the bot and assert no surviving PIDs within `T_KILL`. **Residual limitation:** a process in uninterruptible `D` state cannot terminate until its kernel I/O completes, so immediate termination cannot be guaranteed. The supervisor then keeps the slot and job dir and alerts. Made unlikely by tmpfs. Excluded from immediate-termination tests. | 2, 7, 8 |
| R-29 | **Parent-death race**: the bot exits after spawning a worker (or a worker exits after starting a helper launcher) but before the child installs `PR_SET_PDEATHSIG`. No signal ever arrives, and the child runs on unsupervised. | 2 | 4 | 8 | The expected parent PID is passed explicitly. The signal is installed first, then `getppid()` is immediately compared with the expected PID, with an immediate `_exit` on mismatch. Children are spawned only from long-lived threads. Linux race tests with a delay hook (ACCEPTANCE Phase 2). | 2 |
| R-30 | **Helper subprocesses outlive their worker**: the parent-death signal is not inherited across `fork`, so killing a worker does not by itself kill a helper (for example the Tesseract CLI), which is re-parented and keeps running. | 3 | 4 | 12 | Helpers stay in the worker's process group (L1). A chained parent-death signal through an exec launcher (L2). Container PID-namespace teardown in production (L3). Post-mortem group scan (L4, bot alive). The start-time-checked startup sweep (L4) is recovery only: a helper surviving the bot's death is an L2/L3 containment failure, not mitigated by the sweep. Helper allow-list (no set-ID binaries, no daemonising, no group changes). Linux bot-kill and worker-crash tests with a running helper. Residual: a non-compliant helper outside production is not guaranteed to be contained. | 2, 3, 7, 8 |
| R-27 | **Re-identification of pseudonymous data**: HMAC user keys can be re-linked by anyone holding the key. Per-user counters are personal data. | 2 | 3 | 6 | Keyed HMAC (not a stored salt), key kept as a secret, minimal fields, no image class in per-user events, retention limits, user deletion button, backup rotation. Documented as pseudonymous, never called anonymous. | 1, 2, 8 |
| R-28 | **Directional control characters pollute copied text**, so users copy invisible marks along with extracted text. | 3 | 2 | 6 | Marks only in generated template text. Tests assert that `text_raw`, `text_norm`, the extracted-text section and the TXT contain no inserted bidi controls. | 6 |

## Model limitations to communicate to users

- OCR confidence is the model's self-reported certainty, not measured accuracy.
- Very small, decorative, curved or handwritten text may be missed or misread.
- Image categories are broad guesses from rules (and, if enabled, a local model). The bot does not "understand" the image.
- Quality findings are estimates from signal measurements and can be wrong on artistic or unusual images.

## Planned risks for the inserted phases (2026-12-09)

These apply once the corresponding phase is implemented. Details and mitigations:
[phases/CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) and [phases/DELIVERY_PLAN.md](phases/DELIVERY_PLAN.md). Phase numbers follow revision 4 (P7–P15). This table is the authoritative list of these risks.

| ID | Risk | Main mitigation | Phase |
|---|---|---|---|
| R-31 | Breach of stored financial data and images (database, blobs or backups copied). | Envelope encryption with AAD, master key outside the data volume and backups, encrypted backups, least-privilege processes, no public URLs. | 7, 11 |
| R-32 | Loss of the KMS account or its current key versions makes all history unreadable. | KMS durability guarantees, owner's KMS account recovery, KMS-side protection of current versions, alerts on unexpected destruction, restore drills. | 7, 14, 15 |
| R-33 | Cross-user access (IDOR) through the API or exports. | Composite foreign keys, scoped repository layer, random IDs, 404 for foreign IDs, IDOR suites. | 7, 11, 12, 14 |
| R-34 | Pass 2 or a user edit silently changes financial values. | Prompt rules, deterministic checks, immutable pass 1, AI version 1 kept permanently, AI and user values shown separately. | 9, 10 |
| R-35 | Labels, reviews or exports taken as proof (for example "incoming transfer", "reviewed"). | Descriptive wording, disclaimers, no operational routes or services, allow-list tests. | 9–13 |
| R-36 | Cost growth from two passes and retries; storage growth from originals. | Per-pass and per-attempt usage, limits and ceilings, quotas, measurement in P14. | 7, 8, 9, 14 |
| R-37 | Attack surface of the public HTTPS endpoint. | `initData` validation, sessions, rate limits, strict CSP, reverse proxy, one authorised port. | 11, 15 |
| R-38 | Purged data persists in rotating backups or as physical residue (SSD wear-levelling, snapshots). | Cryptographic erasure, not overwriting: backup sets deleted and verified within 7 days; backup sets deleted at 6 days; residue undecryptable within 7 days through provider-enforced destruction of epoch-key versions fixed at creation (24-hour KMS delay included), independent of master-key rotation and of this service's availability; no application or admin path reads backups (CP §8.0). | 7 |
| R-39 | A restore resurrects permanently deleted content. | Deletion ledger kept outside the database, in two locations and in every backup; applied by the restore tool and at every start; fail closed without it; tested. | 7 |
| R-40 | Stored original metadata (GPS, device) leaks. | Metadata exists only inside the encrypted original; never extracted, logged or served; derivatives stripped; scan tests. | 7, 10 |
| R-41 | The vendored Telegram WebApp script is outdated or tampered with. | Pinned SHA-256 test; documented source, licence, review; monthly update check. | 11 |
| R-42 | The KMS provider fails to enforce a destruction it accepted (the one case the 7-day guarantee cannot cover, CP §8.9 F6). | KMS chosen against documented requirements (provider-enforced destruction times, ≤ 24-hour delay, destruction state reporting); daily verification; alerts and repeated requests; promise worded as conditional on the provider. G1 and G2 unaffected. | 7, 15 |
| R-43 | Deletion ledger lost, truncated or tampered with. | MAC chain, head recorded in the database, two locations plus a copy per backup, fail closed (CP §8.2). | 7 |
| R-44 | Exported files leak after download (outside our control). | Explicit warnings, masked identifiers by default, cleaned images by default, originals only after a metadata warning and confirmation. | 12 |
| R-45 | Export download link leaked or replayed. | Single-use links valid for 10 minutes bound to the account, never logged, `no-store`. | 12 |
| R-46 | One user or a burst overloads the VPS or the provider. | Fair queue, per-user and global limits, back-pressure, circuit breaker, load tests. | 8, 14 |
| R-47 | Duplicate provider charges from redelivered updates, retries or timeouts. | Idempotency keys, duplicate-image prompt, no automatic retry after a read timeout, per-attempt usage. | 8 |
| R-48 | A crash or queue failure corrupts or loses completed results. | Single-transaction persistence, immutability triggers, start-up recovery, crash tests. | 8 |
| R-49 | CSV formula injection when exports are opened in spreadsheets. | Formula neutralisation in CSV only; JSON exact; documented in the manifest. | 12 |
| R-50 | Glassmorphism too slow on typical Android devices in Telegram's browser. | Performance budget, limited blur layers, fallback without blur, measurements on the owner's device. | 13, 14 |
| R-51 | Loss of KMS access for longer than the 5-day pre-provisioned pool makes stored history unreadable when the last version's fixed destruction time arrives (deadline preserved, availability lost; CP §8.9 F2–F4). | Pre-provisioning of 5 epochs; alerts from the first failed top-up and escalation at 5 days; owner's KMS account recovery; restore drills. | 7, 14, 15 |
