// Screen 4: review queue (Plan §12.3): images with items that need manual review. The
// field and classification actions are on the record screen (AI value → your value).

import { api } from '../api.js';
import { act, empty, h, icon, list, section } from '../ui.js';
import { Thumbs, imageCard } from './history.js';

export const title = 'بازبینی';

/** @param {HTMLElement} el @param {any} _p @param {import('../main.js').Nav} nav */
export function render(el, _p, nav) {
  const thumbs = new Thumbs();
  const body = h('div');
  el.append(h('p', { class: 'muted', text: 'این موارد نیازمند بررسی دستی شماست. با ضربه روی هر مورد، مقدارها را ببینید، اصلاح کنید یا علامت بزنید. «بررسی\u200cشده» به معنی تأیید مالی نیست.' }), body);
  const load = () => section(body, () => api.get('/review-queue'), (d) => {
    nav.setBadge(d.items.length);
    if (!d.items.length) return empty('موردی برای بازبینی نیست.');
    return list(d.items, 170, (/** @type {any} */ it) => h('div', { class: 'stack' },
      imageCard(it, thumbs, (id) => nav.go('image', { id })),
      h('div', { class: 'row wrap actions' },
        h('button', { class: 'btn small', type: 'button', onclick: async () => {
          await act(() => api.post(`/images/${it.id}/marks`, { mark: 'reviewed' }), 'علامت بررسی\u200cشده ثبت شد.').catch(() => {});
          load();
        } }, icon('check'), 'بررسی\u200cشده'),
        h('button', { class: 'btn small', type: 'button', onclick: async () => {
          await act(() => api.post(`/images/${it.id}/marks`, { mark: 'unreadable' }), 'به\u200cعنوان ناخوانا علامت خورد.').catch(() => {});
          load();
        } }, 'ناخوانا'))), { label: 'موارد نیازمند بازبینی' });
  });
  load();
  return () => thumbs.close();
}
