// Screen 11: storage and account settings (Plan §12.3): quota, report preferences, limits,
// links to the privacy, retention and deletion controls with the disclosures.

import { api } from '../api.js';
import { bytes, num, usd } from '../fmt.js';
import { act, h, section, stat } from '../ui.js';

export const title = 'فضای ذخیره و تنظیمات';

/** @param {HTMLElement} el @param {any} _p @param {import('../main.js').Nav} nav */
export function render(el, _p, nav) {
  const storage = h('div', { class: 'tiles' });
  const prefs = h('section', { class: 'card glass' });
  const limits = h('div', { class: 'tiles' });
  el.append(storage, prefs, limits,
    h('section', { class: 'card glass' }, h('h2', { text: 'حریم خصوصی و حذف' }),
      h('p', { text: 'نسخه\u200cهای پشتیبان حداکثر 7 روز پس از حذف دائمی باقی می\u200cمانند و از طریق برنامه قابل دسترسی نیستند. شمارش\u200cهای روزانهٔ استفادهٔ شما (بدون محتوا) تا 400 روز می\u200cماند و با «حذف همهٔ داده\u200cها» پاک می\u200cشود.' }),
      h('div', { class: 'row wrap' },
        h('button', { class: 'btn', type: 'button', onclick: () => nav.go('trash') }, 'حذف\u200cشده\u200cهای اخیر'),
        h('button', { class: 'btn', type: 'button', onclick: () => nav.go('help') }, 'راهنما و حریم خصوصی'),
        h('button', { class: 'btn danger', type: 'button', onclick: () => nav.go('deleteall') }, 'حذف همهٔ داده\u200cهای من'))));
  section(storage, () => api.get('/me/storage'), (s) => {
    const pct = s.quota_bytes ? Math.min(100, Math.round((s.used_bytes / s.quota_bytes) * 100)) : 0;
    return [
      wideStat(stat('فضای مصرف\u200cشده', `${bytes(s.used_bytes)} / ${bytes(s.quota_bytes)}`, `${num(pct)}%`),
        h('div', { class: 'meter', role: 'meter', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(pct), 'aria-label': 'فضای مصرف\u200cشده' }, h('span', { style: { width: `${pct}%` } }))),
      stat('تصویرها', num(s.images)), stat('حذف\u200cشده\u200cهای اخیر', num(s.recently_deleted)),
    ];
  });
  section(prefs, () => api.get('/me/settings'), (s) => {
    const detail = /** @type {HTMLSelectElement} */ (h('select', { class: 'input', 'aria-label': 'جزئیات گزارش' },
      h('option', { value: 'short', text: 'خلاصه', selected: s.detail === 'short' }), h('option', { value: 'full', text: 'کامل', selected: s.detail === 'full' })));
    const attach = /** @type {HTMLInputElement} */ (h('input', { type: 'checkbox', checked: s.attach_txt }));
    const low = /** @type {HTMLInputElement} */ (h('input', { type: 'checkbox', checked: s.low_conf_list }));
    const save = () => act(() => api.post('/me/settings', { detail: detail.value, attach_txt: attach.checked, low_conf_list: low.checked }), 'تنظیمات ذخیره شد.').catch(() => {});
    for (const c of [detail, attach, low]) c.addEventListener('change', save);
    return [h('h2', { text: 'گزارش ربات' }),
      h('label', { class: 'field' }, 'جزئیات گزارش', detail),
      h('label', { class: 'check' }, attach, 'پیوست فایل متنی'),
      h('label', { class: 'check' }, low, 'فهرست موارد کم\u200cاطمینان')];
  });
  section(limits, () => api.get('/limits'), (l) => [
    stat('سقف روزانهٔ تصویر', num(l.daily_images)), stat('سقف ماهانهٔ تصویر', num(l.monthly_images)),
    stat('سقف هزینهٔ ماهانه', l.monthly_cost_ceiling_usd === null ? 'ندارد' : usd(l.monthly_cost_ceiling_usd), 'برآوردی'),
    stat('سهمیهٔ فضا', bytes(l.storage_quota_bytes)),
  ]);
}

/** Widen a stat card to the full row and append extra content (the meter). @param {HTMLElement} card @param {HTMLElement} extra */
function wideStat(card, extra) {
  card.classList.add('wide');
  card.append(extra);
  return card;
}
