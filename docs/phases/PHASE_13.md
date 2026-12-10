# Phase P13 — Mini App frontend

Status: **implemented, not accepted.** Started under the owner's recorded waiver of gate
rule 1 (`PHASE_7.md` §5). The manual acceptances of P7–P12 and Closure C remain open. The
owner's manual acceptance on Telegram (Android, iOS, Desktop) and the performance numbers
on the owner's Android phone have **not** been done. Nothing was deployed or hosted.

Specification: `DELIVERY_PLAN.md` P13; `CATEGORIZATION_PLAN.md` §12 (screens, visual
direction, performance budget), §14.2, Q7.

## 1. Acceptance criteria and dependencies

- Dependency: P12 (export API), committed as `6ff539f`; P11 API and sessions.
- Criteria from the plan:
  - all twelve §12.3 screens, against the real API, with loading, empty and error states;
  - glassmorphism with a fallback without `backdrop-filter`; RTL; Vazirmatn subset; light
    and dark from Telegram's theme; safe areas; accessibility; performance budget;
  - strict CSP, no external runtime requests, session token in memory only, masked
    identifiers by default, no provider name;
  - automated: Playwright against a mocked API for every screen and state, RTL, both
    themes, safe areas, fallback, accessibility, provider-name scan, bundle budget,
    vendored-script hash;
  - failure tests: API errors and timeouts, expired session, offline;
  - docs: this file, `docs/THIRD_PARTY.md`, screenshots of the real UI.
- Exit criteria that only the owner can meet: performance numbers on the owner's Android
  phone, and the signed manual checklist (§7).

## 2. Implementation plan

1. Fill the API gaps the screens need (per-image quality and usage, trash dates, pass-2
   lists, dashboard quality and average time, more help sections).
2. Vanilla ES modules, no build step and no framework: shell, API client, own Telegram
   bridge, formatting, UI kit, chart, one module per screen; generated labels.
3. Serve the files from the API process (`/app/`) with a strict shell CSP.
4. Tests: mocked-API UI suite, static file checks, end-to-end with the real API.
5. Documentation, screenshots, gate, commit.

## 3. Specification conflicts and decisions

| Item | Plan says | Done | Why |
|---|---|---|---|
| Telegram script | Vendor `telegram-web-app.js` with its hash (§14.2, Q7) | **Not vendored and not loaded.** Own bridge `js/tg.js` implements the documented event protocol. A test checks that no Telegram script is present or referenced. | The file has no licence statement (hash and date in `docs/THIRD_PARTY.md`). Q7 forbids redistribution without a confirmed licence, and loading it from telegram.org would be an external runtime request. **Owner decision item.** |
| Preact | Optional vendored Preact | Not used: plain DOM with a tiny `h()` helper | No dependency to vendor, review or update; the bundle stays far under budget. |
| Blur | Glass surfaces; blur limited to a few fixed surfaces | Cards are translucent with a border and a shadow; blur only on the tab bar, sticky bars, dialogs and toasts; everything opaque on low-power devices, with reduced transparency or without `backdrop-filter` | The plan's own performance rule. |
| Hosting | — | Served by the API process at `/app/` from an in-memory allow-list | One origin for page and API, so `connect-src 'self'` works and no extra server is needed. Public hosting stays P15. |
| Masking in free text | Masked identifiers by default | Field values by field name (as before), **and** digit runs of 10 or more in the raw text, corrected text, corrections, uncertain items, suspicious numbers and audit values; «نمایش» reveals them | Raw text repeats card and sheba numbers. Amounts (usually under 10 digits) stay readable. |
| Native popups | Telegram confirmation before destructive actions | Telegram's popup when the client supports it; otherwise an accessible in-page dialog | Browsers and old clients have no popup. |
| Date inputs | — | Native `<input type=date>` for filters (Gregorian, as the browser shows it); every displayed date is Jalali with ASCII digits | No date-picker dependency. Recorded as a limitation. |

## 4. What was built

Backend (`image_inspector/webapi/`):
- `static.py`: loads the allow-listed files once; `SHELL_CSP`; `ETag` and `no-cache`.
- `app.py`: `STATIC_ROUTES` (`/app`, `/app/`, `/app/{path}`), public and rate-limited,
  logged by route name only; the static handlers.
- `queries.py`: per-image `quality` and `usage`; trash `deleted_at` and `purge_after`;
  `section2` lists; dashboard `quality` and `average_seconds`.
- `help_fa.py`: six new sections (use of the bot, formats and limits, readability tips,
  the two passes, privacy, financial limitations).

Frontend (`image_inspector/webapp/`, 23 code files, 129,348 bytes; 49,022 bytes gzip):
- `index.html`, `css/app.css` (tokens for both themes, glass and fallback, safe areas,
  44 px targets, focus outlines, reduced motion), `fonts/` (Vazirmatn subset and OFL).
- `js/main.js` (theme, safe areas, low-power detection, tab bar, navigation stack with the
  Telegram BackButton and Escape), `js/api.js` (token in memory, 20 s timeout, one
  re-login on 401, offline/network/timeout codes), `js/tg.js` (bridge), `js/ui.js` (DOM
  helper, inline SVG icons drawn for this project, states, toasts, dialogs, list
  virtualised beyond 100 items), `js/fmt.js` (ASCII digits, Jalali dates, masking),
  `js/chart.js` (own SVG bar chart), `js/labels.js` (generated; the shared part equals
  the bot's labels).
- Screens (`js/screens/`): dashboard, history, image detail, financial records, record
  detail and manual review, review queue, more, processing queue, usage and cost,
  export centre, settings and storage, Recently Deleted, help, delete all my data.

How the twelve §12.3 screens map to modules: 1 dashboard → `dashboard.js`; 2 history →
`history.js`; 3 image detail → `image.js`; 4 financial records → `records.js`; 5 Recently
Deleted → `trash.js`; 6 usage and cost → `usage.js`; 7 processing queue → `queue.js`;
8 export centre → `export.js`; 9 settings and storage → `settings.js`; 10 help →
`help.js`; 11 delete all → `deleteall.js`; 12 record detail and manual review →
`record.js` (with `review.js` for the review tab and `more.js` for the menu).

## 5. Tests and evidence

| Plan item | Tests |
|---|---|
| Every screen with data, loading, error (with retry) and empty states | `tests/test_webapp_ui.py`: `test_screen_loads_with_data`, `test_screen_loading_state`, `test_screen_error_state_and_retry` (12 screens each), `test_screen_empty_state` (7 list screens), `test_image_audit_empty` |
| API errors, timeouts, expired session, offline | `test_server_error_at_boot_offers_retry`, `test_timeout` (20 s, fake clock), `test_expired_launch_data`, `test_expired_session_relogs_once`, `test_session_lost_for_good`, `test_offline`, `test_rate_limited_message`, `test_failed_action_shows_toast_and_keeps_screen`, `test_no_launch_data`, `test_not_allowed_user` |
| RTL, font | `test_rtl_and_persian` |
| Both themes | `test_theme_follows_telegram` (light, dark), `test_theme_change_event`, `test_without_theme_uses_system_preference`; contrast `test_webapp_static.py::test_text_contrast` (both themes, WCAG AA 4.5:1) |
| Safe areas | `test_safe_areas` (Telegram safe-area and content-safe-area events) |
| Fallback without `backdrop-filter` | `test_fallback_without_backdrop_filter`, `test_blur_kept_on_capable_devices`, `test_reduced_motion` |
| Accessibility | `test_accessibility` (14 screens: names, labels, `alt`, 44 px targets, a heading), `test_focus_moves_to_screen_title`, `test_dialog_fallback_is_accessible` |
| Provider-name scan | `test_webapp_static.py::test_no_provider_name` (every file, escapes decoded), `test_help_names_the_processor_generically`, `test_webapp_ui.py::test_provider_name_not_rendered` |
| Bundle budget | `test_bundle_budget` (code ≤ 150 KB gzip: 49,022 bytes; font ≤ 60 KB: 58,164 bytes) |
| Vendored-script hash | Replaced (§3): `test_telegram_script_is_not_vendored_or_loaded`; the font hash `test_font_is_the_pinned_subset`; `test_repo_hygiene.py::test_bundled_font_is_documented` |
| CSP, no external requests, token in memory, masking | `test_csp_blocks_inline_script`, `test_only_same_origin_requests`, `test_no_token_in_storage_url_or_cookies`, `test_identifiers_masked_by_default`, `test_extracted_text_masked_by_default`, `test_stored_values_are_text_not_markup`; static `test_no_external_urls`, `test_no_unsafe_dom_or_storage_api`, `test_html_has_no_inline_script_or_style`, `test_shell_csp_is_strict` |
| Flows | `test_delete_all_needs_two_confirmations`, `test_export_requires_acknowledgement_and_confirms_originals`, `test_field_edit_sends_expected_version`, `test_review_badge` |
| Labels equal the bot's; export codes covered; every module reachable; only allow-listed files | `test_shared_labels_equal_the_bot_labels`, `test_export_labels_cover_every_code`, `test_every_module_is_reachable_from_main`, `test_only_allow_listed_files` |
| Static serving | `tests/test_webapi.py`: `test_shell_is_served_with_its_own_csp`, `test_shell_serves_only_listed_files` (traversal and encoded paths), `test_shell_requests_are_logged_without_paths`, `test_route_allow_list` (now also the three static routes) |
| End to end with the real API | `tests/test_webapp_e2e.py::test_end_to_end`: real sign-in with Telegram-style launch data, every screen in both themes, masked numbers, a field edit stored as version 2 with the AI value kept, an export built and downloaded once (ZIP with `manifest.json`, then `downloaded`), delete-all ending the session; no page errors. `test_mock_fixture_matches_live_api` keeps the mocked API's shape equal to the live API's. |
| Hygiene | `tests/test_repo_hygiene.py` now also scans the webapp's JS, CSS and HTML for literal invisible or bidi characters. |

The mocked API (`tests/webapp_support.py`, `tests/support/webapp_api.json`) uses
synthetic responses captured from the real API with the test harness's seeded data.

### 5.1 Gate

`make check` (lock check, ruff, ruff format, mypy strict, pytest with coverage):

1. Stopped at `ruff format --check`: one file (`tests/test_repo_hygiene.py`) needed
   formatting. Formatted.
2. **Final**: exit 0, **1332 passed, 2 skipped** in 370 s; coverage 78% (10,801
   statements); ruff, format and mypy clean. The new browser suites ran inside it
   (`test_webapp_ui.py`, `test_webapp_static.py`, `test_webapp_e2e.py`, plus the static
   serving tests in `test_webapi.py`). A P14 test file that was being drafted in the
   working tree during this run was not collected by it, and was moved out before the
   commit; ruff, format, mypy and the lock check were then repeated on the committed tree
   (clean).

Earlier targeted runs during development found and fixed real defects:
- `replaceChildren()` printed `null` as text («nullnull» under a field);
- a boot retry registered every event listener again;
- English «tokens» in a Persian line of the history card;
- the Recently Deleted checkbox row was under 44 px;
- full card numbers were visible in the raw text (masking added, §3).

### 5.2 Screenshots (record only, not used as UI)

`docs/phases/phase13/`: taken by `test_end_to_end` with `WEBAPP_SCREENSHOTS` set, at
390×844 in headless Chromium, synthetic data only (the picture is a drawn test receipt).
Light theme: dashboard, history, records, review, more, queue, usage, export, export with
a ready file, settings, trash, help, image detail, record detail, delete-all. Dark theme:
dashboard, image detail. They are not screenshots from a Telegram client.

## 6. Performance

- Measured here: the code is 49,022 bytes gzip (budget 150 KB) and the font 58,164 bytes
  (budget 60 KB). Lists beyond 100 items are virtualised. Blur is on fixed surfaces only.
- **Not measured:** first meaningful screen on a mid-range Android phone over 4G, and
  scrolling smoothness inside Telegram. These need the owner's device (exit criterion).
  Headless Chromium timings on this machine would not be evidence for that.

## 7. Manual acceptance — pending (owner)

On Telegram for Android (a typical mid-range phone), iOS and Desktop, through a non-public
test setup agreed with the owner (none exists yet; no hosting was set up):
- every screen, both themes, safe areas on a notched phone;
- editing a value, undo and restore; review marks;
- queue cancel and retry;
- export download (through Telegram's download prompt);
- Recently Deleted: restore, permanent delete, empty;
- delete all my data;
- the bridge: BackButton, native popups, haptics, theme changes;
- performance numbers: first screen time and scrolling on the Android phone.

**Not done; not accepted.**

## 8. Limitations

- Telegram's own script is not used (§3); the bridge covers only the events the app needs
  and is untested inside real clients.
- Filter date inputs are the browser's native (Gregorian) pickers; displayed dates are
  Jalali.
- Charts show tokens, estimated cost and requests per day or month; there is no per-day
  image count in the usage API, so images per day are not charted.
- Classification confidence is not stored, so the UI shows «نامشخص» for it.
- Normalised field values are not shown separately; the UI shows the stored value.
- Masking in free text uses a digit-run rule (10 or more digits); a shorter identifier in
  free text is not masked, and a long amount written without separators is.
- History filters by query, date range, category and status. The quick "failed" and
  "needs review" links go to the queue and the review tab.
- The thumbnails in Recently Deleted are icons: the thumbnail route serves active images
  only.
- The download button relies on Telegram's `downloadFile` (Bot API 8.0); older clients
  fall back to a browser download link, whose behaviour inside Telegram is part of the
  manual acceptance.
- Screenshots come from headless Chromium, not from a Telegram client.

## 9. Owner actions

- Decide on Telegram's script (keep the own bridge, or confirm a licence to vendor it).
- Agree a non-public test setup for the manual acceptance (requires hosting, which is P15
  and not authorised now), then run the checklist in §7 and record the Android numbers.
- At P15: set the bot's menu button to `https://<host>/app/` (BotFather), and keep the
  reverse proxy from logging request paths (export tokens).
