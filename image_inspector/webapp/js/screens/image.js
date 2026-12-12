// Image detail (Plan §12.3 screen 2): larger image, Section 1 (exact pass-1 text) and,
// separately, Section 2 (pass-2 result), records, classifications, usage, audit, actions.

import { api } from '../api.js';
import { date, maskText, num, usd } from '../fmt.js';
import { label, valueLabel } from '../labels.js';
import { act, chip, confirm, h, icon, section } from '../ui.js';
import { ISSUES, jobChip } from './history.js';

export const title = 'جزئیات تصویر';

const RETRYABLE = new Set(['failed', 'interrupted', 'cancelled']);

/** @param {string} heading @param {...any} children */
const card = (heading, ...children) => h('section', { class: 'card glass' }, h('h2', { text: heading }), ...children);

/**
 * Extracted text with identifier-like numbers masked by default (Plan §12.1) and a toggle.
 * @param {string|null|undefined} text
 */
function rawText(text) {
  const full = text || '';
  const masked = maskText(full);
  const pre = h('pre', { class: 'raw', dir: 'auto', text: masked });
  if (masked === full) return pre;
  const btn = h('button', { type: 'button', class: 'link', 'aria-pressed': 'false' }, icon('eye'), 'نمایش شماره\u200cهای کامل');
  btn.addEventListener('click', () => {
    const shown = btn.getAttribute('aria-pressed') === 'true';
    pre.textContent = shown ? masked : full;
    btn.setAttribute('aria-pressed', shown ? 'false' : 'true');
    if (btn.lastChild) btn.lastChild.textContent = shown ? 'نمایش شماره\u200cهای کامل' : 'پنهان کردن شماره\u200cها';
  });
  return h('div', null, pre, btn);
}

/** A larger image with pinch and double-tap zoom (CSS transform, no library). */
/** @param {string} url */
function zoomable(url) {
  const img = /** @type {HTMLImageElement} */ (h('img', { class: 'zoom-img', src: url, alt: 'تصویر ارسالی (نسخهٔ پاک\u200cشده از فراداده)' }));
  let scale = 1;
  let start = 0;
  const box = h('div', { class: 'zoom', tabindex: '0', 'aria-label': 'برای بزرگ\u200cنمایی دو بار ضربه بزنید' }, img);
  const apply = () => { img.style.transform = `scale(${scale})`; };
  box.addEventListener('dblclick', () => { scale = scale > 1 ? 1 : 2.5; apply(); });
  box.addEventListener('touchstart', (e) => {
    if (e.touches.length === 2) start = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY) / scale;
  }, { passive: true });
  box.addEventListener('touchmove', (e) => {
    if (e.touches.length !== 2 || !start) return;
    const d = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
    scale = Math.min(5, Math.max(1, d / start));
    apply();
  }, { passive: true });
  return box;
}

/** @param {any} rec @param {import('../main.js').Nav} nav */
export function recordSummary(rec, nav) {
  const cls = Object.entries(rec.classifications || {}).map(([dim, c]) => {
    const v = /** @type {any} */ (c);
    return h('li', null, `${valueLabel(dim, v.value)} `, h('small', { class: 'muted', text: `(منبع: ${label('source', v.source)}؛ اطمینان: نامشخص)` }));
  });
  return h('button', { type: 'button', class: 'item glass', onclick: () => nav.go('record', { id: rec.id }) },
    h('div', { class: 'item-main' },
      h('div', { class: 'row' }, h('strong', { text: `${label('kind', rec.kind)} ${num(rec.ordinal + 1)}` }),
        chip(label('review_state', rec.review_state), rec.review_state === 'reviewed' ? 'good' : 'info'),
        rec.manual_review ? chip('نیازمند بازبینی', 'warn') : null),
      cls.length ? h('ul', { class: 'plain' }, cls) : null,
      h('small', { class: 'muted', text: `${num((rec.fields || []).length)} فیلد؛ برای مشاهده و ویرایش ضربه بزنید` })));
}

/** @param {HTMLElement} el @param {{id: string}} params @param {import('../main.js').Nav} nav */
export function render(el, params, nav) {
  /** @type {string|null} */
  let objectUrl = null;
  section(el, () => api.get(`/images/${params.id}`), (d) => {
    const out = [];
    const media = h('div', { class: 'media glass' }, h('div', { class: 'spinner', 'aria-hidden': 'true' }));
    api.objectUrl(`/images/${params.id}/image`).then((url) => {
      objectUrl = url;
      media.replaceChildren(zoomable(url));
    }, () => media.replaceChildren(h('p', { class: 'muted', text: 'تصویر بارگذاری نشد.' })));
    out.push(media);
    const job = d.job;
    out.push(h('div', { class: 'row wrap' },
      h('span', { dir: 'ltr', text: date(d.received_at) }), jobChip(job),
      d.quality ? chip(label('processing_status', d.quality.processing_status), d.quality.processing_status === 'readable' ? 'good' : 'warn') : null,
      ...((d.quality && d.quality.issues) || []).map((/** @type {string} */ i) => chip(ISSUES[i] || i, 'warn')),
      job && job.reason ? chip(label('reason', job.reason), 'bad') : null));
    out.push(card('متن استخراج اولیه',
      h('p', { class: 'muted small', text: 'متن دقیق خوانده\u200cشده در مرحلهٔ اول؛ فقط خواندنی و بدون تغییر.' }),
      d.section1 ? rawText(d.section1.raw_text) : h('p', { text: 'متنی ثبت نشده است.' })));
    const s2 = d.section2;
    out.push(card('نتیجه بازبینی و اصلاح هوشمند',
      !s2 ? h('p', { text: 'بازبینی مرحلهٔ دوم انجام نشده است.' })
        : [s2.status !== 'ok' ? h('p', { class: 'warn-text', text: 'بازبینی و اصلاح هوشمند کامل انجام نشد؛ متن بالا همان استخراج اولیه است.' }) : null,
          h('h3', { text: 'متن اصلاح\u200cشده' }), rawText(s2.corrected_text),
          h('h3', { text: 'اصلاحات' }), (s2.corrections || []).length
            ? h('ul', { class: 'plain' }, s2.corrections.map((/** @type {any} */ c) => h('li', null, h('span', { dir: 'auto', text: maskText(c.original) }), ' ← ', h('span', { dir: 'auto', text: maskText(c.corrected) }), c.reason ? h('small', { class: 'muted', text: ` (${c.reason})` }) : null)))
            : h('p', { class: 'muted', text: 'ندارد' }),
          h('h3', { text: 'موارد مبهم' }), (s2.uncertain || []).length
            ? h('ul', { class: 'plain' }, s2.uncertain.map((/** @type {any} */ u) => h('li', { dir: 'auto', text: maskText(typeof u === 'string' ? u : JSON.stringify(u)) })))
            : h('p', { class: 'muted', text: 'ندارد' }),
          h('h3', { text: 'اعداد مشکوک نیازمند بررسی دستی' }), (s2.suspicious_numbers || []).length
            ? h('ul', { class: 'plain' }, s2.suspicious_numbers.map((/** @type {any} */ s) => h('li', null, h('span', { dir: 'ltr', text: maskText(s.value) }), ' — ', label('finding', s.reason))))
            : h('p', { class: 'muted', text: 'ندارد' })]));
    out.push(card('رکوردهای استخراج\u200cشده', (d.records || []).length
      ? h('div', { class: 'list' }, d.records.map((/** @type {any} */ r) => recordSummary(r, nav)))
      : h('p', { text: 'هیچ رسید، تراکنش، کارت یا حسابی شناسایی نشد.' })));
    out.push(card('مصرف و هزینهٔ برآوردی', (d.usage || []).length
      ? h('div', { class: 'table-wrap', role: 'region', tabindex: '0', 'aria-label': 'جدول مصرف و هزینه' }, h('table', { class: 'table' }, h('thead', null, h('tr', null, ...['مرحله', 'تلاش', 'ورودی', 'خروجی', 'کل', 'هزینهٔ برآوردی'].map((t) => h('th', { scope: 'col', text: t })))),
        h('tbody', null, d.usage.map((/** @type {any} */ u) => h('tr', null,
          h('td', { text: u.pass === 1 ? 'استخراج اولیه' : 'بازبینی و اصلاح' }), h('td', { dir: 'ltr', text: num(u.attempt) }),
          h('td', { dir: 'ltr', text: u.usage_available ? num(u.input_tokens) : 'نامشخص' }), h('td', { dir: 'ltr', text: u.usage_available ? num(u.output_tokens) : 'نامشخص' }),
          h('td', { dir: 'ltr', text: u.usage_available ? num(u.total_tokens) : 'نامشخص' }), h('td', { dir: 'ltr', text: usd(u.estimated_cost_usd) }))))))
      : h('p', { class: 'muted', text: 'مصرفی ثبت نشده است.' })));
    const audit = h('div', null);
    out.push(card('سابقهٔ تغییرات', audit));
    section(audit, () => api.get(`/images/${params.id}/audit`), (a) => (a.items || a).length
      ? h('ol', { class: 'plain timeline' }, (a.items || a).map((/** @type {any} */ e) => h('li', null,
        h('small', { dir: 'ltr', class: 'muted', text: date(e.at) }), ' ', AUDIT[e.action] || e.action,
        e.old_value !== null || e.new_value !== null ? h('span', { class: 'muted', dir: 'auto', text: ` (${maskText(e.old_value ?? '—')} ← ${maskText(e.new_value ?? '—')})` }) : null)))
      : h('p', { class: 'muted', text: 'تغییری ثبت نشده است.' }));
    const actions = h('div', { class: 'row wrap actions' },
      h('button', { class: 'btn', type: 'button', onclick: async () => {
        await act(() => api.post(`/images/${params.id}/marks`, { mark: 'reviewed' }), 'علامت بررسی\u200cشده ثبت شد.');
      } }, icon('check'), 'علامت بررسی\u200cشده'),
      h('button', { class: 'btn', type: 'button', onclick: async () => {
        await act(() => api.post(`/images/${params.id}/marks`, { mark: 'unreadable' }), 'به\u200cعنوان ناخوانا علامت خورد.');
      } }, 'ناخوانا است'),
      job && RETRYABLE.has(job.state) ? h('button', { class: 'btn', type: 'button', onclick: async () => {
        const ok = await confirm({ title: 'تلاش دوباره', message: 'پردازش دوباره درخواست تازه\u200cای به پردازشگر تصویر است و ممکن است دوباره هزینه داشته باشد.', ok: 'تلاش دوباره' });
        if (ok) await act(() => api.post(`/jobs/${job.id}/retry`), 'در صف پردازش قرار گرفت.');
      } }, icon('refresh'), 'تلاش دوباره') : null,
      h('button', { class: 'btn danger', type: 'button', onclick: async () => {
        const ok = await confirm({ title: 'حذف تصویر', message: 'تصویر و همهٔ داده\u200cهای آن به «حذف\u200cشده\u200cهای اخیر» می\u200cرود و تا 30 روز قابل بازگردانی است.', ok: 'حذف', destructive: true });
        if (!ok) return;
        await act(() => api.post(`/images/${params.id}/delete`), 'به «حذف\u200cشده\u200cهای اخیر» منتقل شد.');
        nav.back();
      } }, icon('trash'), 'حذف'));
    out.push(actions);
    return out;
  });
  return () => { if (objectUrl) URL.revokeObjectURL(objectUrl); };
}

/** @type {Record<string, string>} */
export const AUDIT = {
  correct_category: 'اصلاح دسته', correct_type: 'اصلاح نوع', change_role: 'تغییر نقش', correct_kind: 'اصلاح نوع حساب',
  correct_visibility: 'اصلاح وضعیت نمایش', edit_field: 'ویرایش مقدار', restore_version: 'بازگردانی نسخه',
  mark_reviewed: 'علامت بررسی\u200cشده', flag_incorrect: 'علامت نادرست', mark_uncertain: 'علامت نامطمئن',
  mark_unreadable: 'علامت ناخوانا', restore_ai: 'بازگردانی مقدار پردازشگر', delete: 'حذف', restore: 'بازگردانی',
  permanent_delete: 'حذف دائمی', empty_trash: 'خالی کردن حذف\u200cشده\u200cهای اخیر',
};
