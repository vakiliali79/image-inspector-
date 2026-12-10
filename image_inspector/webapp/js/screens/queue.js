// Screen 8: processing queue (Plan §12.3, §19): each job with its state, queue position,
// cancel for queued jobs («توقف پس از مرحلهٔ جاری» for running ones) and an explicit
// retry that states it may cost again. Refreshes every 5 seconds while open.

import { api, withQuery } from '../api.js';
import { date, num } from '../fmt.js';
import { label } from '../labels.js';
import { act, chip, confirm, empty, h, icon, section, segmented } from '../ui.js';

export const title = 'صف پردازش';

const RETRYABLE = new Set(['failed', 'interrupted', 'cancelled']);

/** @param {HTMLElement} el @param {{state?: string}} params @param {import('../main.js').Nav} nav */
export function render(el, params, nav) {
  let state = params.state || '';
  const body = h('div');
  const filter = () => segmented([['', 'همه'], ['queued', 'در صف'], ['running', 'در حال پردازش'], ['failed', 'ناموفق'], ['interrupted', 'متوقف']],
    state, (v) => { state = v; params.state = v; el.replaceChildren(filter(), body); load(); }, 'فیلتر وضعیت');
  el.append(filter(), body);
  const load = (quiet = false) => {
    const get = () => api.get(withQuery('/jobs', { state }));
    if (quiet) {
      // Background refresh: replace only on success, never flash a spinner.
      get().then((d) => body.replaceChildren(draw(d)), () => {});
      return;
    }
    section(body, get, draw);
  };
  /** @param {any} d */
  const draw = (d) => {
      if (!d.items.length) return empty('کاری در صف نیست.');
      const queued = d.items.filter((/** @type {any} */ j) => j.state === 'queued')
        .sort((/** @type {any} */ a, /** @type {any} */ b) => String(a.queued_at).localeCompare(String(b.queued_at)));
      return h('div', { class: 'list', role: 'list', 'aria-label': 'کارها' }, d.items.map((/** @type {any} */ j) => {
        const pos = queued.indexOf(j);
        const tone = j.state === 'done' ? 'good' : RETRYABLE.has(j.state) ? 'bad' : 'warn';
        return h('div', { class: 'item glass', role: 'listitem' }, h('div', { class: 'item-main' },
          h('div', { class: 'row wrap' }, chip(label('job_state', j.state), tone),
            pos >= 0 ? chip(`نوبت ${num(pos + 1)}`, 'info') : null,
            h('small', { class: 'muted', dir: 'ltr', text: date(j.queued_at) })),
          h('div', { class: 'muted small', text: `مرحلهٔ اول: ${label('pass_state', j.pass1)} · مرحلهٔ دوم: ${label('pass_state', j.pass2)}` }),
          j.reason ? h('div', { class: 'warn-text small', text: label('reason', j.reason) }) : null,
          h('div', { class: 'row wrap actions' },
            h('button', { class: 'link', type: 'button', onclick: () => nav.go('image', { id: j.image_id }) }, icon('image'), 'تصویر'),
            j.state === 'queued' || j.state === 'running' ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
              const ok = await confirm({ message: j.state === 'running' ? 'پردازش پس از پایان مرحلهٔ جاری متوقف می\u200cشود.' : 'این کار از صف حذف شود؟', ok: j.state === 'running' ? 'توقف پس از مرحلهٔ جاری' : 'لغو' });
              if (ok) await act(() => api.post(`/jobs/${j.id}/cancel`), 'درخواست لغو ثبت شد.').catch(() => {});
              load();
            } }, icon('x'), j.state === 'running' ? 'توقف پس از مرحلهٔ جاری' : 'لغو') : null,
            RETRYABLE.has(j.state) ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
              const ok = await confirm({ title: 'تلاش دوباره', message: 'تلاش دوباره درخواست تازه\u200cای به پردازشگر تصویر است و ممکن است دوباره هزینه داشته باشد.', ok: 'تلاش دوباره' });
              if (ok) await act(() => api.post(`/jobs/${j.id}/retry`), 'در صف قرار گرفت.').catch(() => {});
              load();
            } }, icon('refresh'), 'تلاش دوباره') : null)));
      }));
  };
  load();
  const timer = setInterval(() => { if (document.visibilityState === 'visible') load(true); }, 5000);
  return () => clearInterval(timer);
}
