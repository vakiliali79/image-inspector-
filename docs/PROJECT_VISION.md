# Image Inspector — Project Vision

> **Superseded in part (2026-12-09): DeepSeek migration.** The local OCR system (Tesseract,
> image-quality analysis, rule-based classification, the OCR report) is **retired** and has been
> removed from the code. Every image is now analysed by the external DeepSeek vision API
> (`deepseek-flash`), with no OCR and no fallback. Wherever this document describes local-only
> processing, "no paid AI APIs", OCR engines, OCR models or OCR settings, that text is
> history only. The current design is in
> [phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md).

Status: Phase 0 (planning, revision 1). No application code exists yet.
Date: 2026-12-06

## 1. One-line summary

Image Inspector is a self-hosted Telegram bot. It takes any image, inspects it on the owner's own VPS with free, open-source models, and returns an honest Persian report. The report covers what the image is, what text it contains, which parts are readable or unreadable, what is technically wrong with the image, and how to take a better one.

## 2. Problem

People often photograph documents, receipts, IDs, screens and notes, and need to know two things:

1. What does the image actually say? (text extraction)
2. Is this image good enough? (quality and readability check, for example before sending it to an office, a bank or an archive)

Existing OCR bots mostly dump text. They do not:

- say which words they are unsure about,
- explain *why* an image is hard to read (blur, glare, skew, cropping),
- support Persian RTL text well,
- keep images private (most depend on paid cloud APIs).

## 3. Product promise

| Promise | Meaning |
|---|---|
| **Inspector, not just OCR** | Every report combines image type, text, quality problems, readability and advice. |
| **Honest** | It never invents words. Uncertain text is marked as uncertain. Scores are labelled as estimates. |
| **Persian-first** | Persian UI, RTL-aware reading order, Persian + English OCR, ASCII digits (0-9) in every number shown. |
| **Private** | Images and extracted text are processed in temporary storage and deleted. Nothing is sent to third-party AI services. Only pseudonymous, non-content usage counters are kept, for limited periods, and users can delete them. |
| **Free to run** | No paid APIs. CPU-only inference on the owner's VPS. |

> **Planned change (2026-12-09).** The "Private" and "Free to run" principles above are already
> superseded in part by the DeepSeek migration (an external, paid image processor). When
> Phase 7 is accepted, "Private" becomes: encrypted, per-user, user-deletable storage of
> images and results, 30-day Recently Deleted, immediate delete-all, no public URLs. See
> [phases/CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) §7, §8 and §16.
> The storage is implemented in P7 on the development branch (off by default, refused in
> production until P15) and awaits acceptance: [phases/PHASE_7.md](phases/PHASE_7.md).

## 4. Target users

- Persian-speaking individuals who need to digitise or check document photos.
- Small offices checking whether scans and photos are legible before submission.
- The VPS owner and invited users. Whether the bot is public or private is an open question (see §8).

## 5. Core user journey

1. The user sends `/start` and receives a Persian explanation of what the bot does.
2. The user sends a photo, or an image as a *file* (recommended: Telegram compresses photos).
3. The bot validates the file (type, size, dimensions) and shows a processing status.
4. The local pipeline runs: preprocessing → quality analysis → OCR → classification → scoring → report.
5. The bot sends a Persian report. If the extracted text is long, it also sends a `.txt` attachment.
6. Temporary files are deleted, whether processing succeeded or failed.

## 6. What the report contains

- **Image type** (for example document, receipt, screenshot, photo), with a confidence value.
- **Scores (estimates)**: overall quality 0-100 and text readability 0-100.
- **OCR summary**: line count, mean and minimum OCR confidence, number of low-confidence regions.
- **Extracted text**, in its original language, in reading order. Uncertain segments are visibly marked.
- **Problems found**: name, severity, affected region, confidence, and a concrete suggestion for each.
- **Improvement advice**: for example "retake without flash", "hold the phone parallel to the page", "send as a file instead of as a photo".

## 7. Explicit non-goals (for v1)

- No translation of extracted text.
- No paid AI or cloud OCR APIs at runtime, ever.
- No permanent storage of images or OCR text by default.
- No identity verification, forgery detection or authenticity judgement. The bot can read an ID document; it does not certify it.
- No claim of detailed scene understanding (for example "this is a 2019 Toyota") beyond what the chosen models support.
- No multi-page PDF processing in v1 (a candidate for later).
- No GPU requirement.

## 8. Open questions for the product owner

These decide model tiers and deployment. Answers are needed before Phase 1 is finalised.

1. **VPS specs**: CPU model and vCPU count, AVX/AVX2 support, CPU architecture (x86_64 or ARM), RAM, free disk, operating system, and whether Docker is already installed.
2. **VPS location and network**: can the VPS reach `api.telegram.org` directly? If the VPS is in a region where Telegram is filtered, a proxy or a different VPS is required. Can it download from GitHub, PyPI, Docker Hub and Hugging Face/Paddle model hosts?
3. **Other services on the VPS**: what already runs there? We must not disturb it, and need to know the RAM/CPU budget left for this bot.
4. **Audience**: private (allow-list of Telegram user IDs) or public? This decides rate limits and abuse protection.
5. **Expected load**: roughly how many images per day, and how many at the same time?
6. **Handwriting expectations**: free CPU models are weak on Persian handwriting. Is "best effort, clearly marked as low confidence" acceptable?
7. **Maximum file size**: the Telegram cloud Bot API allows bots to download files up to 20 MB. Is that enough, or is a self-hosted Bot API server wanted?
8. **Stats and retention**: is it acceptable to keep *pseudonymous* statistics in SQLite (per-user counters keyed by a secret-key HMAC of the Telegram ID, which the key holder could re-link to the user; plus global counts with no user key; never content)? Are the proposed retention periods acceptable (events 30 days, per-user daily usage 90 days, settings until deleted or 365 days inactive, global stats 365 days, logs 14 days, backups 7 days)?
9. **Arabic vs Persian letters**: should the normalised text (`text_norm`) convert Arabic `ي`/`ك` to Persian `ی`/`ک` (rule N4)? It is off until you decide. The raw OCR output is never changed either way.
10. **Raw text in the TXT file**: should the TXT attachment also include a clearly labelled raw OCR section (which may contain Persian digits), or only the normalised text? Proposed default: normalised only.
11. **Separators and percent sign**: in `text_norm`, convert `٫`→`.`, `٬`→`,` and `٪`→`%` (rules N2/N3)? Proposed default: yes.

## 9. Success definition

The project succeeds when, on the owner's VPS and within its resource budget, the bot:

- reliably extracts clear printed Persian and English text, in the right reading order;
- flags unclear text instead of guessing;
- explains image quality problems in a way a non-technical user can act on;
- leaves no image or text behind after processing;
- passes the acceptance criteria in `ACCEPTANCE_CRITERIA.md` for all eight phases.
