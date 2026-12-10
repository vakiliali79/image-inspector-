# Export format reference (P12, schema version 1)

An export is one ZIP file (`image-inspector-export-YYYYMMDD-HHMM.zip`). Specification:
`CATEGORIZATION_PLAN.md` §22. Routes: `API.md` §11.

## Files

| File | Present | Content |
|---|---|---|
| `records.json` | always | The structured export (below). UTF-8, not escaped. Every stored string exactly as stored. |
| `images.csv`, `receipts.csv`, `transactions.csv`, `cards.csv`, `accounts.csv`, `fields.csv` | always (header only when empty) | One row per entity. |
| `usage.csv` | part `usage` | One row per processor request. |
| `images/img-N.<ext>` | part `images` | The stored metadata-free copy (the "prepared" derivative). |
| `images/original/img-N.<ext>` | part `originals` | The exact uploaded bytes, which may contain location, device and capture-time metadata. Only after the warning and the confirmation. |
| `README_FA.txt` | always | Persian explanation: the CSV treatment, the masking, the disclaimer, and the notice that the file is outside the application's control after download. |
| `manifest.json` | always | Export time, selection description (with the search text included only as `has_query`), parts, schema version, identifier form, counts, the CSV treatment, and the SHA-256 and size of every other file. |

## CSV conventions

- UTF-8 **with BOM** and CRLF line ends, so spreadsheet applications show Persian text
  correctly. Values are as stored: Persian and Arabic digits in extracted values are not
  converted. Numbers the application produces (counts, versions, token counts) are ASCII.
- **Formula neutralisation, in the CSV only.** A cell starting with `=`, `+`, `@`, a tab,
  a carriage return, or `-` not followed by a digit gets a `'` prefix. `records.json` holds
  the exact value.
- AI and user values are separate columns, never merged:
  - `ai_value`: the first stored version (`ai_pass2`);
  - `user_value`: the current value, only if the user set it;
  - `effective_value`: the current value;
  - `source`: the source of the current value (`ai_pass2`, `validation`, `user`).
- Multi-valued cells (categories, findings) are joined with `;`.

## Identifier masking

Card numbers, account numbers and IBANs are masked unless the user ticked «شامل شماره‌های
کامل» (`full_numbers`). This covers the fields `card_number`, `account_number` and `iban`,
plus any field whose name contains card, account, iban, sheba or shaba. Masking replaces
every digit except the last four with `*`; other characters stay. It applies to these
fields' values in JSON and CSV: AI, user and effective values, versions, and audit values.
Raw pass-1 text and pass-2 corrected text are not masked. They appear only when the `raw`
or `corrected` part is selected, and then exactly as stored. `identifier_form` (`masked` or
`full`) and `manifest.json`'s `identifiers` say which form the export uses.

## `records.json`

```json
{
  "schema_version": 1,
  "exported_at": "2026-12-10T07:00:00Z",
  "identifiers": "masked",
  "images": [
    {
      "id": "img-1", "received_at": "…", "source": "photo", "format": "JPEG",
      "width": 1200, "height": 1600, "categories": ["card_to_card"],
      "review_state": "unreviewed", "image_file": "images/img-1.jpg", "original_file": null,
      "jobs":  [{"id": "job-1", "state": "done", "pass1": "ok", "pass2": "ok",
                 "technical_reason": null, "queued_at": "…", "finished_at": "…",
                 "requested_by": "bot", "prompt_version": "…"}],
      "pass1": {"job_id": "job-1", "source": "ai_pass1", "raw_text": "…exact…"},
      "pass2": {"job_id": "job-1", "source": "ai_pass2", "status": "ok",
                "prompt_version": "…", "corrected_text": "…", "corrections": […],
                "uncertain": […], "suspicious_numbers": […]},
      "records": [
        {"id": "rec-1", "kind": "receipt", "ordinal": 0,
         "classifications": {"receipt_category": {"value": "card_to_card",
                                                  "source": "ai_pass2", "ai_value": "card_to_card"}},
         "review_state": "unreviewed",
         "fields": [{"id": "fld-1", "name": "amount", "status": "readable",
                     "ai_value": "…", "user_value": null, "effective_value": "…",
                     "source": "ai_pass2", "version": 1, "findings": [],
                     "review_state": "unreviewed",
                     "versions": [{"version": 1, "value": "…", "source": "ai_pass2",
                                   "actor": "ai", "created_at": "…",
                                   "supersedes": null, "restores": null}]}]}
      ],
      "review": {"state": "unreviewed", "audit": [{"subject_type": "field",
                 "subject_id": "fld-1", "action": "edit_field", "old_value": "…",
                 "new_value": "…", "at": "…"}]},
      "usage": [{"job_id": "job-1", "pass": 1, "attempt": 1, "outcome": "ok",
                 "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                 "estimated_cost_usd": 0.0, "currency": "USD", "usage_available": true}]
    }
  ]
}
```

- **IDs are export-local** (`img-N`, `job-N`, `rec-N`, `fld-N`) and consistent within one
  file. No internal ID appears anywhere in the package.
- Keys present by part:
  - `jobs`: `processing`;
  - `pass1`: `raw`;
  - `pass2`: `corrected`;
  - `versions`: `versions`;
  - `review`: `review`;
  - `usage`: `usage`.
- Records, fields and classifications are always present.
- An audit entry whose subject is outside the selection, such as a record not chosen in a
  record-level selection, is left out.
- Costs are estimates. Provider credentials never appear in an export.
- Recently Deleted items are never exported.
