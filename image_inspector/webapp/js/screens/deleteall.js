// Screen: delete all my data (Plan §8, §12.3). Two separate confirmations; afterwards the
// session is forgotten and the app shows the signed-out state.

import { api } from '../api.js';
import { act, confirm, h, icon } from '../ui.js';

export const title = 'حذف همهٔ داده\u200cهای من';

/** @param {HTMLElement} el @param {any} _p @param {import('../main.js').Nav} nav */
export function render(el, _p, nav) {
  const check = /** @type {HTMLInputElement} */ (h('input', { type: 'checkbox', id: 'da-check' }));
  const go = /** @type {HTMLButtonElement} */ (h('button', { class: 'btn danger', type: 'button', disabled: true, onclick: async () => {
    const first = await confirm({ title: 'حذف همهٔ داده\u200cها', message: 'همهٔ تصاویر، رکوردها، حذف\u200cشده\u200cها، تنظیمات و آمار شما برای همیشه حذف می\u200cشود. ادامه می\u200cدهید؟', ok: 'ادامه', destructive: true });
    if (!first) return;
    const second = await confirm({ title: 'تأیید نهایی', message: 'این کار قابل بازگشت نیست. همه چیز حذف شود؟', ok: 'حذف همه', destructive: true });
    if (!second) return;
    go.disabled = true;
    try {
      await act(() => api.post('/me/delete-all', { confirm: 'DELETE_ALL' }), 'درخواست حذف ثبت شد.');
    } catch (_) {
      go.disabled = !check.checked;
      return;
    }
    api.forget();
    nav.signedOut();
  } }, icon('danger'), 'حذف همهٔ داده\u200cهای من'));
  check.addEventListener('change', () => { go.disabled = !check.checked; });
  el.append(
    h('div', { class: 'notice glass warn', role: 'note' }, icon('danger'), h('div', null,
      h('p', { text: 'با این کار، همهٔ داده\u200cهای شما فوراً از دسترس خارج می\u200cشود: تصاویر، متن\u200cها، رکوردها، حذف\u200cشده\u200cهای اخیر، خروجی\u200cهای آماده، تنظیمات و آمار روزانه.' }),
      h('p', { text: 'نسخه\u200cهای پشتیبان حداکثر ظرف 7 روز پاک می\u200cشوند. فایل\u200cهایی که قبلاً دانلود کرده\u200cاید و تاریخچهٔ گفت\u200cوگوی تلگرام شامل این حذف نمی\u200cشوند.' }))),
    h('label', { class: 'check glass', for: 'da-check' }, check, h('span', { text: 'می\u200cدانم این کار قابل بازگشت نیست.' })),
    h('div', { class: 'row end' }, go));
}
