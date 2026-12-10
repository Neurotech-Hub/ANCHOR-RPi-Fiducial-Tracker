// Small SVG x/y charts for the utilities pages (trimmed from ACORN's charts.js). No
// dependencies. Series colors come from CSS classes so charts follow the theme.

import { h, replace } from './ui-helpers.js';

const NS = 'http://www.w3.org/2000/svg';
const M = { top: 12, right: 14, bottom: 34, left: 52 };

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null && v !== false) el.setAttribute(k, v);
  for (const c of children.flat()) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}

function niceStep(span, target) {
  const raw = span / Math.max(1, target);
  const p = 10 ** Math.floor(Math.log10(raw));
  const f = raw / p;
  return (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p;
}

function linearTicks(min, max, target) {
  if (!(max > min)) { const c = Number.isFinite(min) ? min : 0; min = c - 1; max = c + 1; }
  const step = niceStep(max - min, target);
  const lo = Math.floor(min / step + 1e-9) * step;
  const hi = Math.ceil(max / step - 1e-9) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(+v.toPrecision(12));
  return { lo, hi, ticks };
}

function logTicks(min, max) {
  const lo = Math.floor(Math.log10(Math.max(min, 1e-12)));
  const hi = Math.ceil(Math.log10(Math.max(max, min * 10)));
  const ticks = [];
  for (let e = lo; e <= hi; e++) ticks.push(10 ** e);
  return { lo: 10 ** lo, hi: 10 ** hi, ticks };
}

export function fmtTick(v) {
  const a = Math.abs(v);
  if (a === 0) return '0';
  if (a >= 1e4 || a < 1e-2) return v.toExponential(0).replace('e+', 'e');
  if (a >= 100) return v.toFixed(0);
  if (a >= 1) return String(+v.toFixed(1));
  return String(+v.toFixed(2));
}

const finite = (v) => v != null && Number.isFinite(v);

/** Renders into `host`, re-rendering on resize. `draw(width)` returns { svg, onMove? }. */
function mount(host, draw, height) {
  host.classList.add('chart');
  const tip = h('div', { class: 'chart-tip', hidden: true });
  let last = 0;
  let current = null;
  const render = (w, force = false) => {
    const width = Math.max(240, Math.round(w));
    if (width === last && !force) return;
    last = width;
    current = draw(width);
    current.svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    current.svg.setAttribute('width', '100%');
    current.svg.setAttribute('height', height);
    current.svg.setAttribute('role', 'img');
    replace(host, current.svg, tip);
  };
  host.onpointermove = (e) => {
    if (!current?.onMove) return;
    const box = host.getBoundingClientRect();
    const scale = last / box.width;
    const res = current.onMove((e.clientX - box.left) * scale);
    if (!res) { tip.hidden = true; current.guide?.setAttribute('visibility', 'hidden'); return; }
    replace(tip, res.lines.map((l, i) => h('div', { class: i ? '' : 'tip-head' }, l)));
    tip.hidden = false;
    const x = res.x / scale;
    tip.style.left = `${Math.min(Math.max(0, x + 12), box.width - tip.offsetWidth)}px`;
  };
  host.onpointerleave = () => { tip.hidden = true; current?.guide?.setAttribute('visibility', 'hidden'); };
  host._chartRo?.disconnect();
  const ro = new ResizeObserver((entries) => render(entries[0].contentRect.width));
  ro.observe(host);
  host._chartRo = ro;
  render(host.clientWidth || 640, true);
}

/**
 * Line chart over a numeric x axis.
 * opts: {
 *   series: [{ name, cls, points: [{ x, v }], unit, decimals }],
 *   height, logX, logY, yMin, yMax, xLabel, yLabel, fmtX?(x),
 *   bands?: [{ x0, x1, cls }],          shaded x ranges
 *   hlines?: [{ v, cls, label }],       horizontal reference lines
 *   vlines?: [{ x, cls, label }],       vertical markers
 * }
 */
export function lineChart(host, opts) {
  const { series, height = 220, logY = false, logX = false } = opts;
  const pts = series.flatMap((sr) => sr.points).filter((p) => finite(p.v) && (!logY || p.v > 0));
  const xs = series.flatMap((sr) => sr.points.map((p) => p.x));
  const x0 = Math.min(...xs);
  const x1 = Math.max(...xs);
  const vals = pts.map((p) => p.v).concat((opts.hlines || []).map((l) => l.v).filter((v) => !logY || v > 0));
  const yMinData = opts.yMin ?? Math.min(...vals);
  const yMaxData = opts.yMax ?? Math.max(...vals);
  const fmtX = opts.fmtX || ((x) => fmtTick(x));

  mount(host, (width) => {
    const iw = width - M.left - M.right;
    const ih = height - M.top - M.bottom;
    const span = x1 - x0 || 1;
    const lx0 = Math.log10(Math.max(x0, 1e-12));
    const lspan = Math.log10(Math.max(x1, 1e-12)) - lx0 || 1;
    const xOf = logX
      ? (x) => M.left + ((Math.log10(Math.max(x, 1e-12)) - lx0) / lspan) * iw
      : (x) => M.left + ((x - x0) / span) * iw;
    const xAt = logX ? (px) => 10 ** (lx0 + ((px - M.left) / iw) * lspan) : (px) => x0 + ((px - M.left) / iw) * span;
    const y = logY ? logTicks(yMinData, yMaxData) : linearTicks(yMinData, yMaxData, Math.max(3, Math.round(ih / 40)));
    const yOf = logY
      ? (v) => M.top + ih - ((Math.log10(Math.max(v, y.lo)) - Math.log10(y.lo)) / (Math.log10(y.hi) - Math.log10(y.lo))) * ih
      : (v) => M.top + ih - ((v - y.lo) / (y.hi - y.lo)) * ih;
    const clampY = (v) => Math.min(M.top + ih, Math.max(M.top, yOf(v)));

    const grid = s('g', { class: 'grid' });
    for (const v of y.ticks) {
      grid.append(s('line', { x1: M.left, x2: M.left + iw, y1: yOf(v), y2: yOf(v) }));
      grid.append(s('text', { x: M.left - 8, y: yOf(v) + 4, 'text-anchor': 'end', class: 'tick' }, fmtTick(v)));
    }
    const xTicks = logX
      ? logTicks(x0, x1).ticks.flatMap((d) => [d, 2 * d, 5 * d])
      : linearTicks(x0, x1, Math.max(3, Math.floor(iw / 80))).ticks;
    for (const t of xTicks) {
      if (t < x0 - 1e-9 || t > x1 + 1e-9) continue;
      grid.append(s('line', { x1: xOf(t), x2: xOf(t), y1: M.top, y2: M.top + ih, class: 'v' }));
      grid.append(s('text', { x: xOf(t), y: M.top + ih + 15, 'text-anchor': 'middle', class: 'tick' }, fmtTick(t)));
    }
    if (opts.xLabel) grid.append(s('text', { x: M.left + iw / 2, y: height - 3, 'text-anchor': 'middle', class: 'tick axis-label' }, opts.xLabel));
    if (opts.yLabel) grid.append(s('text', { x: 12, y: M.top + ih / 2, 'text-anchor': 'middle', class: 'tick axis-label', transform: `rotate(-90 12 ${M.top + ih / 2})` }, opts.yLabel));

    const layers = [];
    for (const b of opts.bands || []) {
      const a = Math.max(x0, Math.min(b.x0, b.x1));
      const z = Math.min(x1, Math.max(b.x0, b.x1));
      if (z <= a) continue;
      layers.push(s('rect', { x: xOf(a), y: M.top, width: xOf(z) - xOf(a), height: ih, class: `band ${b.cls || ''}` }));
    }
    for (const l of opts.hlines || []) {
      if (logY && !(l.v > 0)) continue;
      const yy = yOf(l.v);
      if (yy < M.top - 1 || yy > M.top + ih + 1) continue;
      layers.push(s('line', { x1: M.left, x2: M.left + iw, y1: yy, y2: yy, class: `ref ${l.cls || ''}` }));
      if (l.label) layers.push(s('text', { x: M.left + iw - 4, y: yy - 4, 'text-anchor': 'end', class: 'tick ref-label' }, l.label));
    }
    for (const sr of series) {
      let d = '';
      let pen = false;
      for (const p of sr.points) {
        if (!finite(p.v) || (logY && !(p.v > 0))) { pen = false; continue; }
        d += `${pen ? 'L' : 'M'}${xOf(p.x).toFixed(1)},${clampY(p.v).toFixed(1)}`;
        pen = true;
      }
      layers.push(s('path', { d, class: `line ${sr.cls || ''}` }));
    }
    for (const l of opts.vlines || []) {
      if (l.x < x0 || l.x > x1) continue;
      layers.push(s('line', { x1: xOf(l.x), x2: xOf(l.x), y1: M.top, y2: M.top + ih, class: `marker ${l.cls || ''}` }));
      if (l.label) layers.push(s('text', { x: xOf(l.x) + 4, y: M.top + 11, class: 'tick marker-label' }, l.label));
    }

    const guide = s('g', { visibility: 'hidden' });
    const guideLine = s('line', { y1: M.top, y2: M.top + ih, class: 'guide' });
    const marks = series.map((sr) => s('circle', { r: 3.5, class: `mark ${sr.cls || ''}` }));
    guide.append(guideLine, ...marks);

    const svg = s('svg', { class: 'chart-svg' }, grid, ...layers, guide);
    const onMove = (px) => {
      if (px < M.left - 4 || px > M.left + iw + 4) return null;
      const xv = xAt(px);
      const gap = (p) => (logX ? Math.abs(Math.log(p.x / xv)) : Math.abs(p.x - xv));
      const ref = series[0].points.reduce((best, p) => (gap(p) < gap(best) ? p : best), series[0].points[0]);
      const gx = xOf(ref.x);
      guideLine.setAttribute('x1', gx);
      guideLine.setAttribute('x2', gx);
      const lines = [fmtX(ref.x)];
      series.forEach((sr, i) => {
        const p = sr.points.find((q) => q.x === ref.x);
        if (!p || !finite(p.v) || (logY && !(p.v > 0))) { marks[i].setAttribute('visibility', 'hidden'); return; }
        marks[i].setAttribute('visibility', 'visible');
        marks[i].setAttribute('cx', gx);
        marks[i].setAttribute('cy', clampY(p.v));
        const dec = sr.decimals ?? (Math.abs(p.v) < 10 ? 2 : 1);
        lines.push(`${sr.name}: ${p.v.toFixed(dec)}${sr.unit ? ` ${sr.unit}` : ''}`);
      });
      guide.setAttribute('visibility', 'visible');
      return { x: gx, lines };
    };
    return { svg, onMove, guide };
  }, height);
}

/** HTML legend for multi-series charts. */
export function legend(items) {
  return h('div', { class: 'legend' }, items.map((it) => h('span', null, h('i', { class: `sw ${it.cls}` }), it.name)));
}
