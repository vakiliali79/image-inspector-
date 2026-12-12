// UI helpers (P13): DOM creation, inline SVG icons, states, dialogs, toasts, lists.
// Text is always set with textContent (never innerHTML), so stored values cannot inject
// markup.

import { ApiError } from './api.js';
import { tg } from './tg.js';

/**
 * @param {string} tag
 * @param {Record<string, any>|null} [props]
 * @param {...(Node|string|number|null|undefined|false|Array<any>)} children
 * @returns {HTMLElement}
 */
export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') el.className = String(v);
      else if (k === 'text') el.textContent = String(v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (v === true) el.setAttribute(k, '');
      else el.setAttribute(k, String(v));
    }
  }
  append(el, children);
  return el;
}

/** @param {Element} el @param {Array<any>} children */
function append(el, children) {
  for (const c of children) {
    if (c === null || c === undefined || c === false) continue;
    if (Array.isArray(c)) append(el, c);
    else el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

const SVG = 'http://www.w3.org/2000/svg';
// Self-made 24x24 stroke icons (project's own, no third-party set).
/** @type {Record<string, string>} */
const ICONS = {
  home: 'M3 11l9-7 9 7M5 10v10h5v-6h4v6h5V10',
  history: 'M3 12a9 9 0 1 0 3-6.7M3 4v5h5M12 7v5l3 2',
  records: 'M4 5h16M4 10h16M4 15h10M4 20h7',
  review: 'M9 11l2 2 4-4M5 4h14v16H5z',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  back: 'M9 6l6 6-6 6',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
  restore: 'M3 12a9 9 0 1 0 3-6.7M3 4v5h5',
  queue: 'M4 6h16M4 12h16M4 18h9',
  chart: 'M4 20V10M10 20V4M16 20v-7M22 20H2',
  export: 'M12 3v12M7 10l5 5 5-5M5 21h14',
  settings: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19 12l2-1-2-4-2 1-2-2V4h-4v2l-2 2-2-1-2 4 2 1v2l-2 1 2 4 2-1 2 2v2h4v-2l2-2 2 1 2-4-2-1z',
  help: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14M12 17h.01',
  shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  danger: 'M12 4l9 16H3zM12 10v4M12 17h.01',
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
  edit: 'M4 20h4L19 9l-4-4L4 16zM13 7l4 4',
  check: 'M5 12l5 5 9-10',
  info: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v6M12 7.5h.01',
  x: 'M6 6l12 12M18 6L6 18',
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM21 21l-5-5',
  refresh: 'M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6',
  image: 'M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15 9h.01',
};

/** @param {string} name @param {string} [label] accessible name when standalone */
export function icon(name, label) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'icon');
  if (label) {
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', label);
  } else svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(SVG, 'path');
  path.setAttribute('d', ICONS[name] || ICONS.more);
  svg.append(path);
  return svg;
}

// ------------------------------------------------------------------ states

export function loading() {
  return h('div', { class: 'state', role: 'status', 'data-state': 'loading' },
    h('div', { class: 'spinner', 'aria-hidden': 'true' }), h('p', { text: 'در حال بارگذاری…' }));
}

/**
 * Placeholder rows while a list loads (glass skeletons).
 * @param {number} [rows] @param {string} [shape] 'items': rows as tall as an image card
 */
export function skeleton(rows = 4, shape = '') {
  const box = h('div', { class: `skeleton ${shape}`.trim(), role: 'status', 'aria-label': 'در حال بارگذاری…', 'data-state': 'loading' });
  for (let i = 0; i < rows; i++) box.append(h('div', { 'aria-hidden': 'true' }));
  return box;
}

/** @param {string} text */
export function success(text) {
  return h('div', { class: 'state glass success', role: 'status', 'data-state': 'success' }, icon('check'), h('p', { text }));
}

/** A tier-1 glass card. @param {...any} children */
export function card(...children) {
  return h('div', { class: 'card glass' }, ...children);
}

/** @param {string} text */
export function empty(text) {
  return h('div', { class: 'state glass', 'data-state': 'empty' }, icon('image'), h('p', { text }));
}

/** @type {Record<string, string>} */
const ERROR_TEXT = {
  offline: 'اتصال به اینترنت برقرار نیست.',
  network: 'ارتباط با سرور برقرار نشد.',
  timeout: 'پاسخ سرور طول کشید.',
  unauthenticated: 'نشست شما به پایان رسید. برنامه را از داخل تلگرام دوباره باز کنید.',
  no_init_data: 'این برنامه باید از داخل تلگرام باز شود.',
  expired: 'اعتبار ورود تمام شده است. برنامه را از داخل تلگرام دوباره باز کنید.',
  not_allowed: 'شما اجازهٔ استفاده از این برنامه را ندارید.',
  forbidden: 'شما اجازهٔ استفاده از این برنامه را ندارید.',
  rate_limited: 'تعداد درخواست\u200cها زیاد است. کمی بعد دوباره تلاش کنید.',
  busy: 'سرور مشغول است. کمی بعد دوباره تلاش کنید.',
  storage_unavailable: 'ذخیره\u200cسازی موقتاً در دسترس نیست.',
  not_found: 'این مورد پیدا نشد.',
  conflict: 'این مورد در این فاصله تغییر کرده است. صفحه را تازه کنید.',
  invalid_value: 'مقدار واردشده معتبر نیست.',
  internal: 'خطای داخلی رخ داد.',
};

/** @param {unknown} err */
export function errorText(err) {
  if (err instanceof ApiError) {
    if (err.status === 401 && ERROR_TEXT[err.code] === undefined) return ERROR_TEXT.unauthenticated;
    return ERROR_TEXT[err.code] || `خطا (${err.status || 'شبکه'})`;
  }
  return ERROR_TEXT.internal;
}

/** @param {unknown} err @param {(() => void)|null} [retry] */
export function failure(err, retry) {
  return h('div', { class: 'state glass error', role: 'alert', 'data-state': 'error' },
    icon('danger'), h('p', { text: errorText(err) }),
    retry ? h('button', { class: 'btn', type: 'button', onclick: retry }, icon('refresh'), 'تلاش دوباره') : null);
}

/**
 * Render an async section: loading, then content, empty or error (with retry).
 * @param {HTMLElement} target
 * @param {() => Promise<any>} load
 * @param {(data: any) => Node|Node[]|null} render
 */
export async function section(target, load, render) {
  // Only the latest load of a target may fill it (a quick second load, e.g. a chart mode
  // switch, must not be overwritten by the slower first answer).
  const run = (sectionRuns.get(target) || 0) + 1;
  sectionRuns.set(target, run);
  target.replaceChildren(loading());
  try {
    const data = await load();
    if (sectionRuns.get(target) !== run) return;
    const out = render(data);
    target.replaceChildren(...(Array.isArray(out) ? out : [out]).filter((n) => n));  // null would render as text
  } catch (err) {
    if (sectionRuns.get(target) !== run) return;
    target.replaceChildren(failure(err, () => section(target, load, render)));
  }
}

/** @type {WeakMap<HTMLElement, number>} */
const sectionRuns = new WeakMap();

// ------------------------------------------------------------------ small components

/** @param {string} text @param {string} [tone] good|warn|bad|info */
export function chip(text, tone = 'info') {
  return h('span', { class: `chip ${tone}` }, text);
}

/**
 * Segmented control.
 * @param {Array<[string, string]>} options [value, label]
 * @param {string} value @param {(v: string) => void} onchange @param {string} label
 */
export function segmented(options, value, onchange, label) {
  const box = h('div', { class: 'segmented glass', role: 'tablist', 'aria-label': label });
  for (const [v, text] of options) {
    box.append(h('button', {
      type: 'button', role: 'tab', 'aria-selected': v === value ? 'true' : 'false',
      class: v === value ? 'on' : '',
      onclick: () => { tg.haptic('selection'); onchange(v); },
    }, text));
  }
  return box;
}

/** @param {string} label @param {string} value @param {string} [hint] */
export function stat(label, value, hint) {
  return h('div', { class: 'stat glass' }, h('span', { class: 'stat-label', text: label }),
    h('strong', { class: 'stat-value', dir: 'ltr', text: value }), hint ? h('small', { text: hint }) : null);
}

/**
 * A stat card that opens a related screen: the whole card is one native button (Enter and
 * Space work; a tap that turns into a scroll does not fire). The accessible name says the
 * value and where it leads; the chevron is decorative.
 * @param {string} label @param {string} value @param {string|undefined} hint
 * @param {string} dest where it leads, for the accessible name @param {() => void} open
 */
export function linkStat(label, value, hint, dest, open) {
  return h('button', { type: 'button', class: 'stat glass stat-link', 'aria-label': `${label}: ${value}${hint ? `، ${hint}` : ''}. ${dest}`, onclick: open },
    h('span', { class: 'stat-label', text: label }),
    h('strong', { class: 'stat-value', dir: 'ltr', text: value }), hint ? h('small', { text: hint }) : null,
    h('span', { class: 'stat-go', 'aria-hidden': 'true' }, icon('back')));
}

/** @param {string} text @param {'good'|'bad'|'info'} [tone] */
export function toast(text, tone = 'info') {
  const root = document.getElementById('toasts');
  if (!root) return;
  const el = h('div', { class: `toast glass ${tone}`, role: 'status' },
    icon(tone === 'good' ? 'check' : tone === 'bad' ? 'danger' : 'info'), h('span', { text }));
  root.append(el);
  setTimeout(() => el.remove(), 3500);
}

/**
 * Confirmation: Telegram's native popup when available, else our dialog.
 * @param {{title?: string, message: string, ok: string, destructive?: boolean}} p
 * @returns {Promise<boolean>}
 */
export async function confirm(p) {
  const native = await tg.confirm({ ...p, cancel: 'انصراف' });
  if (native !== null) return native;
  return new Promise((resolve) => {
    const root = document.getElementById('modal-root');
    if (!root) return resolve(false);
    const done = (/** @type {boolean} */ v) => {
      root.replaceChildren();
      root.hidden = true;
      resolve(v);
    };
    const ok = h('button', { class: `btn ${p.destructive ? 'danger' : 'primary'}`, type: 'button', onclick: () => done(true) }, p.ok);
    const dialog = h('div', { class: 'dialog glass', role: 'alertdialog', 'aria-modal': 'true', 'aria-labelledby': 'dlg-t', 'aria-describedby': 'dlg-m' },
      h('h2', { id: 'dlg-t', text: p.title || 'تأیید' }), h('p', { id: 'dlg-m', text: p.message }),
      h('div', { class: 'row end' }, h('button', { class: 'btn', type: 'button', onclick: () => done(false) }, 'انصراف'), ok));
    root.replaceChildren(h('div', { class: 'scrim', onclick: (/** @type {Event} */ e) => { if (e.target === e.currentTarget) done(false); } }, dialog));
    root.hidden = false;
    ok.focus();
  });
}

/**
 * Run an action with haptics, a toast and error display.
 * @param {() => Promise<any>} fn @param {string} [success]
 */
export async function act(fn, success) {
  try {
    const out = await fn();
    tg.haptic('success');
    if (success) toast(success, 'good');
    return out;
  } catch (err) {
    tg.haptic('error');
    toast(errorText(err), 'bad');
    throw err;
  }
}

/**
 * A list virtualised beyond 100 items (Plan §12.1): fixed row height, only the visible
 * window (plus a margin) is in the DOM.
 * @template T
 * @param {T[]} items @param {number} rowHeight @param {(item: T) => HTMLElement} render
 * @param {{onEnd?: () => void, label: string}} opt
 */
export function list(items, rowHeight, render, opt) {
  const box = h('div', { class: 'list', role: 'list', 'aria-label': opt.label });
  if (items.length <= 100) {
    for (const it of items) box.append(withRole(render(it)));
    if (opt.onEnd) box.append(sentinel(opt.onEnd));
    return box;
  }
  box.classList.add('virtual');
  box.style.height = `${items.length * rowHeight}px`;
  let started = false;
  const draw = () => {
    if (started && !box.isConnected) {
      removeEventListener('scroll', draw);  // the screen was left
      return;
    }
    started = true;
    const top = box.getBoundingClientRect().top;
    const first = Math.max(0, Math.floor(-top / rowHeight) - 10);
    const last = Math.min(items.length, first + Math.ceil(innerHeight / rowHeight) + 20);
    const rows = [];
    for (let i = first; i < last; i++) {
      const el = withRole(render(items[i]));
      el.style.position = 'absolute';
      el.style.insetInline = '0';
      el.style.top = `${i * rowHeight}px`;
      el.style.height = `${rowHeight - 12}px`;
      rows.push(el);
    }
    box.replaceChildren(...rows);
    if (opt.onEnd && last >= items.length - 5) opt.onEnd();
  };
  requestAnimationFrame(draw);
  addEventListener('scroll', draw, { passive: true });
  box.dataset.virtual = String(items.length);
  return box;
}

/** @param {HTMLElement} el */
function withRole(el) {
  el.setAttribute('role', 'listitem');
  return el;
}

/** @param {() => void} fn */
function sentinel(fn) {
  const el = h('div', { class: 'sentinel', 'aria-hidden': 'true' });
  const io = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) {
      io.disconnect();
      fn();
    }
  });
  io.observe(el);
  return el;
}
