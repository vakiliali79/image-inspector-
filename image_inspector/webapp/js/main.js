// Mini App shell (P13): theme, safe areas, session start, tab bar and screen stack.

import { ApiError, api, ensureSession, setInitData } from './api.js';
import { tg } from './tg.js';
import { failure, h, icon, loading } from './ui.js';
import * as dashboard from './screens/dashboard.js';
import * as history from './screens/history.js';
import * as image from './screens/image.js';
import * as records from './screens/records.js';
import * as record from './screens/record.js';
import * as review from './screens/review.js';
import * as more from './screens/more.js';
import * as queue from './screens/queue.js';
import * as usage from './screens/usage.js';
import * as exportCenter from './screens/export.js';
import * as settings from './screens/settings.js';
import * as trash from './screens/trash.js';
import * as help from './screens/help.js';
import * as deleteAll from './screens/deleteall.js';

/** @typedef {{render: (el: HTMLElement, params: any, nav: Nav) => void|(() => void), title: string}} Screen */
/** @typedef {{go: (name: string, params?: any) => void, back: () => void, tab: (name: string) => void, setBadge: (n: number) => void, signedOut: () => void}} Nav */

/** @type {Record<string, Screen>} */
const SCREENS = {
  dashboard, history, image, records, record, review, more, queue, usage,
  export: exportCenter, settings, trash, help, deleteall: deleteAll,
};
const TABS = [
  ['dashboard', 'داشبورد', 'home'],
  ['history', 'تاریخچه', 'history'],
  ['records', 'سوابق مالی', 'records'],
  ['review', 'بازبینی', 'review'],
  ['more', 'بیشتر', 'more'],
];

/** @type {Array<{name: string, params: any, scroll: number}>} */
let stack = [];
/** @type {void|(() => void)} */
let cleanup;

// ------------------------------------------------------------------ appearance

/** @param {string} hex */
function luminance(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || '');
  if (!m) return null;
  const n = parseInt(m[1], 16);
  const ch = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
}

/** @param {number} a @param {number} b */
function contrast(a, b) {
  const [hi, lo] = a > b ? [a, b] : [b, a];
  return (hi + 0.05) / (lo + 0.05);
}

/** @param {string} hex @param {number} alpha */
function rgba(hex, alpha) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

const SCENE = { light: '#e9edfa', dark: '#0a0f1f' };
const ACCENT_VARS = ['--accent', '--accent-text', '--tg-accent', '--accent-glow', '--aurora-accent', '--focus-halo'];

/**
 * Telegram theme parameters: bg_color decides light or dark; button_color with
 * button_text_color become the accent only when the pair has 4.5:1 contrast (otherwise our
 * checked accent stays). The glass palette itself is ours (contrast tested).
 * @param {Record<string, string>} theme
 */
function applyTheme(theme) {
  const bg = luminance(theme.bg_color || '');
  const dark = bg === null ? matchMedia('(prefers-color-scheme: dark)').matches : bg < 0.3;
  const root = document.documentElement;
  root.dataset.theme = dark ? 'dark' : 'light';
  for (const v of ACCENT_VARS) root.style.removeProperty(v);
  const hex = (/** @type {string|undefined} */ v) => (/^#[0-9a-f]{6}$/i.test(v || '') ? String(v) : '');
  const button = hex(theme.button_color);
  const label = hex(theme.button_text_color);
  const lb = luminance(button);
  const ll = luminance(label);
  if (lb !== null) {
    root.style.setProperty('--tg-accent', button);
    root.style.setProperty('--aurora-accent', rgba(button, dark ? 0.26 : 0.20));
    root.style.setProperty('--focus-halo', rgba(button, 0.35));
    if (ll !== null && contrast(lb, ll) >= 4.5) {
      root.style.setProperty('--accent', button);
      root.style.setProperty('--accent-text', label);
      root.style.setProperty('--accent-glow', rgba(button, dark ? 0.40 : 0.32));
    }
  }
  const scene = dark ? SCENE.dark : SCENE.light;
  tg.setHeaderColor(scene);
  tg.setBackgroundColor(scene);
  tg.setBottomBarColor(scene);
}

/** @param {any} inset @param {string} prefix */
function applyInsets(inset, prefix) {
  if (!inset) return;
  for (const side of ['top', 'bottom', 'left', 'right']) {
    const v = Number(inset[side]);
    if (Number.isFinite(v)) document.documentElement.style.setProperty(`--${prefix}-${side}`, `${v}px`);
  }
}

/** Keep the page's bottom padding equal to the tab bar's real height. @param {HTMLElement} bar */
function trackTabBar(bar) {
  new ResizeObserver(() => {
    if (bar.offsetHeight) document.documentElement.style.setProperty('--tabs-h', `${Math.ceil(bar.offsetHeight)}px`);
  }).observe(bar);
}

/** @type {number} last stable visible height Telegram reported (0: none) */
let visibleHeight = 0;

/**
 * Telegram's sheet can cover the bottom of the WebView (before it is expanded, or on some
 * Android clients): lift the tab bar and the page's end above it, as Telegram advises for
 * bottom-pinned elements (viewportStableHeight).
 * @param {any} [d] viewport_changed data
 */
function applyViewport(d) {
  if (d) {
    const height = Number(d.height);
    if (!Number.isFinite(height) || height <= 0 || d.is_state_stable === false) return;
    visibleHeight = height;
  }
  if (!visibleHeight) return;
  const gap = Math.min(Math.max(0, innerHeight - visibleHeight), innerHeight / 2);
  document.documentElement.style.setProperty('--vp-gap', `${Math.round(gap)}px`);
}

function lowPower() {
  const nav = /** @type {any} */ (navigator);
  const weak = (nav.hardwareConcurrency && nav.hardwareConcurrency <= 4) || (nav.deviceMemory && nav.deviceMemory <= 2);
  const blur = CSS.supports('backdrop-filter', 'blur(1px)') || CSS.supports('-webkit-backdrop-filter', 'blur(1px)');
  if (!blur || weak || matchMedia('(prefers-reduced-transparency: reduce)').matches) {
    document.documentElement.classList.add('no-blur');
  }
}

// ------------------------------------------------------------------ navigation

const view = () => /** @type {HTMLElement} */ (document.getElementById('view'));

function draw() {
  if (typeof cleanup === 'function') cleanup();
  cleanup = undefined;
  const top = stack[stack.length - 1];
  const screen = SCREENS[top.name];
  const el = view();
  el.replaceChildren();
  el.dataset.screen = top.name;
  document.title = screen.title;
  const heading = h('h1', { class: 'title', tabindex: '-1', text: screen.title });
  const body = h('div', { class: 'screen-body' });
  const bar = h('header', { class: 'topbar', 'data-screen': top.name },
    stack.length > 1 && !tg.inTelegram
      ? h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'بازگشت', onclick: nav.back }, icon('back'))
      : null,
    heading);
  el.append(bar, body);
  cleanup = screen.render(body, top.params || {}, nav);
  tg.backButton(stack.length > 1);
  for (const b of document.querySelectorAll('#tabs button')) {
    const on = /** @type {HTMLElement} */ (b).dataset.tab === stack[0].name;
    b.setAttribute('aria-current', on ? 'page' : 'false');
  }
  restoreScroll(top.scroll || 0);
  heading.focus({ preventScroll: true });
}

/** @type {(() => void)|undefined} */
let stopRestore;

/**
 * Return to a saved scroll position. Screens load their content asynchronously, so the page
 * may still be too short right after drawing: keep trying while it grows, until the
 * position is reached, the user scrolls or touches, or 3 s pass.
 * @param {number} y
 */
function restoreScroll(y) {
  if (stopRestore) stopRestore();
  scrollTo(0, y);
  if (y <= 0 || Math.abs(scrollY - y) <= 1) return;
  const root = document.documentElement;
  const observer = new ResizeObserver(() => {
    scrollTo(0, y);
    if (Math.abs(scrollY - y) <= 1) stop();
  });
  const timer = setTimeout(() => stop(), 3000);
  const opts = { passive: true, once: true };
  const stop = () => {
    observer.disconnect();
    clearTimeout(timer);
    removeEventListener('wheel', stop);
    removeEventListener('touchstart', stop);
    removeEventListener('keydown', stop);
    stopRestore = undefined;
  };
  addEventListener('wheel', stop, opts);
  addEventListener('touchstart', stop, opts);
  addEventListener('keydown', stop, opts);
  observer.observe(root);
  observer.observe(view());
  stopRestore = stop;
}

/** @type {Nav} */
const nav = {
  go(name, params) {
    if (!SCREENS[name]) return;
    stack[stack.length - 1].scroll = scrollY;
    stack.push({ name, params, scroll: 0 });
    tg.haptic('light');
    draw();
  },
  back() {
    if (stack.length <= 1) return;
    stack.pop();
    draw();
  },
  tab(name) {
    stack = [{ name, params: {}, scroll: 0 }];
    draw();
  },
  setBadge(n) {
    const badge = document.getElementById('review-badge');
    if (!badge) return;
    badge.textContent = n > 99 ? '99+' : String(n);
    badge.hidden = !n;
    badge.setAttribute('aria-label', `${n} مورد برای بازبینی`);
  },
  signedOut() {
    stack = [];
    document.getElementById('tabs')?.setAttribute('hidden', '');
    view().replaceChildren(h('div', { class: 'state glass', 'data-state': 'signed-out' },
      icon('shield'), h('p', { text: 'همهٔ داده\u200cهای شما حذف شد یا در حال حذف است. برای ادامه، برنامه را از داخل تلگرام دوباره باز کنید.' })));
  },
};

function tabBar() {
  const bar = h('nav', { id: 'tabs', class: 'tabs glass', 'aria-label': 'بخش\u200cهای اصلی' });
  for (const [name, label, ic] of TABS) {
    bar.append(h('button', { type: 'button', 'data-tab': name, onclick: () => { tg.haptic('selection'); nav.tab(name); } },
      icon(ic), h('span', { text: label }),
      name === 'review' ? h('span', { id: 'review-badge', class: 'badge', hidden: true }) : null));
  }
  return bar;
}

// ------------------------------------------------------------------ boot

function init() {
  lowPower();
  applyTheme(tg.theme);
  tg.on('theme_changed', (d) => applyTheme((d && d.theme_params) || {}));
  tg.on('safe_area_changed', (d) => applyInsets(d, 'tg-safe'));
  tg.on('content_safe_area_changed', (d) => applyInsets(d, 'tg-content'));
  tg.on('viewport_changed', applyViewport);
  addEventListener('resize', () => applyViewport());
  tg.on('back_button_pressed', () => nav.back());
  addEventListener('keydown', (e) => { if (e.key === 'Escape') nav.back(); });
  const app = /** @type {HTMLElement} */ (document.getElementById('app'));
  app.replaceChildren(h('div', { class: 'scene', 'aria-hidden': 'true' }), h('main', { id: 'view', class: 'view' }), tabBar());
  trackTabBar(/** @type {HTMLElement} */ (document.getElementById('tabs')));
  tg.ready();
  setInitData(tg.initData);
  boot();
}

/** Start (or, after a failure, retry) the session and show the dashboard. */
async function boot() {
  document.getElementById('tabs')?.setAttribute('hidden', '');
  view().replaceChildren(loading());
  try {
    await ensureSession();
  } catch (err) {
    const retry = err instanceof ApiError && (err.status === 0 || err.status >= 500) ? boot : null;
    view().replaceChildren(failure(err, retry));
    return;
  }
  document.getElementById('tabs')?.removeAttribute('hidden');
  nav.tab('dashboard');
  api.get('/dashboard?range=30d').then((d) => nav.setBadge(d.needs_review || 0), () => {});
}

init();
