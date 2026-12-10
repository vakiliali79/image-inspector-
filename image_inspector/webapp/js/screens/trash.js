// Screen 5: Recently Deleted (Plan §12.3, §8): deletion date and days left of 30,
// multi-select restore, permanent delete (single) and empty, each with a confirmation.

import { api, withQuery } from '../api.js';
import { date, daysLeft, num } from '../fmt.js';
import { act, confirm, empty, h, icon, section } from '../ui.js';

export const title = 'حذف\u200cشده\u200cهای اخیر';

/** @param {HTMLElement} el */
export function render(el) {
  /** @type {Set<string>} */
  const picked = new Set();
  const bar = h('div', { class: 'row wrap actions sticky glass' });
  const body = h('div');
  el.append(h('p', { class: 'muted', text: 'موارد حذف\u200cشده 30 روز اینجا می\u200cمانند و سپس خودکار برای همیشه حذف می\u200cشوند.' }), bar, body);
  const drawBar = (/** @type {number} */ count) => {
    bar.replaceChildren(
      h('button', { class: 'btn', type: 'button', disabled: picked.size === 0, onclick: async () => {
        const ids = [...picked];
        if (!(await confirm({ message: `${num(ids.length)} مورد بازگردانده شود؟`, ok: 'بازگردانی' }))) return;
        await act(() => api.post('/images/restore', { ids }), 'بازگردانده شد.').catch(() => {});
        load();
      } }, icon('restore'), `بازگردانی انتخاب\u200cشده\u200cها (${num(picked.size)})`),
      h('button', { class: 'btn danger', type: 'button', disabled: count === 0, onclick: async () => {
        if (!(await confirm({ title: 'خالی کردن حذف\u200cشده\u200cهای اخیر', message: 'همهٔ این موارد برای همیشه حذف می\u200cشوند و قابل بازگردانی نیستند.', ok: 'حذف دائمی همه', destructive: true }))) return;
        await act(() => api.post('/trash/empty'), 'حذف دائمی آغاز شد.').catch(() => {});
        load();
      } }, icon('trash'), 'خالی کردن'));
  };
  const load = () => {
    picked.clear();
    section(body, () => api.get(withQuery('/trash', { limit: 100 })), (d) => {
      drawBar(d.items.length);
      if (!d.items.length) return empty('موردی در حذف\u200cشده\u200cهای اخیر نیست.');
      return h('div', { class: 'list', role: 'list', 'aria-label': 'موارد حذف\u200cشده' }, d.items.map((/** @type {any} */ it) => {
        const box = /** @type {HTMLInputElement} */ (h('input', { type: 'checkbox', 'aria-label': `انتخاب تصویر ${date(it.received_at)}` }));
        box.addEventListener('change', () => { if (box.checked) picked.add(it.id); else picked.delete(it.id); drawBar(d.items.length); });
        const left = daysLeft(it.deleted_at);
        return h('div', { class: 'item glass', role: 'listitem' }, h('label', { class: 'check' }, box), icon('image'), h('div', { class: 'item-main' },
          h('strong', { dir: 'ltr', text: date(it.received_at) }),
          h('small', { class: 'muted', text: `حذف: ${date(it.deleted_at)} · ${left === null ? '' : `${num(left)} روز از 30 روز باقی مانده`}` }),
          h('div', { class: 'row wrap' },
            h('button', { class: 'btn small', type: 'button', onclick: async () => {
              await act(() => api.post('/images/restore', { ids: [it.id] }), 'بازگردانده شد.').catch(() => {});
              load();
            } }, icon('restore'), 'بازگردانی'),
            h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
              if (!(await confirm({ title: 'حذف دائمی', message: 'این مورد برای همیشه حذف می\u200cشود و قابل بازگردانی نیست.', ok: 'حذف دائمی', destructive: true }))) return;
              await act(() => api.post(`/images/${it.id}/purge`), 'حذف دائمی شد.').catch(() => {});
              load();
            } }, icon('trash'), 'حذف دائمی'))));
      }));
    });
  };
  drawBar(0);
  load();
}
