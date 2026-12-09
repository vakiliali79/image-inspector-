# Phase 6 — Intelligent Report Engine: Plan and Implementation Notes

> **RETIRED (2026-12-09).** This document describes the local OCR system, which was removed
> by the DeepSeek migration ([DEEPSEEK_MIGRATION.md](DEEPSEEK_MIGRATION.md)). It is kept as
> history only; none of the code, settings or Docker stages it describes exist any more.

Status: **superseded by the DeepSeek migration** (owner decision Q12, 2026-12-09). It was
implemented and never accepted; final acceptance of the replacement depends on the owner's
documented real Telegram test (`DEEPSEEK_MIGRATION.md` §8). Original status line: implemented; awaiting the owner's review. Branch
`ccr-e53f2e54-nn9xuh` starts from the Phase 5 acceptance commit `3ac1482`. Before work
began, that commit matched `origin/ccr-e53f2e54-nn9xuh` and the tree was clean. Nothing
is merged into `main` or deployed. Phase 7 is not started.

Contents:
- §0 plan
- §1 what was built
- §2 scores
- §3 report structure, formatting, splitting and the TXT
- §4 failure handling and integration
- §5 tests and measurements
- §6 limitations and open items
- §7 privacy and financial safety
- §8 acceptance status

## 0. Plan (written before implementation)

**Inputs reviewed**
- ROADMAP Phase 0 and Phase 6.
- ACCEPTANCE_CRITERIA Phase 6.
- REQUIREMENTS FR-REP and FR-BOT-03.
- ARCHITECTURE §6.3–§6.4, §9 and §10.
- TD-12, TD-13, TD-14 and TD-16.
- The Phase 3 to 5 result schemas and their acceptance records (PHASE_4.md §9, PHASE_5.md §9).
- The current bot reply code (`messages_fa.ocr_result`, `quality_fa`, `classify_fa`) and the Phase 2 user settings.

**Scope confirmed from the owner's Phase 6 message**
- A quality score from 0 to 100 and an estimated readability score, each with its reasons.
- A summary of quality problems and practical suggestions.
- The full extracted OCR text, in the original order.
- Uncertain and unreadable parts.
- The image type, worded as an estimate.
- An explanation whenever a stage did not run.
- Persian wording, ASCII digits, safe Telegram HTML and deterministic splitting.
- A UTF-8 `.txt` file when the report is too long.
- Typed data, separate from the OCR, quality and classification stages.
- No persistence and no content in logs.
- No financial meaning.

**Out of scope**
- Phase 7: a real-world test campaign, profiling, and threshold recalibration.
- Any change to the OCR, quality or classification algorithms or their schemas.
- New dependencies.
- Deployment.

**Already done in Phase 3**
- The `text_norm` builder (rules N1–N5).
- Separation of raw and normalised text (TD-12, TD-13).
- Phase 6 reuses both unchanged.

## 1. What was built

All of it is pure Python 3.12 and the standard library. There are no new dependencies, and `uv.lock` is unchanged.

| File | Role |
|---|---|
| `image_inspector/report/scores.py` | The quality score and the readability score, each with up to 3 factors (§2). |
| `image_inspector/report/model.py` | The typed `Report`, built by `build_report(...)` from the stage results, which it never modifies. It holds the extracted text as typed `TextLine`/`Part` values (word, low-confidence word, or unreadable run), taken from each word's `text_norm`. Bidi controls are removed from this presentation copy only. |
| `image_inspector/report/layout.py` | Language-neutral layout: `Line` (text plus style). It escapes HTML, applies the final ASCII-digit pass (TD-12), splits messages deterministically by UTF-16 length, and builds the UTF-8 TXT. |
| `image_inspector/bot/report_fa.py` | The Persian renderer: section order, wording, short and full detail, the uncertain-text marks, and the choice between messages and messages plus TXT. It reuses the accepted Phase 4 and Phase 5 wording (`quality_fa`, `classify_fa`) unchanged. |
| `image_inspector/bot/handlers.py` | Reads the user's settings and builds the report. It sends HTML messages and, when needed, the TXT as a Telegram document built in memory. It falls back to the Phase 5 reply if the report fails (§4). It logs `report_built` and `report_failed`. |
| `image_inspector/bot/messages_fa.py` | The `/settings` title now says the settings apply to later reports. Before, it said they were "saved for later versions". |
| `tests/support/fake_telegram.py` | Supports `SendDocument`. The file is held in memory for assertions only. |

## 2. Scores

Both scores are heuristics labelled **تخمینی** (estimate). They are not probabilities, and they are not measured accuracy. The report says so, and it says that OCR confidence does not mean the text is correct. Both are integers clamped to 0–100.

**Quality score**
- It starts at 100. Each reported quality issue subtracts a penalty based on its Phase 4 severity: low 5, medium 15, high 30, critical 60.
- A "possible" issue costs half of that.
- A detected `blank_image` costs 100.
- When the quality stage is disabled or failed, the report says "not computed" and gives the reason. It never shows 100 in that case.

**Readability score**
- It is computed only when OCR found text. Otherwise the report says "not computed (no text found / OCR disabled)".
- It starts at 100 and subtracts:
  - 50 × (1 − mean OCR confidence);
  - 30 × (1 − share of confident lines);
  - 20 × the unreadable fraction (unreadable regions ÷ (lines + unrecognised regions), capped at 1);
  - half the penalty of each text-related quality issue: blur, exposure, contrast, resolution, small text, glare, cut-off text or page edge, JPEG quality. Rotation and skew are excluded, because OCR corrects for them.
- A failed quality stage adds no penalty. Nothing is invented.

**Factors.** Each score lists up to 3 factors, largest first. Ties keep the order of the stage result, and factors under 1 point are not shown. Each factor shows the points it cost.

**Deviation from ARCHITECTURE §9.** §9 proposes calibrated piecewise-linear penalties per metric. Phase 4 already turns each metric into an issue with a severity and a detected or possible status, and its thresholds were accepted by the owner. Building the score from those severities keeps the two consistent: no score can drop for a problem the report does not list. It also avoids a second, uncalibrated set of thresholds. The weights are constants in `scores.py` and have **not** been calibrated on real photos. Calibration is Phase 7 work.

## 3. Report structure, formatting, splitting and the TXT

**Section order.** Empty sections are left out, and sections are separated by a blank line.
1. Status line: text found, no text, or OCR disabled.
2. 📊 Scores (estimate), with factors and the estimate note.
3. 🔤 OCR summary.
   - Short: lines, words and mean confidence.
   - Full: also the minimum confidence, low-confidence lines and unreadable regions.
   - Rotation and truncation notes.
4. 🖼 Quality problems.
   - Short: a count line, then one line per issue with its severity. A possible issue is marked "قطعی نیست" (not certain).
   - Full: the accepted Phase 4 section unchanged, with explanation, heuristic confidence and suggestion per issue.
5. 💡 Suggestions. Short only, de-duplicated. In the full report each suggestion sits under its issue.
6. 🏷 Image type: the accepted Phase 5 section, worded as an estimate with its disclaimer. "Unknown" and "failed" are stated as such.
7. ⚠️ Uncertain parts.
   - The number of uncertain lines and where the unreadable regions are, as words (top/bottom, left/right), never pixels.
   - Full detail with the "low-confidence list" setting on: up to 20 uncertain lines.
8. 📎 Image facts: format, size and metadata. Shown at both detail levels, as in the Phase 5 reply.
9. 🔒 Safety line: the report is informational only. It approves, creates and records no transaction, payment or document, and it is not financial evidence or authorisation.
10. 📝 Extracted text. A legend line comes first, then every OCR line in order, with a blank line between OCR blocks. Low-confidence words carry `(?)`, and unreadable words or lines show `[ناخوانا]`. Nothing is guessed.

**Text integrity**
- The extracted text is the presentation copy of `text_norm`.
- `text_raw` is never read for display and never changed.
- The report keeps references to the frozen stage results. A test compares `to_json()` before and after rendering.
- The only changes to the copy:
  - removal of bidi controls and directional marks (U+200E, U+200F, U+061C, U+202A–U+202E, U+2066–U+2069);
  - the final digit pass (a no-op on `text_norm`, which N1 already normalised);
  - HTML escaping in messages.

**Digits.** Every rendered line passes through `normalize_digits` (TD-12). Scores, percentages, counts, dates and OCR text are all ASCII 0–9 in the messages and the TXT. The exception is the raw section at the end of the TXT, which is `text_raw` verbatim (§3, TXT). Rule N2 in `text_norm` already turns Arabic thousands and decimal separators into ASCII, so `۲٬۵۰۰٬۰۰۰` is shown as `2,500,000`. ARCHITECTURE §10 proposes a single `fmt_num()` helper. Instead, numbers are formatted with `str`/`round`, and the final pass guarantees ASCII. The effect is the same, and it is tested on every snapshot.

**Telegram HTML**
- Messages use `parse_mode="HTML"`.
- All text is escaped (`&`, `<`, `>`).
- The only tag produced is `<b>`, around a whole heading line.
- OCR text such as `<b>&amp;</b>` is shown literally.

**Splitting** (deterministic)
- Messages are filled line by line up to 4000 UTF-16 code units of HTML source. Telegram's limit is 4096 characters of parsed text, and the source is never shorter.
- A line that is too long is split at spaces, and a single word that is too long is split by character.
- Splitting happens before escaping, so an entity and a `<b>…</b>` pair are never cut.
- No message starts or ends with blank lines.

**TXT**
- If the full report needs **more than 3 messages**, the bot sends the report without the extracted text, plus a note naming the attachment. The **whole report including the text** then goes as `image-report.txt`.
- With the `attach_txt` setting on, the TXT is always attached, alongside the normal messages.
- The file is UTF-8 without a BOM, uses `\n` line ends, has no markup, and has ASCII digits.
- It is built in memory (`BufferedInputFile`) and never written to disk. The file name is fixed and never taken from user content.
- **OCR text sections (owner decision, 2026-12-09).** The file ends with two verbatim sections, always in this order, after the report and its marked "📝" text:
  1. `Normalized OCR Text (text_norm)`: each OCR line's `text_norm`, exactly as the OCR stage produced it.
  2. `Raw OCR Text (text_raw)`: each OCR line's `text_raw`, **unchanged**: no digit pass, no normalisation, no bidi stripping, no escaping, no `(?)` or `[ناخوانا]` marks. Unreadable and low-confidence lines are included with whatever OCR returned for them.
- Section layout:
  - each section opens with a 40-character `=` rule, its English title, a one-line Persian description, a `lines: N` line (or `lines: 0 (no text found)` / `lines: 0 (OCR did not run)`) and a 40-character `-` rule;
  - then exactly one output line per OCR line, in reading order;
  - the file ends with a rule and `End of Raw OCR Text (text_raw)`, so nothing after the raw text can trim it.
- The sections are written by `to_txt(..., verbatim=...)`, which adds the lines without any processing. They are encoded as strict UTF-8: a character is either written as it is or the report fails and the Phase 5 reply is sent. Nothing is ever replaced. The OCR engine already decodes its output with `errors="replace"`, so `text_raw` is always valid Unicode.
- **Size safeguard.** The Bot API allows documents up to 50 MB, and OCR output is capped (400 lines, 20,000 raw characters), so a real file is a few hundred KB at most. If the file would still exceed `TXT_MAX_BYTES` (5 MiB), both sections are left out **whole**, never cut part-way, and the file says so. If sending the document fails, the messages are still delivered (§4).
- The Telegram messages are unchanged by this: the sections exist only in the TXT.

**User settings** (Phase 2 `/settings`, now applied)
- `detail` (short, the default, or full).
- `attach_txt`.
- `low_conf_list`: lists uncertain lines in the full report.
- If storage is unavailable, the defaults are used.

**Mobile.** Lines are short, there are no tables, emoji section markers are used, and positions are given in words. Whether it reads well on real phones is the open manual test (§6).

**Directional marks.** **None are inserted.** TD-16 makes the choice depend on the manual rendering test on real Telegram clients, which has not been done (§6). The messages, the report part of the TXT and the normalised section never contain bidi controls added by the report, and this is tested. The **raw section is the one deliberate exception**: it holds `text_raw` exactly, including any Persian digits and directional characters the OCR engine returned.

**Visible change from Phase 5.** The default "short" reply now shows one line per quality issue, plus suggestions, instead of the full Phase 4 blocks. The full blocks appear with `detail = full`. The OCR-disabled reply (`fa.result`) is unchanged.

## 4. Failure handling and integration

- `build_report` and `render` run in the bot process, after the worker has returned its frozen results.
- If either raises, the bot logs `report_failed` with the exception type only. It then sends the accepted Phase 5 plain-text reply (`fa.ocr_result`), built from the same unchanged results. A test makes `render` raise and checks the fallback, the unchanged OCR result, and the log.
- A stage that did not run or failed is stated in the report and never shown as a finding:
  - quality: disabled or failed;
  - classification: failed or unknown;
  - OCR: disabled or no text.
- If the TXT document cannot be sent, the messages are still delivered (`_safe`).
- New log events carry declared fields only:
  - `report_built` with `detail` (short or full), `messages` (an integer) and `txt` (none, long or requested);
  - `report_failed` with `error_type`.
- No text, score, label or file name is logged.

## 5. Tests and measurements

**New tests (88)**
- `tests/test_report_scores.py` (14):
  - missing and failed stages;
  - penalties for detected and possible issues;
  - blank image, clamping, top-3 stable factors, monotonic behaviour;
  - readability not computed without OCR or text, and its drop with uncertain or unreadable text;
  - text-issue share; bounds.
- `tests/test_report_layout.py` (15):
  - escaping, and the heading as the only markup;
  - ASCII digits in HTML and TXT;
  - UTF-16 length;
  - split boundary exactly at the limit (20/21/22/23);
  - over-long line and word, entities never cut, balanced heading tags;
  - determinism, and every word in order, on 600 lines (> 3 messages);
  - TXT without BOM or markup.
- `tests/test_report_fa.py` (40):
  - 6 snapshots: document, photo without text and severely degraded image, each in short and full (`tests/fixtures/report/`);
  - scores, estimate note, safety line and ASCII digits in every scenario;
  - section order;
  - Persian digits in OCR text, shown as ASCII;
  - text order equal to `text_norm`, including a code-point equality test with ZWNJ, English, `۱۲٫۵٪` and `A&B`;
  - stage results unchanged and `text_raw` kept with its Persian digits;
  - bidi controls removed from the copy only;
  - markup in OCR text escaped;
  - uncertain and unreadable marks, never guessed, and the uncertain-list setting;
  - unknown classification not presented as a type;
  - missing, failed and disabled stages explained;
  - no text, OCR disabled, rotation note, possible issue not asserted, suggestions;
  - long report giving summary plus full TXT;
  - **TXT threshold**: found by bisection, exactly 3 messages gives no TXT and one more line gives the TXT;
  - `attach_txt`; determinism;
  - nothing written to disk;
  - static checks that the report modules import no I/O, network, storage, logging or bot API, and contain no transaction calls.
- `tests/test_report_txt_sources.py` (10), the two OCR text sections:
  - both sections present, labelled once each, in order: report, marked text, `text_norm`, `text_raw`, end marker; strict layout check (`tests/support/report_txt.py`);
  - **exact raw preservation**: the file's last bytes equal the expected raw section encoded as UTF-8, and the parsed lines equal `text_raw` character for character. The test text includes Persian digits and separators, RLM/LRM, embedding and isolate controls, ZWNJ, kashida, a diacritic, Arabic Yeh/Kaf, `<b>&amp;</b>`, literal `(?)` and `[ناخوانا]`, an emoji and U+2028;
  - low-confidence and unreadable lines: no marks added, raw text given;
  - `text_norm` section equal to `text_norm`; where the pipeline rules applied, the two sections differ;
  - messages unchanged and the report part identical to the file without sections;
  - inputs unchanged; deterministic output;
  - empty text; OCR disabled;
  - mixed Persian and English lines;
  - long (400-line) report;
  - over-size file: both sections left out whole.
- `tests/test_bot_report.py` (9):
  - HTML reply, logs with no content (a card number and Persian text checked);
  - full and `attach_txt` settings, TXT document content;
  - long report with ≤ 3 messages each ≤ 4096 plus the TXT;
  - fallback on report failure;
  - storage error giving the defaults;
  - document send failure;
  - OCR-disabled reply unchanged;
  - nothing persisted: no `.txt` on disk, no content in any file under the test root, no job directories left;
  - the document Telegram receives carries the exact `text_raw` (Persian digits kept) and `text_norm` sections; logs and files hold none of it.

**Regression**
- All earlier bot, OCR, quality and classification tests pass unchanged, including the real-engine worker test. That test exposed that the short report had dropped the image facts. They are now shown at both detail levels.
- Only the `/settings` title constant changed.

**Results** (2026-12-09):
- `make check` (lock check, ruff, ruff format, mypy strict, pytest with coverage), with the real Tesseract engine and Docker available: **1240 passed, 1 skipped**. The skip is a permission test that root bypasses.
- Without the OCR engine: **1216 passed, 25 skipped**. The skips are the real-engine tests.
- Coverage: report package 99–100 %, `report_fa.py` 96 %, total 92 %.
- These figures include the TXT OCR text sections (2026-12-09).
- ruff, ruff format and mypy strict: clean.
- Docker image and container results: §8.

**Measured render time** (this development container, 4 vCPU, x86_64, 30 runs, `render` only):
- One-message reports: median 0.4–0.5 ms.
- A 400-line OCR result (the Phase 3 line cap): median 8 ms. It gives 1 summary message and a 35 KB TXT.

These are development-machine figures, not VPS figures.

## 6. Limitations and open items

1. **The manual Telegram rendering test has not been done.** It requires the owner's real clients (Android, iOS, Desktop, Web; at least 2), so no directional marks are inserted. Mixed Persian and Latin lines, such as a line starting with a number or an English word, may display with a client-dependent base direction. This acceptance criterion is open.
2. **The scores are not calibrated.** The weights are fixed constants. Synthetic tests prove only that the scores are bounded, deterministic and monotonic; they do not prove they match human judgement. Calibration on real images is Phase 7.
3. **Raw text in the TXT** (owner decision, 2026-12-09). The verbatim `text_raw` section can contain Persian or Arabic-Indic digits, directional control characters and invisible characters exactly as OCR returned them. Text editors may display such lines in surprising ways; the characters themselves are correct. A raw line that contains a line-separator character other than `\n` (for example U+2028) is still one OCR line, but some editors show it as two.
4. **The full report keeps the accepted Phase 4 summary wording** exactly, including "0 مشکل و 1 مورد احتمالی" (0 problems and 1 possible issue) when only possible issues exist. The short report says "1 مورد احتمالی" (1 possible issue).
5. **Truncated OCR.** Phase 3 caps OCR at 400 lines. Above that the report says the text was cut, and the TXT holds only what OCR returned.
6. **The TXT threshold is a message count (> 3), not a character count.** It is deterministic and tested at the boundary.
7. **Telegram's limit is enforced conservatively** on HTML source length, so a message can be up to about 2–3 % shorter than strictly necessary.
8. The visible default reply changed from Phase 5 (§3, "Visible change"). The OCR, quality and classification results and behaviour are unchanged.

9. **Real-receipt failure (reported 2026-12-09)**, investigated in `docs/phases/phase6/REAL_RECEIPT_INVESTIGATION.md`. Findings:
   - The readability score double-counts quality penalties and gives 0 to a partly readable receipt. It also gives 53 to a near-total segmentation failure.
   - The quality penalties are additive across related defects.
   - Both need a redesign validated on real images before Phase 6 can be accepted.
   - Root causes in accepted phases are also documented there and proposed for authorisation:
     - handwriting classification triggered by OCR failure (Phase 5);
     - glare logic (Phase 4);
     - a dark-border segmentation failure (Phase 3);
     - photo-variant logging (Phase 2).

## 7. Privacy and financial safety

**Persistence**
- Images, OCR text and reports are not stored.
- The report exists only in memory while the reply is sent.
- The TXT, including both OCR text sections, is sent from memory; tests check that no `.txt` file is created.
- Tests also check that the card number and Persian test text appear in no file under the test root.

**Logging**
- Logs hold counts and enums only.
- A test feeds a card-like number and Persian text and checks they are absent from the logs, together with score words and the label. Another checks the same, plus the raw section title, after sending a TXT with both sections.

**Financial safety**
- The report modules import nothing that can store, send or call a service, and this is checked statically.
- The project contains no transaction code.
- Every report states that scores, image type and text approve, create and record nothing, and are not financial evidence or authorisation.
- The classification and quality wording from Phases 4 and 5 keeps its own disclaimers.
- Any financial posting stays subject to separate business-rule validation and explicit confirmation by an authorised person, outside this bot.

## 8. Acceptance status (ACCEPTANCE_CRITERIA, Phase 6)

Awaiting the owner's review. The status of each criterion is recorded in ACCEPTANCE_CRITERIA.md.

**Met by tests**
- Bounded, deterministic, monotonic scores.
- Readability N/A without text.
- Factors.
- ASCII digits everywhere except the verbatim raw section (owner decision).
- Text-representation rules (Phase 3 tests plus the new code-point test).
- No bidi controls in the extracted text, the report part of the TXT or the normalised section; the raw section keeps them verbatim.
- Escaping.
- The 4096 limit and the TXT threshold.
- Uncertain marks and the confidence wording.
- Snapshots.

**Not met**
- The manual rendering test.
- Template marks chosen from that test.

Docker results (2026-12-09, this development container):
- The images were rebuilt after the TXT OCR text sections were added, from the same code as the commit; only documentation changed after the build.
- Images `image-inspector:phase6` (314 MB) and `image-inspector:phase6-test` (472 MB) built.
- The container test suite (`--network none --read-only`): **1117 passed, 2 skipped**.
  - The Docker CLI is absent inside the container.
  - One permission test needs root.
  - The report tests run inside it: 90 selected with `-k report`, all passed.
- The containment test against `image-inspector:phase6-test`: **2 passed**.
- The production-style `--self-check` (read-only, no network, `--cap-drop ALL`, 1 GB, 2 CPUs): **exit 0**, and the token was absent from the output.
- The self-check exercises OCR, quality and classification; it does not render a report.
