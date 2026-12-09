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
| Format | OpenAI-compatible Chat Completions, non-streaming, `response_format: json_object`, `temperature: 0` |
| Image | one `image_url` block, `data:image/jpeg;base64,…`, `detail: "high"` |
| Routing | none: every accepted image goes to this one model |
| OCR | none, before or after |
| Fallback | none: no OCR fallback, no other provider |

These DeepSeek API facts were checked in the official guide
(https://api-docs.deepseek.com/guides/vision/) on 2026-12-09:

- `deepseek-flash` accepts images (`deepseek-v4-pro` does not);
- accepted formats are JPEG, PNG, GIF and WebP;
- limits: 32 MiB per base64 image, 48 MiB per request, 8192 px per side;
- JSON mode needs the word "json" and an example in the prompt, and can return empty content;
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
5. **Validation** (`vision/schema.py`): strict pydantic schema. In post-processing, nothing is invented or corrected:
   - `normalized` is recomputed locally from `raw`: Persian and Arabic-Indic digits become ASCII, separators are dropped, `*` masks are kept; Sheba is `IR` + digits.
   - Missing `raw` becomes `unreadable` or `absent`; text marked `absent` or `unreadable` becomes `partial`; any mask makes the field `masked`.
   - Luhn (16-digit cards) and ISO 13616 (Sheba) checks only add a warning; the value is shown unchanged.
6. **Rendering** (`bot/vision_fa.py`): a Persian HTML report.
   - Each value is shown normalised, with the original text on a `raw` line, which gets no digit pass.
   - Status labels are shown for partial, masked and unreadable values; low-confidence and uncertain fields are listed.
   - If the image shows a CVV2, only a warning is given; the code is never read.
   - Every report ends with the financial-safety disclaimer.
   - In full detail, the report adds the visible text.
   - Optional attachments: `image-report.txt` and `image-report.json` (the structured result, with `"unverified": true`).

Fields extracted:

- bank;
- transaction type and status text;
- amount and currency;
- date and time;
- tracking and reference numbers;
- sender and recipient;
- source and destination card, account and Sheba;
- destination bank and description;
- for cards: number, holder, bank, expiry, account and Sheba;
- other labelled fields, the visible text, uncertain fields, image readability and notes.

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
| empty, truncated, non-JSON or schema-invalid answer; response > 2 MiB | `E_VISION_BAD_RESPONSE` |

## 5. Security and privacy

- The API key is read from `DEEPSEEK_API_KEY` (env or `/run/secrets/deepseek_api_key`).
  - It is a `SecretStr`, so it is scrubbed from log output; it is sent only in the `Authorization` header.
  - It is never committed, never logged, and never part of `.env.example` (an empty placeholder).
- Logs: the `vision_request` event carries only:
  - the outcome code, HTTP status and attempt;
  - the image size in KiB, the input and output token counts, and the duration.
  It never carries image content, extracted values, the prompt or the response.
- **Images now leave the server**: bank receipts and cards are sent to DeepSeek, an external processor. `/help` says so.
- Financial safety: the prompt, the report and the JSON say the result is unverified. The bot has no code path that verifies, authorises or creates anything.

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
