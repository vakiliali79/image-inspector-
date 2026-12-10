// Record detail and manual review (Plan §12.3 screen 12, §21): AI and user values side by
// side, field editing with version history, undo and restore, classification changes with
// restore of the AI value, review marks. Nothing here confirms a payment or a transfer.

import { ApiError, api } from '../api.js';
import { date, num } from '../fmt.js';
import { L, label, valueLabel } from '../labels.js';
import { act, chip, confirm, h, icon, section, toast } from '../ui.js';
import { fieldValue } from './records.js';

export const title = 'جزئیات سابقه';

const EDITABLE_DIMENSIONS = /** @type {Record<string, string[]>} */ ({
  receipt: ['receipt_category'], transaction: ['transaction_type'], card: ['card_role', 'card_visibility'],
  account: ['account_kind', 'account_role', 'account_visibility'],
});

/** @param {unknown} err */
function conflictHint(err) {
  if (err instanceof ApiError && err.status === 409) toast('این مقدار در این فاصله تغییر کرده بود؛ صفحه تازه شد.');
}

/** @param {any} f @param {() => void} reload */
function fieldRow(f, reload) {
  const box = h('div', { class: 'field-row glass' });
  const view = () => {
    box.replaceChildren(...[
      h('div', { class: 'row wrap' }, h('strong', { text: label('field_name', f.name) }),
        chip(label('field_status', f.status), f.status === 'readable' ? 'good' : 'warn'),
        chip(`منبع: ${label('source', f.source)}`, f.source === 'user' ? 'good' : 'info'),
        f.review_state !== 'unreviewed' ? chip(label('review_state', f.review_state), 'info') : null),
      h('div', { class: 'kv' }, h('span', { class: 'muted', text: 'مقدار پردازشگر' }), fieldValue({ ...f, value: f.ai_value })),
      f.edited ? h('div', { class: 'kv' }, h('span', { class: 'muted', text: 'مقدار شما' }), fieldValue(f)) : null,
      (f.findings || []).length ? h('ul', { class: 'plain warn-text' }, f.findings.map((/** @type {string} */ k) => h('li', { text: label('finding', k) }))) : null,
      h('div', { class: 'row wrap actions' },
        h('button', { class: 'btn small', type: 'button', onclick: edit }, icon('edit'), 'ویرایش'),
        h('button', { class: 'btn small', type: 'button', onclick: versions }, 'نسخه\u200cها'),
        f.edited ? h('button', { class: 'btn small', type: 'button', onclick: undo }, icon('restore'), 'بازگردانی تغییر آخر') : null,
        h('button', { class: 'btn small', type: 'button', onclick: () => mark('reviewed') }, icon('check'), 'بررسی\u200cشده'),
        h('button', { class: 'btn small', type: 'button', onclick: () => mark('incorrect') }, 'نادرست'),
        h('button', { class: 'btn small', type: 'button', onclick: () => mark('uncertain') }, 'نامطمئن')),
    ].filter((n) => n));  // replaceChildren would render null as text
  };
  const edit = () => {
    const input = /** @type {HTMLInputElement} */ (h('input', { class: 'input', dir: 'auto', value: f.value ?? '', maxlength: '2000', 'aria-label': `مقدار تازهٔ ${label('field_name', f.name)}` }));
    box.replaceChildren(h('form', { class: 'stack', onsubmit: async (/** @type {Event} */ e) => {
      e.preventDefault();
      try {
        await act(() => api.patch(`/fields/${f.id}`, { value: input.value, expected_version: f.version }), `«${f.ai_value ?? '—'}» ← «${input.value}» ثبت شد.`);
      } catch (err) {
        conflictHint(err);
      }
      reload();
    } },
    h('label', { class: 'field' }, `${label('field_name', f.name)} (مقدار پردازشگر: `, h('span', { dir: 'auto', text: f.ai_value ?? '—' }), ')', input),
    h('p', { class: 'muted small', text: 'مقدار پردازشگر همیشه نگه داشته می\u200cشود و قابل بازگردانی است.' }),
    h('div', { class: 'row end' }, h('button', { class: 'btn', type: 'button', onclick: view }, 'انصراف'), h('button', { class: 'btn primary', type: 'submit' }, 'ذخیره'))));
    input.focus();
  };
  const undo = async () => {
    try {
      await act(() => api.post(`/fields/${f.id}/undo`, { expected_version: f.version }), 'تغییر آخر برگشت.');
    } catch (err) {
      conflictHint(err);
    }
    reload();
  };
  /** @param {string} m */
  const mark = async (m) => {
    await act(() => api.post(`/fields/${f.id}/marks`, { mark: m }), `علامت «${label('mark', m)}» ثبت شد.`).catch(() => {});
    reload();
  };
  const versions = () => {
    const holder = h('div');
    box.replaceChildren(holder, h('button', { class: 'btn', type: 'button', onclick: view }, 'بستن'));
    section(holder, () => api.get(`/fields/${f.id}/versions`), (v) => h('ol', { class: 'plain timeline' }, v.versions.map((/** @type {any} */ x) =>
      h('li', null, h('strong', { dir: 'ltr', text: `v${num(x.version)}` }), ' ', fieldValue({ ...f, value: x.value }), ' ',
        chip(label('source', x.source), x.source === 'user' ? 'good' : 'info'), h('small', { class: 'muted', dir: 'ltr', text: ` ${date(x.created_at)}` }),
        x.version !== v.versions[v.versions.length - 1].version ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
          try {
            await act(() => api.post(`/fields/${f.id}/restore`, { version: x.version, expected_version: f.version }), `نسخهٔ ${x.version} بازگردانده شد.`);
          } catch (err) {
            conflictHint(err);
          }
          reload();
        } }, 'بازگردانی این نسخه') : null))));
  };
  view();
  return box;
}

/** @param {string} recordId @param {string} dim @param {any} c @param {() => void} reload */
function classRow(recordId, dim, c, reload) {
  const options = Object.keys(L.shared.value[dim] || {});
  const select = /** @type {HTMLSelectElement} */ (h('select', { class: 'input', 'aria-label': `تغییر ${dim}` },
    ...options.map((o) => h('option', { value: o, text: valueLabel(dim, o), selected: o === c.value }))));
  select.addEventListener('change', async () => {
    await act(() => api.post(`/records/${recordId}/classifications`, { dimension: dim, value: select.value }),
      `${valueLabel(dim, c.ai_value)} ← ${valueLabel(dim, select.value)}`).catch(() => {});
    reload();
  });
  return h('div', { class: 'field-row glass' },
    h('div', { class: 'row wrap' }, h('strong', { text: DIM_LABELS[dim] || dim }), chip(`منبع: ${label('source', c.source)}`, c.source === 'user' ? 'good' : 'info'),
      h('small', { class: 'muted', text: 'اطمینان: نامشخص' })),
    h('div', { class: 'kv' }, h('span', { class: 'muted', text: 'مقدار پردازشگر' }), h('span', { text: valueLabel(dim, c.ai_value) })),
    h('label', { class: 'field' }, 'مقدار فعلی', select),
    c.source === 'user' ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
      await act(() => api.post(`/records/${recordId}/restore-ai`, { dimension: dim }), 'مقدار پردازشگر بازگردانده شد.').catch(() => {});
      reload();
    } }, icon('restore'), 'بازگردانی مقدار پردازشگر') : null);
}

/** @type {Record<string, string>} */
const DIM_LABELS = {
  receipt_category: 'دسته\u200cبندی رسید', transaction_type: 'نوع تراکنش', card_role: 'نقش کارت', card_visibility: 'نمایش شماره',
  account_kind: 'نوع شماره', account_role: 'نقش حساب', account_visibility: 'نمایش شماره',
};

/** @param {HTMLElement} el @param {{id: string}} params @param {import('../main.js').Nav} nav */
export function render(el, params, nav) {
  const reload = () => section(el, () => api.get(`/records/${params.id}`), (r) => [
    h('div', { class: 'row wrap' }, h('strong', { text: `${label('kind', r.kind)} ${num(r.ordinal + 1)}` }),
      chip(label('review_state', r.review_state), r.review_state === 'reviewed' ? 'good' : 'info'),
      r.manual_review ? chip('نیازمند بازبینی', 'warn') : null,
      h('button', { class: 'link', type: 'button', onclick: () => nav.go('image', { id: r.image_id }) }, icon('image'), 'تصویر منبع')),
    h('p', { class: 'muted small', text: 'این اطلاعات از تصویر استخراج شده و تأییدنشده است؛ «بررسی\u200cشده» فقط یعنی شما آن را دیده\u200cاید.' }),
    h('section', { class: 'card glass' }, h('h2', { text: 'طبقه\u200cبندی' }),
      ...(EDITABLE_DIMENSIONS[r.kind] || []).filter((d) => r.classifications[d]).map((d) => classRow(r.id, d, r.classifications[d], reload))),
    h('section', { class: 'card glass' }, h('h2', { text: 'فیلدها' }),
      ...(r.fields || []).map((/** @type {any} */ f) => fieldRow(f, reload))),
    h('div', { class: 'row wrap actions' },
      ...['reviewed', 'incorrect', 'uncertain'].map((m) => h('button', { class: 'btn', type: 'button', onclick: async () => {
        if (m === 'incorrect' && !(await confirm({ message: 'این سابقه به\u200cعنوان نادرست علامت بخورد؟', ok: 'علامت بزن' }))) return;
        await act(() => api.post(`/records/${params.id}/marks`, { mark: m }), `علامت «${label('mark', m)}» ثبت شد.`).catch(() => {});
        reload();
      } }, label('mark', m)))),
  ]);
  reload();
}
