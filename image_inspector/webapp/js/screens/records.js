// Screen 3: financial records (Plan §12.3): receipts, transactions, cards, accounts and
// IBANs, with counts, search, date, category and role filters. Card and account numbers
// are masked until the user taps «نمایش».

import { api, withQuery } from '../api.js';
import { date, mask, num } from '../fmt.js';
import { L, label, valueLabel } from '../labels.js';
import { chip, empty, failure, h, icon, list, skeleton } from '../ui.js';

export const title = 'سوابق مالی';

const KINDS = /** @type {Array<[string, string]>} */ ([
  ['receipt', 'رسیدها'], ['transaction', 'تراکنش\u200cها'], ['card', 'کارت\u200cها'], ['account', 'حساب و شبا'],
]);
const IDENTIFIERS = new Set(['card_number', 'account_number', 'iban']);

/** A value that is masked until tapped. @param {string|null} value */
export function secret(value) {
  if (!value) return h('span', { class: 'muted', text: 'نامشخص' });
  const text = h('span', { dir: 'ltr', class: 'mono', text: mask(value) });
  const btn = h('button', { type: 'button', class: 'link', 'aria-label': 'نمایش کامل شماره', 'aria-pressed': 'false' }, icon('eye'), 'نمایش');
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    const shown = btn.getAttribute('aria-pressed') === 'true';
    text.textContent = shown ? mask(value) : value;
    btn.setAttribute('aria-pressed', shown ? 'false' : 'true');
    btn.lastChild && (btn.lastChild.textContent = shown ? 'نمایش' : 'پنهان');
  });
  return h('span', { class: 'secret' }, text, btn);
}

/** @param {any} f */
export function fieldValue(f) {
  if (IDENTIFIERS.has(f.name)) return secret(f.value);
  return h('span', { dir: 'auto', text: f.value ?? 'نامشخص' });
}

/** @param {any} r @param {import('../main.js').Nav} nav */
function recordCard(r, nav) {
  const cls = Object.entries(r.classifications || {})
    .filter(([d]) => !d.endsWith('_visibility'))
    .map(([d, c]) => chip(valueLabel(d, /** @type {any} */ (c).value), /** @type {any} */ (c).source === 'user' ? 'good' : 'info'));
  const fields = (r.fields || []).slice(0, 3).map((/** @type {any} */ f) =>
    h('div', { class: 'kv' }, h('span', { class: 'muted', text: label('field_name', f.name) }), fieldValue(f)));
  return h('div', { class: 'item glass', tabindex: '0', role: 'button', 'aria-label': `${label('kind', r.kind)} ${date(r.received_at)}`,
    onclick: () => nav.go('record', { id: r.id }),
    onkeydown: (/** @type {KeyboardEvent} */ e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); nav.go('record', { id: r.id }); } } },
  h('div', { class: 'item-main' },
    h('div', { class: 'row wrap' }, h('strong', { text: label('kind', r.kind) }), ...cls,
      r.manual_review ? chip('نیازمند بازبینی', 'warn') : null,
      h('small', { class: 'muted', dir: 'ltr', text: date(r.received_at) })),
    ...fields));
}

/** @param {HTMLElement} el @param {any} params @param {import('../main.js').Nav} nav */
export function render(el, params, nav) {
  const f = { kind: 'receipt', query: '', from: '', to: '', category: '', role: '', ...(params.filters || {}) };
  const results = h('div', { class: 'results' });
  const counts = h('div', { class: 'row wrap counts' });
  const controls = h('div');
  el.append(counts, controls, results);

  api.get('/dashboard?range=365d').then((d) => {
    const r = d.records || {};
    counts.replaceChildren(...KINDS.map(([k, t]) => chip(`${t}: ${num(r[k] || 0)}`, 'info')),
      h('button', { type: 'button', class: 'link', onclick: () => nav.go('queue', { state: 'failed' }) }, 'پردازش\u200cهای ناموفق'),
      h('button', { type: 'button', class: 'link', onclick: () => nav.tab('review') }, 'نیازمند بازبینی'));
  }, () => {});

  const drawControls = () => {
    const search = /** @type {HTMLInputElement} */ (h('input', { type: 'search', class: 'input', placeholder: 'جستجو در مقدارها', 'aria-label': 'جستجو', value: f.query, maxlength: '100' }));
    const from = /** @type {HTMLInputElement} */ (h('input', { type: 'date', class: 'input', 'aria-label': 'از تاریخ ارسال', value: f.from }));
    const to = /** @type {HTMLInputElement} */ (h('input', { type: 'date', class: 'input', 'aria-label': 'تا تاریخ ارسال', value: f.to }));
    /** @type {HTMLSelectElement|null} */
    let extra = null;
    if (f.kind === 'receipt') {
      extra = /** @type {HTMLSelectElement} */ (h('select', { class: 'input', 'aria-label': 'دسته' }, h('option', { value: '', text: 'همهٔ دسته\u200cها' }),
        ...Object.keys(L.shared.value.receipt_category).map((c) => h('option', { value: c, text: valueLabel('receipt_category', c), selected: c === f.category }))));
    } else if (f.kind === 'card' || f.kind === 'account') {
      extra = /** @type {HTMLSelectElement} */ (h('select', { class: 'input', 'aria-label': 'نقش' }, h('option', { value: '', text: 'همهٔ نقش\u200cها' }),
        ...Object.keys(L.shared.value.card_role).map((c) => h('option', { value: c, text: valueLabel(`${f.kind}_role`, c), selected: c === f.role }))));
    }
    const apply = () => {
      Object.assign(f, { query: search.value, from: from.value, to: to.value });
      if (extra && f.kind === 'receipt') f.category = extra.value;
      else if (extra) f.role = extra.value;
      reload();
    };
    const tabs = h('div', { class: 'segmented glass', role: 'tablist', 'aria-label': 'نوع سابقه' },
      ...KINDS.map(([k, t]) => h('button', { type: 'button', role: 'tab', class: k === f.kind ? 'on' : '', 'aria-selected': k === f.kind ? 'true' : 'false',
        onclick: () => { Object.assign(f, { kind: k, category: '', role: '' }); drawControls(); reload(); } }, t)));
    const form = h('form', { class: 'filters glass', role: 'search', onsubmit: (/** @type {Event} */ e) => { e.preventDefault(); apply(); } },
      h('div', { class: 'row' }, search, h('button', { class: 'icon-btn', type: 'submit', 'aria-label': 'جستجو' }, icon('search'))),
      h('div', { class: 'filter-grid' }, h('label', { class: 'field' }, 'از', from), h('label', { class: 'field' }, 'تا', to), extra));
    for (const c of [from, to, extra]) c?.addEventListener('change', apply);
    controls.replaceChildren(tabs, form);
  };

  /** @type {any[]} */
  let items = [];
  /** @type {string|null} */
  let cursor = null;
  let busy = false;
  const fetchPage = () => api.get(withQuery('/records', {
    kind: f.kind, query: f.query.trim(), from: f.from, to: f.to,
    category: f.kind === 'receipt' ? f.category : '', role: f.kind === 'card' || f.kind === 'account' ? f.role : '', cursor, limit: 50,
  }));
  const draw = () => {
    params.filters = { ...f };
    results.replaceChildren(items.length
      ? list(items, 150, (r) => recordCard(r, nav), { label: 'سوابق', onEnd: cursor ? more : undefined })
      : empty('سابقه\u200cای با این فیلترها پیدا نشد.'));
  };
  async function more() {
    if (busy || !cursor) return;
    busy = true;
    try {
      const page = await fetchPage();
      items = items.concat(page.items);
      cursor = page.next_cursor;
      draw();
    } catch (err) {
      results.append(failure(err, more));
    } finally {
      busy = false;
    }
  }
  async function reload() {
    cursor = null;
    results.replaceChildren(skeleton(5));
    try {
      const page = await fetchPage();
      items = page.items;
      cursor = page.next_cursor;
      draw();
    } catch (err) {
      results.replaceChildren(failure(err, reload));
    }
  }
  drawControls();
  reload();
}
