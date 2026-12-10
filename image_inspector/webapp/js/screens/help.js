// Screen: help and information (Plan §12.3), from GET /help. Text only, set with textContent.

import { api } from '../api.js';
import { h, icon, section } from '../ui.js';

export const title = 'راهنما و اطلاعات';

/** @param {HTMLElement} el */
export function render(el) {
  const body = h('div');
  el.append(body);
  section(body, () => api.get('/help'), (d) => [
    h('div', { class: 'notice glass', role: 'note' }, icon('shield'), h('p', { text: d.disclaimer })),
    ...d.sections.map((/** @type {{title: string, body: string}} */ s) =>
      h('details', { class: 'card glass' }, h('summary', { text: s.title }), h('p', { text: s.body }))),
  ]);
}
