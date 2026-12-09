# Multi-Level Financial Categorization, Review Workflow and Mini App — Implementation Plan

Status: **plan only; awaiting the owner's decisions (§2) and phase approval (§9).** No code
has been written for this requirement. Written on 2026-12-09 on branch
`ccr-e53f2e54-nn9xuh`, after commit `28ed515`.

All categories below are **descriptive extraction labels**. They prove nothing, authenticate
nothing and authorise nothing (§8).

---

## 1. Inspection findings: the current architecture versus the new requirement

| Area | Current state (verified in the repository) | Consequence for this requirement |
|---|---|---|
| Telegram Mini App | **Does not exist.** No web server, HTML, CSS, JavaScript or `initData` code on any branch (including `main` at `f634c62`). No Mini App specification is in `docs/`. | The "previously specified" Mini App, its "existing Persian RTL iOS-style Glassmorphism interface" and its design must be supplied or defined here (decision D3). |
| 30-day "Recently Deleted" policy | **Does not exist.** Retention today: events 30 days, daily usage 90 days, settings 365 days after inactivity, global statistics 365 days. "Delete my data" deletes immediately. | It must be specified and built (D6). |
| Persistent content | **Forbidden by design.** NFR-SEC-01 requires that original images and extracted text are never stored permanently. `storage/db.py` stores pseudonymous counters only, and `tests/test_storage.py` rejects content columns (`text`, `name`, `file`, …). | Storing receipts, card numbers, IBANs, names and original text reverses a core privacy decision (D2). |
| Image retention | The image exists only in the job directory and in memory; both are deleted after each request. | "Record details" and "source image" need a decision on whether the image is kept (D2). |
| Vision output | Free Persian text (`ee67e29`, at the owner's request): no JSON mode, no schema. | Records, categories and per-field status need structured output. This conflicts with the free-text decision (D1). |
| Confidence | DeepSeek returns no calibrated per-field confidence. The response schema has a `logprobs` key; whether it works with images is unverified. A number the model writes about itself is not a meaningful confidence. | By default, confidence is stored as **unavailable** (§5). |
| User identity | `user_key` = HMAC-SHA256(pseudonym key, Telegram user ID). The raw ID is never stored. | Mini App authentication can map to the same `user_key` (D4). |
| Network exposure | The container is read-only and publishes no ports; the repository hygiene test asserts there is no `ports:` key in `compose.yaml`. | A Mini App needs a public HTTPS endpoint, a domain and TLS on the VPS (D5). |
| Roadmap | Phase 6 (report engine) is still "awaiting the owner's review". The DeepSeek migration was done outside the phase numbering. Phases 7 (integration) and 8 (deployment) are not started. | New phases are inserted before integration and deployment (§9). |

## 2. Decisions required from the owner (blocking)

**D1 — Structured extraction versus the free-text answer.** Records need structure; the
owner asked for free text with no mandatory schema. Options:

- (a) **Recommended.** Keep the free-text Persian reply exactly as it is. Add a **second, separate** structuring request for the same image.
  - Parsing is tolerant: unknown fields are ignored, missing fields become "unavailable", and a value is never invented.
  - A structuring failure never blocks, hides or changes the text reply; the image goes to the manual review queue.
  - Cost: about 2× API calls and tokens per image.
- (b) One request that returns the text plus an optional structured appendix, parsed tolerantly. This is cheaper, but the text and the structure share one token budget and one point of failure.
- (c) Structured output only. Not recommended: it reverses the owner's latest decision.

**D2 — What may be stored.** Records need persistent financial data, which NFR-SEC-01 forbids today. Questions for the owner:

- (i) Store the extracted values and the original extracted text? Recommended: yes, field-level encrypted at rest. The key is a new secret, separate from `BOT_TOKEN` and `PSEUDONYM_KEY`.
- (ii) Store the original image? Recommended: **no** by default. Store only its dimensions, format, size and a keyed hash for duplicate detection. If yes: encrypted, with the same retention as its records.
- (iii) Store full card numbers when they are fully visible? Recommended: store exactly what is visible (encrypted) and show it masked by default in lists.
- NFR-SEC-01 and NFR-SEC-03, ARCHITECTURE §5.2 and the storage schema test are rewritten accordingly. Logs remain content-free.

**D3 — The Mini App specification.** Please provide the earlier Mini App specification and the glassmorphism design references, or confirm that this plan defines them from scratch. Also: frontend stack (D7), supported Telegram clients, and light/dark themes.

**D4 — Authentication.** Proposal:

- The Mini App sends Telegram WebApp `initData`.
- The server validates the HMAC-SHA256 signature (key derived from the bot token, as Telegram specifies), rejects stale `auth_date` (default > 24 h), and derives the same pseudonymous `user_key`.
- The raw Telegram ID is never stored or logged.
- Every query is scoped by `user_key`.

**D5 — Hosting.** Telegram requires an HTTPS URL for a Mini App. This needs a domain, a TLS certificate and a reverse proxy (or a tunnel) on the VPS, plus one exposed HTTPS port. This is a VPS change, so it belongs to the deployment phase and needs explicit authorisation.

**D6 — Retention and Recently Deleted.** Proposal:

- Records live until the user deletes them, with an optional configurable maximum age (default: none).
- A deleted image or record goes to Recently Deleted. It can be restored for 30 days, then it is purged with its associated data: records, fields, classifications, quality assessments, corrections and review status. The purge uses `secure_delete` and a WAL `TRUNCATE` checkpoint, the existing deletion guarantee.
- "Delete my data" stays immediate and complete: no 30-day wait.
- Should the audit trail of a purged record be purged too? Recommended: yes, since it contains the corrected values.

**D7 — Frontend stack and licences.** Recommended: plain HTML/CSS and TypeScript built with a small MIT-licensed toolchain. No runtime CDN (strict Content Security Policy), no tracking, no GPL/AGPL code.

**D8 — Governance.** Please confirm:

- the Phase 6 review outcome;
- acceptance of the DeepSeek migration (`2f4720c`, `ee67e29`, `1a921ef`, `28ed515`);
- the phase renumbering in §9.

## 3. Category model (requirements A–E)

Identifiers are stable ASCII codes; Persian labels are shown in the UI. Every value set includes an explicit "unknown" or "other".

**A. Receipt category** (`receipt_category`):

| Code | Persian label |
|---|---|
| `card_to_card` | کارت به کارت |
| `paya` | پایا |
| `satna` | ساتنا |
| `pol` | پل |
| `bank_deposit` | واریز بانکی |
| `cash_withdrawal` | برداشت نقدی |
| `bill_payment` | پرداخت قبض |
| `purchase` | خرید/پرداخت |
| `other` | سایر |
| `unknown` | نامشخص |

**B. Transaction type** (`transaction_type`):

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

Direction rule: `incoming_transfer` or `outgoing_transfer` is set only on explicit textual evidence printed on the image, such as «واریز به حساب شما», «انتقال از», «مبدأ/مقصد» labels, or a sign. Evidence is recorded as a reference to an extracted field. Otherwise the direction is `unknown`. Roles are never inferred from an amount or a card number alone.

**C. Card** (`card`):

- role: `source`, `destination`, `standalone`, `unknown`;
- visibility, an independent dimension: `full`, `partial` (some digits not visible), `masked` (mask characters printed).

The visible digits and mask characters are kept exactly as printed. A missing digit is never filled in.

**D. Account** (`account`):

- kind: `account_number` or `iban` (Sheba);
- role: `source`, `destination`, `standalone`, `unknown`;
- visibility: `full`, `partial`, `masked`.

Cards, account numbers and IBANs are separate entity types and are never merged.

**E. Image quality and processing status.** These are kept separate from technical failures:

- **Processing status** (`processing_status`, exactly one per image):

  | Code | Meaning | Persian label |
  |---|---|---|
  | `readable` | extraction completed | خوانا |
  | `partially_readable` | some fields could not be extracted | بخشی خوانا |
  | `low_confidence` | possible extraction errors | اطمینان پایین |
  | `unsupported_or_corrupt` | unsupported or corrupted image | تصویر نامعتبر |
  | `no_financial_info` | no relevant financial information | فاقد اطلاعات مالی |
  | `processing_failed` | processing failed | پردازش ناموفق |

- **Quality issues** (`quality_issue`, zero or more per image): `blurry`, `low_resolution`, `lighting_or_glare`, `cropped_or_incomplete`.
- **Review flag**: `manual_review_required` is a separate, derived flag, set when any of the following holds:
  - the status is not `readable`;
  - a field is partial or unreadable;
  - structuring failed;
  - a deterministic check failed;
  - the user flagged the extraction as incorrect.

Rules:

- `processing_failed` carries a **technical reason** and never implies anything about the image. Technical reasons: auth, balance, rate limit, timeout, network, unavailable, refused, bad response, worker crash, worker timeout, worker memory.
- A technical failure is **never** shown as an unreadable or poor-quality image.
- `unsupported_or_corrupt` comes only from the existing deterministic decoder (`E_NOT_AN_IMAGE`, `E_UNSUPPORTED_FORMAT`, `E_IMAGE_CORRUPT`, and too large or too small).
- `low_resolution` may come from both deterministic validation (pixel dimensions) and the AI; both sources are stored.

## 4. Data model (requirement H)

SQLite, normalised, foreign keys on.

**Isolation.** Every table has `user_key` (the existing pseudonym).

- Every query and every foreign-key join is scoped by `user_key`.
- A composite foreign key `(id, user_key)` makes cross-user references impossible at the schema level.
- Tests assert that one user can never read, count, search, correct or restore another user's data.

| Table | Purpose and key columns |
|---|---|
| `images` | One uploaded image: `id`, `user_key`, `received_at`, format, width, height, size, `content_hash` (keyed HMAC, for duplicates only), optional encrypted image blob (D2), `deleted_at`, `purge_after`. |
| `analyses` | One processing attempt for an image: provider, model, `prompt_version`, timings, technical outcome code, encrypted free-text answer, `structuring_status` (`ok`, `failed`, `skipped`). An image can have several attempts (re-analysis). |
| `records` | Super-type for everything extracted from an image: `id`, `user_key`, `image_id`, `analysis_id`, `kind` (`receipt`, `transaction`, `card`, `account`), `ordinal` (position in the image), `deleted_at`. One image has 0..n records. |
| `receipts` | Subtype of `records` (shared PK). |
| `transactions` | Subtype; optional `receipt_id` (a receipt can hold several transactions). Amount and currency are kept as raw (encrypted), normalised digits and status; dates are kept as printed, plus an optional normalised date with source `validation`. |
| `cards` | Subtype; optional `receipt_id` and `transaction_id`. Raw visible text (encrypted), normalised digits with masks kept, visibility. |
| `accounts` | Subtype; `kind` is `account_number` or `iban`. Raw (encrypted), normalised value, visibility. |
| `extracted_fields` | Every field of every record: `record_id`, `name`, `raw_text` (encrypted, exactly as extracted), `normalized` (encrypted, ASCII digits, masks kept, never corrected), `field_status` (`readable`, `partial`, `masked`, `unreadable`, `absent`), `source`, confidence. |
| `classifications` | One row per (subject, dimension) assignment: subject (a record or an image), `dimension` (receipt category, transaction type, card role, card visibility, account kind, account role, processing status, quality issue), `value`, `source` (`ai`, `validation`, `user`), confidence, `is_current`, `supersedes_id`, `created_at`. History is never overwritten. |
| `quality_assessments` | Per image and analysis: processing status, quality issues, technical reason. Each item has its source and confidence. |
| `review_states` | One row per record: `unreviewed`, `reviewed` or `flagged_incorrect`, plus `manual_review_required`, `updated_at`. |
| `user_corrections` | **Append-only audit trail**: subject, action (`correct_category`, `correct_type`, `change_role`, `correct_kind`, `mark_reviewed`, `flag_incorrect`, `restore_ai`, `delete`, `restore_deleted`), old value, new value, `at`. Triggers forbid `UPDATE`; `DELETE` happens only in the purge. |

**Effective value.** The current `user` classification if present, otherwise the current
`validation` or `ai` one. "Restore original AI classification" appends a `restore_ai`
audit entry and makes the AI row current again; nothing is deleted.

**Confidence columns.** Two columns:

- `confidence REAL NULL`;
- `confidence_kind`: `unavailable`, `model_logprob` (only after D-spike, §5), or `deterministic`.

`NULL` with `unavailable` is the default and is shown as «نامشخص». A number is never invented.

**Migration.** A versioned schema migration (`schema_version` table), forward-only, tested from the current schema. Existing settings and counters are kept.

## 5. Extraction, validation and confidence (requirement F)

1. **Text reply** (unchanged): the free Persian answer is shown to the user and stored encrypted as the analysis's "original extracted text".
2. **Structuring pass** (D1a): a separate request for the same prepared image asks for a list of records.
   - Each record has kind, category, type, role, visibility, field values exactly as printed, a status per field, and the evidence for direction or role.
   - Parsing is tolerant; a failure means `structuring_status = failed` plus manual review, never an error reply.
   - Thinking stays disabled; the prompt version is stored.
3. **Deterministic validation** (source `validation`). It never changes a digit; it only adds findings:
   - digit normalisation (Persian and Arabic to ASCII) next to the raw value;
   - mask detection;
   - Luhn check for 16-digit cards;
   - ISO 13616 mod-97 check for IBANs (IR + 24 digits);
   - digit-count checks;
   - pixel-dimension check for `low_resolution`;
   - decoder errors for `unsupported_or_corrupt`.
4. **Confidence.** A model's self-reported number is **not** stored as confidence. Per-token `logprobs` are evaluated in a short spike in Phase 8: whether they are available for vision requests in non-thinking mode, and whether they correlate with errors on owner-supplied test images. Only if both hold are they stored, as `model_logprob`. Otherwise confidence is `unavailable`, and uncertainty is expressed by the field status (`partial`, `unreadable`) and the model's explicit uncertainty markers.
5. **Uncertainty per field**: from the field status and validation findings, never by guessing.

## 6. Review workflow (requirement F)

Users can:

- correct the receipt category or transaction type;
- change a source/destination role;
- correct a card or account classification (role, kind, visibility);
- mark a record as reviewed;
- flag an extraction as incorrect;
- restore the original AI classification;
- delete and restore (Recently Deleted).

Every action:

- is scoped to the user;
- is validated against the allowed value set;
- appends to `user_corrections`;
- updates `review_states`.

Corrections change **labels** only. Correcting extracted digits is a separate decision (not requested here): if allowed, the corrected value is stored as a new `user`-sourced field version, and the original stays visible and restorable.

## 7. Mini App (requirement G)

**Backend.** `aiohttp.web`, already a dependency, runs in the bot process or a sibling process (decided in Phase 10). It exposes a JSON API under `/api/v1` with:

- `initData` authentication (D4) and per-user rate limits;
- a strict Content Security Policy, no third-party requests, and no caching of financial data;
- pagination everywhere.

**Views.** Each view has category counts, search, date filters, and a detail page per record showing its source image (metadata, and the image only if stored, D2), all fields with raw and normalised values, classifications with source and confidence, review status and audit history:

- receipts;
- transactions;
- bank cards;
- bank accounts and IBANs;
- unreadable images;
- processing failures (technical);
- low-confidence extractions;
- the manual review queue;
- Recently Deleted.

**Search and filters.** Search runs per user on the server, over decrypted values in memory (volume per user is small); the threshold for adding a keyed blind index is measured in Phase 12. Date filters cover the upload date and the transaction date (as printed, or normalised when unambiguous; Jalali and Gregorian).

**UI.** Persian, RTL, iOS-style glassmorphism (design per D3), ASCII digits in numbers (project rule), and masked card display by default. Every financial view carries the disclaimer (§8).

## 8. Financial safety (requirement I; all existing rules remain)

- Categories, directions and roles are descriptive labels taken from the image.
  - `incoming_transfer` does not prove that money was received.
  - A receipt category does not authenticate a receipt.
  - A role does not authorise anything.
- The system has **no** code path, endpoint or button that creates, posts, settles, confirms or approves a transaction, or changes a balance. There is no integration with banking or accounting systems.
  - A test enumerates the API routes and fails on any route outside the documented read, review, correct and delete set.
- Labels in the UI use descriptive wording («ثبت‌شده در تصویر», «تأییدنشده»). The disclaimer appears on every record view and in every bot reply.
- The financial digits shown are always what was extracted. Validation findings are shown beside them and never replace them.

## 9. Phase plan (integrated into ROADMAP.md)

Governance is unchanged: strict order, owner approval before each phase, separate commits, real test output, no deployment or VPS change without explicit authorisation.

| Phase | Scope | Exit criteria (summary) |
|---|---|---|
| **6 (closure)** | Owner review of Phase 6 and of the DeepSeek migration. | Owner accepts, or lists changes. |
| **7 — Data model and encrypted storage** | Decisions D2 and D6 applied. Schema and migration, field-level encryption, `user_key` isolation, Recently Deleted (30 days) and purge with the deletion guarantee, privacy requirements and docs rewritten. No UI, no extraction change. | Migration tests; isolation tests (cross-user reads, writes and joins impossible); purge tests including the WAL; encryption-at-rest test (no plaintext in DB files); docs updated. |
| **8 — Structured extraction and categorisation** | D1 applied. Structuring pass, tolerant parser, category model A–E, deterministic validation, the processing status separated from technical failures, the logprob spike, records persisted per image (multi-record). The bot reply adds a category summary and the review-required flag. | Tests: multiple records per image; separate card, account and IBAN types; unknown direction without evidence; masks preserved; no digit correction; technical failure never shown as poor quality; confidence `unavailable` unless measured. |
| **9 — Review workflow and audit trail** | Domain services for every user action in §6, the append-only audit trail, effective-value resolution, restore-AI, and delete/restore. | Tests for every action, audit completeness, immutability triggers, isolation. |
| **10 — Mini App backend** | D4 and D5 design. `aiohttp.web` API with `initData` validation, endpoints for views, filters, counts, search, details and actions, rate limits, CSP, and the route-allow-list safety test. | Signature, expiry and tamper tests; per-user scoping tests; pagination and search tests; no financial-operation routes. |
| **11 — Mini App frontend** | D3 and D7. RTL glassmorphism UI: navigation, the views in §7, filters, search, details, the review actions, Recently Deleted, the disclaimers. | Component and E2E tests (headless Chromium, mocked API), RTL and accessibility checks, manual check on Telegram clients by the owner. |
| **12 — Integration and testing** (former Phase 7) | End-to-end tests and a real-image campaign (owner-supplied images: multi-receipt, masked and partial cards, IBANs, poor quality), performance and cost per image (two API calls), privacy audit. | Measured results reported honestly; no accuracy claim without measurement. |
| **13 — Production deployment** (former Phase 8) | Requires explicit authorisation. Domain, TLS, reverse proxy, Mini App registration with BotFather, backup and restore of the now-sensitive database, monitoring. | Owner-authorised deployment and smoke test. |

## 10. New risks

| Risk | Mitigation |
|---|---|
| A breach or backup of the database exposes stored financial data. | Field-level encryption with a separate key, encrypted backups, minimal retention, masked display, tests that no plaintext appears in DB files. |
| Wrong category or role is taken as fact. | Descriptive labels, unknown by default without evidence, disclaimers, review queue, no operational use (§8). |
| Structuring disagrees with the free-text reply. | Both are stored; the record shows both; a disagreement sets manual review. |
| Two API calls double cost and latency. | Measured in Phase 12; option D1b if needed. |
| Public HTTPS endpoint widens the attack surface. | `initData` validation, rate limits, CSP, no admin endpoints, minimal routes, reverse proxy hardening, owner-authorised exposure only. |
| Telegram IDs or content in Mini App logs. | Same fail-closed logging rules; request logging records route and status only. |
