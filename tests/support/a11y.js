// Accessibility checks run in the page by tests/test_webapp_ui.py (P13).
() => {
  const problems = [];
  const visible = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  for (const el of document.querySelectorAll('button, [role=button], a[href], summary')) {
    if (!visible(el)) continue;
    const name = (el.getAttribute('aria-label') || el.textContent || '').trim();
    if (!name) problems.push('no name: ' + el.outerHTML.slice(0, 80));
    const r = el.getBoundingClientRect();
    if (r.height < 44 || r.width < 44) problems.push('small target: ' + el.outerHTML.slice(0, 80));
  }
  for (const el of document.querySelectorAll('input, select, textarea')) {
    if (!visible(el)) continue;
    const labelled = el.getAttribute('aria-label') || (el.id && document.querySelector(`label[for="${el.id}"]`)) || el.closest('label');
    if (!labelled) problems.push('no label: ' + el.outerHTML.slice(0, 80));
    if (el.type === 'checkbox') {
      const box = el.closest('label') || el;
      if (box.getBoundingClientRect().height < 44) problems.push('small checkbox row');
    } else if (el.getBoundingClientRect().height < 44) problems.push('small field: ' + el.outerHTML.slice(0, 80));
  }
  for (const el of document.querySelectorAll('img')) if (!el.hasAttribute('alt')) problems.push('img without alt');
  for (const el of document.querySelectorAll('svg')) {
    if (el.getAttribute('aria-hidden') !== 'true' && !el.getAttribute('aria-label')) problems.push('svg without name');
  }
  if (!document.querySelector('h1')) problems.push('no h1');
  return problems;
}
