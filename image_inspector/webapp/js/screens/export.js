// Screen: export centre (Plan §22, §12.3). Choose parts and a selection, acknowledge the
// notices, then follow the history: status, expiry, single-use link and cancel.

import { api } from '../api.js';
import { bytes, date, num } from '../fmt.js';
import { label } from '../labels.js';
import { act, chip, confirm, empty, h, icon, section, toast } from '../ui.js';
import { tg } from '../tg.js';

export const title = 'خروجی گرفتن';

const ORDER = ['records', 'raw', 'corrected', 'versions', 'review', 'processing', 'usage', 'images', 'originals'];
const DEFAULT_ON = new Set(['records', 'raw', 'corrected', 'review']);
const RANGES = /** @type {Array<[string, string]>} */ ([
  ['', 'همهٔ زمان\u200cها'], ['7d', '7 روز اخیر'], ['30d', '30 روز اخیر'], ['90d', '90 روز اخیر'], ['365d', '365 روز اخیر'],
]);
const KINDS = /** @type {Array<[string, string]>} */ ([
  ['', 'همهٔ انواع'], ['receipt', 'رسید'], ['transaction', 'تراکنش'], ['card', 'کارت'], ['account', 'حساب'],
]);
const STATUSES = /** @type {Array<[string, string]>} */ ([
  ['', 'همه'], ['needs_review', 'نیازمند بازبینی'], ['reviewed', 'بررسی\u200cشده'],
]);
const TONE = /** @type {Record<string, string>} */ ({
  ready: 'good', downloaded: 'info', queued: 'info', building: 'info', failed: 'bad', expired: 'warn', cancelled: 'warn', removed: 'warn',
});

/** @param {Array<[string, string]>} options @param {string} name @param {string} text */
function select(options, name, text) {
  const id = `ex-${name}`;
  const sel = h('select', { id, name }, options.map(([v, t]) => h('option', { value: v }, t)));
  return [h('label', { for: id, text }), sel];
}

/** @param {string} id @param {string} text @param {boolean} [on] */
function checkbox(id, text, on) {
  const box = /** @type {HTMLInputElement} */ (h('input', { type: 'checkbox', id, checked: on }));
  return { box, row: h('label', { class: 'check', for: id }, box, h('span', { text })) };
}

/** @param {HTMLElement} el @param {any} params */
export function render(el, params) {
  const parts = ORDER.map((p) => ({ p, ...checkbox(`ex-part-${p}`, label('export_part', p), DEFAULT_ON.has(p)) }));
  const records = parts[0].box;
  records.checked = true;
  records.disabled = true;  // the records file is always part of the package
  const originals = parts.find((x) => x.p === 'originals');
  const metaWarn = h('p', { class: 'notice warn', role: 'note', hidden: true, text: 'تصویر اصلی همراه با فراداده\u200cهای آن (مانند زمان و موقعیت مکانی دوربین) در فایل قرار می\u200cگیرد.' });
  originals?.box.addEventListener('change', () => { metaWarn.hidden = !originals.box.checked; });
  const full = checkbox('ex-full', 'شامل شماره\u200cهای کامل (در غیر این صورت فقط 4 رقم آخر)');
  const ack = checkbox('ex-ack', 'می\u200cدانم فایل دانلودشده بیرون از کنترل این برنامه است و حذف داده\u200cها به آن نمی\u200cرسد.');
  const query = /** @type {HTMLInputElement} */ (h('input', { id: 'ex-query', type: 'search', maxlength: '100', autocomplete: 'off' }));
  const form = /** @type {HTMLFormElement} */ (h('form', { class: 'card glass stack', 'aria-labelledby': 'ex-new' }));
  const ids = params && Array.isArray(params.image_ids) ? params.image_ids : null;
  const history = h('div');

  form.append(
    h('h2', { id: 'ex-new', text: 'خروجی جدید' }),
    ids ? h('p', { class: 'muted', text: `${num(ids.length)} تصویر انتخاب\u200cشده` }) : h('div', { class: 'grid2' },
      ...select(RANGES, 'range', 'بازهٔ زمانی'), ...select(KINDS, 'kind', 'نوع رکورد'), ...select(STATUSES, 'status', 'وضعیت بازبینی'),
      h('label', { for: 'ex-query', text: 'جست\u200cوجو' }), query),
    h('fieldset', null, h('legend', { text: 'بخش\u200cها' }), parts.map((x) => x.row), metaWarn),
    full.row,
    h('p', { class: 'notice warn', role: 'note', text: 'این فایل شامل اطلاعات مالی حساس است. آن را فقط در جای امن نگه دارید و برای کسی نفرستید.' }),
    ack.row,
    h('div', { class: 'row end' }, h('button', { class: 'btn primary', type: 'submit' }, icon('export'), 'ساخت فایل')));

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!ack.box.checked) {
      toast('لطفاً ابتدا تأیید کنید که فایل بیرون از کنترل برنامه است.');
      ack.box.focus();
      return;
    }
    /** @type {Record<string, any>} */
    const body = { parts: parts.filter((x) => x.box.checked).map((x) => x.p), full_numbers: full.box.checked, acknowledge: 'OUTSIDE_CONTROL' };
    if (ids) body.image_ids = ids;
    else {
      /** @type {Record<string, string>} */
      const f = {};
      for (const name of ['range', 'kind', 'status']) {
        const v = /** @type {HTMLSelectElement} */ (form.querySelector(`[name=${name}]`)).value;
        if (v) f[name] = v;
      }
      if (query.value.trim()) f.query = query.value.trim();
      body.filters = f;
    }
    if (body.parts.includes('originals')) {
      if (!(await confirm({ title: 'تصویر اصلی با فراداده', message: 'فراداده\u200cهای تصویر اصلی ممکن است زمان و موقعیت مکانی را نشان دهد. ادامه می\u200cدهید؟', ok: 'ادامه', destructive: true }))) return;
      body.originals_confirm = 'ORIGINALS_WITH_METADATA';
    }
    await act(() => api.post('/exports', body), 'ساخت فایل آغاز شد.').catch(() => {});
    load();
  });

  /** @type {number|undefined} */
  let timer;
  const load = () => section(history, () => api.get('/exports'), (d) => {
    clearTimeout(timer);
    if (d.items.some((/** @type {any} */ x) => x.status === 'queued' || x.status === 'building')) {
      timer = setTimeout(() => { if (history.isConnected) quiet(); }, 3000);
    }
    return drawHistory(d.items);
  });
  const quiet = async () => {
    try {
      const d = await api.get('/exports');
      history.replaceChildren(drawHistory(d.items));
      if (d.items.some((/** @type {any} */ x) => x.status === 'queued' || x.status === 'building')) timer = setTimeout(() => { if (history.isConnected) quiet(); }, 3000);
    } catch (_) { /* the next manual refresh shows the error */ }
  };
  /** @param {any[]} items */
  const drawHistory = (items) => {
    if (!items.length) return empty('هنوز خروجی\u200cای نساخته\u200cاید.');
    return h('div', { class: 'list', role: 'list', 'aria-label': 'تاریخچهٔ خروجی\u200cها' }, items.map((x) => {
      const status = label('export_status', x.status);
      const lines = [`${num(x.images || 0)} تصویر`, x.size ? bytes(x.size) : null,
        x.parts.map((/** @type {string} */ p) => label('export_part', p)).join('، ')].filter(Boolean).join(' · ');
      const expiry = x.status === 'ready' && x.expires_at ? `انقضا: ${date(x.expires_at, { time: true })}` : null;
      return h('div', { class: 'item glass', role: 'listitem' }, icon('export'), h('div', { class: 'item-main' },
        h('div', { class: 'row wrap' }, h('strong', { dir: 'ltr', text: date(x.created_at, { time: true }) }), chip(status, TONE[x.status] || 'info'),
          x.full_numbers ? chip('شماره\u200cهای کامل', 'warn') : null),
        h('small', { class: 'muted', text: lines }),
        x.failure ? h('small', { class: 'muted', text: `علت: ${label('export_failure', x.failure)}` }) : null,
        expiry ? h('small', { class: 'muted', text: expiry }) : null,
        h('div', { class: 'row wrap' },
          x.status === 'ready' && !x.link_expires_at ? h('button', { class: 'btn small primary', type: 'button', onclick: () => download(x) }, icon('export'), 'دانلود') : null,
          ['queued', 'building', 'ready'].includes(x.status) ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
            if (!(await confirm({ message: 'این خروجی لغو و فایل آن حذف شود؟', ok: 'لغو خروجی', destructive: true }))) return;
            await act(() => api.post(`/exports/${x.id}/cancel`), 'لغو شد.').catch(() => {});
            load();
          } }, icon('x'), 'لغو') : null)));
    }));
  };
  /** @param {any} x */
  const download = async (x) => {
    let link;
    try {
      link = await act(() => api.post(`/exports/${x.id}/link`));
    } catch (_) {
      load();
      return;
    }
    const url = new URL(link.url, location.origin).href;
    const name = `export-${String(x.created_at).slice(0, 10)}.zip`;
    if (!tg.download(url, name)) {
      const a = h('a', { href: url, download: name, rel: 'noopener' });
      document.body.append(a);
      a.click();
      a.remove();
    }
    toast('پیوند دانلود فقط یک بار و تا 10 دقیقه کار می\u200cکند.');
    setTimeout(load, 1500);
  };

  el.append(form, h('h2', { class: 'section-title', text: 'تاریخچهٔ خروجی\u200cها' }), history);
  load();
  return () => clearTimeout(timer);
}
