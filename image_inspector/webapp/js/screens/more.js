// The «بیشتر» tab (Plan §12.2): the remaining screens.

import { h, icon } from '../ui.js';

export const title = 'بیشتر';

const ENTRIES = /** @type {Array<[string, string, string, string]>} */ ([
  ['queue', 'صف پردازش', 'queue', 'وضعیت، لغو و تلاش دوباره'],
  ['usage', 'مصرف و هزینه', 'chart', 'توکن\u200cها، هزینهٔ برآوردی و سقف\u200cها'],
  ['export', 'خروجی گرفتن', 'export', 'فایل JSON و CSV از داده\u200cهای شما'],
  ['settings', 'فضای ذخیره و تنظیمات', 'settings', 'سهمیه، گزارش و حریم خصوصی'],
  ['trash', 'حذف\u200cشده\u200cهای اخیر', 'trash', 'بازگردانی تا 30 روز'],
  ['help', 'راهنما و اطلاعات', 'help', 'نحوهٔ کار، حریم خصوصی و محدودیت\u200cها'],
  ['deleteall', 'حذف همهٔ داده\u200cهای من', 'danger', 'حذف دائمی و فوری'],
]);

/** @param {HTMLElement} el @param {any} _p @param {import('../main.js').Nav} nav */
export function render(el, _p, nav) {
  el.append(h('div', { class: 'list menu' }, ENTRIES.map(([name, text, ic, hint]) =>
    h('button', { type: 'button', class: `item glass${name === 'deleteall' ? ' danger-item' : ''}`, onclick: () => nav.go(name) },
      icon(ic), h('div', { class: 'item-main' }, h('strong', { text }), h('small', { class: 'muted', text: hint })), icon('back')))));
}
