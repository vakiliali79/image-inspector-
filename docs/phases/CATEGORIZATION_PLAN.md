# Financial Categorization, Contextual Correction, Secure History and Mini App — Architecture Plan

Status: **planning document, revision 3 (2026-12-09).**

- Branch: `ccr-e53f2e54-nn9xuh`.
- Revision 1 was commit `74f3aa8`; revision 2 was `6f1ecdb`. Revision 3 records the owner's
  answers to Q1–Q12 (§18) and the mandatory clarifications on raw-text immutability, the
  deletion, backup and key lifecycle, original image bytes and correction safety.
- **No implementation has started.**
- Approving a decision approves the architecture only. It does not authorise implementation, a production change or a deployment.
- Each phase in §15 needs the owner's explicit approval before it starts.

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
15. Phase plan and acceptance criteria (D8)
16. Conflicts with existing requirements and the exact changes needed
17. Risks
18. Open questions for the owner

---

## 1. Inspection findings (current state, verified in the repository)

| Area | Current state | Relevance |
|---|---|---|
| Vision processing | One request per image to the configured image-capable processor. Model `deepseek-flash`, thinking disabled since `1a921ef`. | Stays as **pass 1**. The answer is free Persian text, without schema or JSON mode. |
| User-visible name | Every user-facing text says «پردازشگر تصویر» (`28ed515`). A regression test scans every reply. | Applies to all new bot texts and to the whole Mini App. |
| Storage | SQLite with a pseudonymous `user_key` (HMAC-SHA256 of the Telegram ID). Stored: settings, counters, events, global statistics. **No content.** Enforced by NFR-SEC-01 and `tests/test_storage.py`. | Reversed by D2 (approved). The exact changes are in §16. |
| Images | Kept only in a temporary job directory and in memory, and deleted after each request. Decoded only inside an isolated, killable worker process. | Originals will be stored encrypted (D2). Decoding of untrusted images, including thumbnail creation, stays in the worker. |
| Token usage | Logged per request in the `vision_request` event (input and output units only). Not stored, not priced. | Must be persisted per pass, with cost estimates (§9). |
| Deletion | "Delete my data" deletes immediately. Deletion uses `secure_delete` plus a WAL `TRUNCATE` checkpoint. | Kept for delete-all. Extended to files and keys (§8). |
| Mini App, web server, frontend, Recently Deleted | **None exist** on any branch, `main` included. | Defined from scratch here (D3). |
| Network | Long polling; no inbound port. The container is read-only and `compose.yaml` publishes no ports (tested). | A Mini App needs public HTTPS. This is deferred to the deployment phase (D5). |
| Roadmap | Phase 6 was "implemented, awaiting the owner's review", but its OCR report code was removed by the DeepSeek migration. | Recorded as **superseded by the DeepSeek migration** (Q12). Final acceptance of the migration depends on the owner's documented real Telegram test (§15.0). |
| Pass-1 text handling | The current parser returns the answer with leading and trailing whitespace removed (`VisionResult(text.strip(), …)` in `image_inspector/vision/client.py`), and the renderer removes bidi control characters. Neither is stored today. | **Not byte-exact.** Phase 7 must persist the `content` string exactly as decoded from the API response and move every trimming, escaping and bidi handling into the presentation layer (§3.3, §15.8 criterion 7). No code is changed in this planning task. |

## 2. Decision table

| ID | Decision | Status |
|---|---|---|
| D1 | One additional request per image (pass 2) for correction, structuring, classification and quality assessment. The report has two separate sections: the original extraction, then «نتیجه بازبینی و اصلاح هوشمند» at the end. | **Direction set by the owner; Q1, Q3 and Q4 approved.** Remaining detailed design §3–§4: *proposed, pending approval.* |
| D2 | Encrypted, private, per-user storage of original images, raw text, corrected text and structured records. Access only through authorised backend endpoints. | **APPROVED (architecture only)**, with Q2, Q5 and Q6 approved. Implementation design §7–§8: proposed, pending phase approval. |
| D3 | The Mini App is defined from scratch: iOS-style glassmorphism, Persian RTL, mobile first. | **Specification §12: proposed, pending approval.** |
| D4 | Authentication with Telegram WebApp `initData`, validated on the backend, mapped to the existing `user_key`, with per-user authorization on every endpoint. | **Proposed, pending approval** (§11). Session limits (Q10) and admin scope (Q11) approved. |
| D5 | Public HTTPS hosting is required for the Mini App, but **no VPS, port, DNS or TLS change now**. | **Approved as deferred to Phase 13.** Hosting design: proposed (§14.3). |
| D6 | Active history is kept until deleted; Recently Deleted for 30 days, then permanent purge; delete-all stays immediate. | **Approved by the owner**, with Q5 (7-day backup window) and Q8 (aggregates) approved. Exact lifecycle §8. |
| D7 | Lightweight stack: `aiohttp.web` (already present), hand-written SQL migrations, the `cryptography` library, a vanilla ES-module frontend without a build step. | **Proposed, pending approval** (§14). The pinned Telegram script copy (Q7) is approved with documentation conditions. |
| D8 | Phase order: closure, 7 storage, 8 pass 2 and categories, 9 review, 10 API, 11 frontend, 12 integration, 13 deployment. | **Proposed, pending approval.** The numbers become final only after the reconciliation in §15.0. |

## 3. Processing pipeline and the two-section report (D1)

### 3.1 Pipeline per image

1. **Intake (unchanged).**
   - The bot checks access, applies limits and downloads the file into a private job directory.
2. **Preparation (unchanged, plus storage artefacts).** In the isolated worker:
   - decode and validate the image;
   - apply the EXIF rotation and strip metadata;
   - fit the image and write `prepared.jpg`;
   - **new (Phase 7):** write a small thumbnail (`thumb.jpg`, for example 320 px on the longest side).
   - The supervisor reads both files, bounded as today.
3. **Persist (new, Phase 7).** The bot encrypts and stores:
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
6. **Pass 2, contextual correction and structuring (new, Phase 8).**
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
7. **Deterministic validation (new, Phase 8).**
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
  - Token `logprobs` may be evaluated in a Phase 8 spike: availability for image requests, and correlation with real errors on owner-supplied images. They are adopted only with evidence, as `confidence_kind = logprob_validated`.
- **Uncertainty** is marked per field: field status (`readable`, `partial`, `masked`, `unreadable`, `absent`), the uncertain list from pass 2, and validation findings.
- **Original results are preserved.** Pass-1 text, pass-2 output and AI classifications are immutable. User actions are **append-only audit events** that create new current classifications; nothing is overwritten.
- **User actions** (Phase 9):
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
- **Key hierarchy** (lifecycle in §8.4):

  | Key | Created | Stored | Wrapped by | Destroyed |
  |---|---|---|---|---|
  | Master key (KEK), `DATA_ENCRYPTION_KEY`, with a `key_id` | provisioned by the owner | secret (env or Docker secret); offline copy kept by the owner | — | after rotation, once no live key or unexpired backup depends on it |
  | Per-user key | at the user's first stored image | `key_store` table | KEK | delete-all (immediately) |
  | Per-image key | at intake | `key_store` table | per-user key | permanent purge of the image (immediately) |
  | Per-backup key | at each backup run | backup-key directory, separate from backup files | KEK | when that backup expires (at most 7 days) |

  The per-image key encrypts that image's blobs, texts, field values and content-bearing audit values.
- **Associated data (AAD)** binds each ciphertext to the internal user ID, `image_id`, table, column and row ID. A ciphertext copied to another row or another user fails to decrypt.
- **Nonces** are 96-bit random; a fresh one is used for every encryption.
- **Files:**
  - live under `DATA_DIR/blobs/` in two-level fan-out directories named by random IDs (never user input or `user_key`);
  - mode `0600`, directories `0700`;
  - written atomically (temp file, fsync, rename) and read with `O_NOFOLLOW`;
  - a sweeper removes orphans after a grace period.
- **Search and filters.** Filters use plaintext classification and timestamp columns. Text search decrypts the user's own records in memory on the server; per-user volume is small. A keyed blind index for exact lookups (for example the last 4 digits) is added only if measurements require it.
- **Failure policy:**
  - with storage enabled, the app refuses to start without a valid key;
  - a decryption failure is logged as an event without content, and the item is shown as damaged;
  - nothing ever falls back to plaintext.

### 7.3 Key management

- **Secrets.** `DATA_ENCRYPTION_KEY` is separate from `BOT_TOKEN`, `PSEUDONYM_KEY` and `DEEPSEEK_API_KEY`; equality is rejected at startup. It is never logged; it is registered with the log scrubber.
- **Rotation.**
  - A new KEK gets a new `key_id`.
  - An offline command re-wraps all per-user keys and live per-backup keys; data does not need re-encryption.
  - The old KEK is destroyed after the re-wrap and after every backup that depends on it has expired (at most 7 days).
- **Loss.** Losing the KEK makes all stored images and records **permanently unreadable**. The owner must keep an offline copy of the key **separate from data backups**.
- **`PSEUDONYM_KEY`.** Rotating it would unlink users from their stored history, so rotation becomes an emergency-only operation with a documented re-keying procedure.
- **Honest limit.** Someone with root on the VPS **and** the KEK can read live (not deleted) data. The design protects deleted data, copies of the disk or backups without the KEK, and every application and admin path; it is not a defence against a fully compromised host.

### 7.4 Access

- No public URLs.
- Image files are never served by path. Every image or thumbnail request goes through an authorised API endpoint that:
  - checks ownership;
  - decrypts in memory;
  - streams the **prepared or thumbnail derivative only**, with `Cache-Control: no-store` and a correct content type.
- The frontend loads images with `fetch` and an Authorization header into `blob:` URLs, released after use.
- **Administrators (Q11, approved)** see only global, non-identifying aggregate statistics. No bot command, API route or admin tool reads any user's content, per-user records, Recently Deleted items or backups. A route allow-list test enforces this.

### 7.5 Storage quota (Q6, approved)

- Default **2 GB per user**, configurable (`USER_STORAGE_QUOTA_BYTES`, documented in Phase 7; no env file is changed now).
- Counted: the encrypted sizes of the original, prepared and thumbnail blobs of every image that is not yet purged, **including items in Recently Deleted**. Text and records are small and counted too.
- When an upload would exceed the quota, it is **rejected before processing** (no request to «پردازشگر تصویر», no cost) with a Persian message explaining the limit and that emptying Recently Deleted or deleting images frees space.
- Older images are **never deleted automatically** to make room.
- The dashboard shows used and available space.

## 8. Retention, Recently Deleted, deletion, backups and the key lifecycle (D6 and Q5 — approved)

### 8.1 States

| State | Rule |
|---|---|
| Active | An image and all associated data stay until the user deletes them. |
| Recently Deleted | Deleting an image (or a selection) sets `deleted_at` and `purge_after = deleted_at + 30 days`. The items disappear from active views, counts and search; only the Recently Deleted view and the restore action can reach them. The user can restore one or several during the 30 days. The view shows the deletion date and the days remaining. Keys are unchanged in this state. |
| Permanent delete (single) or Empty Recently Deleted | Immediate purge (§8.3). |
| Automatic purge | The backend maintenance loop (at startup, then hourly; not a frontend timer) purges everything whose `purge_after` has passed. It is idempotent and resumable. Each step is logged as an event without content. |
| Delete all my data (bot `/settings`, and the Mini App) | **Immediate permanent deletion**, as today, of everything for the user: active items, Recently Deleted items, records, aggregates, settings, events and the user's key (§8.3). |

### 8.2 Deletion ledger (prevents restoration of deleted content)

A **deletion ledger** records every permanent deletion so that no backup can bring purged
content back.

- **Content.** Only: sequence number, scope (`image` or `user`), the random target ID (`image_id`, or the random internal account ID; never `user_key` or a Telegram ID), and the purge time. No content, no category, no amount.
- **Location.** A small append-only file `ledger.db`, kept **outside** the main database, written with fsync to the data volume **and** to a second ledger location (a separate volume or directory, configured in Phase 13). A copy is also added to every backup run as a separate file.
- **Retention.** Each entry is kept for **14 days**, longer than the 7-day backup window, then pruned.
- **Startup rule (fail closed).** On every start, before serving anything, the bot applies the newest available ledger to the database and blob store (idempotently purging every listed item that still exists). If the database contains user content but no ledger copy is readable, the bot and the API **refuse to start**.
- **Restore rule.** The restore tool restores into an offline staging directory, applies the newest ledger found among the live copies and all backup sets, verifies that no listed ID remains, and only then swaps the staging data in. If no ledger copy exists, it **refuses to restore user content**: losing backed-up data is preferred to resurrecting deleted data.

### 8.3 Exact purge sequence

For one image (single permanent delete, empty Recently Deleted, or 30-day expiry):

1. Append a tombstone for the image to the ledger (both copies, fsync). From here on the purge is guaranteed to complete, even across a crash, because startup re-applies the ledger.
2. Delete the image's wrapped key from `key_store`. **From this moment the content is cryptographically inaccessible** to the application and to normal administrative access.
3. Delete the image's rows: texts, corrections, records, fields, classifications, quality, review state, audit events, jobs and per-image usage.
4. Unlink the original, prepared and thumbnail blobs.
5. Commit with `secure_delete` and run a WAL `TRUNCATE` checkpoint, as today.
6. Log a content-free `purge` event.

For **delete-all**: the same steps with a `user` tombstone, deleting the per-user key in step 2 (which makes every image key of that user unusable at once), then all of the user's rows, blobs, aggregates, settings and events, and the `users` row. The request returns only after step 5.

Per-user daily aggregates survive single-image purges (§8.6) and are removed by delete-all.

### 8.4 Key lifecycle

| Key | Event | Effect |
|---|---|---|
| Per-image key | Image soft-deleted | No change; the image is hidden but restorable. |
| Per-image key | Restored within 30 days | No change. |
| Per-image key | Permanently purged | Destroyed in step 2 of §8.3; tombstone written first. |
| Per-user key | Delete-all | Destroyed in step 2; every image key under it becomes unusable. |
| Per-backup key | Backup created | Generated randomly, wrapped by the KEK, stored apart from the backup file. |
| Per-backup key | Backup older than 7 days | Backup file deleted **and** its backup key destroyed. A stray copy of the file is then undecryptable. |
| KEK | Rotated | Old KEK destroyed once nothing live or in an unexpired backup depends on it (at most 7 days after the re-wrap). |

Keys retained inside backups cannot defeat the deletion policy:

- an old backup can only be read with its per-backup key, which is destroyed after 7 days;
- before 7 days, the only path to read a backup is the restore tool, which applies the ledger first (§8.2), and the application applies it again at startup;
- no administrative command or API route can open a backup.

### 8.5 Backups and the exact timeline

- **What is backed up.** The SQLite database (online backup API), the `blobs/` directory and a copy of the ledger. The backup set is encrypted with its per-backup key.
- **Rotation.** Daily; 7 backups kept.

Timeline for a permanent deletion at time **T**:

| Time | Live application | Backups |
|---|---|---|
| T | Content and its key are gone; nothing reachable through the bot, the Mini App or admin tools. | Backups taken before T still contain the ciphertext and the wrapped key. |
| T … T + 7 days | Unchanged. | Readable only through the restore tool, which purges the item again from the ledger before anything is served. |
| ≤ T + 7 days | — | The last backup containing the item expires; the file is deleted and its per-backup key destroyed. **Final backup expiry.** |
| T + 14 days | The ledger entry is pruned. | — |

This residual backup window is disclosed in `/help`, the Mini App help and the privacy docs.

### 8.6 Aggregate statistics (Q8, approved)

- `global_daily_stats` has no user identifier. It keeps counts of images, errors and categories, and token and cost totals per day. It is **not** reduced by user deletions, which keeps cost accounting complete. Retention: **365 days**.
- Per-user daily aggregates (`user_daily_usage`, extended with token and cost totals) are personal data:
  - they contain counts and totals only, never content;
  - they **survive single-image purges for up to 400 days**, so the dashboard's charts stay correct;
  - they are deleted on **delete-all**;
  - this is **disclosed explicitly** in `/help`, the Mini App help, the delete confirmation dialogs and the privacy docs.
- Nothing in any aggregate can identify an image, a receipt or an amount.

## 9. Token usage and cost

### 9.1 Per request (`token_usage`, one row per pass per job)

The row records:

- `pass` (`extraction` or `correction`), `model`, `prompt_version`, `outcome` (`ok` or a technical code), `duration_ms`;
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
| `key_store` | `scope` (`user` or `image`), `owner_id`, `wrapped_key`, `wrapping_key_id`, `created_at`. Deleted rows are the crypto-shredding mechanism (§8.3–§8.4). |
| `backup_keys` (separate directory, not in the database) | One wrapped key per backup run; destroyed when the backup expires (§8.4). |
| `images` | `id`, `user_key`, `received_at`, `source` (photo or document), format, width, height, byte sizes, `content_hmac` (keyed, for duplicate hints), `wrapped_image_key`, blob IDs (original, prepared, thumb), `deleted_at`, `purge_after`. |
| `processing_jobs` | `id`, `image_id`, `started_at`, `finished_at`, `status` (§5.5), `technical_reason`, pass-1 and pass-2 states. One image may have several jobs (re-analysis). |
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
- **Least privilege.** The API process receives only the **derived** WebApp secret, never the bot token, so it cannot act as the bot. It also gets `PSEUDONYM_KEY` and the KEK. It does not get the processor API key.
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

### 12.2 Navigation

A bottom tab bar (iOS style), right to left:

- **داشبورد** (dashboard);
- **تاریخچه** (history);
- **سوابق مالی** (financial records): segmented control for receipts, transactions, cards, and accounts and IBANs;
- **بازبینی** (review queue, with a badge count);
- **بیشتر** (more): Recently Deleted, information and help, delete all my data.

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

There is no endpoint that creates, posts, settles, confirms or approves any financial operation. A test enumerates all routes against this allow-list.

## 13. Financial safety (all existing rules remain mandatory)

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

### 14.1 Backend: `aiohttp.web` in a separate process (proposed)

- `aiohttp` is **already a pinned dependency** (Apache-2.0); there is no new web framework. It is a mature async server, the same stack as the bot.
- **Separation:**
  - `image_inspector/webapi/` holds the HTTP API, run as its own process, `python -m image_inspector.webapi`, in a **separate container** from the same image.
  - The bot process holds the bot token, the processor key, the workers and the maintenance and purge jobs.
  - The API process holds only the WebApp secret, `PSEUDONYM_KEY` and the KEK (§11). A compromised API process cannot send Telegram messages or call the processor.
- **Shared storage.** Both processes share the data volume. SQLite runs in WAL mode with `busy_timeout`. The bot owns migrations and purge; the API writes user actions in short transactions.
  - The WAL `TRUNCATE` checkpoint can be momentarily blocked by the API's readers; the existing retry loop handles this.
  - If measured contention is a problem, PostgreSQL is the documented upgrade path. It is not proposed now (another service to run on the VPS).
- **Migrations.** Hand-written numbered SQL files plus a small runner, with no ORM and no Alembic or SQLAlchemy dependency: the schema is explicit and reviewable, and its tests are what enforces isolation.
- **Cryptography.** The `cryptography` package (Apache-2.0 or BSD-3-Clause, with a binary wheel); one new runtime dependency, justified because home-made cryptography is not acceptable.

### 14.2 Frontend: vanilla ES modules, no build step (proposed)

- Plain HTML, CSS and JavaScript ES modules, typed with JSDoc and served as static files by the API process, with a strict CSP and no runtime CDN, analytics or third-party font.
- **Why:** no Node toolchain in a Python repository, no framework lock-in, a small and auditable footprint.
- If component complexity grows, **Preact (MIT, about 4 KB)** is the fallback, vendored with a pinned hash.
- **Telegram WebApp script (Q7, approved): a pinned, reviewed copy** is vendored and served by the API process; nothing is loaded from `telegram.org` at runtime. Conditions, documented in `docs/THIRD_PARTY.md` (created in Phase 11):
  - **version** and the exact **source URL** it was downloaded from, with the download date;
  - the **SHA-256** of the file, checked by a test;
  - its **licence**, verified from the source at vendoring time. If no licence permitting redistribution can be confirmed, the file is not vendored and the owner decides again (loading it from `telegram.org` would then need a new approval);
  - a **security review** note: network calls the script makes, globals it defines, `postMessage` handling, and confirmation that it has no `eval` or remote code loading;
  - an **update procedure**: check upstream at least monthly and when Telegram announces WebApp changes; diff against the pinned copy; re-review; update the hash and the record in one commit.
- **Tests:** the Python Playwright package (Apache-2.0, dev only) with the preinstalled Chromium drives the real UI against a mocked API. It checks RTL, both themes, safe areas, accessibility and the scan for the provider name.

### 14.3 Deployment prerequisites (Phase 13 only; nothing changes now)

- A domain name and DNS record, a TLS certificate (for example ACME), and a reverse proxy (Caddy, Apache-2.0, or nginx, BSD-2-Clause) terminating HTTPS and forwarding only `/api/v1` and the static app to the API container.
- One inbound HTTPS port opened on the VPS firewall.
- The Mini App URL registered with BotFather (menu button or `web_app` button).
- `DATA_ENCRYPTION_KEY` and the backup key provisioned, and the offline key copy made.
- The backup job and restore test, monitoring, disk capacity for images (estimate in Phase 12), per-user quotas (Q6), the second deletion-ledger location (§8.2) and the separate per-backup key directory (§8.4).
- **Every VPS change needs separate, explicit authorisation from the owner.** Unrelated services (including the separate Pacman VPS) are never touched.

## 15. Phase plan and acceptance criteria (D8)

Governance (unchanged):

- strict order, one phase at a time;
- each phase tested, documented in `docs/phases/PHASE_N.md` with real test output, and committed separately;
- explicit owner approval before the next phase;
- no merge to `main` and no deployment without authorisation.

**No earlier phase is marked complete without evidence.**

### 15.0 Closure of the existing work (before Phase 7)

Recorded decisions (Q12, approved):

- **Phase 6 is superseded by the DeepSeek migration** (recorded in `ROADMAP.md` and `PHASE_6.md`). Its OCR report code no longer exists.
- Phases 3–5 were retired by the same migration.
- **Final acceptance** of the migration (`2f4720c`, `ee67e29`, `1a921ef`, `28ed515`) depends on the owner's **documented real Telegram test**. The checklist is in `DEEPSEEK_MIGRATION.md` §8. Until the owner records that test, the migration is *implemented, not accepted*. This session has not deployed it and has recorded no real image test.

Phase 7 starts only after the owner records the migration test result (or explicitly waives it) and approves Phase 7. With that, the phase numbers below are final.

### 15.1 Phase 7 — Secure storage, encryption and the deletion lifecycle

Scope:

- the schema and migrations for §10 (all tables, even those first filled in later phases);
- the encryption and key management of §7;
- blob storage;
- persistence of every processed image: exact original bytes, prepared image, thumbnail, pass-1 text (byte-exact; the parser's current trimming moves into the presentation layer), processing job, pass-1 token usage, technical failure reason;
- the deletion ledger, the purge sequence and the key lifecycle of §8.2–§8.4;
- the storage quota (§7.5);
- the pricing table, cost estimation and aggregates;
- Recently Deleted and purge, and delete-all extended;
- backups with per-backup keys, expiry and the ledger-applying restore tool (procedure and tests);
- the privacy documentation and the bot's `/help` privacy text updated **in the same phase** in which storage starts, plus a usage line for pass 1.

There is no pass 2, no Mini App and no deployment.

Acceptance criteria are in §15.8.

### 15.2 Phase 8 — Pass 2: contextual correction, structured extraction and categorization

Scope: §3–§6 except the user actions:

- the pass-2 request and prompt;
- the tolerant parser;
- deterministic validation;
- the category model A–E;
- quality and status separated from technical failures;
- the two-section Telegram report with Section 2 at the end and its failure behaviour;
- pass-2 usage and cost;
- the confidence spike (logprobs).

Acceptance:

- Section 1 is rendered from the stored pass-1 text by presentation-only functions, and a test proves pass-1 text is never modified or overwritten by pass 2.
- Changed or new amounts, identifiers, dates, quantities, prices, dimensions, product codes and table associations are each flagged by a dedicated test and never silently accepted.
- Section 2 is last, under the exact heading.
- A pass-2 failure shows Section 1 and the Persian explanation.
- Multiple records per image are supported, with card, account and IBAN as separate types.
- Direction stays `unknown` without evidence.
- A changed or new number is flagged and never silently accepted; masks are preserved.
- Mathematical inconsistency is reported, not rewritten.
- A technical failure is never classified as image quality.
- Confidence is `unavailable` unless validated.
- Usage is recorded per pass, and missing usage is stored as `NULL`.
- The provider-name scan passes.
- The full gate is green.

### 15.3 Phase 9 — Manual review and audit trail

Scope: the domain services for every user action in §6, the append-only audit events, effective-value resolution, restore-AI, mark unreadable, and the review queue logic. The services are UI-agnostic and also used by the API.

Acceptance:

- one test per action;
- audit completeness;
- immutability triggers;
- the AI results are still intact after any sequence of actions;
- isolation tests for every action.

### 15.4 Phase 10 — Mini App backend and authentication

Scope: the API process of §11 and §12.4, session handling, the authorised image streaming, rate limits and security headers, and the route allow-list safety test.

Acceptance:

- `initData` validation: a valid signature passes; tampered, expired or missing data fails.
- IDOR tests: a foreign ID returns 404 on every endpoint, including the image bytes.
- The API never receives the bot token or the processor key.
- Content is never logged.
- The full gate is green.

### 15.5 Phase 11 — Mini App frontend

Scope: §12.1–§12.3.

Acceptance:

- Playwright tests of every screen against a mocked API (RTL, light and dark, safe areas, the fallback without `backdrop-filter`, accessibility checks);
- the provider-name scan;
- no external runtime requests at all (the Telegram script is the pinned copy, Q7), and its SHA-256 test passes;
- the owner's manual check on iOS, Android and Desktop Telegram.

### 15.6 Phase 12 — Integration and testing (former Phase 7)

Scope:

- end-to-end flows;
- a real-image campaign with owner-supplied images: multiple receipts, masked and partial cards, IBANs, poor quality;
- latency and **cost per image over both passes**;
- disk usage per image;
- concurrency;
- a privacy audit (no plaintext in the database, WAL, blobs or logs);
- purge and restore drills.

Results are reported honestly, with no accuracy claim without measurement.

### 15.7 Phase 13 — Production deployment (former Phase 8; explicit authorisation)

Scope: §14.3:

- pre-flight checks of the VPS (read-only);
- domain, TLS and reverse proxy;
- containers;
- secrets;
- backups;
- monitoring;
- BotFather registration;
- a smoke test;
- `DEPLOYMENT.md`, `OPERATIONS.md` (including key rotation and restore) and `USER_GUIDE_FA.md`.

Nothing in this phase starts without separate authorisation.

### 15.8 Proposed Phase 7 acceptance criteria

1. **Docs first.** Before storage is switched on, the following are updated as in §16:
   - NFR-SEC-01, FR-ADM-04 and FR-BOT-03;
   - ARCHITECTURE §5.2, PROJECT_VISION, README and DEEPSEEK_MIGRATION §5;
   - the bot `/help` privacy text, which must describe encrypted storage, storage of the exact original with its metadata (never shown), the 30-day Recently Deleted, delete-all, the backup window of at most 7 days, per-user counts kept up to 400 days (removed by delete-all), and the 2 GB quota.
2. **Migrations.** Numbered, forward-only and transactional. A test migrates a database created by the current code with its existing data, which is preserved. `schema_version` is correct. Re-running is a no-op.
3. **Schema integrity.** Foreign keys are enforced (a test fails with them off). Composite `(id, user_key)` foreign keys exist. A cross-user reference insert fails. Immutability triggers on `extraction_texts` and `audit_events` reject `UPDATE`.
4. **Encryption.**
   - AES-256-GCM with per-user and per-image keys and AAD binding.
   - A test scans the database, WAL and blob files after storing a known marker image and text: **no plaintext** marker bytes, Persian text, card numbers or IBANs.
   - A ciphertext swapped between rows or users fails to decrypt.
   - A tampered ciphertext fails.
   - Wrong-key decryption fails.
5. **Key handling.**
   - Startup fails without a valid `DATA_ENCRYPTION_KEY` when storage is enabled.
   - The key must differ from the other secrets.
   - The key is never logged (scrubber test).
   - KEK rotation (re-wrap) is tested.
   - The documented procedure for an offline key copy exists.
6. **Blob storage.**
   - Random names only, no user-controlled path.
   - Modes `0600` and `0700`.
   - Atomic writes and `O_NOFOLLOW` reads.
   - The orphan sweeper is tested.
   - The thumbnail is created in the worker.
   - The original bytes round-trip exactly, including embedded metadata (test with a fixture carrying EXIF GPS and device tags).
   - Prepared and thumbnail derivatives contain no metadata (test), are stored as separate blobs, and never replace the original.
   - No metadata value (GPS, device, capture time) appears in the database, logs or any API or bot output (scan test).
7. **Persistence of processing.**
   - Every image processed by the bot is stored with its exact original, prepared image and thumbnail, its job, its pass-1 text and its pass-1 usage (missing usage stored as `NULL`).
   - **Raw text immutability:** the stored pass-1 text equals the API `content` string byte for byte. Tests use answers with leading and trailing whitespace, bidi controls, zero-width characters, HTML metacharacters and Persian and Arabic digit variants; rendering for Telegram, `.txt` and the Mini App leaves the stored bytes unchanged; an `UPDATE` is rejected by the trigger.
   - Technical failures are stored with a reason and no quality label.
   - A storage failure still delivers the reply and tells the user that history was not saved.
8. **Isolation.** Every repository function requires `user_key`. Tests confirm that user B cannot list, count, read, search, delete, restore or purge user A's items. A property test with random IDs confirms the same.
9. **Lifecycle** (with a fake clock):
   - delete moves the image to Recently Deleted with `purge_after = +30 days`;
   - restore works for single and multiple items;
   - permanent delete and empty-all are immediate;
   - the automatic purge runs in the backend maintenance loop at startup and hourly, and is idempotent;
   - after a purge, no rows, blobs or image keys remain, and no plaintext remains in the database, WAL or files;
   - delete-all is immediate and complete, including blobs, aggregates and the user key;
   - the purge sequence of §8.3 holds: a crash injected after each step leaves the item inaccessible and is completed at the next start (ledger replay).
10. **Aggregates.** Global non-identifying statistics are unaffected by user deletions and pruned after 365 days. Per-user aggregates survive single purges, are pruned after 400 days and are removed by delete-all.
11. **Pricing and cost.** Versioned pricing rows. The estimate is computed from the recorded usage, and missing usage gives a missing cost. It is labelled as an estimate.
12. **Backups, ledger and key lifecycle** (tested locally with a fake clock):
    - a backup taken before a permanent deletion, then restored with the restore tool, does **not** bring the deleted content back: no rows, blobs or keys of the item remain and the application cannot show it (single delete, empty Recently Deleted, 30-day expiry and delete-all cases);
    - the same backup copied manually over the live data is purged by the startup ledger replay before anything is served;
    - with no ledger copy available, the restore tool refuses and the application refuses to start on a database containing user content;
    - after 7 days the backup file is removed and its per-backup key destroyed; the remaining file bytes cannot be decrypted;
    - ledger entries are pruned after 14 days, and contain no content, `user_key` or Telegram ID;
    - KEK rotation re-wraps user and backup keys; the old KEK is destroyed only after dependent backups expire;
    - no admin command or API route can read backups or deleted items (route allow-list test);
    - the procedure (backup, expiry, restore, key copy) is written in `PHASE_7.md` and later in `OPERATIONS.md`.
15. **Quota.** The 2 GB default is configurable. An upload that would exceed it is rejected before any request to the processor, with a Persian message; items in Recently Deleted count until purged; no image is ever deleted automatically to free space.
16. **Provider name and financial safety.** New user-facing texts (help, quota, history messages) pass the provider-name scan and keep the unverified-extraction disclaimer.
13. **Logging and privacy.** New events are declared with schemas; logs contain no content, keys, IDs or paths (scan tests on success, failure and purge paths).
14. **No deployment and no VPS change.** The full gate (lint, mypy, tests, lock check) is green; the self-check passes; `PHASE_7.md` contains the real test output.

## 16. Conflicts with existing requirements and the exact changes needed

None of these safeguards is removed now. Each change takes effect only when the phase that
implements it is accepted. Until then, the current text stays in force and is annotated as
"planned change".

| Existing safeguard | Conflict | Exact change (effective when) |
|---|---|---|
| **NFR-SEC-01**: original images and OCR text are not stored permanently. | D2 stores them. | Replace with: "Original images, extracted and corrected text and structured records are stored only encrypted at rest (AES-256-GCM, envelope keys), isolated per user, accessible only through authorised backend endpoints, retained until deletion, kept in Recently Deleted for 30 days and then permanently purged; delete-all is immediate; purged data is cryptographically inaccessible at once and expires from backups within 7 days; restores apply the deletion ledger. The exact original image (with embedded metadata) is kept encrypted and never shown; only metadata-stripped derivatives are displayed. Temporary job files are still deleted after each job." (Phase 7) |
| **ARCHITECTURE §5.2** "pseudonymous, non-content", the "Never stored" list, and `tests/test_storage.py` forbidding content columns. | Content tables are added. | §5.2 is split into non-content tables (rules unchanged, test kept) and encrypted content tables (new rules, new encryption and isolation tests). The never-stored list keeps: raw Telegram IDs, usernames and names from Telegram profiles, captions and message text, filenames, `file_id`s, **plaintext** content, and EXIF or metadata **outside** the encrypted original blob (never extracted into columns, logs or responses). (Phase 7) |
| **FR-BOT-03 / FR-ADM-04**: delete my data removes settings, counters and events. | Scope must include all content. | Extend to images, blobs, texts, records, audit events, usage, keys and the user row; still immediate. (Phase 7) |
| **NFR-SEC-03**: logs contain no content. | None; kept unchanged. | Extended to the API process; request logs record route class and status only. (Phase 10) |
| **NFR-SEC-07**: no inbound ports. | The Mini App needs HTTPS ingress. | "No inbound ports for the bot. The Mini App API is reachable only through an HTTPS reverse proxy on one authorised port." (Phase 13; no change now) |
| **PROJECT_VISION** "Private" principle. | Storage and the external processor. | Reworded to encrypted, per-user, user-deletable storage plus the external processor; the third-party part is already superseded by the migration. (Phase 7) |
| **Bot `/help` privacy text** («تصویر فقط موقتاً … حذف می‌شود», «محتوای تصویر … ذخیره نمی‌شود») | It becomes false the moment storage starts. | Rewritten in the **same** Phase 7 change that enables storage, never earlier and never later. |
| **DEEPSEEK_MIGRATION §5** "Nothing from the image or the answer is stored". | Same. | Updated in Phase 7. |
| Retention table: `user_daily_usage` 90 days; backups 7 days ("pruned rows disappear from backups once older backups rotate out"). | Monthly charts need longer per-user aggregates; backups must not resurrect deleted content. | `user_daily_usage` 400 days, removed by delete-all (Q8); backups with per-backup keys destroyed at 7 days, ledger-applying restore, ledger 14 days (Q5, §8). (Phase 7) |
| **Pass-1 text handling**: the current parser trims the answer (`text.strip()`), and the renderer removes bidi controls. | Not byte-exact (Q3, clarification 1). | Storage keeps the API `content` exactly; trimming, escaping, bidi handling and splitting become presentation-only functions on a copy, with tests (Phase 7). |
| **Earlier "no fixed JSON output format"** decision | Pass 2 needs structure. | It applies to pass 1 and the user-visible text. Pass-2 JSON is internal (Q1, approved). |
| **Phase 6 status and settings «جزئیات گزارش» and «فهرست موارد نامطمئن»** (no effect since the free-text change) | Stale. | Phase 6 recorded as superseded (Q12, done in this revision); the settings are reused or removed in Phase 8. |
| **Admin commands** show global statistics today. | Must never extend to content. | Unchanged; a route and command allow-list test is added in Phase 7 and Phase 10 (Q11). |

## 17. Risks (added to RISK_REGISTER.md as R-31 to R-41)

| ID | Risk | Mitigation |
|---|---|---|
| R-31 | A breach of stored financial data and images (the database, blobs or backups are copied). | Envelope encryption with AAD, a separate KEK, encrypted backups, least-privilege processes, no public URLs, short backup rotation. |
| R-32 | KEK loss makes all history unreadable. | An offline key copy kept separately; rotation procedure; restore drills. |
| R-33 | Cross-user access (IDOR) through the API. | Composite foreign keys, a scoped repository layer, random IDs, 404 for foreign IDs, IDOR test suite. |
| R-34 | Pass 2 silently changes financial values. | Prompt rules plus a deterministic digit-preservation check, an immutable pass 1, separate sections, review flags. |
| R-35 | Labels are taken as proof (for example "incoming transfer"). | Descriptive wording, disclaimers, no operational endpoints, a route allow-list test. |
| R-36 | Cost growth from two passes and storage growth from originals. | Per-pass usage tracking, dashboards, quotas (Q6), measurement in Phase 12. |
| R-37 | Public HTTPS endpoint attack surface. | `initData` validation, sessions, rate limits, strict CSP and headers, a reverse proxy, an authorised single port. |
| R-38 | Purged data persists in backups. | Maximum 7-day window (Q5); per-backup keys destroyed on expiry; no admin or application path reads backups; disclosure. |
| R-39 | A restore resurrects permanently deleted content. | Deletion ledger outside the database with a second copy and a copy in every backup; ledger applied by the restore tool and at every start; fail closed without a ledger; tests (§8.2). |
| R-40 | Stored original metadata (GPS, device) leaks. | Metadata only inside the encrypted original; never extracted, logged or served; derivatives stripped; scan tests. |
| R-41 | The vendored Telegram WebApp script becomes outdated or is tampered with. | Pinned SHA-256 test, documented source, licence and review, monthly update check (Q7). |

## 18. Owner decisions on Q1–Q12 (all approved, 2026-12-09)

| # | Decision | Where applied |
|---|---|---|
| Q1 | Pass 2 may use structured JSON internally; pass 1 stays natural Persian text. | §3.2 |
| Q2 | The exact original upload bytes, including embedded metadata, are kept in encrypted private storage. Location and device metadata are never exposed in the Mini App or any user-facing output. Display images and thumbnails may be metadata-stripped and never replace the original. | §3.1, §7.1, §15.8 (6) |
| Q3 | Section 1 is sent immediately; Section 2 separately when ready. Raw extraction is byte-exact and immutable; escaping, direction-control handling and other display-safety steps happen only in the presentation layer. If pass 2 fails, the first result stays and the user is told the review could not be completed. | §3.1, §3.3, §3.4, §15.8 (7) |
| Q4 | Per request: input, output and total tokens plus the estimated USD cost, labelled as an estimate. | §9.4 |
| Q5 | Backups may keep deleted data for at most 7 days, provided it is immediately inaccessible through the application and normal administrative access. Backup expiry, key deletion and the key lifecycle are defined and tested; keys in backups cannot silently defeat deletion. | §8.2–§8.5, §15.8 (12) |
| Q6 | Default quota 2 GB per user, configurable; uploads rejected when full; older images never deleted automatically. | §7.5, §15.8 (15) |
| Q7 | A pinned, reviewed copy of the Telegram Mini App script, with version, source, licence, security review and update procedure documented. | §14.2 |
| Q8 | Per-user daily counts may remain up to 400 days after an image is deleted, removed by delete-all, and disclosed explicitly. Global non-identifying statistics: 365 days. | §8.6, §12.3 (help) |
| Q9 | USD prices from the provider's official pricing source, with peak and off-peak rates, versioned by effective date. | §9.2 |
| Q10 | Login link (`initData`) at most 1 hour old; 15-minute idle timeout; 12-hour absolute session lifetime. Server-side `initData` validation is always required. | §11 |
| Q11 | Admins see only global, non-identifying aggregate statistics, never user content. | §7.4, §11 |
| Q12 | Phase 6 is recorded as superseded by the DeepSeek migration; final acceptance depends on the owner's documented real Telegram test. | §15.0, `ROADMAP.md`, `PHASE_6.md`, `DEEPSEEK_MIGRATION.md` §8 |

Still pending the owner's approval: the remaining detailed design of D1, D3, D4, D7 and the
phase order D8, and approval to start Phase 7.
