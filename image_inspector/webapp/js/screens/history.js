// Screen 2: image history (Plan §12.3): cards with thumbnail, date, category summary,
// status and quality chips, tokens and estimated cost; search, date range, category and
// status filters; infinite scroll.

import { api, withQuery } from '../api.js';
import { date, num, usd } from '../fmt.js';
import { label, valueLabel, L } from '../labels.js';
import { chip, empty, failure, h, icon, list, skeleton } from '../ui.js';

export const title = 'تاریخچهٔ تصویرها';

/** Thumbnails: fetched with the session, shown as object URLs, revoked on leave. */
export class Thumbs {
  constructor() {
    /** @type {Map<string, string>} image ID -> object URL (rows are re-created on scroll) */
    this.cache = new Map();
    this.io = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        const img = /** @type {HTMLImageElement} */ (e.target);
        this.io.unobserve(img);
        const id = String(img.dataset.id);
        api.objectUrl(`/images/${id}/thumb`).then((url) => {
          this.cache.set(id, url);
          img.src = url;
        }, () => img.classList.add('broken'));
      }
    }, { rootMargin: '200px' });
  }

  /** @param {string} id */
  img(id) {
    const img = /** @type {HTMLImageElement} */ (h('img', { class: 'thumb', alt: 'تصویر کوچک', 'data-id': id, width: '64', height: '64', decoding: 'async' }));
    const cached = this.cache.get(id);
    if (cached) img.src = cached;
    else this.io.observe(img);
    return img;
  }

  close() {
    this.io.disconnect();
    for (const u of this.cache.values()) URL.revokeObjectURL(u);
  }
}

/** @param {any} job */
export function jobChip(job) {
  if (!job) return chip('بدون پردازش', 'info');
  const tone = job.state === 'done' ? 'good' : job.state === 'failed' || job.state === 'interrupted' ? 'bad' : 'warn';
  return chip(label('job_state', job.state), tone);
}

/** @param {any} item @param {Thumbs} thumbs @param {(id: string) => void} open */
export function imageCard(item, thumbs, open) {
  const cats = (item.categories || []).map((/** @type {string} */ c) => valueLabel('receipt_category', c));
  const q = item.quality;
  const u = item.usage || {};
  return h('button', { type: 'button', class: 'item glass', onclick: () => open(item.id), 'aria-label': `تصویر ${date(item.received_at)}` },
    thumbs.img(item.id),
    h('div', { class: 'item-main' },
      h('div', { class: 'row' }, h('strong', { dir: 'ltr', text: date(item.received_at) }), jobChip(item.job),
        item.review && item.review.needs_review ? chip('نیازمند بازبینی', 'warn') : null),
      h('div', { class: 'muted', text: cats.length ? cats.join('، ') : 'بدون دسته\u200cبندی' }),
      h('div', { class: 'row wrap' },
        q && q.processing_status && q.processing_status !== 'readable' ? chip(label('processing_status', q.processing_status), 'warn') : null,
        ...(q && q.issues ? q.issues.map((/** @type {string} */ i) => chip(ISSUES[i] || i, 'warn')) : []),
        h('small', { class: 'muted', text: `${num(u.total_tokens || 0)} توکن · ${usd(u.estimated_cost_usd)}` }))));
}

/** @type {Record<string, string>} */
export const ISSUES = {
  blurry: 'تار', low_resolution: 'وضوح کم', lighting_or_glare: 'نور یا بازتاب', cropped_or_incomplete: 'بریده یا ناقص',
};

/** @param {HTMLElement} el @param {any} params @param {import('../main.js').Nav} nav */
export function render(el, params, nav) {
  const thumbs = new Thumbs();
  const f = { query: '', from: '', to: '', category: '', status: '', ...(params.filters || {}) };
  const results = h('div', { class: 'results' });
  const search = /** @type {HTMLInputElement} */ (h('input', { type: 'search', class: 'input', placeholder: 'جستجو در متن و مقدارها', 'aria-label': 'جستجو', value: f.query, maxlength: '100' }));
  const from = /** @type {HTMLInputElement} */ (h('input', { type: 'date', class: 'input', 'aria-label': 'از تاریخ', value: f.from }));
  const to = /** @type {HTMLInputElement} */ (h('input', { type: 'date', class: 'input', 'aria-label': 'تا تاریخ', value: f.to }));
  const category = /** @type {HTMLSelectElement} */ (h('select', { class: 'input', 'aria-label': 'دسته' },
    h('option', { value: '', text: 'همهٔ دسته\u200cها' }),
    ...Object.keys(L.shared.value.receipt_category).map((c) => h('option', { value: c, text: valueLabel('receipt_category', c), selected: c === f.category }))));
  const status = /** @type {HTMLSelectElement} */ (h('select', { class: 'input', 'aria-label': 'وضعیت بازبینی' },
    h('option', { value: '', text: 'همه' }), h('option', { value: 'needs_review', text: 'نیازمند بازبینی', selected: f.status === 'needs_review' }),
    h('option', { value: 'reviewed', text: 'بررسی\u200cشده', selected: f.status === 'reviewed' })));
  const form = h('form', { class: 'filters glass', role: 'search', onsubmit: (/** @type {Event} */ e) => { e.preventDefault(); reload(); } },
    h('div', { class: 'row' }, search, h('button', { class: 'icon-btn', type: 'submit', 'aria-label': 'جستجو' }, icon('search'))),
    h('div', { class: 'filter-grid' }, h('label', { class: 'field' }, 'از', from), h('label', { class: 'field' }, 'تا', to), category, status));
  for (const c of [from, to, category, status]) c.addEventListener('change', () => reload());
  el.append(form, results);

  /** @type {any[]} */
  let items = [];
  /** @type {string|null} */
  let cursor = null;
  let busy = false;
  // Bumped by every reload: an answer for older filters (or a page of them) is dropped.
  let run = 0;

  const open = (/** @type {string} */ id) => nav.go('image', { id });
  const draw = () => {
    if (!items.length) {
      results.replaceChildren(empty(f.query || f.from || f.to || f.category || f.status ? 'موردی با این فیلترها پیدا نشد.' : 'هنوز تصویری ارسال نکرده\u200cاید. تصویر رسید یا کارت را برای ربات بفرستید.'));
      return;
    }
    results.replaceChildren(list(items, 112, (it) => imageCard(it, thumbs, open), { label: 'تصویرها', onEnd: cursor ? more : undefined }));
  };
  const fetchPage = () => api.get(withQuery('/images', { query: f.query.trim(), from: f.from, to: f.to, category: f.category, status: f.status, cursor, limit: 50 }));
  async function more() {
    if (busy || !cursor) return;
    busy = true;
    const mine = run;
    try {
      const page = await fetchPage();
      if (mine !== run) return;
      items = items.concat(page.items);
      cursor = page.next_cursor;
      draw();
    } catch (err) {
      if (mine === run) results.append(failure(err, () => { more(); }));
    } finally {
      if (mine === run) busy = false;  // a reload already cleared it for the new filters
    }
  }
  async function reload() {
    Object.assign(f, { query: search.value, from: from.value, to: to.value, category: category.value, status: status.value });
    params.filters = { ...f };
    cursor = null;
    items = [];
    busy = false;
    const mine = ++run;
    // Card-shaped placeholders: about one screen of them, as tall as the cards they stand for.
    results.replaceChildren(skeleton(3, 'items'));
    try {
      const page = await fetchPage();
      if (mine !== run) return;
      items = page.items;
      cursor = page.next_cursor;
      draw();
    } catch (err) {
      if (mine === run) results.replaceChildren(failure(err, reload));
    }
  }
  reload();
  return () => thumbs.close();
}
