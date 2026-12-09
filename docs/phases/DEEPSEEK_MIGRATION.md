# DeepSeek Migration — OCR system retired

Status: implemented on branch `ccr-e53f2e54-nn9xuh` (2026-12-09). The owner authorised
removing the entire OCR system and analysing every image with the DeepSeek vision API.
Accuracy on real images has **not** been measured. The owner will test the bot
manually in Telegram after deployment.

## 1. Decision

| Item | Value |
|---|---|
| Provider | DeepSeek (external API) |
| Model | `deepseek-flash`, exactly (`DEEPSEEK_MODEL`) |
| Endpoint | `POST {DEEPSEEK_BASE_URL}/chat/completions`, base `https://api.deepseek.com` |
| Format | OpenAI-compatible Chat Completions, non-streaming, `temperature: 0`; free Persian text answer (no JSON mode, no schema) |
| Image | one `image_url` block, `data:image/jpeg;base64,…`, `detail: "high"` |
| Routing | none: every accepted image goes to this one model |
| OCR | none, before or after |
| Fallback | none: no OCR fallback, no other provider |

These DeepSeek API facts were checked in the official guide
(https://api-docs.deepseek.com/guides/vision/) on 2026-12-09:

- `deepseek-flash` accepts images (`deepseek-v4-pro` does not);
- accepted formats are JPEG, PNG, GIF and WebP;
- limits: 32 MiB per base64 image, 48 MiB per request, 8192 px per side;
- the API can return empty content;
- error codes: 400, 401, 402, 408, 413, 422, 429, 500, 503, 504;
- non-streaming responses may contain blank keep-alive lines.

DeepSeek's API guides do **not** state its data retention or training policy.

## 2. What was removed (the OCR architecture is retired)

Removed from the code (still in git history):

- `image_inspector/ocr/` (the Tesseract C-API binding, segmentation, layout and normalisation), `pipeline/ocr_pipeline.py`;
- `image_inspector/quality/` (Phase 4 quality analysis) and `image_inspector/classify/` (Phase 5 rule classifier);
- `report/model.py`, `report/scores.py`, `bot/report_fa.py`, `bot/quality_fa.py` and `bot/classify_fa.py` (the Phase 6 OCR report);
- `models/MANIFEST.json`, `docker/fetch_verified.py`, `docker/build_tesseract.sh`, and the `fetch` and `tesseract` Docker stages with `/opt/tesseract`;
- `tools/` (the OCR, quality and classification benchmarks and the receipt probe);
- all OCR, quality and classification tests and fixtures;
- the settings `OCR_*`, `QUALITY_ENABLED` and `CLASSIFICATION_ENABLED`; exit code 7 (`E_OCR_UNAVAILABLE`); the error code `E_OCR_FAILED`.

PaddleOCR and PaddleOCR-VL were evaluated in scratch environments only and never added to
the repository or the image. `docs/phases/PHASE_3.md` to `PHASE_6.md` describe the
retired system and are kept as history only.

## 3. New flow

1. **Bot** (unchanged): access control, pre-checks, rate limit and queue, capped download into a private job directory.
2. **Worker** (`pipeline/vision_prep.py`, isolated process, unchanged containment):
   - decodes and validates the image (magic bytes, pixel limits, first frame only);
   - applies the EXIF rotation and strips metadata;
   - keeps the original resolution up to `VISION_MAX_SIDE` (default 4096; DeepSeek allows 8192), and otherwise downscales with LANCZOS;
   - writes `prepared.jpg` (quality `VISION_JPEG_QUALITY`, 4:4:4, ≤ 20 MiB, lowering the quality only if needed).
3. **Supervisor**: reads `prepared.jpg` (bounded, `O_NOFOLLOW`, exact size, JPEG signature), then deletes the job directory.
4. **Bot → DeepSeek** (`vision/client.py`): one request with the system prompt (`vision/prompt.py`) and the image.
   - Only 500, 503, 504 and network errors are retried, once, after 2 s.
   - The admission slot is held for the call.
5. **Answer** (`vision/client.py`): the model's reply is plain Persian text and is used as it is.
   - Only the API envelope (the Chat Completions JSON) is parsed; the answer text is not parsed, validated against a schema or rewritten, only trimmed.
   - An empty answer is an error. A reply cut at `DEEPSEEK_MAX_TOKENS` (`finish_reason: length`) is kept and marked as possibly incomplete.
6. **Rendering** (`bot/vision_fa.py`): the text is shown directly under a heading.
   - Lines, original digits, masks and the model's "unreadable" markers are kept exactly; there is no digit rewriting.
   - Bidi control characters are removed, and HTML is escaped, so the model's text is never markup.
   - Long answers are split at line boundaries into messages within Telegram's 4096-unit limit (`report/layout.py`).
   - Above 8 messages, the remaining text is not sent as messages; the full answer comes as `image-report.txt`.
   - `/settings` "attach text file" always adds that file.
   - Every report ends with the financial-safety disclaimer.
   - The "detail" and "uncertain list" settings have no effect on this free-text report.

### Free-text answers (2026-12-09 revision)

The first version used DeepSeek JSON mode with a strict field schema. Answers that did not
match it were rejected as `E_VISION_BAD_RESPONSE`, even when they held useful information.
At the owner's request, the answer is now free Persian text. The prompt (`vision/prompt.py`) asks the model to:

- report every readable piece of information, bank receipt fields first: bank, amount and currency, date, time, tracking and reference numbers, sender, recipient, source and destination cards, accounts, Sheba/IBAN, destination bank and description;
- then report all other visible text, without summarising details away;
- organise the answer clearly, with no fixed template;
- never invent or correct values, and never guess digits (an unreadable digit becomes `؟`);
- keep masks exactly as shown;
- mark unclear or partial values explicitly;
- never transcribe a CVV2, PIN or one-time code;
- never state that a receipt is genuine or that a transfer happened.

The removed module `vision/schema.py` provided local digit normalisation and the card and Sheba check-digit warnings; with free text, these no longer exist.

### HTTP 200 rejected as `E_VISION_BAD_RESPONSE` (fix, 2026-12-09)

**Production evidence** (correlation `979735f55baa0e26`): `vision_request` with `http_status=200` and `E_VISION_BAD_RESPONSE` after 17 s.

**Root cause:**

- `deepseek-flash` runs in **thinking mode by default**; the docs say "Thinking mode is enabled by default".
- In that mode the model writes its chain of thought to `message.reasoning_content`; `message.content` is documented as nullable.
- The request set `max_tokens=4096` and did not disable thinking. The reasoning could use the output budget and return `content` as null or empty, with `finish_reason: length`.
- The parser treated any non-string or blank `content` as a bad response. It logged nothing that would show which case occurred.
- Whether this exact path, or another shape, produced `979735f55baa0e26` cannot be proven from the old logs. The new `vision_response_shape` event records the shape of every 200 response, so the next occurrence is diagnosable.

**Fix:**

1. The request sends `"thinking": {"type": "disabled"}`. This is documented to take precedence over `reasoning_effort`. Reading an image needs no reasoning, and it also makes `temperature: 0` effective.
2. Parsing (`inspect_response`) follows the documented response contract:
   - Accepted: string `content`, or an array of text parts (accepted defensively). Extra and unknown fields are tolerated.
   - `content_filter` or a non-empty `refusal` → `E_VISION_REFUSED`.
   - `aborted`, `insufficient_system_resource`, or an `error` object in a 200 body → `E_VISION_UNAVAILABLE`.
   - Bad envelope (not UTF-8, not JSON, no choices, no message) → `E_VISION_BAD_RESPONSE`.
   - No usable answer (null, empty, non-text, reasoning only, tool calls only) → `E_VISION_BAD_RESPONSE`.
   - A non-empty answer cut by `length` is shown and marked as possibly incomplete.
3. Each 200 response logs `vision_response_shape` with these fields only:
   - `reason`;
   - top-level key count and unknown-key count;
   - `has_choices` and `choices_count`;
   - `has_message`;
   - `content_type` and `content_chars`;
   - `reasoning_chars` and `reasoning_units`;
   - `refusal_present`, `tool_calls_present` and `error_object`;
   - `finish_reason`.

   It never logs the content, the reasoning, the key, the image or the request.

## 4. Errors (Persian message, no fallback)

| Condition | Code |
|---|---|
| No key configured | `E_VISION_NOT_CONFIGURED` |
| 401 / 403 | `E_VISION_AUTH` |
| 402 (insufficient balance) | `E_VISION_BALANCE` |
| 429 | `E_VISION_RATE_LIMITED` |
| 408 / 504 / client timeout | `E_VISION_TIMEOUT` |
| connection error | `E_VISION_NETWORK` |
| 500 / 503 / other | `E_VISION_UNAVAILABLE` |
| 400 / 422 | `E_VISION_REJECTED` |
| 413 | `E_VISION_IMAGE_TOO_LARGE` |
| `finish_reason: content_filter` | `E_VISION_REFUSED` |
| empty answer; API envelope that is not valid Chat Completions JSON; response > 2 MiB | `E_VISION_BAD_RESPONSE` |

## 5. Security and privacy

- The API key is read from `DEEPSEEK_API_KEY` (env or `/run/secrets/deepseek_api_key`).
  - It is a `SecretStr`, so it is scrubbed from log output; it is sent only in the `Authorization` header.
  - It is never committed, never logged, and never part of `.env.example` (an empty placeholder).
- Logs: the `vision_request` event carries only:
  - the outcome code, HTTP status and attempt;
  - the image size in KiB, the input and output token counts, and the duration.
  It never carries image content, extracted values, the prompt or the response.
- **Images now leave the server**: bank receipts and cards are sent to DeepSeek, an external processor. `/help` says so.
- Financial safety: the prompt and the report say the result is unverified. The bot has no code path that verifies, authorises or creates anything.
- **Planned change (2026-12-09).** Today nothing from the image or the answer is stored. When
  Phase 7 is accepted (decision D2 and Q1–Q12 approved), images and results will be stored
  encrypted per user: the exact original with its metadata (never shown), a byte-exact
  pass-1 text, a 30-day Recently Deleted, immediate delete-all, and backups that expire within
  7 days and cannot restore deleted content. `/help` is updated in the same change. See
  [CATEGORIZATION_PLAN.md](CATEGORIZATION_PLAN.md) §7–§8.
- **Known gap for Phase 7 — closed in P7 (pending acceptance):** the parser now keeps the
  answer exactly as received; trimming happens only in the presentation layer, and the
  stored pass-1 text is byte-exact (tests in `tests/test_secure_storage.py`,
  `tests/test_vision.py`). Storage stays off unless `STORAGE_ENABLED=true`, which
  production refuses until P15. See [PHASE_7.md](PHASE_7.md).

## 6. Configuration and deployment

New settings (see `docs/CONFIGURATION.md`):

- `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL` and `DEEPSEEK_MODEL`;
- `DEEPSEEK_TIMEOUT_SECONDS` and `DEEPSEEK_MAX_TOKENS`;
- `VISION_MAX_SIDE` and `VISION_JPEG_QUALITY`.

The startup event logs `deepseek_api_key_configured` (true or false), never the key.
The container now needs outbound HTTPS to `api.deepseek.com` in addition to Telegram. The
database and the `bot-data` volume are unchanged; no migration is needed.

## 7. Checks performed

These are minimal checks only, as instructed; no benchmark or accuracy evaluation was run:

- ruff, mypy (strict) and pytest (the HTTP call is faked; no real API request);
- the dependency lock check;
- the Docker runtime build and `--self-check`.

The results are in the commit and in the final report.

## 8. Acceptance checklist (Phase 6 superseded; owner decision Q12, 2026-12-09)

Phase 6 is recorded as superseded by this migration. The migration is **implemented, not
accepted**. Final acceptance needs every item below, with the real Telegram test documented
by the owner:

- [x] Full test gate green on the branch (779 passed, 2 skipped: no Docker daemon; one
      permission test skipped as root), recorded at commit `28ed515` and re-run at `6f1ecdb`.
- [ ] `--self-check` passes in the image that is deployed.
- [x] No OCR engine, model, quality or classification code left in the code or image.
- [x] The provider name is absent from every Telegram reply («پردازشگر تصویر»), with a
      regression test.
- [x] Content-free HTTP 200 response diagnostics (`vision_response_shape`).
- [ ] **Owner's real Telegram test**, documented here: date, deployed commit, number and kinds
      of images (receipt, card, other), whether each reply arrived, any error codes with
      correlation IDs. No image content or financial values are written here.
- [ ] Owner's acceptance statement.

No real request to the processor has been made from this development environment, and this
session has not deployed anything.

