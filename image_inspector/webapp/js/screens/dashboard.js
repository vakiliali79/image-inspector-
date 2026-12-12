// Screen 1: dashboard (Plan §12.3).

import { api } from '../api.js';
import { barChart } from '../chart.js';
import { bytes, num, usd } from '../fmt.js';
import { h, linkStat, section, segmented, stat } from '../ui.js';

export const title = 'داشبورد';

/**
 * First day (UTC, YYYY-MM-DD) of the dashboard's 30-day window, the same window as the API's
 * `range=30d` preset (today and the 29 days before it), so a card opens the matching list.
 * @param {Date} [now]
 */
export function windowStart(now = new Date()) {
  return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - 29)).toISOString().slice(0, 10);
}

/** @param {Array<{day: string, total_tokens: number, estimated_cost_usd: number, requests: number}>} days */
function byDay(days) {
  /** @type {Map<string, {tokens: number, cost: number, requests: number}>} */
  const out = new Map();
  for (const d of days) {
    const cur = out.get(d.day) || { tokens: 0, cost: 0, requests: 0 };
    cur.tokens += d.total_tokens;
    cur.cost += d.estimated_cost_usd;
    cur.requests += d.requests;
    out.set(d.day, cur);
  }
  return out;
}

/**
 * @param {Map<string, {tokens: number, cost: number, requests: number}>} map
 * @param {number} count @param {'day'|'month'} unit
 */
function series(map, count, unit) {
  const now = new Date();
  const points = [];
  for (let i = count - 1; i >= 0; i--) {
    const d = unit === 'day'
      ? new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - i))
      : new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - i, 1));
    const key = d.toISOString().slice(0, unit === 'day' ? 10 : 7);
    let tokens = 0;
    let cost = 0;
    let requests = 0;
    for (const [k, v] of map) {
      if (k.startsWith(key)) {
        tokens += v.tokens;
        cost += v.cost;
        requests += v.requests;
      }
    }
    points.push({ key, tokens, cost, requests });
  }
  return points;
}

/** @param {HTMLElement} el @param {any} _p @param {import('../main.js').Nav} nav */
export function render(el, _p, nav) {
  const tiles = h('div', { class: 'tiles' });
  const charts = h('div', { class: 'charts' });
  el.append(h('p', { class: 'muted', text: 'آمار 30 روز اخیر؛ هزینه\u200cها برآوردی است.' }), tiles, charts);
  section(tiles, async () => {
    const [d, s] = await Promise.all([api.get('/dashboard?range=30d'), api.get('/me/storage')]);
    return { d, s };
  }, ({ d, s }) => {
    nav.setBadge(d.needs_review || 0);
    const q = d.quality || {};
    const jobs = d.jobs || {};
    const u = d.usage || {};
    const r = d.records || {};
    const from = windowStart();
    // A fresh params object per click: screens write their filter state back into it.
    const go = (/** @type {string} */ name, make = () => ({})) => () => nav.go(name, make());
    /** @param {string} kind */
    const records = (kind) => go('records', () => ({ filters: { kind, from } }));
    // Cards with a matching screen open it (with the same 30-day window where the screen
    // filters by date); the rest (success count, quality, average time) stay plain stats.
    return [
      linkStat('تصویرهای ارسالی', num(d.images), undefined, 'نمایش در تاریخچه', go('history', () => ({ filters: { from } }))),
      stat('پردازش موفق', num(jobs.done || 0)),
      linkStat('خطای فنی', num((jobs.failed || 0) + (jobs.interrupted || 0)), 'جدا از مشکل کیفیت تصویر', 'نمایش پردازش\u200cهای ناموفق', go('queue', () => ({ state: 'failed' }))),
      stat('کیفیت پایین یا ناخوانا', num((q.low_confidence || 0) + (q.partially_readable || 0)), 'مشکل کیفیت تصویر'),
      linkStat('رسیدها', num(r.receipt || 0), undefined, 'نمایش رسیدها', records('receipt')),
      linkStat('تراکنش\u200cها', num(r.transaction || 0), undefined, 'نمایش تراکنش\u200cها', records('transaction')),
      linkStat('کارت\u200cها', num(r.card || 0), undefined, 'نمایش کارت\u200cها', records('card')),
      linkStat('حساب\u200cها و شباها', num(r.account || 0), undefined, 'نمایش حساب\u200cها و شباها', records('account')),
      linkStat('نیازمند بازبینی', num(d.needs_review || 0), undefined, 'باز کردن صف بازبینی', go('review')),
      linkStat('توکن ورودی / خروجی', `${num(u.input_tokens)} / ${num(u.output_tokens)}`, undefined, 'جزئیات مصرف و هزینه', go('usage')),
      linkStat('کل توکن\u200cها', num(u.total_tokens), u.usage_unknown ? `${num(u.usage_unknown)} درخواست با مصرف نامشخص` : undefined, 'جزئیات مصرف و هزینه', go('usage')),
      linkStat('هزینهٔ برآوردی', usd(u.estimated_cost_usd), 'برآورد است، نه صورت\u200cحساب', 'جزئیات مصرف و هزینه', go('usage')),
      stat('میانگین زمان پردازش', d.average_seconds === null || d.average_seconds === undefined ? 'نامشخص' : `${d.average_seconds.toLocaleString('en-US')} s`),
      linkStat('فضای مصرف\u200cشده', `${bytes(s.used_bytes)} / ${bytes(s.quota_bytes)}`, `آزاد: ${bytes(Math.max(0, s.quota_bytes - s.used_bytes))}`, 'فضای ذخیره و تنظیمات', go('settings')),
    ];
  });
  let mode = 'day';
  let metric = 'tokens';
  const drawCharts = () => section(charts, async () => {
    const range = mode === 'day' ? '30d' : '365d';
    return api.get(`/usage?range=${range}`);
  }, (data) => {
    const points = series(byDay(data.days || []), mode === 'day' ? 30 : 12, mode === 'day' ? 'day' : 'month');
    const fmt = metric === 'cost' ? usd : num;
    const values = points.map((p) => ({ label: p.key, value: metric === 'cost' ? p.cost : metric === 'tokens' ? p.tokens : p.requests }));
    return h('div', { class: 'card glass' },
      segmented([['day', 'روزانه (30 روز)'], ['month', 'ماهانه (12 ماه)']], mode, (v) => { mode = v; drawCharts(); }, 'بازهٔ نمودار'),
      segmented([['tokens', 'توکن'], ['cost', 'هزینهٔ برآوردی'], ['requests', 'درخواست']], metric, (v) => { metric = v; drawCharts(); }, 'شاخص نمودار'),
      barChart(values, { title: metric === 'cost' ? 'هزینهٔ برآوردی' : metric === 'tokens' ? 'توکن' : 'درخواست', format: fmt }),
      h('p', { class: 'muted small', text: 'نمودار درخواست\u200cها به پردازشگر تصویر را نشان می\u200cدهد (هر تصویر معمولاً دو درخواست دارد).' }));
  });
  drawCharts();
}
