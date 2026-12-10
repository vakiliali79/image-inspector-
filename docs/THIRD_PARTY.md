# Third-party material in the Mini App (P13)

The Python package inventory is in `THIRD_PARTY_LICENSES.md`. This file covers what the
Mini App frontend (`image_inspector/webapp/`) ships or deliberately does not ship.

The frontend has **no runtime dependency**: no framework, no chart or icon library, no CDN.
All JavaScript, CSS and icons are the project's own code. The only third-party file served
to the browser is the font below.

## 1. Vazirmatn (font) — shipped

| Item | Value |
|---|---|
| File | `image_inspector/webapp/fonts/vazirmatn-subset.woff2` |
| Size | 58,164 bytes (budget: 60 KB, Plan §12.1) |
| SHA-256 | `331354ccd79e4c3d4bbd53abe3e391016b7dddb82700910aadfcd4a087e5c6ec` |
| Upstream | Vazirmatn v33.003 by Saber Rastikerdar, https://github.com/rastikerdar/vazirmatn |
| Source archive | `vazirmatn-v33.003.zip` from the v33.003 GitHub release, SHA-256 `0a9afd41967e6f57096a56a181a23f81a2b999b62f1f2a4e4b26736580854fdb`, downloaded 2026-12-10 |
| Source file | `fonts/webfonts/Vazirmatn[wght].woff2` (variable weight) |
| Licence | SIL Open Font License 1.1; the licence text is shipped next to the font as `fonts/OFL.txt` (copied from the release) |
| Modification | Subset only (no glyph changes), as the OFL allows. Reserved font name: none is declared in the release's licence file. |

How the subset was made: `pyftsubset` from fontTools 4.55.3 (MIT, run once through `uvx`,
not a dependency) on the source file, with `--layout-features='*'` and `--flavor=woff2`. The
exact command line was not kept. The result was read back with the same fontTools
version: the font maps these 194 code points, and keeps its OpenType features (including
`init`, `medi`, `fina`, `rlig`, `liga`, `ccmp` and `tnum`):

```text
U+0020-007E,U+00A0,U+00AB,U+00BB,U+00D7,U+060C,U+061B,U+061F,U+0621-063A,U+0640-0652,
U+0654,U+0660-066C,U+0670,U+067E,U+0686,U+0698,U+06A9,U+06AF,U+06BE,U+06C0,U+06CC,
U+06D5,U+06F0-06F9,U+200C-200F,U+2013-2014,U+2018-2019,U+201C-201D,U+2022,U+2026,U+2212
```

To reproduce: `pyftsubset 'Vazirmatn[wght].woff2' --unicodes=<the list above>
--layout-features='*' --flavor=woff2 --output-file=vazirmatn-subset.woff2`. The bytes may
differ by fontTools version, so the hash above is the reference. Characters outside the
list fall back to the system font.
`tests/test_webapp_static.py::test_font_is_the_pinned_subset` checks the hash, and
`tests/test_repo_hygiene.py::test_bundled_font_is_documented` checks this record.

## 2. Telegram's `telegram-web-app.js` — **not** shipped (owner decision item)

The plan (§12.1, §14.2, Q7) expected Telegram's Mini App script to be vendored with its
hash. On inspection the file carries **no licence statement**:

| Item | Value |
|---|---|
| URL | `https://telegram.org/js/telegram-web-app.js` |
| Fetched | 2026-12-10, 127,770 bytes |
| SHA-256 | `baa788a6f686f4238db1b82ce8e76470930af7411b18b521ebb95a2c1480a267` |
| Licence | none stated in the file or next to it |

Q7's rule is "no redistribution without a confirmed licence", and loading it from
telegram.org at runtime would break the "no external runtime requests" requirement. So the
script is neither in the repository nor loaded. Instead, `js/tg.js` is the project's own
small bridge that speaks the documented Mini App event protocol
(https://core.telegram.org/api/web-events):

- launch parameters (`tgWebAppData`, `tgWebAppVersion`, `tgWebAppPlatform`,
  `tgWebAppThemeParams`) come from the URL fragment and stay in memory;
- outgoing events through `window.TelegramWebviewProxy.postEvent` (mobile and desktop
  clients) or `postMessage` to `https://web.telegram.org` (web clients);
- incoming events through `window.Telegram.WebView.receiveEvent` or `message` events,
  accepted only from `https://web.telegram.org`;
- only the events the app uses: ready, expand, theme, safe areas, back button, haptics,
  the confirmation popup, header colour and file download.

Security notes on the bridge: no `eval` and no dynamic code; incoming data is parsed as
JSON and used only for colours, insets and button IDs; the launch data is sent once to
`POST /api/v1/session` and never stored. `tests/test_webapp_static.py` checks that no
Telegram script is present or referenced.

**Owner decision:** keep the own bridge (current state), or confirm a licence for
Telegram's script so it can be vendored with its hash. The owner's manual acceptance on
Android, iOS and Desktop is also the check that the bridge works in real clients (back
button, popups, haptics, safe areas, download); the automated tests cannot run inside a
Telegram client.

## 3. Development-only tools

- **Playwright for Python 1.63.0** (Apache-2.0) with **greenlet 3.5.6** (MIT AND PSF-2.0)
  and **pyee 13.0.1** (MIT): the Mini App browser tests. They drive the Chromium build
  preinstalled on the test machine. Not in the runtime image; the browser tests are also
  excluded from the Docker test stage (`.dockerignore`), which has no browser.
- **fontTools 4.55.3** (MIT): used once to make the font subset (§1). Not a dependency.
