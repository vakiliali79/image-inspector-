# Phase 15: production preparation (code and documents only)

Status: **prepared, not deployed.** Authorisation for this phase covers implementation and
testing on a sandbox only. No server was contacted, nothing was deployed, `STORAGE_ENABLED`
was not enabled anywhere, no data or Docker volume was touched, and nothing was merged or
released. Activation is the owner's separate decision ([../DEPLOYMENT_FA.md](../DEPLOYMENT_FA.md)).

Starting point: commit `2c98ced` (KMS steps 1–3 with OpenBao and the reaper, done). The
remaining work, in dependency order:

| Step | Scope | Section |
|---|---|---|
| 4 | Key holder in its own container and user; database read access for it (WAL/SHM); production storage gate; restore tool service | §1 |
| 5 | Mini App redesign (glass design system, every screen) | §2 |
| 6 | Deployment preparation: full-stack drill, deployment and activation guides, final review | §3 |

Storage features themselves (encrypted originals and derivatives, history, Recently Deleted,
30-day retention and purge, backups, restore, export, editing, audit) were built and tested
in P7–P14.

## 1. Step 4: key holder container and database permissions

**Code.**

- `storage/db.py`: `Database(read_gid=…)`. Directory `2710` in that group, only the database
  and its `-wal`/`-shm` files `0640`; `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE` so `-wal`/`-shm`
  outlive the writer's last close (a reader in another user ID cannot create them); the WAL
  is truncated on close instead. Without `read_gid` nothing changes (`0700`/`0600`).
- Settings `DATA_READ_GID` for the bot, the API, the pricing tool and the restore tool (the
  restore keeps the group on the restored database). Empty means unset.
- `keyholder/server.py`: `db_rows` fails closed (§6 of SECURITY_REVIEW); new alert kind
  `db_unreadable`; start-up, the watchdog tick, the hand-over and the successor treat an
  unreadable database as "unavailable, retry".
- `ipc.request(refuse_uid=…)` and `KeyHolderClient(separate_uid=True)`: in production the
  bot and the API refuse a key holder in their own user ID, checked with `SO_PEERCRED`
  before anything is sent.
- `config.py`: the hard production refusal of `STORAGE_ENABLED` is replaced by real
  preconditions (`KEYHOLDER_SOCKET`, `BACKUP_DIR`, `DATA_READ_GID`); the default stays off.
- `compose.yaml`: services `storage-init` and `keyholder` (profile `storage`) and `restore`
  (profile `restore`), volumes `bot-backup` and `keyholder-run`, secret `kms_credential`;
  bot and API join groups 10020/10030 and mount the socket and backup volumes. A plain
  `docker compose up` still starts only `bot` and `api`, with `DATA_READ_GID` empty, so the
  data volume keeps its modes until the owner activates storage.
- `scripts/storage_drill/`: the repeatable full-stack drill (test machines only; it refuses
  to run where the real project's volumes exist).

**Defect found and fixed during the gate.** The first version set the modes of `-wal` and
`-shm` through a newly opened file descriptor. Closing any descriptor of a file releases
every POSIX lock the process holds on it, so a second `Database.open()` in the same process
(the bot and API share a process in the tests) dropped the first connection's SQLite locks
and `test_webapi.py::test_list_performance_10000_records` died with SIGBUS on the WAL
index. Modes are now set by path after an `lstat` check, and the database file itself is
opened only when it does not exist yet (the earlier code had the same latent hazard for the
main file). Regression test: `test_second_open_keeps_the_first_connections_locks`.

**Tests.** `tests/test_db_read_group.py` (modes, WAL kept and truncated, API keeps the group,
a reader in another user ID reads but cannot write and cannot open private files, fail-closed
reads including an untraversable directory), `tests/test_compose_storage.py` (the Compose
layout as Compose renders it), `tests/test_profiles.py` (production preconditions,
same-user refusal before any byte is sent).

**Container drill** (`scripts/storage_drill/run.sh`, 2026-12-12, sandbox Docker 29.9.3,
OpenBao 2.7.3 Shamir 3/2, container SQLite 3.40.1): `RESULT: PASS`.

| Check | Result |
|---|---|
| OpenBao initialised, unsealed with 2 shares, configured; tokens written to secret files; no token in any output | pass |
| Key holder (10003) starts before the bot's first run, waits (`db_unreadable`), then serves | pass |
| Bot stand-in (10001, production profile, same-user check on): bootstrap 6 epoch keys, store 3 images, soft-delete 1, backup, store 1 more, purge 1 | pass |
| Key holder reads 6 epoch rows with the bot stopped; `DELETE` refused; data directory listing and `blobs/` refused | pass |
| Bot container: no `/run/secrets`; groups 10001, 10020, 10030 only | pass |
| Modes: directory `2710 10001:10020`, database/`-wal`/`-shm` `0640 10001:10020`, WAL 0 bytes after close, `blobs/` `0700` | pass |
| Key holder restart: `keys: 6` reloaded through OpenBao; `locked: true`, `dontdump: true` | pass |
| Restore (`--profile restore`, bot and key holder stopped): "tombstones applied: 1 images" | pass |
| After restore: purged image absent; kept image readable; soft-deleted image back in Recently Deleted; post-backup image absent (point in time) | pass |
| Reaper pass: `failed: 0` | pass |

## 2. Step 5: Mini App redesign ("Frosted Aurora" glass)

The design system is described in [../MINIAPP_DESIGN.md](../MINIAPP_DESIGN.md): visual
direction, tokens, components, layout, accessibility and performance rules. It replaces the
P13 decision "blur only on the tab bar" with the owner's glass requirement, plus
mitigations for slow devices.

**Implementation.** The stack is unchanged: vanilla ES modules, one stylesheet, no new
dependency. CSP `style-src 'self'` still holds, and no `color-mix()` is used, for older
Telegram WebViews.

| Area | Change |
|---|---|
| `css/app.css` | Rewritten around tokens: scene and aurora colours, three glass tiers (fill, blur, saturate), edges, highlights, recess, three shadows, accent glow, focus halo, radii, spacing, type and motion. Light and dark sets. Every surface (top bar, tab bar, cards, stats, segmented control, filters, inputs, buttons, notices, states, skeletons, sheet, toast) uses the tier classes. |
| Background | A fixed `.scene` layer: five radial aurora pools over a linear gradient. Never blurred, filtered or animated, so it costs one paint. |
| Fallbacks | Without `backdrop-filter` (`@supports not`), on low-power devices (`.no-blur`: ≤4 cores or Save-Data), with `prefers-reduced-transparency` or forced colours: opaque solid tiers with the same borders and shadows. Reduced motion stops the sheet, toast and skeleton animations. |
| States | Loading (spinner, and skeleton rows for lists), empty, error with retry, success, toast with a tone icon, and a bottom-sheet dialog (centred from 560px). |
| `js/main.js` | Telegram theme: the `button_color` tints the aurora accent and focus halo, and becomes the button colour only at contrast ≥ 4.5:1. The header, background and bottom-bar colours follow the scene. |
| `js/tg.js` | `setBackgroundColor` (Bot API 6.1) and `setBottomBarColor` (7.10), version-gated. |
| `js/ui.js` | `skeleton()`, `success()`, `card()`, `toast(text, tone)`; new icon. |
| Screens | History and records reload lists with skeletons. The filter forms use a two-column grid. The storage meter sits inside a full-width stat card. |

**Tests.** `tests/test_webapp_static.py` checks contrast (≥ 4.5:1) for text over every glass
tier on the scene and on each aurora colour, and over the solid fallbacks.
`tests/test_webapp_ui.py` checks:
- blur on capable devices, with the exact values per tier;
- the opaque fallback;
- that the scene has no filter or animation;
- reduced motion.

`tests/test_webapp_e2e.py` walks every screen. `tests/test_webapp_shots.py` (opt-in through
`WEBAPP_SCREENSHOTS`) renders the states.

**Screenshots** (`phase15/screens/`, 390×844 at scale 2, synthetic data only, converted to
WebP). Each was reviewed for layout faults; three were fixed:
- the retry button's icon picked up the state-icon style;
- the meter took a grid cell of its own;
- the filter fields were laid out unevenly.

| Screen | Light | Dark |
|---|---|---|
| Dashboard | [light-dashboard](phase15/screens/light-dashboard.webp) | [dark-dashboard](phase15/screens/dark-dashboard.webp) |
| History | [light-history](phase15/screens/light-history.webp) | [dark-history](phase15/screens/dark-history.webp) |
| Image details | [light-image](phase15/screens/light-image.webp) | [dark-image](phase15/screens/dark-image.webp) |
| Financial records | [light-records](phase15/screens/light-records.webp) | [dark-records](phase15/screens/dark-records.webp) |
| Record details | [light-record](phase15/screens/light-record.webp) | — |
| Review queue | [light-review](phase15/screens/light-review.webp) | [dark-review](phase15/screens/dark-review.webp) |
| Processing queue | [light-queue](phase15/screens/light-queue.webp) | [dark-queue](phase15/screens/dark-queue.webp) |
| More | [light-more](phase15/screens/light-more.webp) | [dark-more](phase15/screens/dark-more.webp) |
| Storage and settings | [light-settings](phase15/screens/light-settings.webp) | [dark-settings](phase15/screens/dark-settings.webp) |
| Usage and cost | [light-usage](phase15/screens/light-usage.webp) | [dark-usage](phase15/screens/dark-usage.webp) |
| Export (and ready) | [light-export](phase15/screens/light-export.webp), [ready](phase15/screens/light-export-ready.webp) | [dark-export](phase15/screens/dark-export.webp) |
| Recently Deleted | [light-trash](phase15/screens/light-trash.webp) | [dark-trash](phase15/screens/dark-trash.webp) |
| Delete all data | [light-deleteall](phase15/screens/light-deleteall.webp) | [dark-deleteall](phase15/screens/dark-deleteall.webp) |
| Help and privacy | [light-help](phase15/screens/light-help.webp) | [dark-help](phase15/screens/dark-help.webp) |
| Loading | [state-light-loading](phase15/screens/state-light-loading.webp) | [state-dark-loading](phase15/screens/state-dark-loading.webp) |
| Empty | [state-light-empty](phase15/screens/state-light-empty.webp) | [state-dark-empty](phase15/screens/state-dark-empty.webp) |
| Error with retry | [state-light-error](phase15/screens/state-light-error.webp) | [state-dark-error](phase15/screens/state-dark-error.webp) |
| Confirmation sheet | [state-light-dialog](phase15/screens/state-light-dialog.webp) | [state-dark-dialog](phase15/screens/state-dark-dialog.webp) |
| Toast | [state-light-toast](phase15/screens/state-light-toast.webp) | — |
| No-blur fallback | [state-light-fallback-dashboard](phase15/screens/state-light-fallback-dashboard.webp) | — |

To regenerate the screenshots:
`SHOTS=DIR WEBAPP_SCREENSHOTS=DIR uv run --frozen pytest tests/test_webapp_e2e.py tests/test_webapp_shots.py`

**Limitations.**
- The screenshots come from desktop Chromium emulating a phone.
- Real Telegram clients (iOS, Android, Desktop, and old WebViews) were not tested here; this
  is listed among the owner's checks.
- The low-power heuristic (≤4 cores) turns blur off on many mid-range phones by design;
  those phones get the solid tiers.

## 3. Step 6: deployment preparation and final review

**Documents.**
- [../DEPLOYMENT_FA.md](../DEPLOYMENT_FA.md) (new): the owner's exact Persian steps.
  - Prerequisites.
  - A: record the commit, copy the data volume read-only, update.
  - B: `DATA_READ_GID=10020` and a mode check.
  - C: KMS credential `root:10040 0440`, start the key holder, isolation checks.
  - D: enabling `STORAGE_ENABLED`, the owner's decision, with the next-day checks.
  - Also: after a restart; restore; rollback; troubleshooting; limitations.
- [../DEPLOYMENT.md](../DEPLOYMENT.md): rewritten from "not ready" into the prepared state,
  with the component and privilege table, a readiness checklist and the activation order.
- [../RECOVERY.md](../RECOVERY.md), [../OPERATIONS.md](../OPERATIONS.md) and
  [../OPENBAO_FA.md](../OPENBAO_FA.md): the restore service, the credential move, and
  stale "P15" references.
- [../SECURITY_REVIEW.md](../SECURITY_REVIEW.md) §7.

**Backup and restore verification.** The container drill in §1 covered:
- backup creation;
- verification (all checks true);
- point-in-time restore through the `restore` service, with a tombstone re-applied
  (`tombstones applied: 1 images`) and a purged image staying gone;
- a reaper pass.

The automated DR drills of P14 (`tests/test_dr_drill.py`, `tests/test_secure_storage.py`)
also run in every gate. The drill was not repeated after steps 5–6 because those steps change
no Python or Compose code.

**Final gate.** `make check` on the final commit: see the commit message and the final report.
Known intermittent test (existing, not a regression):
`tests/test_container_containment.py::test_bot_kill_in_container_leaves_no_worker_or_helper`
failed in 1 of 6 runs during step 4, on the baseline and on the new code alike, and passed
in every full gate since. The `test_log_schemas` tests fail when run alone, on the baseline
too (they depend on import order). They pass in the full gate.

**Not done (needs the owner's approval):**
- deploying to the VPS;
- enabling `STORAGE_ENABLED`;
- merging into `main`;
- any release.

## 4. UI fix: dashboard cards open their screens

This is a Mini App bug fix, not a new phase. No backend API, schema, storage, KMS, key
holder, authentication or deployment file changed.

**Card to destination.** Navigation goes through the shell's screen stack (`nav.go`), with no
reload. Back works three ways: the top-bar button outside Telegram, Escape, and Telegram's
BackButton.

"30-day window" below means `from` is set to UTC today − 29 days. That is the same window
as the API's `range=30d`, which the dashboard counts use.

| Card | Destination | Context carried |
|---|---|---|
| تصویرهای ارسالی | History (`history`) | `from` = the 30-day window |
| خطای فنی | Processing queue (`queue`) | state filter «ناموفق» (`failed`), the same target as the records screen's «پردازش‌های ناموفق» link |
| رسیدها / تراکنش‌ها / کارت‌ها / حساب‌ها و شباها | Financial records (`records`) | kind tab (`receipt` / `transaction` / `card` / `account`) and `from` = the 30-day window |
| نیازمند بازبینی | Review queue (`review`) | none (the queue lists only items that need review) |
| توکن ورودی / خروجی, کل توکن‌ها, هزینهٔ برآوردی | Usage and cost (`usage`) | none |
| فضای مصرف‌شده | Storage and settings (`settings`) | none |
| پردازش موفق, کیفیت پایین یا ناخوانا, میانگین زمان پردازش | not clickable | No screen lists exactly these: the queue has no "done" filter, history and review have no quality filter, and the average has no detail screen. |

The dashboard has no "deleted images" card, so Recently Deleted stays reachable from More
and from Settings.

**Other details.**
- Each click builds fresh parameters, because screens write their filter state back into
  them. Clicking a card again therefore never inherits filters changed on an earlier visit.
- Found by the new tests: on back, the shell restored the scroll position before the
  screen's data had loaded, so the page was still short and the dashboard jumped to the top.
  `restoreScroll` now keeps trying while the page grows. It stops when the position is
  reached, when the user scrolls, touches or types, or after 3 s.

**Tests.** `tests/test_webapp_dashboard_nav.py`, 21 tests:
- every linked card reaches its screen, with the expected API query;
- back returns to the dashboard without a reload;
- the filter controls show the carried context;
- repeated clicks and a fast double tap;
- plain cards stay non-interactive;
- Enter and Space;
- accessible names, and no nested controls;
- Telegram BackButton events;
- scrolling over cards does not navigate, and the scroll position is restored;
- RTL and no horizontal overflow at 320, 360 and 390 px, with linked and plain cards the
  same size and colour.

The dashboard screenshots in `phase15/screens/` were regenerated.

## 5. UI fix: layout issues from the Android recording

Three problems from the owner's Android Telegram recording. The fixes are in the Mini App
frontend only.

| Issue | Root cause | Fix |
|---|---|---|
| Image details scroll sideways | The usage table (6 no-wrap columns) sat in its card without the scroll wrapper the Usage screen uses. At 320–390 px it made the page 494 px wide. In RTL the extra width is on the left, so the whole page panned. Long unbroken values (JSON in "uncertain") also spilled past their card. | The table is in a `.table-wrap` region (keyboard-focusable, scrolls inside the card). `.card` and `.item-main` use `overflow-wrap: anywhere`, which only breaks a value that cannot fit. A guard on `body`, `overflow-x: clip`, stops any future overflow from panning the page; unlike `hidden`, it keeps the sticky top bar working. |
| Dashboard end under the tab bar | The page's bottom padding was a fixed 104 px. It did not follow the tab bar's real height (taller with large system fonts or Android text zoom). It also ignored Telegram's `viewport_changed`, which reports when the client's sheet still covers the bottom of the WebView. | `main.js` measures the tab bar (`--tabs-h`, via ResizeObserver). It also applies Telegram's stable viewport height (`--vp-gap`): heights marked `is_state_stable: false` are ignored, and the gap is capped at half the screen. The page padding, the tab bar, the toasts and the dialog sheet use both. The default still adds up to 104 px. |
| History loading | Five 64 px placeholder bars stood in for image cards about 108 px tall (136 px below 360 px), so the page jumped when the data came. A slower answer for older filters (or a "load more" page) could also replace a newer one. That gave wrong loading, empty and error transitions. | Three placeholders the size of a card, so the first card lands exactly where its placeholder was. Every reload carries a sequence number, and an answer for older filters is dropped. The shared `section()` helper does the same per target, for example a quick chart-mode switch on the dashboard. |

What was not changed: the dashboard card links (§4), back navigation and scroll restore,
the glass design, other screens' loading states, and everything outside the Mini App.

**Tests.** `tests/test_webapp_layout_fixes.py`, 24 tests. 12 of them fail on the previous
frontend.
- Image details at 320, 360, 390 and 768 px: no element outside the viewport, no content
  spilling past its box, page width equal to the viewport, RTL kept.
- The usage table scrolls inside its region.
- The page cannot pan sideways, and the top bar stays sticky.
- The dashboard's last block and last tile clear the tab bar at four widths and two heights.
- The clearance holds with a taller tab bar, Telegram safe areas, and a Telegram viewport
  that covers the bottom (unstable and nonsense heights included).
- Dashboard links still work.
- History placeholders match the cards; only the latest filters' answer is shown;
  loading → error → retry → results → empty → results.
- `section()` keeps only its latest load.

**Screenshots.** `test_webapp_shots.py::test_layout_fix_screenshots` runs at 360 px, dark
theme:
- [image text](phase15/screens/fix-image-text.webp)
- [usage table](phase15/screens/fix-image-table.webp)
- [dashboard end](phase15/screens/fix-dashboard-end.webp)
- [history loading](phase15/screens/fix-history-loading.webp)
- [history loaded](phase15/screens/fix-history-loaded.webp)

The history loading state screenshots were regenerated.

**Limits.** Nothing was tested on a real Android device. Telegram's sheet behaviour is
emulated with its documented `viewport_changed` event. In the recording the dashboard had
not been scrolled to the end. With the default tab bar the end already cleared it; the
overlap showed up with a taller tab bar and with a covered viewport, and both now leave a
24 px gap. The full image on the details screen still has no reserved space while it
loads, because history was the screen in scope for loading states.
