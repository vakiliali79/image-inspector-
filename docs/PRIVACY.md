# Privacy: data inventory and P14 audit

Status: development audit, 2026-12-10. Applies to the code on branch
`ccr-e53f2e54-nn9xuh`. No production data exists; nothing was deployed. Threats and
controls are in [THREAT_MODEL.md](THREAT_MODEL.md); key handling in
[OPERATIONS.md](OPERATIONS.md).

## 1. What is stored

| Data | Where | Protection | Lifetime |
|---|---|---|---|
| Original image (exact bytes), prepared image, thumbnail | Blob files named by random IDs | AES-256-GCM, a per-image key under a per-user key under the daily epoch key under the KMS | Until the user deletes it; then 30 days in Recently Deleted; then purged |
| Pass-1 text (exactly as received), pass-2 corrected text, corrections, uncertain items, suspicious numbers | `extraction_texts`, `correction_results` | Every content column is ciphertext (migration `0002`); no plaintext content column exists | Same as the image |
| Structured values (amounts, card, account and sheba numbers, names, dates), field versions, evidence | `records`, `cards`, `accounts`, `extracted_fields`, `field_versions` | Ciphertext columns | Same as the image |
| Audit trail of edits and marks | `audit_events` | Old and new values are ciphertext | Same as the image |
| User identity | `users`, every `user_key` column | Pseudonymous key (keyed hash of the Telegram ID); the Telegram ID itself is not stored | Until delete-all |
| Usage and cost aggregates | `user_daily_usage`, `token_usage`, `global_daily_stats` | No content, no Telegram ID | 400 days (usage), 365 days (global) |
| Technical events | `events` | Declared, content-free fields | 30 days |
| Backups | Local backup volume and off-site target | Streamed through AES-256-GCM; no plaintext archive is written | Deleted at `S_e + 6 days`; KMS version destroyed by `S_e + 7 days` |
| Export packages | Temporary file while ready | Removed after a single download, on expiry (10 minutes) or at restart | Minutes |

## 2. What leaves the system

- The prepared image and pass-1 text go to the external image processor
  («پردازشگر تصویر») for the two passes. Its retention is governed by its own terms, which
  this audit did not examine.
- Telegram receives the bot's replies, which include extracted text for the user.
- Exports go to the user who asked for them. After download, the file is outside the
  application's control; the dialog, `README_FA.txt` and the help say so.
- The Mini App makes no third-party requests (no CDN, analytics, font service or Telegram
  script).

## 3. User rights in the product

- Delete one image (to Recently Deleted), restore it, or purge it at once.
- Empty Recently Deleted.
- Delete everything (bot «تنظیمات» or the Mini App), with two confirmations in the Mini
  App. A deletion is final once committed: restores apply every tombstone first.
- Export own data (records, texts, optionally originals).

## 4. P14 audit

| Check | Method | Result |
|---|---|---|
| No plaintext at rest after processing, export and delete-all | `test_integration_e2e.py`: scans every file under the data, backup and temporary roots for card numbers (with and without separators), Persian field text and an EXIF maker string; a planted file proves the scan works | Pass: no hit |
| Purged data not resurrected by a restore | `test_dr_drill.py`, `test_secure_storage.py` restore tests | Pass |
| No content in logs | The integration test scans the captured logs for the same markers, the Telegram user ID and image paths; `test_log_schemas.py` checks every declared event | Pass |
| No identifiers in clear on screen by default | Mini App tests (`test_identifiers_masked_by_default`, `test_extracted_text_masked_by_default`), integration test | Pass |
| No provider name shown to users | `test_webapp_static.py::test_no_provider_name`, `test_user_texts_no_provider.py`, `test_bot.py::test_no_provider_name_in_any_telegram_reply` | Pass |
| Session token not persisted in the browser | `test_no_token_in_storage_url_or_cookies` | Pass |

Not audited: a production host, its proxy logs, the off-site provider and the KMS
provider (P15); behaviour inside real Telegram clients (owner acceptance).

## 5. Limitations

- A total server loss cannot be restored at all (finding F-1); it never exposes data.
- The external image processor sees image content; this is inherent to the design.
- A root attacker on the live host can read live data (THREAT_MODEL §5).
