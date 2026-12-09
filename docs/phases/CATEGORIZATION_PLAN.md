# Image Inspector — Architecture Plan: Secure History, Two-Pass Correction, Categorization, Review, Export and Mini App

Status: **planning document, revision 8 (2026-12-09).**

- Branch: `ccr-e53f2e54-nn9xuh`.
- Revision 1 was commit `74f3aa8`; revision 2 was `6f1ecdb`. Revision 3 records the owner's
  answers to Q1–Q12 (§18) and the mandatory clarifications on raw-text immutability, the
  deletion, backup and key lifecycle, original image bytes and correction safety.
- Revision 4 adds the newly approved capabilities (export, concurrent processing, manual
  editing, cost and usage controls, duplicate prevention and reliability), the engineering
  requirements, the Mini App quality requirements, and a **security correction** of the
  deletion lifecycle (§8.0: cryptographic erasure is the guarantee; physical overwriting is
  not). Contradictions found with revision 3 are listed in §25, not silently changed.
- Revision 5 applies the owner's decisions D8–D16 (§24): external KMS with daily epoch keys so
  that permanent deletion never waits for master-key rotation, local and off-site backups,
  the approved limits, duplicate reuse, cancellation, and export rules.
- Revision 6 makes the 7-day maximum strict: exact schedule including the KMS destruction
  delay (§8.5) and failure handling for KMS and service outages (§8.9).
- Revision 7 states the exact mechanism for working without the KMS: plaintext epoch keys
  exist only in the memory of a dedicated key-holder process, which is recycled daily with an
  in-memory hand-over and has a hard lifetime limit; offline operation therefore survives
  only while that process (or its successor) lives, and a restart or reboot during a KMS
  outage is a maintenance case (§7.3, §8.4, §8.5, §8.9; contradiction C10 in §25).
- Revision 8 makes the daily roll exact: which key is re-wrapped under which, a two-phase
  roll in which the previous epoch key is dropped only after the new state is committed,
  crash and partial-update handling, the hand-over rule when a roll fails, and restores that
  apply tombstones before re-keying (§7.3, §8.4–§8.7, §8.9, §10; C11 in §25).

**Where each policy is defined (one authoritative place each):**

| Policy | Authoritative section |
|---|---|
| Raw extraction immutability and presentation-only display | §3.3 |
| Correction safety (pass 2) | §4 |
| Categories | §5 |
| Encryption and keys, including the key-holder process and key use during KMS outages | §7.2–§7.3 |
| Deletion, backup, key lifecycle, ledger, restore, exact schedule, failure handling | §8 (schedule §8.5, failures §8.9) |
| Token usage, pricing, cost display | §9 |
| Data model | §10 |
| Authentication and authorization | §11 |
| Mini App | §12 |
| Financial safety | §13 |
| Queue, concurrency, retries, idempotency, duplicates, crash recovery | §19 |
| Cost and usage limits | §20 |
| Manual editing and review | §21 (with §6) |
| Export | §22 |
| Provider abstraction | §23 |
| Phases, scope, tests and exit criteria | [`DELIVERY_PLAN.md`](DELIVERY_PLAN.md) |
| Requirement IDs | `REQUIREMENTS.md` §1.8 and §2.7 (short statements linking here) |
| Risks | `RISK_REGISTER.md` |
- **No implementation has started.**
- Approving a decision approves the architecture only. It does not authorise implementation, a production change or a deployment.
- Each phase in `DELIVERY_PLAN.md` needs the owner's explicit approval before it starts.

Every category, direction, role and correction described here is a **descriptive, unverified
extraction label** (§13).

Contents:

1. Inspection findings
2. Decision table D1–D8
3. Processing pipeline and the two-section report (D1)
4. Correction safety rules
5. Categorization model
6. Confidence, uncertainty and review
7. Secure storage, encryption and key management (D2)
8. Retention, Recently Deleted and deletion (D6)
9. Token usage and cost
10. Data model
11. Authentication and authorization (D4)
12. Mini App specification (D3)
13. Financial safety
14. Technology choices (D7) and hosting prerequisites (D5)
15. Phase plan (moved to `DELIVERY_PLAN.md`)
16. Conflicts with existing requirements and the exact changes needed
17. Risks
18. Owner decisions Q1–Q12
19. Processing queue, concurrency and reliability
20. Cost and usage controls
21. Manual editing and review
22. Data export
23. Image-processor abstraction
24. Owner decisions D8–D16
25. Contradictions found in earlier revisions and how they are resolved

---

## 1. Inspection findings (current state, verified in the repository)

| Area | Current state | Relevance |
|---|---|---|
| Vision processing | One request per image to the configured image-capable processor. Model `deepseek-flash`, thinking disabled since `1a921ef`. | Stays as **pass 1**. The answer is free Persian text, without schema or JSON mode. |
| User-visible name | Every user-facing text says «پردازشگر تصویر» (`28ed515`). A regression test scans every reply. | Applies to all new bot texts and to the whole Mini App. |
| Storage | SQLite with a pseudonymous `user_key` (HMAC-SHA256 of the Telegram ID). Stored: settings, counters, events, global statistics. **No content.** Enforced by NFR-SEC-01 and `tests/test_storage.py`. | Reversed by D2 (approved). The exact changes are in §16. |
| Images | Kept only in a temporary job directory and in memory, and deleted after each request. Decoded only inside an isolated, killable worker process. | Originals will be stored encrypted (D2). Decoding of untrusted images, including thumbnail creation, stays in the worker. |
| Token usage | Logged per request in the `vision_request` event (input and output units only). Not stored, not priced. | Must be persisted per pass, with cost estimates (§9). |
| Deletion | "Delete my data" deletes immediately, with `secure_delete` and a WAL `TRUNCATE` checkpoint. | Kept for delete-all as hygiene only; the guarantee for stored content becomes cryptographic erasure (§8.0). |
| Concurrency | `WORKER_COUNT` (default 1), `QUEUE_MAX_SIZE` (default 10), `RATE_LIMIT_PER_MINUTE` (default 5), one active job per user (FR-BOT-13), bounded retries in the vision client. In-memory queue. | Replaced in P8 by a persistent, fair queue with separate limits (§19). |
| Intake validation | Size precheck, MIME check, decoding in the isolated worker with `MAX_IMAGE_PIXELS` (default 40 MP) and `MIN_IMAGE_SIDE`; temp job files on tmpfs. | Kept; re-verified and extended in P8 (§19.1). |
| Mini App, web server, frontend, Recently Deleted | **None exist** on any branch, `main` included. | Defined from scratch here (D3). |
| Network | Long polling; no inbound port. The container is read-only and `compose.yaml` publishes no ports (tested). | A Mini App needs public HTTPS. This is deferred to the deployment phase (D5). |
| Roadmap | Phase 6 was "implemented, awaiting the owner's review", but its OCR report code was removed by the DeepSeek migration. | Recorded as **superseded by the DeepSeek migration** (Q12). Final acceptance of the migration depends on the owner's documented real Telegram test (`DELIVERY_PLAN.md`, closure step). |
| Pass-1 text handling | The current parser returns the answer with leading and trailing whitespace removed (`VisionResult(text.strip(), …)` in `image_inspector/vision/client.py`), and the renderer removes bidi control characters. Neither is stored today. | **Not byte-exact.** Phase 7 must persist the `content` string exactly as decoded from the API response and move every trimming, escaping and bidi handling into the presentation layer (§3.3, `DELIVERY_PLAN.md` P7). No code is changed in this planning task. |

## 2. Decision table

| ID | Decision | Status |
|---|---|---|
| D1 | One additional request per image (pass 2) for correction, structuring, classification and quality assessment. The report has two separate sections: the original extraction, then «نتیجه بازبینی و اصلاح هوشمند» at the end. | **Design baseline** (applied on the owner's instruction of 2026-12-09 to use the established recommendations; confirmed per phase at approval). |
| D2 | Encrypted, private, per-user storage of original images, raw text, corrected text and structured records. Access only through authorised backend endpoints. | **APPROVED (architecture only)**, with Q2, Q5 and Q6 approved. Implementation design §7–§8: proposed, pending phase approval. |
| D3 | The Mini App is defined from scratch: iOS-style glassmorphism, Persian RTL, mobile first. | **Design baseline** (applied on the owner's instruction of 2026-12-09 to use the established recommendations; confirmed per phase at approval). |
| D4 | Authentication with Telegram WebApp `initData`, validated on the backend, mapped to the existing `user_key`, with per-user authorization on every endpoint. | **Design baseline** (applied on the owner's instruction of 2026-12-09 to use the established recommendations; confirmed per phase at approval). |
| D5 | Public HTTPS hosting is required for the Mini App, but **no VPS, port, DNS or TLS change now**. | **Approved as deferred to the deployment phase (now P15).** Hosting design: proposed (§14.3). |
| D6 | Active history is kept until deleted; Recently Deleted for 30 days, then permanent purge; delete-all stays immediate. | **Approved by the owner**, with Q5 (7-day backup window) and Q8 (aggregates) approved. Exact lifecycle §8. |
| D7 | Lightweight stack: `aiohttp.web` (already present), hand-written SQL migrations, the `cryptography` library, a vanilla ES-module frontend without a build step. | **Design baseline** (applied on the owner's instruction of 2026-12-09 to use the established recommendations; confirmed per phase at approval). |
| D8 | Phase order: closure, P7 storage, P8 queue and cost controls, P9 pass 2 and categories, P10 editing and review, P11 API, P12 export, P13 frontend, P14 integration and hardening, P15 deployment. | **APPROVED 2026-12-09** (`DELIVERY_PLAN.md`). The closure step precedes P7. |

## 3. Processing pipeline and the two-section report (D1)

### 3.1 Pipeline per image

1. **Intake (unchanged).**
   - The bot checks access, applies limits and downloads the file into a private job directory.
2. **Preparation (unchanged, plus storage artefacts).** In the isolated worker:
   - decode and validate the image;
   - apply the EXIF rotation and strip metadata;
   - fit the image and write `prepared.jpg`;
   - **new (P7):** write a small thumbnail (`thumb.jpg`, for example 320 px on the longest side).
   - The supervisor reads both files, bounded as today.
3. **Persist (new, P7).** The bot encrypts and stores:
   - the original upload bytes, exactly as received (Q2);
   - the prepared image and the thumbnail;
   - a `processing_jobs` row.
   - The original upload is stored exactly as received, **including its embedded metadata**
     (Q2). The prepared image and thumbnail are separate, metadata-stripped derivatives; they
     never replace the original.
4. **Pass 1, initial extraction (unchanged request).**
   - The same prompt as today and the free Persian text answer (no schema, no JSON mode).
   - The `content` string is stored **byte-exact and immutable**, exactly as decoded from the
     API response: no trimming, normalisation, bidi removal, escaping or any other change. A
     database trigger rejects any `UPDATE`.
   - Its usage is stored separately (§9).
5. **Section 1 is sent immediately (Q3, approved).**
   - The user receives the original extraction as soon as pass 1 completes, followed by a status line «در حال بازبینی و اصلاح هوشمند…».
6. **Pass 2, contextual correction and structuring (new, P9).**
   - One request to the **same configured processor and model**, with thinking disabled.
   - Its result is written to separate tables; it **never overwrites** the pass-1 text.
   - It sends the **same prepared image** and the **complete pass-1 text**, marked as untrusted input to be checked against the image.
   - The prompt is versioned. Its tasks:
     - (a) contextual Persian correction;
     - (b) technical terminology correction;
     - (c) structured extraction of all records;
     - (d) receipt classification;
     - (e) transaction classification;
     - (f) card identification and role;
     - (g) account and IBAN identification and role;
     - (h) readability and quality assessment;
     - (i) ambiguous and suspicious fields.
7. **Deterministic validation (new, P9).**
   - Local checks on the pass-2 output (§4.2): digit preservation, Luhn, IBAN mod-97, digit counts, masks, and cross-checks against pass 1.
   - They add findings and **never change a value**.
8. **Section 2 is sent separately at the end, when ready.**
   - It carries the heading «نتیجه بازبینی و اصلاح هوشمند».
   - It is followed by the usage line (§9.4) and the financial-safety disclaimer.
9. **Records are persisted** (§10): the classifications, quality assessment, validation findings and review flags.

There is no OCR, no other provider and no routing by category: every image goes through the same two passes with the same processor.

### 3.2 Pass-2 output format (Q1, approved)

Pass 2 must return structure (records, fields, classes), so it asks for **one JSON object**
(JSON mode). The JSON is internal: users see only rendered Persian text. This does **not**
affect pass 1, which remains natural Persian text without schema or JSON mode.

The pass-2 JSON contains:

- `corrected_text` (Persian);
- `corrections[]`: original fragment, corrected fragment, kind, reason;
- `uncertain[]`;
- `suspicious_numbers[]`;
- `records[]` (§5), each field with its value exactly as printed, a status and an evidence quote;
- `quality`.

Parsing is **tolerant**:

- unknown keys are ignored;
- missing keys become "unavailable";
- one invalid record does not invalidate the others;
- nothing is filled in.

If the JSON cannot be used at all, pass 2 counts as failed (§3.4).

### 3.3 Telegram report layout

```
[Section 1 — original extraction]
🧾 نتیجهٔ تحلیل تصویر (پردازشگر تصویر)
<pass-1 text exactly as received>
                       … pass 2 runs …
[Section 2 — at the END]
🧠 نتیجه بازبینی و اصلاح هوشمند
• متن اصلاح‌شده: <corrected Persian text>
• اصلاحات املایی و اصطلاحی: <original → corrected, only meaningful ones>
• خلاصهٔ طبقه‌بندی: رسید(ها)، تراکنش(ها)، کارت(ها)، حساب/شبا(ها) با نقش و نوع
• موارد مبهم: …
• اعداد مشکوک نیازمند بررسی دستی: …
[usage line, §9.4]
[financial-safety disclaimer]
```

Rules:

- **Section 1 is never modified, normalised, corrected or overwritten.** The pass-1 answer is stored byte-exact.
- **Storage layer versus presentation layer (Q3, mandatory).**
  - The stored raw text is the single source of truth and is never mutated.
  - Every display transformation is a pure function applied at render time to a **copy**:
    trimming of leading and trailing whitespace, HTML escaping, removal or isolation of bidi
    control characters (anti-spoofing), splitting at line boundaries into messages within
    Telegram's 4096-unit limit, and the `.txt` attachment.
  - None of these results is written back to storage. The stored text can always be shown
    unchanged in the Mini App's "exact original" view (escaped for HTML by the browser's
    text APIs, never by editing the value).
  - A test stores a text containing leading and trailing whitespace, bidi controls, HTML
    metacharacters and zero-width characters, renders it, and asserts the stored bytes are
    unchanged.
- Corrected text never appears in Section 1. Section 2 is always last before the usage line and the disclaimer.
- Long sections are split the same way. Above the message cap (today 8 messages), the complete report is attached as a `.txt` file with both sections clearly separated.

### 3.4 Failure behaviour

| Failure | Behaviour |
|---|---|
| Pass 1 fails | Today's Persian technical error. Nothing is shown as extraction. The job is stored with a technical failure reason (§5.5). |
| Pass 2 fails (API, network, rate limit, timeout, empty or unusable response) | Section 1 has already been sent and is retained unchanged. Section 2 is replaced by «بازبینی و اصلاح هوشمند انجام نشد؛ نتیجهٔ بالا همان استخراج اولیه است.» plus the technical reason class. The image is flagged for manual review; no categories are invented. Pass-2 usage, if any was reported, is still recorded. |
| Storage fails | The Telegram reply is still delivered. The user is told that this image could not be saved to history, and a correlation ID is logged. It is never silently dropped. |

## 4. Correction safety rules

### 4.1 Rules in the pass-2 prompt

- Use only visual evidence from the image and general language and terminology knowledge.
- Never invent unclear words, and never guess product names without visual support.
- Never overwrite the pass-1 text; pass 2 writes only its own, separate output.
- Never change any of the following:
  - amounts, quantities, prices, dates or times;
  - card numbers, account numbers, IBANs, tracking or reference codes, other identifiers;
  - product codes, model numbers and part numbers;
  - dimensions or technical specifications;
  - table associations: which value belongs to which row and column.
- Never rewrite a printed value because it is arithmetically inconsistent: report the inconsistency as suspicious instead.
- Where uncertainty remains, mark the field as uncertain rather than choosing a reading.

### 4.2 Deterministic enforcement (not left to the prompt)

- **Digit preservation.** Every digit sequence in `corrected_text` and in the structured fields is normalised to ASCII for comparison only.
  - A sequence that does not occur in pass 1 is flagged as a **changed or new number**: it is listed under «اعداد مشکوک», and the field is marked uncertain and sent to review.
  - It is still shown exactly as returned; it is **never** silently accepted as a correction.
- **Structured values versus pass 1.** A field value that is absent from pass 1 is marked `source_check = not_in_pass1`, which means review.
- **Checksums.** A Luhn failure on a 16-digit card or a mod-97 failure on an IBAN produces a finding; the value is unchanged.
- **Masks.** Mask characters and their positions must match what pass 1 and pass 2 report. A mask that disappears is a suspicious change.
- **Tables.** When pass 1 and pass 2 differ in the number of rows or of values per row, or a value appears in a different row, the record is flagged for review.
- **Product codes and alphanumeric identifiers.** Latin-letter-and-digit tokens (codes, model and part numbers) are compared like digit sequences; a token that changed or appeared is flagged.
- **No silent acceptance.** Any flagged difference is shown in Section 2 under «اعداد مشکوک» or «موارد مبهم», marks the field uncertain and sets manual review. The structured value stays exactly as pass 2 returned it next to the pass-1 evidence; neither is rewritten.

## 5. Categorization model (independent dimensions; many records per image)

An image is never limited to one category. It holds zero or more receipts, transactions,
cards and accounts. Each **classification dimension** is independent: one value per
(subject, dimension), plus multi-valued quality issues. Every value set has an explicit
"unknown" (or "other"). The UI shows Persian labels.

### 5.1 A. Receipt category (`receipt_category`)

| Code | Persian label |
|---|---|
| `card_to_card` | کارت به کارت |
| `paya` | پایا |
| `satna` | ساتنا |
| `pol` | پل |
| `deposit` | واریز |
| `withdrawal` | برداشت |
| `bill_payment` | پرداخت قبض |
| `purchase` | خرید/پرداخت |
| `other` | سایر |
| `unknown` | نامشخص |

### 5.2 B. Transaction type (`transaction_type`)

| Code | Persian label |
|---|---|
| `incoming_transfer` | انتقال ورودی |
| `outgoing_transfer` | انتقال خروجی |
| `deposit` | واریز |
| `withdrawal` | برداشت |
| `card_to_card` | کارت به کارت |
| `purchase` | خرید |
| `bill_payment` | پرداخت قبض |
| `fee` | کارمزد |
| `other` | سایر |
| `unknown` | نامشخص |

**Direction** (incoming or outgoing) is set only with **visible evidence**. Examples: «واریز به حساب شما», «انتقال از», «مبدأ/مقصد» labels, or a printed sign. The evidence is stored as a quote of the extracted text. Without evidence the type stays non-directional or `unknown`. Roles are **never** inferred from an amount or a card number alone.

### 5.3 C. Bank card (`card_role`, `card_visibility`)

- Role: `source` (کارت مبدأ), `destination` (کارت مقصد), `standalone` (کارت مستقل), `unknown` (نقش نامشخص).
- Visibility, an independent dimension:
  - `full`;
  - `partial` (part of the number not visible);
  - `masked` (mask characters printed).

The exact visible digits and mask characters are kept. Missing digits are never invented.

### 5.4 D. Bank account (`account_kind`, `account_role`, `account_visibility`)

- Kind: `account_number` (شمارهٔ حساب) or `iban` (شبا).
- Role: `source`, `destination`, `standalone`, `unknown`.
- Visibility: `full`, `partial`, `masked`.

Card numbers, account numbers and IBANs are **separate entity types and columns** and are never merged or converted into one another.

### 5.5 E. Image quality and processing status

Three separate concepts, so technical failures are never reported as image problems:

**1. Processing status** (`processing_status`, exactly one per image and job):

| Code | Persian label | Source |
|---|---|---|
| `readable` | خوانا | pass 2 and validation |
| `partially_readable` | بخشی خوانا | pass 2 and field statuses |
| `low_confidence` | اطمینان پایین | uncertainty markers and validation findings; **not** a fabricated score |
| `unsupported_or_corrupt` | تصویر نامعتبر یا پشتیبانی‌نشده | deterministic decoder only |
| `no_financial_info` | فاقد اطلاعات مالی | pass 2 |
| `processing_failed` | پردازش ناموفق | technical failure; **always carries a technical reason** |

**2. Quality issues** (`quality_issue`, zero or more):

- `blurry` (تار)
- `low_resolution` (وضوح پایین): from pass 2 and from a deterministic pixel check; both sources are kept
- `lighting_or_glare` (نور نامناسب یا بازتاب)
- `cropped_or_incomplete` (بریده یا ناقص)

**3. Manual review required** (`manual_review_required`): a derived flag, set by any of:

- a status other than `readable`;
- an uncertain or partial field;
- a suspicious number;
- a validation failure;
- a pass-2 failure;
- the user flagging the extraction as incorrect or marking the image unreadable.

**Technical failure reasons** (for `processing_failed` only, never shown as quality):

- `api_auth`, `api_balance`, `api_rate_limit`, `api_timeout`, `api_network`, `api_unavailable`, `api_refused`, `api_bad_response`, `api_not_configured`;
- `worker_crash`, `worker_timeout`, `worker_memory`;
- `storage_failure`.

## 6. Confidence, uncertainty and review

- **Classification source.** Every classification row records its source: `ai_pass2`, `validation` or `user`. AI pass 1 produces text only; its classifications, if any, come through pass 2.
- **Confidence.**
  - Stored only when the processor provides a meaningful, **validated** measure.
  - A model's self-reported number is **not** a calibrated confidence and is not stored as one.
  - Default: `confidence = NULL`, `confidence_kind = unavailable`, displayed as «نامشخص».
  - Token `logprobs` may be evaluated in a P9 spike: availability for image requests, and correlation with real errors on owner-supplied images. They are adopted only with evidence, as `confidence_kind = logprob_validated`.
- **Uncertainty** is marked per field: field status (`readable`, `partial`, `masked`, `unreadable`, `absent`), the uncertain list from pass 2, and validation findings.
- **Original results are preserved.** Pass-1 text, pass-2 output and AI classifications are immutable. User actions are **append-only audit events** that create new current classifications; nothing is overwritten.
- **User actions** (P10; the full editing model, including field values and versions, is §21):
  - correct the receipt category or transaction type;
  - correct a card or account role (and kind or visibility);
  - mark fields or records as reviewed;
  - flag an extraction as incorrect;
  - mark an image as unreadable;
  - restore the original AI classification.

  Each action is validated against the allowed values, scoped to the user and audited.
- **Effective value.** The current `user` classification if there is one, otherwise `validation`, otherwise `ai_pass2`. Restoring the AI value appends a `restore_ai` event.

## 7. Secure storage, encryption and key management (D2 — approved; Q2, Q5, Q6 approved)

### 7.1 What is stored

| Item | Form | Notes |
|---|---|---|
| Original upload | encrypted blob (file) | **Exact bytes as received from Telegram, including embedded EXIF, GPS and device metadata (Q2).** Never modified, re-encoded or replaced by a derivative. Never served to the Mini App or any user-facing output; only an explicit, separate export decision in a future phase could change that. |
| Prepared display image | encrypted blob (file) | A derivative: EXIF rotation applied, **all metadata stripped**. The only full-size image the Mini App shows. |
| Thumbnail | encrypted blob (file) | A metadata-stripped derivative, created in the isolated worker. |
| Pass-1 text (raw extraction) | encrypted column | The `content` string exactly as decoded from the API response. Immutable; never normalised, trimmed or rewritten (§3.3). |
| Pass-2 corrected text and corrections | encrypted columns, a separate table | Never merged with or written over raw text. |
| Structured field values (raw and normalised) | encrypted columns | Card numbers, account numbers, IBANs, names, amounts, dates, tracking codes. |
| Classifications, statuses, quality, review state, timestamps, token counts, costs, blob sizes | plaintext columns | Needed for filters, counts and quotas; no content. |
| Audit events | old and new values encrypted where they contain content; action and time in plaintext | Append-only. |

Metadata that is **never** extracted into the database, logs or any API response: GPS
coordinates, device make and model, serial numbers, software names, capture timestamps from
EXIF. It exists only inside the encrypted original blob.

### 7.2 Encryption design

- **Algorithm.** AES-256-GCM from the `cryptography` package (Apache-2.0 or BSD-3-Clause, widely audited). There is no home-made cryptography.
- **Key hierarchy — which key protects which data** (lifecycle in §8.4; this table is the authoritative definition):

  | Key | Protects | Stored | Wrapped by | Destroyed |
  |---|---|---|---|---|
  | **Master key** | the epoch keys | inside an **independent external KMS** (§7.3); non-exportable; never on the VPS, never in a backup | — | one **key version per daily epoch**, created with a **provider-enforced destruction time fixed at creation** so that destruction completes by the epoch's deadline (≤ 7 days after the epoch began, schedule in §8.5). The key object itself is replaced every 30 days. |
  | **Epoch key** (random, one per day) | the per-user keys, the ledger MAC key and the backup-set key of that epoch | wrapped copy in the `epoch_keys` table and in that epoch's backup set (usable only through a KMS unwrap); plaintext **only in the memory of the key-holder process** (§7.3), never in a file, a tmpfs, a log or another process. The next 5 epoch keys are **pre-provisioned** (§7.3) | master-key version of the epoch | plaintext dropped with the key-holder process at the first hand-over after the next roll (hard limit `S_e + 6 days`); every wrapped copy unusable once its master-key version is destroyed (≤ `S_e + 7 days`) |
  | **Per-user key** | that user's per-image and per-export keys | `key_store` table; plaintext only in short-lived caches of the bot and API processes (§7.3) | epoch key | a **new generation at every daily epoch roll**; the user's row is deleted at delete-all (G1) |
  | **Per-image key** | that image's blobs (original, prepared, thumbnail), pass-1 and pass-2 texts, structured fields and field versions, content-bearing audit values | `key_store` table; plaintext only in short-lived caches of the bot and API processes (§7.3) | current per-user key generation | row deleted at permanent purge (G1); any leftover copy is undecryptable once the epoch versions it was wrapped under are destroyed (G3, ≤ 7 days) |
  | **Per-export key** | one temporary export file while it waits for download | `key_store` table (scope `export`) | current per-user key generation | when the export link is used or expires (10 minutes), or its data is deleted |
  | **Backup-set key** | one backup set (database copy, blobs, ledger copy) | in the backup set's header | epoch key of the set's epoch | the set is deleted at ≤ 7 days (G2); copies anywhere become undecryptable when the epoch's master-key version is destroyed (G3) |
  | **Ledger MAC key** | integrity of the deletion ledger (§8.2) | ledger header | current epoch key (re-wrapped at every roll) | never while the ledger exists |
  | **KMS access credential** | permission for this service to use (not export) its master key | host secret readable only by the key-holder process and the restore tool (never by the bot, API or workers); least privilege, restricted by KMS policy to the VPS | — | revoked on compromise or decommissioning |

- **Associated data (AAD)** binds each ciphertext to the internal account ID, `image_id`, table, column and row ID. A ciphertext copied to another row or another user fails to decrypt.
- **Nonces** are 96-bit random; a fresh one is used for every encryption.
- **Plaintext never reaches persistent storage.** Image bytes and texts are decrypted only in memory or in the job and export working directories, which are on `tmpfs` (RAM) as today (`compose.yaml`). Production pre-flight (Phase 15) checks that host swap is disabled or encrypted, since tmpfs pages could otherwise be swapped to disk.
- **Files:**
  - live under `DATA_DIR/blobs/` in two-level fan-out directories named by random IDs (never user input or `user_key`);
  - mode `0600`, directories `0700`;
  - written atomically (temp file, fsync, rename) and read with `O_NOFOLLOW`;
  - a sweeper removes orphans after a grace period.
- **Search and filters.** Filters use plaintext classification and timestamp columns. Text search decrypts the user's own records in memory on the server; per-user volume is small. A keyed blind index for exact lookups (for example the last 4 digits) is added only if measurements require it.
- **Failure policy:**
  - with storage enabled, the bot and API serve no stored content and accept no new images
    (Persian maintenance message) until the key-holder process holds the current epoch key
    (§7.3, §8.9);
  - a decryption failure is logged as an event without content, and the item is shown as damaged;
  - nothing ever falls back to plaintext.

### 7.3 Key management

- **External KMS (production requirement).** The master key lives in an independent key
  management service, not on the VPS and not in a plain secret file. The KMS must:
  - keep keys **non-exportable** and support **versioned keys with destruction of individual
    versions**;
  - support a **destruction time fixed when a key version is created and enforced by the
    provider itself**, without any later request from this service, completing at most
    **24 hours** after the scheduled start (the provider's documented maximum delay is used
    in every deadline, §8.5);
  - report the destruction state of every version, so that it can be verified;
  - be operated by a party independent of the VPS hosting provider;
  - provide durability guarantees, an audit log of key use, and access policies that
    restrict the service's credential to wrap/unwrap and version management from the VPS;
  - be reachable over TLS from the VPS (one allowed outbound host).
  The service talks to it through a small `KeyManager` adapter. A software emulator of the
  adapter exists **only** for development and tests; the production profile refuses to start
  with it. The concrete KMS is selected against these requirements in P15 and recorded in
  `OPERATIONS.md`; P7 builds and tests the adapter interface with the emulator.
- **Pre-provisioning.** Every successful roll tops up a pool of the **next 5 epochs**: for
  each, a master-key version is created with its destruction time already fixed (§8.5), a
  random epoch key is generated **locally** by the key-holder process, wrapped by that
  version through the KMS (one wrap call), and the wrapped copy is stored. The plaintext stays
  in the key holder's memory. What this does and does not make possible without the KMS is
  defined next.
- **How keys are used, including while the KMS is unreachable (exact mechanism).** This is
  envelope encryption. The master key never leaves the KMS and is used only to wrap and
  unwrap epoch keys and to manage versions. Every other operation — encrypting and decrypting
  content, wrapping and unwrapping per-user, per-image, per-export, backup-set and ledger MAC
  keys — is local AES-256-GCM with a plaintext key held in memory. Three different things
  must not be confused:

  | State of an epoch key | Where | Usable for cryptography without the KMS? |
  |---|---|---|
  | **Pre-provisioned** — its KMS version exists with a fixed destruction time, and the key was generated | KMS (version) + `epoch_keys` table (wrapped copy) + key-holder memory (plaintext) | Only because of the plaintext in memory. |
  | **Possessed as encrypted (wrapped) material** — the copy in `epoch_keys` or in a backup set | data volume, backup volume, off-site | **No.** Unwrapping needs the KMS version; during an outage the wrapped copy is useless, and after the version's destruction it is useless forever. |
  | **Usable** — plaintext in memory | the key-holder process only | Yes, for as long as that process lives and keeps the key (limits below). |

  Daily operation during a KMS outage is therefore possible **only from plaintext keys
  already in the key holder's memory**: the roll takes the next pre-provisioned epoch key
  from memory, the per-user re-keying and the backup-set key wrapping are local operations,
  and no KMS call is needed. Nothing is possible from wrapped material alone.

- **The key-holder process.** A dedicated, minimal process (its own container from the same
  image and its own Unix user) is the only place where epoch keys exist in plaintext, and the
  only runtime holder of the KMS credential.
  - **Interface:** a local Unix socket in a directory on a private tmpfs volume shared only
    with the bot and API containers (directory `0750`, socket `0660`); every connection is
    checked by peer credentials (`SO_PEERCRED`) against the bot and API user IDs. Workers and
    every other process have no access. Operations: wrap and unwrap of per-user keys, the
    ledger MAC key and backup-set keys under the **current** epoch key; the roll; status.
    There is **no operation that returns an epoch key**. Outside a roll, every operation uses
    the current epoch only; during a roll, the retiring epoch is accepted for unwrapping and
    the incoming epoch for wrapping, and nothing else (retired epochs are refused, §8.4). The
    key holder reads the committed epoch state through a read-only database connection (it
    already reads the wrapped copies in `epoch_keys` at start).
  - **Extraction protection:** core dumps disabled (`RLIMIT_CORE = 0`) and the process marked
    non-dumpable (`PR_SET_DUMPABLE = 0`, which also blocks `ptrace` by non-root processes);
    key buffers locked in memory and excluded from dumps where the platform allows
    (`mlock`, `MADV_DONTDUMP`); host swap disabled or encrypted (P15 pre-flight); keys are
    never written to any file, tmpfs, socket other than the hand-over channel, or log (log
    scrubber and tests). Root on the host or the hypervisor can still read process memory:
    that is the compromised-host limit below.
  - **Lifetime and recycling:** the key holder is replaced **daily, right after the roll**,
    by an in-memory hand-over: it starts a fresh process, passes the current and the
    pre-provisioned epoch keys over an inherited `socketpair` (never through the filesystem),
    the successor verifies each key against its stored key-check value, takes over the
    socket, and the old process exits. **Hand-over rule:** exactly the key of the epoch that
    the committed database state marks `current`, plus pool keys of later epochs, are passed;
    a `retired` epoch key is never passed. After a committed roll this means the previous
    day's key is not handed over; if the roll has not committed, the previous key is still
    the current one and is handed over (otherwise stored history would become unreadable),
    still bounded by the hard limit. Process exit — not in-process zeroization, which Python
    cannot guarantee — is what removes plaintext; key buffers are still overwritten before
    exit as best effort. **Hard limit:** a key-holder process must exit before
    `S_e + 6 days` of the oldest epoch key it has ever held (with daily hand-over it exits
    about one day after `S_e + 1 day`). A watchdog thread in the process enforces this
    independently of the event loop, and the key holder refuses to load or use any epoch key
    past `S_e + 6 days` even if the KMS would still unwrap it.
  - **Restart:** an unplanned exit (crash, container restart, server reboot) loses all
    plaintext. The new process unwraps the current and pre-provisioned epoch keys from
    `epoch_keys` **through the KMS**. If the KMS is unreachable at that moment, no key is
    usable: this is failure case F4 (§8.9).
- **Bot and API processes.** They never see an epoch key or the KMS credential. They obtain
  per-user keys (and the ledger MAC key) from the key holder and unwrap per-image and
  per-export keys locally.
  - **Caches** of plaintext per-user and per-image keys are keyed by key generation, expire
    after at most 10 minutes, and are cleared at every roll, purge and delete-all in the same
    process.
  - **Recycling:** both processes restart gracefully after each roll (the queue is
    persistent, §19), which removes every cached key of the previous generation. **Hard
    limit:** a process must exit before `S_e + 6 days` of the oldest key generation it has
    ever unwrapped; a watchdog thread enforces it, and the key holder refuses requests from a
    process whose registered start time exceeds the limit (the health check then fails and
    the container is restarted).
  - A restart of the bot or API, at any time and also during a KMS outage, needs no KMS:
    it resumes through the key holder.
- **Workers and temporary material.** Workers never receive any key. They receive
  decrypted image bytes in the per-job tmpfs directory (§7.2), which is deleted at the end
  of the job and swept at every start; tmpfs content disappears with the container. No key
  material is ever written to tmpfs, the data volume or the backup volume.
- **Restore tool.** A separate, short-lived process. It unwraps a set's epoch key through the
  KMS, holds it only in memory, refuses sets past `S_e + 6 days`, and exits when the restore
  ends (§8.6).
- **What is encrypted under what (the invariant the roll keeps).** Stored content is
  never re-encrypted: each image's blobs and texts stay encrypted under that image's
  **per-image key `K_i`**, which never changes. Only small wrapped keys change. Between rolls,
  for the current epoch *c*, every live wrapped key is under the current epoch's chain:

  | Key material in the live database | Wrapped by | That key is protected by |
  |---|---|---|
  | per-image key `K_i` (live and Recently Deleted items) | user's generation `g_c(u)` | `E_c` |
  | per-export key (pending exports) | user's generation `g_c(u)` | `E_c` |
  | per-user generation `g_c(u)` | epoch key `E_c` | KMS version `v_c` |
  | ledger MAC key | `E_c` | `v_c` |
  | epoch key `E_c` (row `current`) and pool keys `E_{c+1..c+5}` (rows `pool`) | KMS versions `v_c`, `v_{c+1..c+5}` | KMS (non-exportable) |

  Each wrapped row records its generation and epoch, and the AAD binds them (§10). An
  existing record from any earlier day therefore stays decryptable after the key holder that
  served that day exits, because its `K_i` has been re-wrapped at every roll since:
  `v_c → E_c → g_c(u) → K_i → content`, and `E_c` is in the current key holder's memory.
- **Daily epoch roll** at a fixed time `R` (default 00:00 UTC, configurable), immediately
  before each daily backup, and before every other backup such as the pre-migration backup.
  The incoming epoch *n* is the epoch whose planned interval contains the present time
  (normally *c* + 1; epochs whose planned start has passed are skipped, never used later).
  The roll has four phases:
  1. **Prepare (key holder).** `E_n` is taken from the pool (or, if the pool lacks it and the
     KMS is reachable, created with the destruction time of epoch *n*'s planned start,
     §8.5). The key holder enters the roll state: `E_c` retiring (unwrap only), `E_n`
     incoming (wrap only).
  2. **Re-wrap (bot, one SQLite transaction** opened with `BEGIN IMMEDIATE`, `synchronous =
     FULL`, holding the same lock as purges, §8.3): for every user, unwrap `g_c(u)` under
     `E_c` and generate `g_n(u)`, wrap it under `E_n`; unwrap every per-image and per-export
     key with `g_c(u)` and wrap it with `g_n(u)` (local, in the bot's memory); a key whose
     image or user ID is in the deletion ledger is purged instead of re-wrapped; re-wrap the
     ledger MAC key from `E_c` to `E_n`; delete every row of generation *c*; mark epoch *n*
     `current` and delete the `epoch_keys` row of *c*; check inside the transaction that no
     wrapped row of another generation or epoch remains; commit.
  3. **Confirm (key holder).** The key holder reads the committed state. Only when it shows
     *n* `current` does it mark `E_c` retired (every request for *c* is refused from then
     on). If the bot or the key holder fails before the commit, SQLite rolls the
     transaction back, the database is entirely in epoch *c*, `E_c` is still current, and the
     roll is retried every 15 minutes with a content-free alert (F10, §8.9).
  4. **Back up and recycle.** Backup set *n* is taken, then the key holder is replaced by
     hand-over (without `E_c`) and the bot and API restart, which removes every remaining
     plaintext of `E_c` and of generation *c* (target: within 1 hour of the roll).
  **Start-up and post-roll invariant check:** a wrapped row of another generation or epoch,
  or a `retired` epoch row (for example after a database file was copied by hand), triggers
  a repair roll if that epoch key can still be loaded (before its `S_e + 6 days`); otherwise
  the affected items are shown as damaged, a content-free alert is raised, and nothing is
  ever served from a half-wrapped state or in plaintext.
  Re-keying the per-user keys every epoch is what makes deletion independent of master-key
  rotation: a leftover copy of a deleted image key is wrapped by a per-user key generation
  whose only path to plaintext runs through a master-key version that is destroyed within
  7 days.
- **Version destruction** is fixed at creation and enforced by the KMS; the exact schedule
  (backup expiry at 6 days, destruction start at 6 days, completion by 7 days) is defined
  once in §8.5. The service additionally sends an explicit destruction request at the same
  moment when it can reach the KMS; the guarantee does not depend on that request.
- **30-day master-key rotation:** every 30 days a new master-key object replaces the old one
  for new epochs (credential and cryptographic hygiene). The old object is deleted after its
  last version has been destroyed. **No deletion guarantee waits for this rotation.**
- **Key backups.** No offline or exported copy of the master key exists (it would defeat
  version destruction). Disaster recovery after the loss of the VPS uses the KMS from a new
  server with a newly issued credential (§8.5). Per-user, per-image, per-export and epoch keys
  exist only wrapped, inside the database and its backups.
- **Secrets.** The KMS credential and `PSEUDONYM_KEY`, `BOT_TOKEN`, `DEEPSEEK_API_KEY` are
  separate; equality is rejected at startup; none is ever logged (log scrubber).
- **Loss.** Losing the KMS account or its current key versions makes all stored history
  **permanently unreadable**. Mitigations: the KMS's durability guarantees, the owner's account
  recovery set up with the KMS, KMS-side protection against destroying the current versions,
  and alerts on any unexpected version destruction.
- **KMS unavailable:** handled by the failure design in §8.9. Operation continues only from
  the plaintext keys in a running key holder (above); a restart or reboot during the outage
  stops it. Maintenance mode is only an availability measure; it is **not** what keeps the
  deletion deadline — the deadline is kept by provider-enforced destruction times fixed at
  version creation and by the process lifetime limits above.
- **`PSEUDONYM_KEY`.** Rotating it would unlink users from their stored history, so rotation
  becomes an emergency-only operation with a documented re-keying procedure.
- **Honest limit.** Someone controlling the running host can use the service's KMS access and
  read live data, and residue of data deleted within the current 7-day window. The design
  protects every application and admin path, copies of the disk or backups, and — after
  version destruction — all residue of deleted data. It is not a defence against a fully
  compromised running host.

### 7.4 Access

- No public URLs.
- Image files are never served by path. Every image or thumbnail request goes through an authorised API endpoint that:
  - checks ownership;
  - decrypts in memory;
  - streams the **prepared or thumbnail derivative only**, with `Cache-Control: no-store` and a correct content type.
- The frontend loads images with `fetch` and an Authorization header into `blob:` URLs, released after use.
- **Administrators (Q11, approved)** see only global, non-identifying aggregate statistics. No bot command, API route or admin tool reads any user's content, per-user records, Recently Deleted items or backups. A route allow-list test enforces this.

### 7.5 Storage quota (Q6, approved)

- Default **2 GB per user**, configurable (`USER_STORAGE_QUOTA_BYTES`, documented in P7; no env file is changed now).
- Counted: the encrypted sizes of the original, prepared and thumbnail blobs of every image that is not yet purged, **including items in Recently Deleted**. Text and records are small and counted too.
- When an upload would exceed the quota, it is **rejected before processing** (no request to «پردازشگر تصویر», no cost) with a Persian message explaining the limit and that emptying Recently Deleted or deleting images frees space.
- Older images are **never deleted automatically** to make room.
- The dashboard shows used and available space.

## 8. Retention, Recently Deleted, deletion, backups and the key lifecycle (D6, Q5 — approved; revision 4 security correction)

This section is the **single authoritative definition** of the deletion, backup and key
lifecycle. Other documents link here and do not restate it.

### 8.0 What deletion guarantees, and what it does not

**Primary mechanism: cryptographic erasure.** Deleted content becomes unreadable because the
key that decrypts it is destroyed. Logical database deletion, journal and checkpoint
management, file unlinking and backup expiry support this mechanism; they are not the
guarantee.

**Not a guarantee: physical overwriting.** SQLite `secure_delete`, WAL `TRUNCATE`
checkpoints and file unlinking do **not** guarantee that old bytes are physically gone. SSD
wear-levelling and over-provisioning, filesystem journals, copy-on-write filesystems, VPS
snapshots and provider-level copies can all keep old blocks. These steps remain as
**hygiene** (they shrink what is left behind and keep the database compact), and no document
claims more than that. Because content is only ever written encrypted (§7.2), what may
survive physically is ciphertext and wrapped keys, never plaintext.

Guarantee tiers for a permanent deletion at time **T** (single delete, empty Recently
Deleted, 30-day expiry, or delete-all):

| Tier | When | Guarantee | How it is verified |
|---|---|---|---|
| G1 — inaccessible | at **T** (before the request returns, or before the purge job reports success) | No application path (bot, Mini App, API, export) and no normal administrative path can read the content. Its key row, rows and blobs are deleted; the ledger entry exists. | Tests (§8.7); content-free `purge` event. |
| G2 — out of backups | **≤ T + 7 days** (approved Q5; by schedule ≤ T + 6 days, §8.5) | Every backup set that contained the content is deleted from every backup location, together with the backup-set key in its header. | Daily backup-inventory verifier (§8.5); tests. |
| G3 — cryptographically unrecoverable residue | **≤ T + 7 days**, independent of the 30-day master-key rotation and of this service's availability | Any residual bytes (free pages, SSD blocks, snapshots, a stray backup copy) are undecryptable: the deleted key's last wrapping chain ends at the master-key version of the epoch in force at T, and that version's destruction, fixed at its creation and enforced by the external KMS, starts at `S_e + 6 days` and completes by `S_e + 7 days` including the 24-hour maximum delay (§8.5). Holds through outages of this service; the only exception is the KMS provider itself failing to destroy (§8.9 F6). | KMS destruction state checked daily by the verifier (§8.5); tests with the KMS emulator (§8.7). |

**Why G3 ≤ T + 7 days holds.** Each epoch *e* starts with a roll at `S_e` and its single
backup set is taken right after the roll, i.e. *before* any deletion in that epoch (T ≥ `S_e`).
The destruction of the epoch's master-key version is fixed at creation to start at
`S_e + 6 days` and completes, within the KMS's maximum delay of 24 hours, by `S_e + 7 days`
≤ T + 7 days (schedule in §8.5). Earlier epochs' versions are destroyed earlier. Because the
per-user keys are regenerated at every roll, no surviving key can unwrap a leftover copy of a
deleted image key.

**What the guarantee depends on, and what happens when something fails:** provider-enforced
destruction of KMS versions, and the lifetime limits of every process that holds plaintext
keys (§7.3); §8.9 proves that no cached or locally retained key outlives the deadline and
defines each failure case. In summary, G1–G3 keep the 7-day maximum during any outage of the service, its
network, or its access to the KMS. The one case this system cannot control is the KMS
provider itself failing to enforce a destruction it has accepted; for that case the wording
is limited explicitly (§8.9, case F6).

Copies outside this system are not covered: files a user exported and downloaded, images and
messages kept in the user's Telegram chat history, and data held by the external image
processor under its own retention terms.

The approved user-facing promise is unchanged: inaccessible immediately, removed from backups
and cryptographically unrecoverable within at most 7 days, subject only to the KMS provider
enforcing destruction (§8.9).

### 8.1 States

| State | Rule |
|---|---|
| Active | An image and all associated data stay until the user deletes them. |
| Recently Deleted | Deleting an image (or a selection) sets `deleted_at` and `purge_after = deleted_at + 30 days` (approved, unchanged). The items disappear from active views, counts, search and exports; only the Recently Deleted view and the restore action can reach them. The user can restore one or several during the 30 days. The view shows the deletion date and the days remaining. Keys are unchanged in this state. Any pending export containing the item is cancelled and its file deleted. |
| Permanent delete (single) or Empty Recently Deleted | Immediate purge (§8.3). |
| Automatic purge | The backend maintenance loop (at startup, then hourly; not a frontend timer) purges everything whose `purge_after` has passed. It is idempotent and resumable. |
| Delete all my data (bot `/settings`, and the Mini App) | **Immediate permanent deletion** of everything for the user: active and Recently Deleted items, records, field versions, audit events, exports, aggregates, settings, events, queued jobs and the per-user key (§8.3). |

### 8.2 Deletion ledger (deletion records that survive failures)

The ledger records every permanent deletion so that no crash, restore or backup can bring
purged content back.

- **Content.** Only: sequence number, scope (`image` or `user`), the random target ID
  (`image_id`, or the random internal account ID; never `user_key` or a Telegram ID), the
  purge time, and a chained MAC. No content, category or amount.
- **Integrity.** Each entry carries `HMAC(ledger MAC key, previous MAC ‖ entry)`. Removing,
  reordering or editing an entry breaks the chain. Adding a forged entry is impossible
  without the key (and could only delete more, never less).
- **Head recorded in the database.** Every purge transaction stores the new ledger head
  (sequence and MAC) in the database. A ledger that is *behind* the head recorded in a
  database it is applied to has been truncated or rolled back.
- **Locations.** Append-only file `ledger.db`, kept **outside** the main database, written
  with fsync to the data volume **and** to the local backup volume (separate storage, §8.5);
  a copy is added to every backup set.
- **Retention.** Entries are kept for **14 days** (longer than the 7-day backup window); a
  pruned prefix is replaced by a checkpoint entry that keeps the chain verifiable.
- **Missing ledger.** If no valid copy is readable and the database contains user content,
  the bot and the API **refuse to start**, and the restore tool refuses to restore user
  content. An alert (content-free) is raised.
- **Compromised ledger.** Every copy is verified. Copies with a broken chain are ignored and
  reported. Valid copies are merged (the union of their entries is applied; deleting more is
  the safe direction). If no valid copy reaches the head recorded in the database, the
  system fails closed as for a missing ledger.
- **Recovery from fail-closed.** Only by the owner, by a documented procedure: either supply
  a valid ledger copy, or discard all user content and keys (re-initialise). Serving content
  that might have been deleted is never an option.

### 8.3 Exact purge sequence

For one image:

1. Append the tombstone to the ledger (both copies, fsync).
2. In one database transaction (`synchronous=FULL`): delete the image's wrapped key from
   `key_store`, delete all of its rows (texts, corrections, records, fields, field versions,
   classifications, quality, review state, audit events, jobs, per-image usage, pending
   exports), and record the new ledger head. **G1 holds once this commits.**
3. Unlink the original, prepared and thumbnail blobs and any pending export file.
4. Hygiene: `secure_delete` is on and a WAL `TRUNCATE` checkpoint is attempted; neither is
   treated as erasure (§8.0).
5. Log a content-free `purge` event.

A crash at any point is completed at the next start: the ledger replay (§8.6) re-applies
step 2 and 3 for every tombstone whose rows, key or blobs still exist.

For **delete-all**: the same steps with a `user` tombstone; step 2 deletes the per-user key
(which makes every image and export key of that user unusable at once) and all of the user's
rows, aggregates, settings, events and queued jobs, and the `users` row. The request returns
only after step 2 has committed and step 3 has run.

Per-user daily aggregates survive single-image purges (§8.8) and are removed by delete-all.

### 8.4 Key lifecycle

| Key | Event | Effect |
|---|---|---|
| Per-image key | Soft delete; restore within 30 days | No change. |
| Per-image key | Permanent purge | Ledger entry first, then the key row is deleted (G1). Leftover copies undecryptable ≤ 7 days (G3). |
| Per-image key | Daily epoch roll | Re-wrapped under the user's new key generation in the roll transaction; the previous wrapped row is deleted in the same transaction; a key in the deletion ledger is purged, never re-wrapped. The content itself is never re-encrypted. |
| Per-user key | Daily epoch roll | New generation; previous generation's rows deleted; previous generation unusable once its epoch version is destroyed. |
| Per-user key | Delete-all | Ledger entry first, then deleted with all user rows (G1); leftover copies undecryptable ≤ 7 days (G3). |
| Per-export key | Link used once, or 10 minutes passed, or its data deleted | Key row and file deleted. |
| Epoch key | Pre-provisioned (up to 5 epochs ahead) | Generated locally by the key holder; wrapped by a new master-key version whose destruction time is fixed at creation; wrapped copy stored; plaintext only in key-holder memory. |
| Epoch key | Roll at `S_e` (becomes current) | Used by the key holder to wrap the new per-user generation, the ledger MAC key and backup-set key *e*. |
| Epoch key | Next roll (phases 1–2) | Retiring: used only to unwrap generation *e* and the ledger MAC key inside the roll transaction. |
| Epoch key | Roll commit confirmed by the key holder (phase 3) | Retired: every request for epoch *e* refused; its `epoch_keys` row was deleted in the commit; its plaintext leaves memory when the old key-holder process exits at the hand-over that follows (target ≤ 1 hour) and is never passed to the successor. |
| Epoch key | Roll fails or is interrupted | Stays current (the database is entirely in epoch *e*); handed over as current at the daily hand-over; the roll is retried every 15 minutes; never held past `S_e + 6 days` (F10, §8.9). |
| Epoch key | `S_e + 6 days` (hard limit) | No process may still hold its plaintext: any key-holder process that ever held it has exited (watchdog); it is never loaded again, even if the KMS could still unwrap it. |
| Per-user / per-image key (plaintext cache) | TTL 10 minutes; roll; purge; delete-all; process restart after the roll | Cache entry dropped; the bot and API processes restart after each roll; hard limit: no process holds a key of generation *e* after `S_e + 6 days`. |
| Key-holder process | Unplanned exit (crash, container restart, server reboot) | All plaintext epoch keys lost; reloaded only through the KMS; while the KMS is unreachable this is F4 (§8.9). |
| Epoch key | `S_e + 6 days` | Destruction of its master-key version starts (provider-enforced); completed by `S_e + 7 days`; every wrapped copy of the epoch key, and everything under it, becomes undecryptable. |
| Backup-set key | Set deleted at `S_e + 6 days` | Deleted with the set (G2); stray copies undecryptable by `S_e + 7 days` through the epoch version destruction (G3). |
| Master key | Every 30 days | New key object for new epochs; old object deleted after its last version is destroyed. No deletion guarantee depends on this. |

### 8.5 Backups, expiry and the exact deletion schedule

- **What is backed up.** A compact database copy made with `VACUUM INTO` (which leaves out
  free pages, so purged rows are not carried along), the live `blobs/` files and a ledger
  copy, taken right after the roll commit of epoch *e*, so every wrapped key in it is under
  generation *e* and `E_e`. The set is encrypted with its backup-set key, wrapped by `E_e`;
  the set's header also carries `E_e` wrapped by KMS version `v_e`. **Each set is
  self-contained:** restoring it needs only `v_e` through the KMS — not the key holder's
  memory, not another set and not any other epoch key. `v_e` is destroyed only from
  `S_e + 6 days`, the moment the set itself expires, so a set is restorable through its whole
  retention, from either the local or the off-site copy alone. After the loss of the VPS, a
  set can be restored on a new server with a newly issued KMS credential. While the KMS is
  unreachable no set can be restored (§8.9).
- **Locations (approved):** a **local** backup volume on the VPS, separate from the data
  volume, and an **encrypted off-site** copy of the same set.
- **Off-site expiry is enforced by the storage itself:** each object is written with a
  server-side expiry (lifecycle rule or object expiry) at `S_e + 6 days`, and the target keeps
  no versioned, soft-deleted or replicated copies beyond that time. Deletion there therefore
  does not depend on the VPS being up.

**Exact schedule for epoch *e*** (authoritative; all other documents link here). `S_e` is the
roll time of epoch *e* (daily at `R`); `d_KMS` ≤ 24 hours is the KMS's documented maximum
destruction delay.

| Time | Event | Enforced by |
|---|---|---|
| `S_e` | Epoch roll; backup set *e* written to the local volume and off-site. Its master-key version already carries its destruction time (`S_e + 6 days`), fixed at creation (pre-provisioning, §7.3). | service |
| `S_{e+1}` (next roll), plus the hand-over | After the roll commit is confirmed, epoch key *e* is retired; its plaintext leaves memory when the key-holder process that held it exits at the hand-over (target: within 1 hour of the roll). Bot and API processes restart, dropping caches of generation *e*. If the roll has not committed, *e* stays current (F10). | service (key holder, process recycling) |
| `S_e + 6 days` | Backup set *e* deleted from the local volume (service) and expires off-site (storage lifecycle). Destruction of master-key version *e* starts; the service also sends an explicit destruction request if it can reach the KMS. **Hard limit:** no process holds plaintext of epoch key *e* or of generation *e* keys (watchdogs; the key holder refuses epoch *e*). | storage provider, KMS provider, service |
| `S_e + 6 days + d_KMS` ≤ `S_e + 7 days` | Master-key version *e* destroyed. | KMS provider |
| `S_e + 7 days` | The verifier confirms: set *e* absent from both locations; version *e* reported destroyed. Anything else raises an alert (§8.9). | service |

Consequences:
- **Backup retention is 6 days** (a set can be restored only while it exists), within the
  approved maximum of 7 days; the remaining day is the KMS destruction margin.
- For a deletion at any time T during epoch *e* (`S_e` ≤ T < `S_{e+1}`): G2 by
  `S_e + 6 days` ≤ T + 6 days; G3 by `S_e + 7 days` ≤ T + 7 days.
- Epochs that start late (a delayed roll) only shorten these intervals: the destruction time
  of each pre-provisioned version is fixed for its *planned* start.

- **Inventory and verification.** Each set is recorded in a backup inventory (ID, epoch,
  created, locations, expires). The daily verifier lists both locations, reports stray
  copies, deletes any set past `S_e + 6 days` that still exists locally, and checks the KMS
  destruction state of every version past `S_e + 7 days`.
- **Restore** happens only through the restore tool and its staging area (§8.6).
- **No access outside restore.** No bot command, API route or admin tool opens a backup.

Timeline for a deletion at time **T** in epoch *e*:

| Time | Live application | Backups | Residue |
|---|---|---|---|
| T | Content, its key and rows are gone (G1). | Sets made before T still hold the ciphertext and wrapped keys; readable only through the restore tool, which purges the item again first. | Possible ciphertext residue on disk. |
| `S_e + 6 days` ≤ T + 6 days | — | Last set containing the item deleted from both locations (G2). | Destruction of version *e* starts. |
| `S_e + 7 days` ≤ T + 7 days | — | — | Version *e* destroyed: residue and any stray copy undecryptable (G3). |
| T + 14 days | Ledger entry pruned (replaced by a checkpoint). | — | — |

### 8.6 Restore staging and start-up replay

Restore (by the owner, documented in `OPERATIONS.md`):

1. The bot and API are stopped or in maintenance mode (they answer only with a Persian
   maintenance message; no user data is served).
2. The tool (a separate short-lived process, §7.3) unwraps the set's epoch key `E_e` through
   the KMS (only sets that still exist — at most 6 days old — can be restored; a set whose
   epoch version has been destroyed cannot be restored, by design), verifies its integrity
   (GCM tags) and removes the backup-set layer into a **staging directory** on tmpfs or an
   encrypted staging volume, never into the live data path. Inside, every key is still
   wrapped under generation *e* and `E_e`; **nothing is re-wrapped yet.**
3. It loads every available ledger copy (live, second location, all backup sets it can
   open), verifies the chains and merges the valid entries (§8.2). Missing or unusable
   ledger → stop.
4. It applies every tombstone to the staging data: keys first, then rows, then blobs.
5. It verifies that no tombstoned ID remains, that the database's recorded ledger head is
   not ahead of the merged ledger, and runs `PRAGMA integrity_check`.
6. **Only now** it re-keys the staging data directly from epoch *e* to the current epoch *c*
   by a roll (§7.3, phase 2) in staging: `E_c` is unwrapped through the KMS from the live or
   the restored `epoch_keys` (the restored pool covers *c* ≤ *e* + 5), or, if absent,
   created with the destruction time of epoch *c*'s planned start; pool rows for epochs
   before *c* are removed. A purged key is therefore never wrapped under a newer epoch.
7. It runs the invariant check, swaps the staging data into place, exits (dropping `E_e`
   and `E_c`), and allows the services to start.

On **every** start, before serving anything, the bot repeats steps 3–5 against the live data
(start-up replay). This also covers a backup copied over the live data by hand. Start-up
replay uses the live and second-location ledger copies and the copy in the current epoch's
set (the only one the key holder can open); it never needs an older epoch key or the KMS. If
these copies do not reach the recorded head, it fails closed (§8.2).

### 8.7 Deletion tests (assigned to Phase 7; listed once here)

- G1 at T for single delete, empty Recently Deleted, 30-day expiry (fake clock) and
  delete-all: no key row, rows or blobs remain; no application or admin route returns the
  item.
- A crash injected after each purge step is completed at the next start.
- Restore of a set made before a deletion does not bring the content back (all four cases);
  a set copied manually over live data is purged by start-up replay.
- Missing ledger → restore refused and start-up refused; a ledger with a broken chain is
  ignored; a truncated ledger (behind the recorded head) → fail closed; a forged entry is
  rejected.
- Schedule (fake clock, KMS emulator with a configurable destruction delay up to 24 hours):
  each version is created with its destruction fixed at `S_e + 6 days`; the set is deleted
  locally and marked expired off-site at `S_e + 6 days`; the version is destroyed by
  `S_e + 7 days` even when the service is stopped or cannot reach the KMS from
  `S_e + 1 day` on; deletions at the first and last minute of an epoch both meet T + 7 days;
  a set kept aside cannot be decrypted after `S_e + 7 days`.
- Epoch roll: per-user key generations replaced; the copy of the database file taken before
  a purge (simulating SSD or snapshot residue) cannot yield the deleted image key once the
  epoch version is destroyed — with or without the current keys; version destruction is
  scheduled at the set's expiry and verified; a 30-day master-key rotation changes nothing in
  these results.
- Failure cases F1–F10 of §8.9, each with the expected outcome, including: rolls continue
  from the pre-provisioned pool for 5 days without the KMS while the key holder runs; a
  stopped service misses rolls and the deadline still holds; pool exhaustion makes the
  affected stored data unreadable on schedule rather than extending the deadline; alerts
  fire at the defined times; the production profile refuses the KMS emulator.
- **Key-availability acceptance criteria** (each is an automated test with the KMS emulator,
  a fake clock and real processes; all must pass for P7 acceptance):

  | ID | Scenario | Pass condition |
  |---|---|---|
  | AC-K1 — KMS outage | Emulator made unreachable right after a successful top-up; key holder, bot and API keep running for 12 simulated days. | Rolls 1–5 and their backup sets succeed with zero KMS calls; alerts at the first failed top-up, daily, and every 6 hours from day 5; after the pool is empty no roll and no backup happen; stored content of the last epoch becomes unreadable at its `S_e + 6 days` (key holder drops it, refuses it) and its version is destroyed by `S_e + 7 days`; no deadline is extended. |
  | AC-K2 — process restart | (a) Bot and API killed and restarted during the outage. (b) Planned key-holder hand-over during the outage. (c) Key holder killed during the outage. | (a) Service resumes through the key holder with no KMS call. (b) Successor serves; the old PID is gone; the previous epoch key is not in the successor (its key-check value is refused); no key byte is found in any file, the tmpfs volumes, the socket directory or logs. (c) F4: Persian maintenance message, no new images, no roll, no backup; destruction proceeds on schedule; after the KMS returns, the key holder reloads only epochs before their `S_e + 6 days` and resumes. |
  | AC-K3 — server restart | All containers and the tmpfs volumes recreated during the outage (simulated reboot). | Same as AC-K2 (c); with the KMS reachable, normal start through KMS unwrap. |
  | AC-K4 — expired key material | Clock advanced past `S_e + 6 days` for a held epoch and for a cached generation; a stale wrapped epoch key offered to the key holder while the emulator's destruction delay is still running. | Each process that held them has exited (watchdog) or is refused by the key holder and restarted; the key holder refuses to load or use epoch *e* even though the emulator can still unwrap it; the production check for process age reports nothing older than its limit. |
  | AC-K5 — attempted recovery after key destruction | An image purged at T; attacker material at `S_e + 7 days`: a copy of the database and WAL taken before the purge, every backup file ever written, the current `epoch_keys` table, a memory dump of the running key holder, bot and API (test hook), and the KMS credential. | The deleted image key cannot be unwrapped: the dumps contain no epoch key older than the current one and no key of a generation older than the current one; the emulator refuses to unwrap with destroyed version *e*; no combination yields the image's plaintext; same result with the 30-day rotation on or off. |
  | AC-K6 — extraction protection | Key holder sent `SIGABRT`; `/proc/<pid>` dumpable flag read. | No core file anywhere; process non-dumpable; non-root `ptrace` refused. |
  | AC-K7 — interrupted re-wrapping | Bot killed at each step of roll phase 2 (property test over random kill points, including mid-commit); key holder killed during phases 1–3; disk-full error during the commit. | The database is entirely in epoch *c* or entirely in *n*; every stored item decrypts; the key holder still has `E_c` until it has read the committed state; the retry succeeds; no item is lost or duplicated. |
  | AC-K8 — partial database update | Rows of an older generation or a `retired` epoch row injected (a hand-copied database file); one wrapped row corrupted. | Invariant check detects it at start and after the roll; repair roll while that epoch is loadable; otherwise items shown as damaged with a content-free alert; nothing served half-wrapped or in plaintext. |
  | AC-K9 — key-holder hand-over failure | Successor crashes; successor's key-check fails; socket takeover fails; hand-over after a failed roll. | Old process keeps serving and retries hourly with an alert; it exits at its hard limit (then KMS reload or F4); after a committed roll the retired key is absent from the successor; after a failed roll the still-current key is handed over and history stays readable. |
  | AC-K10 — restoring backups from different epochs | For each retained set *e* = *c*−5 … *c*: restore from the local copy only and from the off-site copy only, with a fresh key holder that has no keys in memory; a set containing an image purged after the set was taken; a set past `S_e + 6 days`. | Each set restores using only `v_e` and `v_c` through the KMS; the purged image is tombstoned before any re-wrap and no copy of its key exists under generation *c* in the staging or live database or WAL; the result is entirely in epoch *c*; the expired set is refused; while the KMS is unreachable, restore is refused with a clear message. |
  | AC-K11 — persistent roll failure | Roll made to fail from `S_{c+1}` on, KMS reachable. | `E_c` stays current and readable; alerts from the first failure, escalation every 6 hours from day 5; at `S_c + 6 days` the key is dropped and the version destroyed by `S_c + 7 days` (F10); the deadline is never extended. |

- Content markers are never found in plaintext in the database, WAL, blobs, backups,
  exports at rest, or logs (plaintext is never written; this does not depend on overwriting).

### 8.8 Aggregate statistics (Q8, approved)

- `global_daily_stats` has no user identifier. It keeps counts of images, errors and categories, and token and cost totals per day. It is **not** reduced by user deletions, which keeps cost accounting complete. Retention: **365 days**.
- Per-user daily aggregates (`user_daily_usage`, extended with token and cost totals) are personal data:
  - they contain counts and totals only, never content;
  - they **survive single-image purges for up to 400 days**, so the dashboard's charts and usage limits stay correct;
  - they are deleted on **delete-all**;
  - this is **disclosed explicitly** in `/help`, the Mini App help, the delete confirmation dialogs and the privacy docs.
- Nothing in any aggregate can identify an image, a receipt or an amount.

### 8.9 Failure handling: keeping the 7-day maximum

Principle: **when availability and the deletion deadline conflict, the deadline wins.**
Destruction times are fixed in the KMS when versions are created, and every process holding
plaintext keys has a hard lifetime limit (§7.3), so no failure of this service can postpone
destruction. Maintenance mode protects users from errors; it is not a deletion mechanism and
is never counted as one.

**What offline operation honestly provides.** During a KMS outage, daily rolls and backups
continue for up to 5 days **only while a key-holder process that already holds the keys keeps
running**, directly or through successful in-memory hand-overs. The wrapped copies of the
pre-provisioned keys are useless without the KMS. A key-holder crash, a container restart or
a server reboot during an outage ends offline operation at once (F4). Storing plaintext keys
anywhere that survives a restart is not done, because such a copy could not be destroyed
reliably by the deadline.

| Case | What happens | Deletion deadline |
|---|---|---|
| F1 — the service cannot reach the KMS, and the key holder keeps running | Rolls continue from the pre-provisioned keys in key-holder memory (up to 5 rolls); backups continue (backup-set keys are wrapped locally by the in-memory epoch key); daily hand-overs continue without the KMS. New pre-provisioning is impossible. A content-free alert is raised at the first failed top-up and daily after. Already-scheduled versions are destroyed on time by the KMS. | Kept. |
| F2 — F1 lasts until the pool is exhausted (> 5 days) | No new epoch can be created: no roll and **no backup** (backups are taken only right after a roll). Live data stays under the last provisioned epoch, whose version's destruction time is fixed. The service keeps serving until that epoch's `S_e + 6 days`, with escalating alerts (owner notified at 5 days and every 6 hours); the key holder then drops the key (hard limit) and the KMS destroys the version by `S_e + 7 days`. **All stored history protected by it becomes permanently unreadable**; the service refuses to show stored content, accepts no new images until KMS access is restored, and says so in Persian. The key holder never creates an epoch key that is not wrapped by a KMS version with a fixed destruction time. | Kept — at the cost of losing stored history, which is the documented trade-off. |
| F3 — the service or VPS is down (rolls missed) | Missed rolls are not needed for the deadline: versions already created are destroyed on schedule by the KMS, off-site sets expire by lifecycle, and the plaintext keys died with the processes. Local backup sets past `S_e + 6 days` are deleted first thing on restart (they are already undecryptable after `S_e + 7 days`). If the outage outlasts the destruction time of the version protecting live data, stored history becomes unreadable as in F2. | Kept. |
| F4 — the key holder restarts (crash, container restart, server reboot) while the KMS is unreachable | All plaintext epoch keys are gone and the wrapped copies cannot be unwrapped: stored content cannot be read; the bot shows a Persian maintenance message, accepts no new images; no roll and no backup can happen. Destruction still proceeds on schedule (F3). When the KMS returns, the key holder reloads only epochs before their `S_e + 6 days` and service resumes; epochs whose version was destroyed meanwhile are lost as in F2. | Kept. |
| F5 — the off-site target is unreachable | Expiry happens on the storage side by lifecycle, independent of the service; the verifier alerts. | Kept. |
| F6 — the KMS provider fails to enforce an accepted destruction, or its own service is down at the destruction time | Outside this system's control. The verifier detects that a version past `S_e + 7 days` is not destroyed, alerts, and repeats explicit destruction requests until the provider confirms. | **Not guaranteed.** The documented promise is limited to: "cryptographically unrecoverable within 7 days, provided the KMS provider enforces the destruction it accepted". G1 and G2 are unaffected. |
| F7 — the bot or API restarts (any time, including a KMS outage) | Caches are empty; the process re-registers with the key holder and resumes without the KMS. Start-up replay runs first (§8.6). | Kept. |
| F8 — the daily key-holder hand-over fails | The old process keeps serving (without any retired epoch key) and retries hourly with an alert. If no hand-over succeeds before its hard limit, it exits: with the KMS reachable the new process loads keys through the KMS; otherwise F4. | Kept (the hard limit is never extended). |
| F9 — key material reaches its limit | At `S_e + 6 days` any process still holding a key of epoch *e* or generation *e* exits (watchdog) or is refused by the key holder and restarted; the key holder refuses to load epoch *e* even while the KMS destruction delay runs. | Kept. |
| F10 — the daily roll fails or is interrupted (crash, disk full, key-holder exit mid-roll) | The roll transaction rolls back; the database stays entirely in epoch *c*; `E_c` stays current and is handed over as current; stored history stays readable; the roll is retried every 15 minutes with a content-free alert, escalating to the owner every 6 hours from 5 days. No backup is taken until a roll succeeds. If no roll succeeds before `S_c + 6 days`, `E_c` is dropped at its hard limit and `v_c` is destroyed by `S_c + 7 days`: stored history then becomes unreadable, as in F2, and the service says so in Persian. | Kept — the documented trade-off; never extended and never silent. |

**Proof that no cached or locally retained key makes deleted data recoverable after the
deadline.** Take an image purged at T in epoch *e* (`S_e` ≤ T < `S_{e+1}`). Its key `K` is
recoverable only from (a) a plaintext copy of `K`, or (b) a wrapped copy of `K` plus the
plaintext of the per-user generation `g_{e'}` that wrapped it, where *e'* ≤ *e* (the live row
is deleted at T, so no later generation ever wrapped `K`).
1. Plaintext `K` and plaintext `g_{e'}` exist only in bot and API caches (never on disk,
   never in workers). They are cleared by TTL, purge and roll, and in any case vanish when
   the process exits, which happens before `S_{e'} + 6 days` ≤ `S_e + 6 days` (hard limit).
2. Otherwise `g_{e'}` must be unwrapped from its wrapped copy, which needs the plaintext of
   epoch key `E_{e'}`. That plaintext exists only in key-holder processes, each of which exits
   before `S_{e'} + 6 days`, and is never loaded again after that time; it was never in a
   file, tmpfs, backup or log.
3. Otherwise `E_{e'}` must be unwrapped from a wrapped copy (database residue or a backup
   set), which needs KMS version *e'*, destroyed by `S_{e'} + 7 days` ≤ `S_e + 7 days` ≤ T + 7 days.
4. Pre-provisioned future keys never wrapped `K` (it was purged before their epochs began),
   and the restore tool obeys the same limits and refuses expired sets.
5. Re-wrapping never creates a newer copy of `K`. A roll re-wraps only rows present at its
   commit; purges and rolls hold the same lock, so a roll after T never sees `K`, and a roll
   that commits before T leaves `K` under generation *e* of the epoch containing T; keys in
   the ledger are purged, not re-wrapped. Copies written by a roll that later rolled back
   (WAL residue) use the incoming epoch *n*, whose planned start precedes the attempt, so a
   later deletion at T still meets `S_n + 7 days` ≤ T + 7 days. A restore applies tombstones
   before re-keying (§8.6), so a restored purged key is never wrapped under the current epoch.

Hence, after T + 7 days, no key held by any process, cache, file or backup can recover `K`.
The proof's assumptions are stated, not hidden: the KMS enforces destruction (F6); the host
was not compromised before the deadline (an attacker controlling the running host can copy
keys while they legitimately exist, §7.3 honest limit); and physical RAM of exited processes
is not read by the kernel, the hypervisor or the hosting provider before it is reused (the
same compromised-host limit).

Why data loss in F2–F4 is accepted rather than an extension: extending would require keeping
a version alive past its fixed destruction time, or keeping a plaintext key past its limit,
both of which the approved 7-day maximum forbids. The pool size (5) and the alerts give the
owner at least 5 days to restore KMS access before that point **if the key holder keeps
running**; after a restart during the outage, the margin is the time left until the current
epoch's destruction.

## 9. Token usage and cost

### 9.1 Per request (`token_usage`, one row per pass per job)

The row records:

- `pass` (`extraction` or `correction`), `attempt` (each retry is its own row), `model`, `prompt_version`, `outcome` (`ok` or a technical code), `duration_ms`;
- `input_tokens`, `output_tokens`, `total_tokens`;
- `cache_hit_tokens` and `cache_miss_tokens`, when the API reports them;
- `reasoning_tokens`, when reported;
- `usage_available` (a boolean);
- `pricing_version_id`, `estimated_cost` (a decimal stored as an integer of micro-units), `currency`.

**Missing usage is `NULL` with `usage_available = false`, never 0.** Failed requests that report usage are recorded as well.

### 9.2 Pricing (`pricing_versions`, versioned configuration)

- A row holds: model, currency, `valid_from`, `valid_to`, per-million-token prices for input cache hit, input cache miss and output, optional peak/off-peak time windows, and a source note.
- New prices are a new version; old versions are never edited, so past estimates stay reproducible.
- Prices are entered **in USD** by the owner from the provider's **official pricing source**, with the source and the date checked recorded in the row (Q9, approved). Each version has an effective date; peak and off-peak windows are supported. This plan does not hard-code prices.

### 9.3 Estimated cost versus billing

- A cost is an **estimate** computed from the recorded usage and the pricing version. It is labelled «هزینهٔ تخمینی» everywhere, with a note that actual billing by the provider may differ (discounts, rounding, cache accounting, price changes).
- Daily and monthly summaries per user (dashboard) and globally (admin) are computed from the per-request rows and the aggregates in §8.
- If usage is unavailable, the cost is also unavailable and shown as «نامشخص».

### 9.4 Transparency

- Every Telegram report ends with a usage block (Q4, approved) showing, **per request**, input, output and total tokens and the estimated cost in USD, for example:
  - «استخراج اولیه: ورودی 1520، خروجی 410، مجموع 1930 توکن — هزینهٔ تخمینی 0.0005 دلار»
  - «بازبینی و اصلاح: ورودی 2050، خروجی 730، مجموع 2780 توکن — هزینهٔ تخمینی 0.0008 دلار»
  - «هزینه‌ها تخمینی است و ممکن است با صورت‌حساب واقعی متفاوت باشد.»
  - Unavailable usage is shown as «نامشخص», never as 0. (The numbers above are format examples, not measurements.)
- The Mini App shows the same values per image and in aggregate.
- The second request's consumption is never hidden.
- Credentials never reach the frontend.

## 10. Data model (SQLite, normalised; foreign keys ON; versioned migrations)

**Isolation.**

- Every table has `user_key`.
- Child tables reference parents through **composite foreign keys `(parent_id, user_key)`**, so a cross-user reference is impossible at the schema level.
- The repository layer requires `user_key` in every query; there is no unscoped data-access function.

| Table | Key columns and purpose |
|---|---|
| `users` | `user_key` PK, `account_id` (random, used in AAD and in the deletion ledger), `created_at`, `deletion_state`. The raw Telegram ID is never stored. |
| `key_store` | `scope` (`user`, `image` or `export`), `owner_id`, `wrapped_key`, `generation`, `epoch`, `created_at`; the only place where per-image and per-export keys are stored wrapped (the AAD binds scope, owner, generation and epoch). Deleting a row gives G1; cryptographic erasure of residue follows within 7 days through epoch-version destruction (§8.0, §8.4). |
| `field_versions` | `field_id`, `version`, encrypted `value`, `source` (`ai_pass2`, `validation`, `user`), `actor`, `created_at`, `supersedes_version`, `restores_version`. Append-only (§21). |
| `exports` | `id`, `user_key`, `created_at`, `filters_json` (no content), `parts`, `status`, `item_count`, `size`, file ID (its wrapped per-export key is in `key_store`), `expires_at`, `downloads_left`. File and key deleted at expiry (§22). |
| `queue_state` | Persisted scheduler state: last processed Telegram `update_id`, circuit-breaker state (§19). |
| `job_sources` | Unique keyed hash of (chat ID, message ID) per job, for idempotency (§19.5). |
| `ledger_head` | Last applied deletion-ledger sequence and MAC (§8.2). |
| `epoch_keys` | Epoch ID, master-key version reference, wrapped epoch key, key-check value, planned start, `state` (`current` or `pool`), created. Exactly one `current` row; the previous `current` row is deleted in the roll transaction (§7.3). |
| Backup inventory (outside the database, beside the backups) | Set ID, epoch, created, locations, expiry (§8.5). |
| `images` | `id`, `user_key`, `received_at`, `source` (photo or document), format, width, height, byte sizes, `content_hmac` (keyed, for duplicate hints), blob IDs (the wrapped per-image key is in `key_store`) (original, prepared, thumb), `deleted_at`, `purge_after`. |
| `processing_jobs` | `id`, `image_id`, `stage` (§19.1), `queued_at`, `started_at`, `finished_at`, `status` (§5.5), `technical_reason`, pass-1 and pass-2 states, `cancel_requested`. One image may have several jobs (re-analysis). |
| `extraction_texts` | `job_id` PK, encrypted `raw_text` (pass 1, byte-exact), `received_at`. An immutability trigger rejects `UPDATE`. |
| `correction_results` | `job_id` PK, encrypted `corrected_text`, `corrections_json`, `uncertain_json`, `suspicious_json`, `prompt_version`, `status` (`ok`, `failed`, `unusable`). Immutable. |
| `records` | Super-type: `id`, `user_key`, `image_id`, `job_id`, `kind` (`receipt`, `transaction`, `card`, `account`), `ordinal`, `deleted_at`. |
| `receipts`, `transactions`, `cards`, `accounts` | Subtypes sharing the PK with `records`. Optional links: `transactions.receipt_id`, and `cards`/`accounts` → `receipt_id` and `transaction_id`. Card number, account number and IBAN live in **separate tables or columns**. |
| `extracted_fields` | `record_id`, `name`, encrypted `raw_value` (as printed), encrypted `normalized_value` (ASCII digits, masks kept, **never corrected**), `field_status`, `source_check`, encrypted `evidence`. |
| `classifications` | `subject_type` (`image` or `record`), `subject_id`, `dimension`, `value`, `source`, `confidence`, `confidence_kind`, `is_current`, `supersedes_id`, `created_at`. |
| `quality_assessments` | `job_id`, `processing_status`, `issues` (multi-valued, a child table), `technical_reason`, source for each item. |
| `validation_findings` | `record_id`/`field_id`, kind (`luhn_fail`, `iban_fail`, `digit_changed`, `not_in_pass1`, `mask_changed`, `row_mismatch`, …). |
| `review_states` | `subject` (image, record or field), `state` (`unreviewed`, `reviewed`, `flagged_incorrect`, `marked_unreadable`), `manual_review_required`, `updated_at`. |
| `audit_events` | Append-only (triggers forbid `UPDATE`; `DELETE` only by purge): `user_key`, subject, `action` (`correct_category`, `correct_type`, `change_role`, `correct_kind`, `mark_reviewed`, `flag_incorrect`, `mark_unreadable`, `restore_ai`, `delete`, `restore`, `permanent_delete`, `empty_trash`), encrypted old and new values, `at`. |
| `token_usage` | §9.1. |
| `pricing_versions` | §9.2 (global, not per user). |
| `schema_version` | Migration bookkeeping. |

The existing tables (`user_settings`, `user_daily_usage` extended, `events`, `global_daily_stats` extended) are kept. **Migrations** are numbered, forward-only SQL files applied in one transaction at startup by the bot process, which owns the migrations. The API process refuses to start on a version mismatch. They are tested from a database created by the current code.

## 11. Authentication and authorization (D4)

- **Session start.**
  - The Mini App sends `Telegram.WebApp.initData` once, to `POST /api/v1/session`.
  - The backend validates it with the official algorithm: `secret = HMAC_SHA256(key="WebAppData", msg=bot_token)`, then `HMAC_SHA256(secret, data_check_string)` must equal `hash`, compared in constant time.
  - `auth_date` must be at most **1 hour** old (Q10, approved). This limit is in addition to, never instead of, the signature validation on every session start.
  - The user ID comes from the validated `user` field only and is mapped to `user_key = HMAC(PSEUDONYM_KEY, id)`. The ID is then discarded and never stored or logged.
- **Sessions (Q10, approved).** The backend issues an opaque random session token: **15-minute idle timeout, 12-hour absolute lifetime**, stored hashed on the server. Expiry always requires a new, fully validated `initData`. The frontend keeps it **in memory only**, and API calls send it as `Authorization: Bearer`. No cookies, so no CSRF surface.
- **Least privilege.** The API process receives only the **derived** WebApp secret, never the bot token, so it cannot act as the bot. It also gets `PSEUDONYM_KEY` and access to the key-holder socket (§7.3); it never receives an epoch key or the KMS credential. It does not get the processor API key.
- **Authorization.** Every endpoint resolves the session to a `user_key` and loads objects **by `(id, user_key)`**. A foreign or unknown ID returns **404**, so existence is not revealed. IDs are random 128-bit values, not sequential.
- **Allow-list.** The existing allow-list and admin settings apply to the Mini App as well.
- **Admins (Q11, approved).** The Mini App has no admin view of any user's data. Admin functions remain in the bot and show only global, non-identifying aggregates.
- **Abuse controls.** Per-user and per-IP rate limits; request-size limits; JSON-only API; a strict CSP; `X-Content-Type-Options: nosniff`; `Referrer-Policy: no-referrer`; frame ancestors limited to Telegram's web origins.

## 12. Mini App specification (D3 — defined from scratch)

### 12.1 Visual direction

- **Glass surfaces.** Premium iOS-inspired glassmorphism: translucent cards using `backdrop-filter: blur()` and saturation, a 1 px light border, soft layered shadows, large corner radii (around 20 px) and a subtle gradient background.
  - **Fallback:** where `backdrop-filter` is unsupported (some Android WebViews), use opaque translucent surfaces with the same layout.
- **Motion.** Smooth 200–300 ms transitions. `prefers-reduced-motion` is respected.
- **Layout.** Persian RTL (`dir="rtl"`), mobile first and responsive up to tablet and desktop Telegram.
- **Safe areas.** iPhone-style safe areas via `env(safe-area-inset-*)` and Telegram's `safeAreaInset` and `contentSafeAreaInset`.
- **Appearance.** Dark and light, following Telegram `themeParams` and `colorScheme`, with design tokens (CSS custom properties) for both.
- **Typography and icons.** Self-hosted Vazirmatn variable font (SIL OFL 1.1) and a self-made or ISC/MIT SVG icon set, inline. ASCII digits in numbers, per the project rule. Masked card display by default, with "show" requiring a tap.
- **Real UI only.** HTML/CSS components; no static screenshots as interface.
- **Telegram integration.** The Telegram BackButton, haptic feedback on actions, and the native confirmation popup before destructive actions.
- **Accessibility.** Contrast checked in both themes, focus outlines, labelled controls, and touch targets of at least 44 px.
- **A complete functional product, not a static prototype:** every screen in §12.3 works against the real API with real data, loading, empty and error states.
- **Performance budget** (verified in P13 and P14 on a typical mid-range Android phone inside Telegram's in-app browser):
  - initial transfer ≤ 150 KB compressed excluding the font, and ≤ 60 KB for a subset Vazirmatn `woff2`;
  - first meaningful screen ≤ 2.5 s on a mid-range Android device over a 4G-class connection;
  - smooth scrolling of long lists (virtualised beyond 100 items);
  - blur layers limited to a few fixed surfaces; reduced or disabled blur on devices that report low performance or lack `backdrop-filter`;
  - no runtime dependency beyond the vendored Telegram script and an optional vendored Preact (§14.2).

### 12.2 Navigation

A bottom tab bar (iOS style), right to left:

- **داشبورد** (dashboard);
- **تاریخچه** (history);
- **سوابق مالی** (financial records): segmented control for receipts, transactions, cards, and accounts and IBANs;
- **بازبینی** (review queue, with a badge count);
- **بیشتر** (more): processing queue, usage and cost, export center, storage and account settings, Recently Deleted, privacy and deletion controls, information and help, delete all my data.

### 12.3 Screens

1. **Dashboard.** Glass stat tiles:
   - total uploaded images;
   - successful and failed processing (technical failures listed separately from quality problems);
   - total receipts, transactions and cards;
   - total bank accounts and IBANs;
   - unreadable images, low-confidence records and manual-review items;
   - input, output and total tokens;
   - estimated API cost (labelled as an estimate);
   - average processing duration;
   - storage used and available out of the quota (§7.5).

   Charts:
   - **daily** for the last 30 days and **monthly** for the last 12 months (images, tokens, estimated cost);
   - drawn as inline SVG by our own small code, with no chart library.
2. **Image history.**
   - A list of cards. Each shows the thumbnail (authorised fetch), date and time (Jalali, with Gregorian on demand), image category summary, processing status chip, quality issue chips, tokens and estimated cost.
   - Search over the user's texts and fields, a date-range filter, and category and status filters, with infinite scroll.
   - **Detail view:**
     - the larger image (prepared version, pinch-zoom);
     - **«متن استخراج اولیه»**, the original pass-1 text, read-only and exact;
     - **separately**, **«نتیجه بازبینی و اصلاح هوشمند»**, the corrected text, corrections, ambiguous fields and suspicious numbers;
     - extracted records with fields (raw value, normalised value, status, validation findings);
     - classifications with their source and confidence («نامشخص» when unavailable);
     - usage per pass and the estimated cost;
     - the audit history;
     - actions: delete, re-review.
3. **Financial records.**
   - Lists for receipts, transactions, cards, and accounts and IBANs, with category counts, search, date filters (upload date; transaction date as printed or normalised when unambiguous) and category and role filters.
   - Each record links to its source image.
   - Quick filters: unreadable images, processing failures, low confidence.
4. **Review queue.** The records and images with `manual_review_required`. Actions:
   - correct the category or type;
   - change the role;
   - correct the card or account classification;
   - mark fields or records as reviewed;
   - flag as incorrect;
   - mark the image unreadable;
   - restore the AI classification.

   Every change shows "AI value → your value" and can be undone through restore.
5. **Recently Deleted.**
   - Items show the deletion date and the days remaining out of 30.
   - Multi-select, restore (single or multiple), permanent delete (single), and **Empty Recently Deleted**, each with a confirmation.
   - Automatic expiry is performed by the backend (§8).
6. **Information and help** (Persian). The pages cover:
   - how to use the bot;
   - supported image types and limits;
   - how to improve readability: lighting, focus, a flat full frame, and sending as a file;
   - how extraction (pass 1) and intelligent review and correction (pass 2) work, and why the two sections are separate;
   - tokens and the **estimated** cost, and why the second request adds consumption;
   - history, Recently Deleted (30 days), delete-all and the 2 GB storage quota;
   - privacy: encrypted storage; the exact original image is kept encrypted with its embedded metadata, which is never shown; the external «پردازشگر تصویر»; the backup window of at most 7 days after permanent deletion; per-user daily counts kept up to 400 days after an image is deleted and removed by delete-all; global non-identifying statistics kept 365 days; admins see only global statistics;
   - **financial-safety limitations** (§13).
7. **Delete all my data.** A double confirmation, then an immediate permanent deletion (§8).
8. **Processing queue.** Every image with its own stage (§19.1), queue position and progress; cancel for queued jobs (and «توقف پس از مرحلهٔ جاری» for in-flight jobs, §19.4); interrupted jobs with an explicit «تلاش دوباره» that states it may cost again.
9. **Usage and cost.** Per request, per image, per day and per month: input, output and total tokens and estimated USD cost, pass 1 and pass 2 separately, unknown shown as «نامشخص»; remaining limits and warnings (§20).
10. **Export center.** Build an export (§22) from filters or the current selection, choose parts and formats (cleaned images by default; exact originals only after the metadata warning and confirmation), see the sensitive-data warning and the "outside our control after download" notice; export history with status, expiry countdown and download.
11. **Storage and account settings.** Quota used and available; report preferences; limits in force; links to privacy, retention and deletion controls (Recently Deleted, delete-all) with the backup and aggregate-retention disclosures.
12. **Record details and manual review** are part of screens 3 and 4: field-level editing with version history, AI and user values side by side, undo and restore (§21).

Every user-facing reference to the provider is «پردازشگر تصویر». The brand name never appears in the Mini App: an automated scan of the frontend files and API responses enforces this, as in the bot.

### 12.4 API surface (all under `/api/v1`, authenticated, per-user)

| Method and path | Purpose |
|---|---|
| `POST session` | Start a session (§11). |
| `GET dashboard?range=` | Counts, tokens, costs, charts. |
| `GET images?query&from&to&category&status&cursor` | History list. |
| `GET images/{id}` | Image detail. |
| `GET images/{id}/thumb`, `GET images/{id}/image` | Authorised, decrypted bytes, `no-store`. |
| `GET records?kind&category&role&from&to&query&cursor`, `GET records/{id}` | Records. |
| `GET review-queue` | Items needing review. |
| `POST records/{id}/classifications` | A user correction (dimension and value). |
| `POST records/{id}/restore-ai`, `POST {subject}/review-state` | Restore the AI value; set the review state. |
| `POST images/{id}/delete`, `POST images/restore` (batch), `POST images/{id}/purge`, `POST trash/empty` | Deletion lifecycle. |
| `POST me/delete-all` | Delete all my data. |
| `GET help` | Help content (static). |
| `PATCH fields/{id}` (new version), `GET fields/{id}/versions`, `POST fields/{id}/restore` | Field editing (§21). |
| `POST {subject}/marks` | Review marks: reviewed, incorrect, uncertain, unreadable. |
| `GET jobs?state`, `POST jobs/{id}/cancel`, `POST jobs/{id}/retry` | Processing queue (§19). |
| `GET usage?range`, `GET limits` | Usage, cost and limits (§9, §20). |
| `POST exports`, `GET exports`, `GET exports/{id}`, `POST exports/{id}/cancel`, `GET exports/download/{token}` | Export (§22); the download route is the only one authenticated by a single-use, 10-minute token instead of the session. |
| `GET me/storage`, `GET/POST me/settings` | Quota and settings. |

There is no endpoint that creates, posts, settles, confirms or approves any financial operation. A test enumerates all routes against this allow-list.

## 13. Financial safety (all existing rules remain mandatory)

Manual review, field edits, review marks and exports are also **not** authorization: a
record marked «بررسی‌شده» or corrected by the user is still an unverified extraction, and
no edit, review, queue or export action creates, posts, confirms or settles a transaction or
changes a balance. AI-generated and human-entered values are always labelled separately.

All information is unverified extraction. The system **never**:

- authenticates a receipt;
- confirms that a transfer actually occurred;
- authorises a payment;
- creates or posts debit or credit transactions;
- changes a balance or settles an obligation.

In particular:

- A transaction labelled `incoming_transfer` does not prove that money was received.
- A receipt category does not authenticate the receipt.
- A card or account role must not authorise any operation.

Posting a transaction would require a separate, future system with its own business-rule validation and explicit, authorised human confirmation; it is **out of scope**. There is no integration with banking or accounting systems.

UI wording is descriptive («درج‌شده در تصویر», «تأییدنشده»). The disclaimer appears on every report, every record view and the help page. Financial digits are always shown as extracted; validation findings appear beside them and never replace them.

## 14. Technology choices (D7) and hosting prerequisites (D5)

### 14.1 Backend: `aiohttp.web` in a separate process (design baseline)

- `aiohttp` is **already a pinned dependency** (Apache-2.0); there is no new web framework. It is a mature async server, the same stack as the bot.
- **Separation:**
  - `image_inspector/webapi/` holds the HTTP API, run as its own process, `python -m image_inspector.webapi`, in a **separate container** from the same image.
  - The bot process holds the bot token, the processor key, the workers and the maintenance and purge jobs.
  - The API process holds only the WebApp secret, `PSEUDONYM_KEY` and access to the key-holder socket (§7.3, §11); epoch keys and the KMS credential exist only in the key-holder process. A compromised API process cannot send Telegram messages or call the processor.
- **Shared storage.** Both processes share the data volume. SQLite runs in WAL mode with `busy_timeout`. The bot owns migrations, the queue and scheduled purges; the API writes user actions in short transactions. User-initiated purges from the API go through the same purge module (§8.3), serialised by a lock, so both processes write the ledger identically.
  - The WAL `TRUNCATE` checkpoint can be momentarily blocked by the API's readers; the existing retry loop handles this.
  - If measured contention is a problem, PostgreSQL is the documented upgrade path. It is not proposed now (another service to run on the VPS).
- **Migrations.** Hand-written numbered SQL files plus a small runner, with no ORM and no Alembic or SQLAlchemy dependency: the schema is explicit and reviewable, and its tests are what enforces isolation.
- **Cryptography.** The `cryptography` package (Apache-2.0 or BSD-3-Clause, with a binary wheel); one new runtime dependency, justified because home-made cryptography is not acceptable.

### 14.2 Frontend: vanilla ES modules, no build step (design baseline)

- Plain HTML, CSS and JavaScript ES modules, typed with JSDoc and served as static files by the API process, with a strict CSP and no runtime CDN, analytics or third-party font.
- **Why:** no Node toolchain in a Python repository, no framework lock-in, a small and auditable footprint.
- If component complexity grows, **Preact (MIT, about 4 KB)** is the fallback, vendored with a pinned hash.
- **Telegram WebApp script (Q7, approved): a pinned, reviewed copy** is vendored and served by the API process; nothing is loaded from `telegram.org` at runtime. Conditions, documented in `docs/THIRD_PARTY.md` (created in P13):
  - **version** and the exact **source URL** it was downloaded from, with the download date;
  - the **SHA-256** of the file, checked by a test;
  - its **licence**, verified from the source at vendoring time. If no licence permitting redistribution can be confirmed, the file is not vendored and the owner decides again (loading it from `telegram.org` would then need a new approval);
  - a **security review** note: network calls the script makes, globals it defines, `postMessage` handling, and confirmation that it has no `eval` or remote code loading;
  - an **update procedure**: check upstream at least monthly and when Telegram announces WebApp changes; diff against the pinned copy; re-review; update the hash and the record in one commit.
- **Tests:** the Python Playwright package (Apache-2.0, dev only) with the preinstalled Chromium drives the real UI against a mocked API. It checks RTL, both themes, safe areas, accessibility and the scan for the provider name.

### 14.3 Deployment prerequisites (P15 only; nothing changes now)

- A domain name and DNS record, a TLS certificate (for example ACME), and a reverse proxy (Caddy, Apache-2.0, or nginx, BSD-2-Clause) terminating HTTPS and forwarding only `/api/v1` and the static app to the API container.
- One inbound HTTPS port opened on the VPS firewall.
- The Mini App URL registered with BotFather (menu button or `web_app` button).
- The external KMS selected against §7.3, its master key created, the service's least-privilege credential provisioned, and its outbound host allowed.
- The backup job and restore test, monitoring, disk capacity for images (estimate in P14), per-user quotas (Q6), the local backup volume and the off-site backup target (§8.5), the KMS account recovery set up by the owner (§7.3), host swap disabled or encrypted (§7.2), and separate development, test and production configurations (different bot tokens, keys and data directories; production refuses test keys).
- **Every VPS change needs separate, explicit authorisation from the owner.** Unrelated services (including the separate Pacman VPS) are never touched.

## 15. Phase plan (moved)

The phase plan — scope, exclusions, dependencies, security and privacy implications,
database, API and UI changes, automated, manual and failure tests, documentation and
objective exit criteria for the closure step and P7–P15 — is now defined only in
[`DELIVERY_PLAN.md`](DELIVERY_PLAN.md). The Phase 7 acceptance criteria approved in
revision 3 are carried over there, corrected for §8.0.

## 16. Conflicts with existing requirements and the exact changes needed

None of these safeguards is removed now. Each change takes effect only when the phase that
implements it is accepted. Until then, the current text stays in force and is annotated as
"planned change".

| Existing safeguard | Conflict | Exact change (effective when) |
|---|---|---|
| **NFR-SEC-01**: original images and OCR text are not stored permanently. | D2 stores them. | Replace with: "Original images, extracted and corrected text and structured records are stored only encrypted at rest (AES-256-GCM, envelope keys), isolated per user, accessible only through authorised backend endpoints, retained until deletion, kept in Recently Deleted for 30 days and then permanently purged; delete-all is immediate; deletion relies on cryptographic erasure (key destruction), not physical overwriting: purged data is inaccessible to every application and administrative path at once, removed from backups within 7 days, and its residue becomes undecryptable within 7 days through destruction of the epoch key version in the external KMS; restores apply the deletion ledger (CATEGORIZATION_PLAN §8). The exact original image (with embedded metadata) is kept encrypted and never shown; only metadata-stripped derivatives are displayed. Temporary job files are still deleted after each job." (Phase 7) |
| **ARCHITECTURE §5.2** "pseudonymous, non-content", the "Never stored" list, and `tests/test_storage.py` forbidding content columns. | Content tables are added. | §5.2 is split into non-content tables (rules unchanged, test kept) and encrypted content tables (new rules, new encryption and isolation tests). The never-stored list keeps: raw Telegram IDs, usernames and names from Telegram profiles, captions and message text, filenames, `file_id`s, **plaintext** content, and EXIF or metadata **outside** the encrypted original blob (never extracted into columns, logs or responses). (Phase 7) |
| **FR-BOT-03 / FR-ADM-04**: delete my data removes settings, counters and events. | Scope must include all content. | Extend to images, blobs, texts, records, field versions, audit events, exports, queued jobs, usage, keys and the user row; still immediate (§8.1). (P7; extended as each phase adds data) |
| **FR-BOT-13**: one active job per user at a time; **FR-BOT-08** queue position. | Concurrency becomes configurable. | Per-user concurrency limit with default 1, fair global queue, per-image status (§19). (P8) |
| **NFR-SEC-03**: logs contain no content. | None; kept unchanged. | Extended to the API process; request logs record route class and status only. (P11) |
| **NFR-SEC-07**: no inbound ports. | The Mini App needs HTTPS ingress. | "No inbound ports for the bot. The Mini App API is reachable only through an HTTPS reverse proxy on one authorised port." (P15; no change now) |
| **PROJECT_VISION** "Private" principle. | Storage and the external processor. | Reworded to encrypted, per-user, user-deletable storage plus the external processor; the third-party part is already superseded by the migration. (Phase 7) |
| **Bot `/help` privacy text** («تصویر فقط موقتاً … حذف می‌شود», «محتوای تصویر … ذخیره نمی‌شود») | It becomes false the moment storage starts. | Rewritten in the **same** Phase 7 change that enables storage, never earlier and never later. |
| **DEEPSEEK_MIGRATION §5** "Nothing from the image or the answer is stored". | Same. | Updated in Phase 7. |
| Retention table: `user_daily_usage` 90 days; backups 7 days ("pruned rows disappear from backups once older backups rotate out"). | Monthly charts need longer per-user aggregates; backups must not resurrect deleted content. | `user_daily_usage` 400 days, removed by delete-all (Q8); backup sets deleted and verified within 7 days, ledger-applying restore, ledger 14 days (Q5, §8). (Phase 7) |
| **Pass-1 text handling**: the current parser trims the answer (`text.strip()`), and the renderer removes bidi controls. | Not byte-exact (Q3, clarification 1). | Storage keeps the API `content` exactly; trimming, escaping, bidi handling and splitting become presentation-only functions on a copy, with tests (Phase 7). |
| **Earlier "no fixed JSON output format"** decision | Pass 2 needs structure. | It applies to pass 1 and the user-visible text. Pass-2 JSON is internal (Q1, approved). |
| **Phase 6 status and settings «جزئیات گزارش» and «فهرست موارد نامطمئن»** (no effect since the free-text change) | Stale. | Phase 6 recorded as superseded (Q12, done in this revision); the settings are reused or removed in P9. |
| **Admin commands** show global statistics today. | Must never extend to content. | Unchanged; a route and command allow-list test is added in P7 and P11 (Q11). |

## 17. Risks

Risks R-31 to R-53 for this plan are defined only in [`../RISK_REGISTER.md`](../RISK_REGISTER.md)
(section "Planned risks for the inserted phases").

## 18. Owner decisions Q1–Q12 (all approved, 2026-12-09)

| # | Decision | Where applied |
|---|---|---|
| Q1 | Pass 2 may use structured JSON internally; pass 1 stays natural Persian text. | §3.2 |
| Q2 | The exact original upload bytes, including embedded metadata, are kept in encrypted private storage. Location and device metadata are never exposed in the Mini App or any user-facing output. Display images and thumbnails may be metadata-stripped and never replace the original. | §3.1, §7.1, `DELIVERY_PLAN.md` P7 |
| Q3 | Section 1 is sent immediately; Section 2 separately when ready. Raw extraction is byte-exact and immutable; escaping, direction-control handling and other display-safety steps happen only in the presentation layer. If pass 2 fails, the first result stays and the user is told the review could not be completed. | §3.1, §3.3, §3.4, `DELIVERY_PLAN.md` P7 |
| Q4 | Per request: input, output and total tokens plus the estimated USD cost, labelled as an estimate. | §9.4 |
| Q5 | Backups may keep deleted data for at most 7 days, provided it is immediately inaccessible through the application and normal administrative access. Backup expiry, key deletion and the key lifecycle are defined and tested; keys in backups cannot silently defeat deletion. | §8 (corrected in revision 4, §25), `DELIVERY_PLAN.md` P7 |
| Q6 | Default quota 2 GB per user, configurable; uploads rejected when full; older images never deleted automatically. | §7.5, `DELIVERY_PLAN.md` P7 |
| Q7 | A pinned, reviewed copy of the Telegram Mini App script, with version, source, licence, security review and update procedure documented. | §14.2 |
| Q8 | Per-user daily counts may remain up to 400 days after an image is deleted, removed by delete-all, and disclosed explicitly. Global non-identifying statistics: 365 days. | §8.8, §12.3 (help) |
| Q9 | USD prices from the provider's official pricing source, with peak and off-peak rates, versioned by effective date. | §9.2 |
| Q10 | Login link (`initData`) at most 1 hour old; 15-minute idle timeout; 12-hour absolute session lifetime. Server-side `initData` validation is always required. | §11 |
| Q11 | Admins see only global, non-identifying aggregate statistics, never user content. | §7.4, §11 |
| Q12 | Phase 6 is recorded as superseded by the DeepSeek migration; final acceptance depends on the owner's documented real Telegram test. | `DELIVERY_PLAN.md` closure step, `ROADMAP.md`, `PHASE_6.md`, `DEEPSEEK_MIGRATION.md` §8 |

D8–D16 were approved on 2026-12-09 (§24). Still required: the owner's approval to start
Phase 7, after the closure step.

## 19. Processing queue, concurrency and reliability (approved capability B and E; phase P8)

Authoritative definition of the queue, concurrency, retry, idempotency, duplicate and
crash-recovery policies.

### 19.1 Stages and states

Every image is an independent **job** with its own status, visible in Telegram (one status
message per image, edited in place) and in the Mini App queue screen.

| Stage | Meaning |
|---|---|
| `received` | The Telegram update was accepted and deduplicated (§19.5). |
| `validating` | Download, size and MIME checks, decoding in the isolated worker, decompression-bomb limits, quota check. |
| `queued` | Waiting for a processing slot (position shown). |
| `pass1` | First-pass extraction request in flight. |
| `pass2` | Second-pass correction and structuring in flight (from P9). |
| `persisting` | Writing results in one transaction. |
| `completed` | Done; results visible. |
| `failed` | With a technical reason (§5.5); never shown as an image-quality problem. |
| `cancelled` | Cancelled by the user (§19.4). |
| `interrupted` | A process crash happened after a request was sent (§19.7). |

Jobs and their states are rows in the database (`processing_jobs`), so a restart never loses
track of them. The original image is stored encrypted at intake (§7), so queued jobs hold
only IDs in memory, never image bytes or Telegram `file_id`s.

### 19.2 Concurrency and fairness

- **Separate limits**, all configurable by environment variable without code changes
  (initial defaults approved 2026-12-09):
  - worker (decode) concurrency: `WORKER_COUNT` (exists today, default 1);
  - global provider-request concurrency: default 2;
  - per-user concurrent jobs: default 1 (consistent with today's FR-BOT-13);
  - global queue capacity: default 50 jobs; per-user queue capacity: default 10 jobs.
- **Fair scheduling:** round-robin across users with queued jobs (each user's next job in
  turn), FIFO within a user. One user's backlog cannot take every slot.
- **Back-pressure:** when a capacity is reached, new uploads are refused with a Persian
  message (never silently dropped); nothing is downloaded or sent to the processor.
- **Memory protection:** bounded queues; image bytes only in the worker and in tmpfs job
  directories sized by `TMPFS_SIZE`; worker RSS limit and recycling (exist today); a
  start-up check that `TMPFS_SIZE` covers the worst case of concurrent jobs × maximum file size.

### 19.3 Retries, timeouts and rate limits

| Failure | Retried? |
|---|---|
| Connection error before the request was sent | Yes, up to **3 retries** (approved default; configurable), exponential backoff with jitter. |
| HTTP 429 | Yes, honouring `Retry-After`; up to 3 retries; a global cool-down pauses all provider requests when 429s repeat (circuit breaker). |
| HTTP 5xx, `insufficient_system_resource`, `aborted` | Yes, up to 3 retries with backoff; circuit breaker after repeated failures. |
| Read timeout after the request was sent | **Not eligible for automatic retry**: the provider may have processed and billed it. The job ends `failed` (`api_timeout`), usage `unknown`; the user may retry explicitly, and is told that this may cost again. |
| 400, 401, 402, 403, content filter, refusal, validation failures, quota or limit refusals, authorization failures | **Never retried.** |

Every attempt is a separate `token_usage` row (attempt number, outcome, usage or unknown), so
retries are never hidden. Total time per pass is bounded by a configurable deadline.

### 19.4 Cancellation

- **Queued** (not yet sent): cancelled immediately; no provider request; no cost.
- **Pass 1 or pass 2 in flight (approved):** a sent request cannot be recalled, and the
  system **never assumes the provider stopped processing or billing**. The cancellation is
  recorded; the service keeps waiting for the response up to the normal deadline; the
  eventual result and its usage and estimated cost are recorded and displayed, marked
  «لغوشده — نتیجهٔ درخواستِ در جریان» so the user sees what was paid for and can delete it.
  If no response arrives, usage and cost are shown as unknown («نامشخص»), never as zero.
  **No subsequent stage is started** (no pass 2, no retry).
- **Persisting / completed:** cannot be cancelled; the user deletes instead.

### 19.5 Idempotency and duplicates

- **Repeated Telegram updates:** a unique constraint on the job's source key — a keyed hash
  of (chat ID, message ID), not the raw IDs — makes a redelivered update a no-op. The last
  processed `update_id` is persisted so polling resumes without replays.
- **Upload retries** of the same Telegram message map to the same source key.
- **Concurrent duplicates:** the unique constraint is checked in the same transaction that
  creates the job, so two simultaneous deliveries create one job.
- **Duplicate-image policy (approved):** an image is identified per user by a keyed content
  hash of the original bytes (`content_hmac`, already planned in `images`).
  - Same message delivered again → the same job (never charged twice).
  - A different message with identical bytes, while the user has an **active** (not deleted)
    result for it → the existing result is **reused and shown with no provider request and
    no charge**, with the note «این تصویر قبلاً تحلیل شده است». A «تحلیل دوباره» button
    starts a re-analysis only on that explicit action (charged, stated on the button).
  - Identical bytes while the first job is still running → the second upload waits for and
    reuses that job's result.
  - An image whose earlier result is in Recently Deleted or purged is processed as a new
    submission (reuse never revives deleted data).
  - The hash is per-user keyed, so identical images of different users are not linkable.
- Provider-side idempotency keys are not known to exist for this API (to be verified in P8);
  duplicate charges after a read timeout are therefore prevented by the no-retry rule above.

### 19.6 Accounting

Usage and estimated cost are recorded per request (pass, attempt) and summed per image, per
user per day, and globally (§9). Missing usage is `unknown`, never zero.

### 19.7 Crash recovery and integrity of completed results

- Results of a pass are written in one transaction at `persisting`; completed jobs are
  never modified by the queue afterwards (immutability triggers, §10).
- At start-up: jobs in `received`, `validating` or `queued` are re-queued; jobs whose
  request had been sent (`pass1`, `pass2`) without a stored result are marked
  `interrupted`, never re-sent automatically (avoids double charges); the user is told and may
  retry explicitly.
- Orphaned temp directories are swept (exists today). A queue failure can at worst fail
  pending jobs; it cannot alter completed records.

## 20. Cost and usage controls (approved capability D; phase P8, extended in P9)

Authoritative definition of limits and ceilings. All values are configurable by environment
variable; the initial defaults were approved on 2026-12-09 (concurrency and queue defaults are
in §19.2, retries in §19.3).

| Control | Scope | Initial default | On reaching it |
|---|---|---|---|
| Images per day | per user | 50 | refuse new uploads with a Persian message |
| Images per month | per user | 1,000 | refuse |
| Estimated cost ceiling | per user, optional | off | refuse |
| Requests per minute (existing `RATE_LIMIT_PER_MINUTE`) | per user | 5 | refuse with a wait hint |
| Provider requests per minute | global | 30 | **queue** (jobs wait; nothing is dropped) |
| Estimated cost per day / per month | global | set by the owner | refuse new uploads for everyone with a Persian message; admins notified (aggregate only) |

- **Warnings:** at 80 % of any per-user limit or ceiling, the reply includes a Persian
  warning; the Mini App shows the remaining allowance.
- **Checked before any request:** limits are checked at intake and again before each pass.
  For ceilings, a worst-case cost (input estimate + `max_tokens` output at the higher of peak
  and off-peak price) is reserved before the request and settled with the actual usage.
  When usage is unknown, the reservation stays counted for limit purposes (conservative) but
  is **displayed as unknown**, never as zero or as the reservation.
- **No hidden requests:** the only provider requests are pass 1, pass 2 and their recorded
  retry attempts; a test asserts every provider call creates a `token_usage` row.
- Pass 1 and pass 2 are accounted separately everywhere (§9).

## 21. Manual editing and review (approved capability C; phase P10)

Authoritative definition; it supersedes the shorter list of user actions in §6 and keeps
all of §6's rules (immutable AI results, confidence `unavailable` unless validated).

- **Field-level editing.** A user can edit the value of any structured field (amount, date,
  card, account, IBAN, tracking code, name, product line, …), and the classification
  dimensions (receipt category, transaction type, card and account role, kind, visibility).
- **Versions.** `field_versions` holds every value of a field:
  - version 1 is the AI value from pass 2 (or `validation`), **kept permanently**;
  - each user edit appends a new version with `source = user`, the actor (the owning account;
    `system` for automated steps), the time, the field and the previous version it replaces;
  - nothing is updated in place (triggers reject `UPDATE`/`DELETE` except purge).
- **Undo and restore:** the user can restore any earlier version, including the original
  AI value; restoring appends a new version pointing to the restored one.
- **Review marks** per field or record: `reviewed`, `incorrect`, `uncertain`, `unreadable`
  (each appended as an audit event; the latest is current).
- **Audit trail:** every edit, mark, restore, deletion and restoration is an append-only
  audit event (§10). Content-bearing old and new values are encrypted with the image key.
- **Validation of user values:** the same deterministic checks (Luhn, IBAN mod-97, digit
  counts) run on user-entered values and show findings; they never block or change a value.
- **AI versus human is always visible:** every value carries its source; the Mini App and
  exports show «مقدار هوش مصنوعی» and «اصلاح کاربر» separately.
- **Isolation:** every edit is loaded and written by `(id, user_key)`; foreign IDs → 404.
- **Not authorization:** a reviewed or corrected record is still an unverified extraction
  (§13). No edit or review action creates, posts, confirms or settles any financial
  transaction; there is no such route (allow-list test).
- Raw pass-1 text and pass-2 corrected text are **not** editable; edits apply to structured
  fields only.

## 22. Data export (approved capability A; phase P12)

Authoritative definition of the export feature.

### 22.1 Content and formats

- **Selection:** a single record or image, or a filtered group (date range, categories,
  types, roles, status, review state, text search), always within the requesting user's own
  active data (never Recently Deleted unless a future decision adds it).
- **Selectable parts:** raw pass-1 extraction (immutable, exact); pass-2 corrected text and
  corrections; structured records and categories; field versions with AI and user values
  side by side; review marks and audit history; timestamps and processing metadata (job
  states, technical reasons, prompt versions — never provider credentials); token usage and
  estimated cost per request; **images only when explicitly selected**:
  - the default image export is the **cleaned** (metadata-stripped) full-resolution copy;
  - the **exact original bytes** are exported only after the user explicitly selects
    «تصویر اصلی (با فراداده)», reads a clear warning that the file may contain location,
    device and capture-time metadata, and confirms (approved 2026-12-09; this is the only
    user-initiated exception to Q2's rule against exposing that metadata).
- **Package:** one ZIP file:
  - `records.json` — UTF-8 JSON preserving structure and relationships (image → job →
    records → fields → versions; IDs are export-local), each value with `source`
    (`ai_pass1`, `ai_pass2`, `validation`, `user`);
  - CSV files per entity (`images.csv`, `receipts.csv`, `transactions.csv`, `cards.csv`,
    `accounts.csv`, `fields.csv`, `usage.csv`), **UTF-8 with BOM** and CRLF line ends for
    spreadsheet compatibility with Persian text;
  - `images/` when selected;
  - `manifest.json` (export time, filters, counts, schema version, per-file SHA-256) and
    `README_FA.txt` (Persian explanation and the disclaimer).
- **Raw extraction is never changed by export.** JSON carries the stored string exactly.
  CSV is a representation: cells that a spreadsheet would execute as formulas (starting with
  `=`, `+`, `@`, tab or carriage return, or `-` not followed by a digit) are prefixed with
  `'` in the CSV only; the manifest says so and `records.json` remains exact.
- AI and user values are separate columns (`ai_value`, `user_value`, `effective_value`,
  `source`), never merged.

### 22.2 Security

- **Authorization and isolation:** export requests are built server-side from the session's
  account only; filters are validated against allowed values; every ID in a request is
  checked by `(id, user_key)`; foreign or unknown IDs → 404; there is no parameter that can
  name another user. IDOR and filter-manipulation tests are part of P12.
- **Generation:** a bounded background job (one export per user at a time, size and item
  caps), streaming into a tmpfs working directory, then encrypted with a per-export key to
  `DATA_DIR/exports/` (mode `0600`, random name).
- **Download access (approved):** delivered through the Mini App with a random,
  **single-use** download link valid for **10 minutes**, bound to the account; served through
  the API with `Cache-Control: no-store` and `Content-Disposition: attachment`; never a
  permanent or public URL; the token is never logged. The export is never sent as a chat
  message.
- **Expiry and cleanup:** the file and its key are deleted when the link is used, at link
  expiry, when the user cancels, when any included item is deleted, or at delete-all; a
  sweeper deletes anything older than 1 hour regardless. Export history (time, filters,
  counts, status — no content) is shown in the Mini App and removed by delete-all.
- **Sensitive data:** the export dialog states that the file contains financial data. Full
  card, account and IBAN numbers are included only if the user ticks «شامل شماره‌های کامل»;
  otherwise structured identifier columns show the masked form, and raw text is excluded
  unless selected (so masking never alters a raw value — it chooses which representation is
  exported, and the manifest says which).
- **Outside our control after download:** the dialog, `README_FA.txt` and help say plainly
  that a downloaded file is outside the application's deletion and retention controls
  (Recently Deleted, delete-all and backup expiry do not reach it).
- Export never writes to stored data except the export's own status rows.

## 23. Image-processor abstraction (engineering requirement; phase P9)

- The bot and services depend on an internal `ImageProcessor` interface with two operations
  (`extract(image) → raw text + usage` and `review(image, raw_text) → structured result +
  usage`) and a normalised usage record (input, output, cache, reasoning tokens; `unknown`
  allowed).
- The current provider is one adapter (`vision/deepseek.py`); prompts, pricing rows and
  response parsing are per adapter. Replacing the provider means adding an adapter, a pricing
  version and adapter tests — not rewriting the queue, storage, review, export or UI.
- User-facing text always says «پردازشگر تصویر» whatever the adapter.

## 24. Owner decisions D8–D16 (approved 2026-12-09)

| ID | Decision | Where applied |
|---|---|---|
| D8 | Phase order C, P7–P15. | `DELIVERY_PLAN.md` |
| D9 | Master-key rotation every **30 days**; no deletion guarantee waits for it (daily epoch keys, §7.3). | §7.3, §8.0, §8.4 |
| D10 | Master key held in an **independent external KMS**, non-exportable, with per-epoch version destruction; a plain VPS secret file is not the production design (only the least-privilege KMS credential is a host secret). | §7.2, §7.3 |
| D11 | **Local and encrypted off-site** backups, maximum **7-day** retention, verified daily. | §8.5 |
| D12 | Export through the Mini App with a **single-use download link valid for 10 minutes**. | §22.2 |
| D13 | Initial limits, all configurable: 50 images per user per day; 1,000 per user per month; 1 concurrent job per user; 2 concurrent provider requests globally; 50 jobs in the global queue; 10 queued jobs per user; up to 3 retries for eligible transient failures. | §19.2, §19.3, §20 |
| D14 | Identical uploads reuse the existing result with no provider charge; re-analysis only on explicit user action. | §19.5 |
| D15 | Cancelling an in-flight request never assumes the provider stopped; its eventual result and cost are recorded and shown; no later stage starts. | §19.4 |
| D16 | Cleaned images are the default export; exact originals only after explicit selection, a metadata and privacy warning, and confirmation. | §22.1 |

D1, D3, D4 and D7 are applied as the design baseline on the owner's instruction (2026-12-09)
to use the recommendations already established; each phase's approval confirms its part.

## 25. Contradictions found in earlier revisions and how they are resolved

| # | Revision 3 said | Problem | Resolution (no approved policy weakened) |
|---|---|---|---|
| C1 | Purge step "commit with `secure_delete` and a WAL `TRUNCATE` checkpoint"; test "no plaintext remains in the database, WAL or files after a purge". | Reads as physical erasure, which SSDs, snapshots and journals make impossible to guarantee. | Kept as hygiene only; the guarantee is cryptographic erasure with tiers G1–G3 (§8.0). Tests check that plaintext is never written (§8.7). |
| C2 | "From this moment the content is cryptographically inaccessible" at key-row deletion. | Deleting a row does not destroy the bytes of the wrapped key; with the master key, leftover bytes could still be unwrapped. | G1 (inaccessible to every application and admin path) holds at once; full cryptographic unrecoverability of residue (G3) follows within 7 days through epoch-version destruction and daily per-user re-keying (revision 5, §7.3, §8.4). |
| C3 | Per-backup keys kept in a separate server directory and destroyed at 7 days, so "a stray copy is then undecryptable". | After the loss of the server, backups could not be restored (the keys were only on the server), and leftover bytes of that directory have the same physical-erasure problem. | Backup-set keys are wrapped by the epoch key in the set header (disaster recovery works through the KMS from a new server); sets are deleted from both locations and verified at ≤ 7 days (G2, unchanged); stray copies become unreadable when the epoch version is destroyed, ≤ 7 days (G3). |
| C4 | Ledger integrity was not specified; only "no ledger → refuse". | A tampered or truncated ledger could let a restore resurrect deleted data. | MAC-chained entries, head recorded in the database, merge of valid copies, fail closed (§8.2). |
| C5 | Q2: never expose embedded location or device metadata in user-facing output. The new export capability includes "original uploaded images". | Exporting exact original bytes would hand that metadata to the user. | Resolved by D16: cleaned copy by default; exact originals only after explicit selection, a metadata and privacy warning, and confirmation. Q2 storage of exact originals is unchanged. |
| C6 | §6 limited user corrections to labels; field values were not editable. | Capability C requires field-level value editing. | Extended in §21 with a permanent AI version 1 and append-only versions; raw and corrected text stay immutable. |
| C7 | Phase numbering P7–P13. | The new capabilities would overload phases. | Revised to P7–P15 (`DELIVERY_PLAN.md`); approved decisions keep their meaning, only phase numbers move. |
| C9 | Revision 5: "a KMS outage longer than the backup window delays G3"; KMS destruction "pending period of at most 24 hours" while sets expired at 7 days. | Both allowed deletion to exceed the approved 7-day maximum. | Revision 6: destruction times fixed at version creation and enforced by the KMS; pre-provisioned epochs; backup expiry and destruction start at 6 days, completion by 7 days including the 24-hour delay (§8.5); failure cases F1–F6 with the one uncontrollable case (F6) stated explicitly (§8.9). |
| C8 | Revision 4: residue of deleted data became undecryptable only at master-key retirement (up to 37 days), with the master key in a host secret file plus an offline copy. | Permanent deletion depended on master-key rotation; an offline copy and an on-host key file cannot be reliably destroyed. | Revision 5: master key in an external KMS without offline copies; daily epoch keys with per-epoch version destruction and per-user re-keying give G3 ≤ 7 days, independent of the 30-day rotation (§7.3, §8.0). |
| C10 | Revision 6: the next 5 epoch keys are pre-provisioned, "plaintext kept only in process memory", so rolls and backups continue "without contacting the KMS for up to 5 days"; §11 and §14.1 gave the API process "the KEK". | Did not say which process holds plaintext keys, how they survive restarts, or how cached keys end; wrapped copies cannot be used without the KMS, so after any restart during an outage the claim was false; a KEK in the API contradicted the KMS design. | Revision 7: a dedicated key-holder process is the only holder of plaintext epoch keys and of the KMS credential, with daily in-memory hand-over and hard lifetime limits; bot and API caches and processes have the same limits; offline operation is claimed only while the key holder runs, and a restart during an outage is F4; proof and tests in §8.9 and §8.7 (AC-K1–AC-K6). |
| C11 | Revision 7: "the old process drops the previous epoch's key at the roll and does not pass it on"; §8.6 re-keyed restored data "immediately" (step 2) before applying tombstones (step 4); §10 kept the wrapped per-image key both in `images` and in `key_store`. | Dropping the key before the roll is known to have committed would make history unreadable after an interrupted roll; re-keying before tombstones would wrap a purged key under the current epoch and keep it recoverable past T + 7 days; two copies of a wrapped key could diverge at a roll. | Revision 8: explicit wrapping table, four-phase roll with key-holder confirmation of the committed state, hand-over rule by committed state, F10, invariant and repair check, restore re-keys only after tombstones, a single `key_store` with generation and epoch; tests AC-K7–AC-K11 (§7.3, §8.4–§8.7, §8.9, §10). Architectural change for P7: the key holder reads the epoch state read-only; no change to D8–D16 or the 7-day maximum. |
