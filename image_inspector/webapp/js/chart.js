// Inline SVG bar chart (Plan §12.3: our own small code, no chart library).

const SVG = 'http://www.w3.org/2000/svg';

/**
 * @param {Array<{label: string, value: number}>} points in chronological order
 * @param {{title: string, format: (v: number) => string}} opt
 */
export function barChart(points, opt) {
  const width = 320;
  const height = 120;
  const pad = 4;
  const max = Math.max(1, ...points.map((p) => p.value));
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('class', 'chart');
  svg.setAttribute('role', 'img');
  const total = points.reduce((s, p) => s + p.value, 0);
  svg.setAttribute('aria-label', `${opt.title}: ${opt.format(total)}`);
  // The chart runs right to left with the page (newest on the left).
  const n = Math.max(points.length, 1);
  const slot = (width - pad * 2) / n;
  const bar = Math.max(1, slot * 0.7);
  points.forEach((p, i) => {
    const h = p.value <= 0 ? 0 : Math.max(2, (p.value / max) * (height - pad * 2));
    const rect = document.createElementNS(SVG, 'rect');
    rect.setAttribute('x', String(width - pad - (i + 1) * slot + (slot - bar) / 2));
    rect.setAttribute('y', String(height - pad - h));
    rect.setAttribute('width', String(bar));
    rect.setAttribute('height', String(h));
    rect.setAttribute('rx', String(Math.min(3, bar / 2)));
    const title = document.createElementNS(SVG, 'title');
    title.textContent = `${p.label}: ${opt.format(p.value)}`;
    rect.append(title);
    svg.append(rect);
  });
  const base = document.createElementNS(SVG, 'line');
  base.setAttribute('x1', String(pad));
  base.setAttribute('x2', String(width - pad));
  base.setAttribute('y1', String(height - pad));
  base.setAttribute('y2', String(height - pad));
  base.setAttribute('class', 'axis');
  svg.append(base);
  return svg;
}
