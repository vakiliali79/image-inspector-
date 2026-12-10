// Screen 9: usage and cost (Plan §12.3, §20): per day and per month, pass 1 and pass 2
// separately, unknown shown as «نامشخص»; limits in force and warnings. Costs are estimates.
// Per-request and per-image usage is on each image's detail screen.

import { api } from '../api.js';
import { num, usd } from '../fmt.js';
import { h, section, segmented, stat } from '../ui.js';

export const title = 'مصرف و هزینه';

/** @param {any[]} rows @param {'day'|'month'} unit */
function group(rows, unit) {
  /** @type {Map<string, Record<number, any>>} */
  const out = new Map();
  for (const r of rows) {
    const key = unit === 'day' ? r.day : String(r.day).slice(0, 7);
    const cur = out.get(key) || {};
    const p = cur[r.pass] || { requests: 0, input_tokens: 0, output_tokens: 0, total_tokens: 0, estimated_cost_usd: 0, usage_unknown: 0 };
    for (const k of Object.keys(p)) p[k] += r[k] || 0;
    cur[r.pass] = p;
    out.set(key, cur);
  }
  return [...out.entries()].sort((a, b) => b[0].localeCompare(a[0]));
}

/** @param {any} p */
const cells = (p) => p
  ? [num(p.requests), num(p.input_tokens), num(p.output_tokens), num(p.total_tokens), usd(p.estimated_cost_usd), p.usage_unknown ? num(p.usage_unknown) : '—']
  : ['—', '—', '—', '—', '—', '—'];

/** @param {HTMLElement} el */
export function render(el) {
  const limits = h('div', { class: 'tiles' });
  const table = h('div');
  let unit = /** @type {'day'|'month'} */ ('day');
  el.append(limits, h('p', { class: 'muted small', text: 'هزینه\u200cها برآوردی است و صورت\u200cحساب نیست. هر تصویر معمولاً دو درخواست دارد: استخراج اولیه و بازبینی و اصلاح.' }),
    segmented([['day', 'روزانه'], ['month', 'ماهانه']], unit, (v) => { unit = /** @type {any} */ (v); el.replaceChildren(); render(el); }, 'بازه'), table);
  section(limits, () => api.get('/limits'), (l) => {
    const out = [
      stat('تصویرهای امروز', `${num(l.today.images)} / ${num(l.daily_images)}`),
      stat('تصویرهای این ماه', `${num(l.this_month.images)} / ${num(l.monthly_images)}`),
      stat('هزینهٔ برآوردی این ماه', usd(l.this_month.cost_usd_including_reserved),
        l.monthly_cost_ceiling_usd === null ? 'بدون سقف هزینه' : `سقف: ${usd(l.monthly_cost_ceiling_usd)}`),
    ];
    const warn = [];
    if (l.today.images >= l.daily_images * 0.8) warn.push('به سقف روزانهٔ تصویر نزدیک شده\u200cاید.');
    if (l.this_month.images >= l.monthly_images * 0.8) warn.push('به سقف ماهانهٔ تصویر نزدیک شده\u200cاید.');
    if (l.monthly_cost_ceiling_usd && l.this_month.cost_usd_including_reserved >= l.monthly_cost_ceiling_usd * 0.8) warn.push('به سقف هزینهٔ ماهانه نزدیک شده\u200cاید.');
    return [...out, ...warn.map((w) => h('p', { class: 'warn-text', role: 'status', text: w }))];
  });
  section(table, () => api.get(`/usage?range=${unit === 'day' ? '30d' : '365d'}`), (u) => {
    const rows = group(u.days || [], unit);
    const head = ['بازه', 'مرحله', 'درخواست', 'ورودی', 'خروجی', 'کل', 'هزینهٔ برآوردی', 'مصرف نامشخص'];
    return [
      h('div', { class: 'tiles' }, stat('کل توکن\u200cها', num(u.totals.total_tokens)), stat('هزینهٔ برآوردی', usd(u.totals.estimated_cost_usd)),
        stat('درخواست\u200cها', num(u.totals.requests), u.totals.usage_unknown ? `${num(u.totals.usage_unknown)} با مصرف نامشخص` : undefined)),
      rows.length ? h('div', { class: 'table-wrap glass' }, h('table', { class: 'table' },
        h('thead', null, h('tr', null, head.map((t) => h('th', { scope: 'col', text: t })))),
        h('tbody', null, rows.flatMap(([key, passes]) => [1, 2].map((p) => h('tr', null,
          p === 1 ? h('th', { scope: 'row', rowspan: '2', dir: 'ltr', text: key }) : null,
          h('td', { text: p === 1 ? 'استخراج اولیه' : 'بازبینی و اصلاح' }),
          ...cells(passes[p]).map((c) => h('td', { dir: 'ltr', text: c })))))))) : h('p', { class: 'muted', text: 'در این بازه مصرفی ثبت نشده است.' }),
    ];
  });
}
