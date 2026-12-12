# Mini App design system: "Frosted Aurora" glass

Owner requirement (2026-12-12): true glassmorphism across the whole Mini App, inspired by
iOS translucent menus. Frosted surfaces with visible background blur, layered depth, thin
light borders, soft highlights, delicate shadows, an ambient gradient background, floating
navigation and dialogs; no solid dashboard cards, flat Material styling, heavy blur, neon,
or excessive borders and shadows. This file fixes the visual direction and the reusable
components **before** implementation; `image_inspector/webapp/css/app.css` implements it
and its tokens are the single source of truth.

It replaces one P13 decision: P13 limited blur to the fixed tab bar (Plan §12.1, for cost on
low-end phones). The owner now requires blur on every glass surface. The cost is contained
instead by the rules in §6 (tiers, an opaque fallback on weak devices, no animated blur).

## 1. Visual direction

- **Scene.** A calm, deep background of layered gradients with three soft "aurora" light
  pools (one tinted by the Telegram accent). The pools are fixed and static, so blurred
  glass above them shows colour and depth without moving pixels behind every scroll frame.
- **Material.** Frosted glass in three elevations. Each surface is a translucent tint plus
  a backdrop blur with raised saturation, a 1 px light border (stronger on the top edge), a
  soft inner highlight along the top, a faint diagonal sheen, and a shadow that grows with
  elevation. Nothing is pure white or pure black.
- **Light mode**: pale lavender-to-sky scene, white-tinted glass, ink text.
  **Dark mode**: deep indigo-to-slate scene, smoky blue glass, near-white text. The mode
  follows Telegram's `bg_color` (or the system setting outside Telegram).
- **Motion**: short and quiet (120–240 ms, standard easing); press feedback by a slight
  scale and brightness change; sheets rise from the bottom. Everything stops with
  `prefers-reduced-motion`.
- **Typography**: Vazirmatn (bundled subset, OFL), variable weight. Persian text never gets
  letter-spacing. Numbers use tabular figures and ASCII digits, set `dir="ltr"` where mixed.

## 2. Tokens (CSS custom properties)

| Group | Tokens | Notes |
|---|---|---|
| Scene | `--scene-0`, `--scene-1`, `--scene-2`, `--aurora-1..3` | Base gradient stops and the three light pools. |
| Glass tint | `--glass-1`, `--glass-2`, `--glass-3` | Surface (cards, rows), raised (bars, inputs, segmented), floating (tab bar, dialogs, sheets, toasts). Light: white at 0.56 / 0.66 / 0.74; dark: smoky blue at 0.52 / 0.60 / 0.70. |
| Opaque fallback | `--solid-1..3` (`--glass-solid` = `--solid-1`) | Used without `backdrop-filter`, on weak devices and with reduced transparency. Same layout. |
| Blur | `--blur-1: 16px`, `--blur-2: 22px`, `--blur-3: 30px`, `--saturate: 165%` | Never animated. |
| Border | `--edge`, `--edge-top`, `--line` | 1 px; the top edge is brighter (light falls from above). |
| Highlight | `--hi-inner`, `--sheen` | Inset top highlight; a faint 160° sheen gradient on the surface. |
| Elevation | `--shadow-1..3` | Two layers each: a tight contact shadow and a wide soft one; dark mode deeper, never black blobs. |
| Colour | `--text`, `--muted`, `--accent`, `--accent-text`, `--good`, `--warn`, `--bad` and their `-bg` tints, `--info-bg` | WCAG AA (4.5:1) checked by `tests/test_webapp_static.py` on the scene, on glass over the scene, and on the opaque fallback. |
| Shape | `--r-sm: 12px`, `--r-md: 18px`, `--r-lg: 24px`, `--r-pill: 999px` | Controls, cards, floating surfaces, chips and the tab bar. |
| Space | `--s-1..8` = 4, 8, 12, 16, 20, 24, 32, 40 px | All paddings and gaps. |
| Type | `--fs-xs .8125rem`, `--fs-sm .9rem`, `--fs-md 1rem`, `--fs-lg 1.125rem`, `--fs-xl 1.5rem`, `--fs-num 1.4rem` | Line height 1.75 for text, 1.35 for titles. |
| Motion | `--t-fast 120ms`, `--t-med 200ms`, `--t-slow 240ms`, `--ease` | |
| States | `--press-scale .97`, `--hover-lift`, `--focus-ring`, `--disabled-opacity .45` | |

Telegram theme parameters: `bg_color` decides light or dark; `button_color` and
`button_text_color` become `--accent`/`--accent-text` only when the pair reaches 4.5:1
(otherwise our accent stays); the accent also tints one aurora pool. The header, background
and bottom-bar colours of the Telegram client are set to the scene colour so there is no
seam (`web_app_set_header_color`, `web_app_set_background_color`,
`web_app_set_bottom_bar_color`, each only where the client supports it).

## 3. Components

Every component is a class on plain elements built by `js/ui.js` (no framework).

| Component | Class / helper | Tier | Description |
|---|---|---|---|
| Glass surface | `.glass` (+ `.glass-2`, `.glass-3`) | 1–3 | The material itself. Any surface uses it; components pick their tier. |
| Card | `card()` → `.card.glass` | 1 | Content group; title row optional. |
| List row | `.item.glass` | 1 | 64 px minimum, thumbnail, title, meta, chevron. Pressed state. |
| Stat tile | `stat()` → `.stat.glass` | 1 | Label, large tabular number, hint. |
| Linked stat tile | `linkStat()` → `button.stat.glass.stat-link` | 1 → 2 on hover | Same size and colours as a stat tile; the whole card is one native button. Adds a quiet chevron at the inline end, the shared press scale, a tier-2 hover (through the tier variables, so the solid fallback stays opaque) and a visible focus ring. Used only where a matching screen exists. |
| Top bar | `.topbar` | 2 | Sticky floating capsule: back button (outside Telegram) and the large title. |
| Tab bar | `.tabs.glass` | 3 | Floating pill at the bottom with an active "bubble"; badge on Review. The page's bottom padding follows its measured height (`--tabs-h`) and Telegram's stable viewport (`--vp-gap`). |
| Segmented control | `segmented()` → `.segmented.glass` | 2 | Pill track, active segment as a lit glass bubble. |
| Button | `.btn` (`.primary`, `.danger`, `.small`, `.ghost`) | 2 | Glass by default; primary is a luminous accent fill with a highlight. 44 px targets. |
| Icon button | `.icon-btn` | 2 | 44 × 44, round-rect. |
| Inputs | `input`, `select`, `textarea`, `.input` | 2 | Recessed glass (inner shadow), accent focus ring. |
| Check / toggle row | `.check` | 1 | Full-row 44 px hit area. |
| Chip | `chip()` → `.chip` | — | Tinted pill for statuses. |
| Notice | `.notice` (`.warn`, `.good`, `.bad`) | 1 | Inline message with icon. |
| Sticky action bar | `.sticky.glass` | 2 | Selection actions, stays under the top bar. |
| Dialog / sheet | `confirm()` → `.dialog.glass` | 3 | Bottom sheet on phones, centred card from 560 px; scrim dims and slightly blurs. |
| Toast | `toast(text, tone)` → `.toast.glass` | 3 | Floating pill above the tab bar with a tone icon (success, error, info). |
| States | `loading()`, `skeleton(n)`, `empty()`, `failure()`, `success()` | 1 | Loading (spinner and shimmering glass skeleton rows), empty (icon in a glass orb), error (with retry), success. |
| Meter, chart | `.meter`, `.chart` | — | Accent fills with a soft glow; axes in `--line`. |

Interactive states for every control: rest, hover (pointer devices), pressed
(`--press-scale` and a brighter tint), focused (`:focus-visible` ring outside the border),
disabled (`--disabled-opacity`, no pointer events), loading (`aria-busy`, spinner).

## 4. Layout

- One column up to 760 px wide, centred; safe areas from Telegram (`safe_area_changed`,
  `content_safe_area_changed`) and `env(safe-area-inset-*)`.
- The top bar sticks under the safe area; the tab bar floats 8 px above the bottom inset;
  content has bottom padding so the last row is never under the tab bar.
- Stat tiles in a responsive grid (min 150 px); lists full width; dialogs as sheets.
- Full RTL: logical properties only (`inset-inline`, `padding-inline`, `margin-inline`),
  chevrons mirrored, numbers isolated with `dir="ltr"`.

## 5. Accessibility

- AA contrast for text and controls in both modes on glass, scene and fallback (tested).
- 44 × 44 px minimum targets (tested), visible focus ring, focus moves to the screen title on
  navigation, dialogs are `alertdialog` with `aria-modal` and return focus.
- `prefers-reduced-motion`: no transitions, no shimmer. `prefers-reduced-transparency` and
  `forced-colors`: opaque surfaces and system colours with visible borders.
- Icons are decorative (`aria-hidden`) unless standalone (then `role="img"` with a label).

## 6. Performance rules

- Blur only on `.glass` surfaces, never on the scene, never animated, at most 30 px.
- The scene is a fixed layer of static gradients: no animation, no images, no filters.
- `no-blur` (set by `main.js`): no `backdrop-filter` support, ≤ 4 CPU cores or ≤ 2 GB memory,
  or reduced transparency. Every surface then uses its opaque tier colour; borders, radii,
  shadows and layout stay, so the design still reads as layered.
- Virtualised lists (over 100 rows) keep the same classes; only visible rows exist.
- No new dependencies, fonts or images; the only font is the existing subset.
