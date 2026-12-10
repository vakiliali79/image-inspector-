# Mini App API reference (P11)

Base path: `/api/v1`. JSON only (`Content-Type: application/json` for request bodies; at
most 64 KiB). Every route except `GET /health` and `POST /session` needs
`Authorization: Bearer <token>`. No cookies.

Source of truth: `image_inspector/webapi/app.py` (`ROUTES`); a test compares the router
with that list. No route creates, posts, confirms, approves or settles any financial
operation; no route offers an admin or cross-user view of content (Plan §11, §13, Q11).

All information returned is **unverified extraction** (see `GET /help`).

## Errors

`{"error": "<code>"}` with a fixed code; never a stack trace or an internal message.

| Status | Code | When |
|---|---|---|
| 400 | `bad_query`, `bad_json` | Malformed query parameter, cursor, date range or JSON |
| 401 | `unauthenticated` | Missing, unknown or expired session; refused `initData` |
| 403 | `not_allowed` | Telegram user not on the allow-list (session start only) |
| 404 | `not_found` | Unknown **or another user's** ID (existence is never revealed); malformed IDs |
| 409 | `conflict`, `not_cancellable`, `not_retryable`, `deletion_in_progress` | Optimistic-version conflict; job state; delete-all pending |
| 413 | `too_large` | Body over 64 KiB |
| 415 | `json_required` | Body not JSON |
| 422 | `invalid_value`, `confirmation_required` | Value outside the allowed set or size |
| 429 | `rate_limited` | With `Retry-After` |
| 503 | `busy`, `storage_unavailable` | Database busy / key holder unavailable, with `Retry-After` |

## Session

| Route | Body | Answer |
|---|---|---|
| `POST /session` | `{"init_data": "<Telegram.WebApp.initData>"}` | `{"token", "expires_at", "idle_timeout_seconds": 900}` |
| `DELETE /session` | — | `{"ok": true}` |
| `GET /health` | — | `{"status": "ok"}` or 503 `unavailable` |

`initData` is validated with Telegram's HMAC algorithm (constant-time) and must be at
most one hour old. Sessions: 15-minute idle timeout, 12-hour absolute lifetime; the token
is kept only as a hash in the API's memory.

## Reading

| Route | Query | Answer |
|---|---|---|
| `GET /dashboard` | `range=today\|7d\|30d\|90d\|365d` | counts, records per kind, categories, needs-review count, job states, usage totals |
| `GET /images` | `from`, `to` (`YYYY-MM-DD`), `category`, `status=needs_review\|reviewed`, `query`, `cursor`, `limit` (1–100) | `{"items": [...], "next_cursor"}` newest first |
| `GET /images/{id}` | — | metadata (no EXIF), jobs, Section 1 raw text, Section 2 corrected text, quality, records with fields and classifications, usage per request |
| `GET /images/{id}/thumb`, `GET /images/{id}/image` | — | the thumbnail / prepared derivative, decrypted in memory, `Cache-Control: no-store`. The original upload is never served. |
| `GET /images/{id}/audit` | — | the audit trail (old and new values decrypted) |
| `GET /records` | `kind`, `category`, `role`, `from`, `to`, `query`, `cursor`, `limit` | records with fields (current and AI value, version, findings) |
| `GET /records/{id}` | — | one record |
| `GET /review-queue` | — | images needing review, oldest first |
| `GET /fields/{id}/versions` | — | every version (AI version 1 first) |
| `GET /jobs` | `state=queued\|running\|done\|failed\|cancelled\|interrupted` | the newest 200 jobs |
| `GET /usage` | `range` or `from`/`to` | per day and pass: requests, tokens, estimated USD cost (`cost_is_estimate: true`) |
| `GET /limits` | — | configured limits, today's and this month's usage |
| `GET /me/storage` | — | used bytes, quota, active and recently deleted counts |
| `GET /me/settings` | — | `{"detail", "attach_txt", "low_conf_list"}` |
| `GET /help` | — | Persian help and the disclaimer |

`query` searches the decrypted current field values of the newest 2,000 records (values
are encrypted at rest, so SQL cannot search them).

## Editing and review (Plan §21)

| Route | Body |
|---|---|
| `PATCH /fields/{id}` | `{"value": "<text or null>", "expected_version": n}` → a new user version |
| `POST /fields/{id}/undo` | `{"expected_version": n}` → restores the version the current one superseded |
| `POST /fields/{id}/restore` | `{"version": v, "expected_version": n}` → appends a copy of version `v` (1 = AI value) |
| `POST /records/{id}/classifications` | `{"dimension", "value"}` (closed sets per record kind) |
| `POST /records/{id}/restore-ai` | `{"dimension"}` |
| `POST /{images\|records\|fields}/{id}/marks` | `{"mark": "reviewed\|incorrect\|uncertain\|unreadable"}` |

`expected_version` is the version the user edited; a stale value answers 409 `conflict`.
A mark «بررسی‌شده» (reviewed) is not a financial confirmation.

## Deletion

| Route | Body | Effect |
|---|---|---|
| `POST /images/{id}/delete` | — | to Recently Deleted (30 days) |
| `POST /images/restore` | `{"ids": [...]}` (1–100) | back from Recently Deleted |
| `GET /trash` | `cursor`, `limit` | Recently Deleted |
| `POST /images/{id}/purge` | — | 202: inaccessible at once; the bot purges at its next tick (≤ 1 minute) |
| `POST /trash/empty` | — | 202: as purge, for everything in Recently Deleted |
| `POST /me/delete-all` | `{"confirm": "DELETE_ALL"}` | 202: every image inaccessible at once, every session ended; the bot completes the deletion (ledger, keys, all rows) at its next tick |

The API process never writes the deletion ledger: the bot remains its only writer.

## Jobs

| Route | Effect |
|---|---|
| `POST /jobs/{id}/cancel` | 202 for a queued or running job; the bot honours it within about 2 seconds (a stage that already started finishes; no later stage starts) |
| `POST /jobs/{id}/retry` | 202 for a failed, interrupted or cancelled job: a new, charged job for the same image, run by the bot within the queue and the limits (one queued retry per image) |

## Settings

`POST /me/settings` with any of `detail` (`short`\|`full`), `attach_txt` (bool),
`low_conf_list` (bool).

## 11. P12 additions: data export (Plan §22)

Format of the package: `docs/EXPORT_FORMAT.md`.

| Method and path | Body / answer |
|---|---|
| `POST /exports` | Body: exactly one of `image_ids` (≤ 500), `record_ids` (≤ 500) or `filters`; `parts` (subset of `records`, `raw`, `corrected`, `versions`, `review`, `processing`, `usage`, `images`, `originals`; `records` always included); `full_numbers` (bool, default `false`); `acknowledge: "OUTSIDE_CONTROL"` (required: the user saw that a downloaded file is outside the application's control); `originals_confirm: "ORIGINALS_WITH_METADATA"` (required with `originals`, after the metadata warning). Answer `202 {"id", "status": "queued"}`. |
| `GET /exports` | `{"items": [...]}`: the newest 50 of the history (time, selection description, parts, image count, size, status, failure code; never content or the search text). |
| `GET /exports/{id}` | One history item. `status`: `queued`, `building`, `ready`, `downloaded`, `expired`, `cancelled`, `failed`, `removed`. `failure`: `too_large`, `disk_full`, `storage`, `internal`, `restart`, `items_changed`. |
| `POST /exports/{id}/link` | For a `ready` export, once: `{"url": "/api/v1/exports/download/<token>", "expires_at"}`. The link is valid for 10 minutes and for one download. A second call is `409`. |
| `POST /exports/{id}/cancel` | A `queued`, `building` or `ready` export: the work stops, and the file and its key are deleted. Otherwise `409`. |
| `GET /exports/download/{token}` | **Public route**: the token is the credential (a download started by Telegram's client cannot carry the session header). Answer: the ZIP, `Content-Type: application/zip`, `Content-Disposition: attachment`, `Cache-Control: no-store`. After the response, the file and key are deleted. A used, expired, unknown or malformed token gives `404 not_found`. So does an export whose images or account changed. |

`filters` keys:
- `from`, `to` (`YYYY-MM-DD`, at most 400 days), or `range` (`today`, `7d`, `30d`, `90d`, `365d`);
- `kind` (`receipt`, `transaction`, `card`, `account`);
- `category` (receipt categories), `type` (transaction types), `role` (card and account roles);
- `status` (`needs_review`, `reviewed`);
- `query` (1–100 characters, searched in the current values of the newest 2,000 records).

Any other key or value gives `422 invalid_filter`. `{}` selects every active image.

New error codes:
- `422`: `acknowledgement_required`, `invalid_selection`, `invalid_parts`,
  `originals_confirmation_required`, `invalid_filter`, `too_many_items`, `nothing_to_export`;
- `413`: `export_too_large`;
- `409`: `conflict` (another export is open, the export is not ready, or a link was already issued).

A foreign or unknown ID anywhere in the request gives `404 not_found`, and nothing is exported.

## 12. P13 additions: the Mini App shell and data for its screens

### 12.1 Static files (outside `/api/v1`)

| Method and path | Answer |
|---|---|
| `GET /app` | `302` to `/app/`. |
| `GET /app/` | The Mini App page (`index.html`). |
| `GET /app/{path}` | One of the files under `image_inspector/webapp/` with an allow-listed extension (`.html`, `.css`, `.js`, `.woff2`, `.txt`), by its exact relative path. Anything else is `404 {"error": "not_found"}`. |

- The files are read into memory once at start-up (`webapi/static.py`). The request path is
  only a key into that map: it is never joined to a filesystem path, so `..`, encoded
  separators and directory paths are 404.
- Public routes: static files carry no data. They still pass the per-IP rate limit and the
  content-free request log (route name `webapp_root`, `webapp_index` or `webapp_file`;
  never the path).
- Headers: the shell's own CSP (below), `Cache-Control: no-cache` with an `ETag`
  (`If-None-Match` gives `304`), and the common `nosniff`, `no-referrer`, CORP, COOP and
  `Permissions-Policy` headers.
- Shell CSP: `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:;
  font-src 'self'; connect-src 'self'; frame-ancestors https://web.telegram.org
  https://*.telegram.org; base-uri 'none'; form-action 'none'`. `blob:` images are the
  thumbnails and prepared copies that the app fetches with its session header and shows
  through object URLs.
- The Mini App's URL for the bot's menu button is `https://<host>/app/` once public hosting
  exists (P15, owner action). Nothing is hosted now.

### 12.2 Fields added for the screens

- `GET /images` and `GET /images/{id}`: each image has `quality`
  (`processing_status` and `issues` of the latest assessment, or `null`) and `usage`
  (`total_tokens`, `estimated_cost_usd`, `usage_unknown` over the image's processor
  calls).
- `GET /trash`: items also have `deleted_at` and `purge_after`.
- `GET /images/{id}`: `section2` adds `corrections`, `uncertain` and
  `suspicious_numbers` (the decrypted pass-2 lists). `quality` keeps `issues`.
- `GET /dashboard`: adds `quality` (quality assessments per `processing_status`, for active
  images received in the range; an image processed again counts once per assessed job)
  and `average_seconds` (mean start-to-finish time of successful jobs in the range, or
  `null`).
- `GET /help`: more sections (how to use the bot, formats and limits, readability tips,
  the two passes, privacy, financial limitations).

