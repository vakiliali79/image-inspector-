# Phase P9 — Pass 2: contextual correction, structured extraction, categorization; provider abstraction

Status: **implemented, not accepted.** Started under the owner's recorded waiver of gate
rule 1 (`PHASE_7.md` §5). The P7 and P8 manual acceptances and Closure C remain open.
Nothing was deployed and no real request was sent to the processor in this phase.

Specification: `DELIVERY_PLAN.md` P9; `CATEGORIZATION_PLAN.md` §3–§6, §9, §10, §23.

## 1. Implementation plan

1. Pure modules: versioned pass-2 prompt, tolerant parser, deterministic validation,
   Persian Section 2 renderer (`image_inspector/review/`).
2. `ImageProcessor` interface (`image_inspector/processor.py`); the provider client gains
   `extract` and `review` and is the one adapter.
3. Persistence of pass-2 results in the P7 tables, in one transaction
   (`image_inspector/storage/records.py`).
4. Bot: Section 1 at once, pass 2 inside the P8 queue, limits and cancellation, Section 2
   last with the usage of both passes and the disclaimer.
5. Tests, configuration, prompt documentation, threat model.

## 2. Specification conflicts and decisions

| Item | Plan says | Done | Why |
|---|---|---|---|
| Adapter file name | `vision/deepseek.py` | The adapter stays `vision/client.py` (`DeepSeekVision`) | Renaming would churn every earlier phase's imports and tests; the interface boundary is what matters. |
| Section 1 status line | «در حال بازبینی و اصلاح هوشمند…» after Section 1 | A separate status message with a cancel button, edited into Section 2 when ready | Section 2 then always lands last and the status line does not stay behind. |
| Usage block | At the end of the report | Section 1 carries none; the block after Section 2 lists both passes per request | "The second request's consumption is never hidden" (§9.4) and one block per report. |
| Pass-2 limits | Inside the P8 limits | The job keeps one request-job count; before pass 2 the cost check uses pass 1 as priced plus a pass-2 worst case | A refusal skips pass 2 and keeps Section 1. |
| Confidence spike (logprobs) | Evaluate in P9 | Not run; `confidence_kind = unavailable` everywhere | Needs real requests on owner-supplied images; no accuracy claim is made. |
| Table row associations | Flag rows that moved | Not modelled in the pass-2 schema; only changed numbers are flagged | Documented limitation (threat model §8). |
| Effective classification | user > validation > AI | Validation overrides are stored as new current rows; AI rows are kept (`is_current = 0`) | Append-only; no `UPDATE` of classifications. |

## 3. What was built

- `review/prompt.py` — `pass2-v1`; pass-1 text delimited as untrusted data.
- `review/schema.py` — tolerant parser: unknown keys ignored, missing keys unavailable,
  invalid records skipped and counted, values kept exactly, enums fall back to
  `unknown`/`other`, bounded sizes; unusable answers return `None` (pass 2 failed).
- `review/validate.py` — digit and code preservation against pass 1 (ASCII comparison
  only), masks, Luhn, IBAN mod-97, digit counts, direction and role evidence; findings
  only, values never changed; the manual-review flag.
- `review/render.py` — Section 2 in Persian: corrected text, meaningful corrections,
  classification summary with Persian labels, ambiguous items, suspicious numbers with
  the reason, manual-review notice; failure text with the technical reason class.
- `processor.py` — `ImageProcessor` (`extract`, `review`, `model`, `configured`).
- `vision/client.py` — `build_review_request` (JSON mode, thinking disabled),
  `extract`, `review`; same retry policy as pass 1.
- `storage/records.py` — `correction_results`, `records` and subtypes (card number,
  account number and IBAN in separate columns), `extracted_fields`, `field_versions`
  version 1, `classifications` (`confidence_kind = unavailable`), `quality_assessments`
  and issues, `validation_findings`, `review_states`; failures store `processing_failed`
  with a technical reason and no records.
- Bot: `_review_stage` in `bot/handlers.py`; usage rows per pass (`extraction`,
  `correction`); job `pass2_state` (`ok`, `failed`, `unusable`, `skipped`); crash in
  `pass2` → `interrupted` (P8 recovery), pass-1 text kept.
- Settings: `REVIEW_PASS_ENABLED` (default on), `REVIEW_MAX_TOKENS` (8192).

No migration: every table was created by `0002` in P7.

## 4. Tests and evidence

| Plan test | Where |
|---|---|
| Section 1 rendered from stored text by presentation-only functions | `test_review.py::test_render_never_changes_stored_text` |
| Pass 2 never overwrites pass 1 | `test_bot_storage.py::test_two_sections_and_pass2_persisted_separately` |
| Changed or new amounts, identifiers, dates, quantities, prices, dimensions, product codes flagged | `test_review.py::test_changed_or_new_numbers_are_flagged_never_corrected`, `test_decimal_point_move_is_flagged`, `test_product_code_change_is_flagged`, `test_changed_number_in_corrected_text_is_flagged` |
| Table associations | Not covered (see §2) |
| Masks preserved | `test_review.py::test_mask_disappearing_is_flagged`, `test_masked_card_preserved_passes` |
| Arithmetic inconsistency reported, not rewritten | Parser keeps `suspicious_numbers`; nothing recomputed (`test_section2_lists_findings_in_persian`) |
| Direction `unknown` without evidence | `test_review.py::test_direction_needs_visible_evidence`, `test_role_needs_visible_evidence` |
| Card, account and IBAN separate | `test_review.py::test_card_account_iban_stay_separate` |
| Technical failure never classed as quality | `test_bot_storage.py::test_pass2_failure_keeps_section1` |
| Pass-2 failure keeps Section 1 with the Persian explanation (timeout, 429, refusal, malformed JSON, partial JSON) | `test_bot_storage.py::test_pass2_failure_keeps_section1` (5 cases) |
| Usage per pass, unknown as `NULL` | `test_bot_storage.py::test_two_sections_and_pass2_persisted_separately` |
| Crash between passes | `test_bot_storage.py::test_crash_between_passes_is_interrupted` |
| Cancellation starts no later stage | `test_bot_storage.py::test_cancel_during_pass1_starts_no_pass2` |
| Adapter contract (a second fake adapter passes the same suite) | `test_processor_contract.py` (both adapters) |

Gate result: see §4.1.

### 4.1 Gate

`make check` (lock check, ruff, ruff format, mypy strict, pytest with coverage):
**exit 0 — 1015 passed, 2 skipped, total coverage 75 %.** A first run failed one hygiene
test (literal bidi/invisible characters in `tests/test_review.py`); they were replaced by
`\u` escapes and the full gate was re-run green.

## 5. Manual acceptance — pending

The owner's real images (receipts, masked cards, IBANs, poor quality) through both
passes have **not** been run; this needs the owner's test bot, real images and a real
API key, none of which this session uses. Results are to be recorded here without
content (counts and finding kinds only). No accuracy claim is made.

## 6. Limitations

- Cost per image roughly doubles with pass 2 (two requests); configurable off.
- Table associations not modelled; validation shows differences, it cannot prove values.
- The pass-2 prompt has never been run against the real model in this session; its
  output quality is unmeasured.
