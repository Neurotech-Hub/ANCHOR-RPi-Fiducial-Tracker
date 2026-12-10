/**
 * Ring geometry model: interactive views of the ANCHOR IR ring (VSMY2853G x 6 at
 * 50 mm) and the head-worn VEMD5110X01 photodiode, with per-LED signal, Cramér-Rao
 * resolution and a sweet-spot distance search. State lives in the URL hash.
 */

import { LED_PARTS, PARTS } from '../shared/js/anchor-geometry.js';
import { legend } from '../shared/js/charts.js';
import { badge, button, h, icon, initTheme, replace, toast } from '../shared/js/ui-helpers.js';
import {
  AXES, AXIS_UNITS, METRICS, UNKNOWNS, defaultParams, evaluate, lambertExponent, ledSpec, sweepDistance,
} from './model.js';
import { eyeView, planeView, resolutionChart, signalChart } from './views.js';

initTheme();

const DEFAULTS = defaultParams();
const p = { ...DEFAULTS, ...readHash() };

// ---- controls ---------------------------------------------------------------------------

const GROUPS = [
  { title: 'LED ring', part: true, fields: [
    ['distanceMm', 'Panel distance D', 'mm', 20, 1000, 1],
    ['ringRadiusMm', 'Ring radius', 'mm', 10, 120, 1],
    ['ledToeInDeg', 'LED toe-in (toward axis)', '°', -30, 30, 0.5],
    ['ledCurrentMa', 'LED drive current', 'mA', 5, 250, 5],
  ], info: [
    ['LED part', 'Which emitter is on the ring. Sets beam width (half-intensity angle) and brightness from the datasheet.'],
    ['Panel distance D', 'Straight-line distance from the LED ring face to the photodiode on the head.'],
    ['Ring radius', 'Distance from the ring centre to each LED.'],
    ['LED toe-in', 'Tilt of each LED. Positive aims it toward the ring centre, negative aims it outward.'],
    ['Drive current', 'Current through each LED. Brightness scales in proportion; the calibration was taken at 100 mA.'],
  ] },
  { title: 'Detector', fields: [
    ['detHalfDeg', 'Half-sensitivity angle', '°', 10, 85, 1],
    ['detAreaMm2', 'Sensitive area', 'mm²', 1, 30, 0.5],
    ['detRelSens', 'Rel. sensitivity at 850 nm', '', 0.1, 1, 0.05],
  ], info: [
    ['Half-sensitivity angle', 'How far off-axis light can arrive before the photodiode responds at only half strength. VEMD5110X01: 65°.'],
    ['Sensitive area', 'Light-collecting area of the photodiode. Bigger area, more signal.'],
    ['Rel. sensitivity at 850 nm', 'Fraction of peak response at the LED wavelength. The VEMD5110X01 daylight filter makes this an estimate (about 0.6).'],
  ] },
  { title: 'Head pose', fields: [
    ['x', 'Offset x (east)', 'mm', -60, 60, 0.5],
    ['y', 'Offset y (north)', 'mm', -60, 60, 0.5],
    ['z', 'Offset z (toward head)', 'mm', -100, 100, 0.5],
    ['yawDeg', 'Yaw (turn about y)', '°', -40, 40, 0.5],
    ['pitchDeg', 'Pitch (nod about x)', '°', -40, 40, 0.5],
    ['rollDeg', 'Roll (about view axis)', '°', -45, 45, 0.5],
    ['pivotMm', 'Rotation pivot behind detector', 'mm', 0, 200, 5],
    ['travelMm', 'Required lateral travel ±', 'mm', 0, 40, 0.5],
  ], info: [
    ['Offsets x, y, z', 'Where the detector sits relative to straight-on at distance D. x is right/left and y is up/down as seen from the head; z is toward or away from the ring.'],
    ['Yaw, pitch, roll', 'Head rotation: turning side to side, nodding, and tilting the head toward a shoulder.'],
    ['Rotation pivot', 'How far behind the detector the head rotates. 0 means it spins in place; around 100 mm is closer to a real neck.'],
    ['Required lateral travel', 'How far the head must be able to move sideways while every LED stays readable. Used to decide which distances count as valid.'],
  ] },
  { title: 'Noise & limits', fields: [
    ['noiseFloor', 'Noise floor (σ)', 'Amp', 0.5, 50, 0.5],
    ['noiseCv', 'Proportional noise', 'fraction', 0, 0.2, 0.005],
    ['avgFrames', 'Frames averaged', 'N', 1, 32, 1],
    ['satCounts', 'Saturation', 'Amp', 100, 5000, 50],
    ['minSnr', 'Min weakest LED', '× floor', 1, 20, 0.5],
  ], info: [
    ['Noise floor', 'Typical frame-to-frame jitter in amplitude when nothing moves (standard deviation from a static recording).'],
    ['Proportional noise', 'Extra jitter that grows with brightness, as a fraction of the amplitude.'],
    ['Frames averaged', 'How many frames are averaged per estimate. More frames means less noise but more lag.'],
    ['Saturation', 'Highest amplitude the detector can report before it clips.'],
    ['Min weakest LED', 'The dimmest LED must stay at least this many times above the noise floor to count as readable.'],
  ] },
  { title: 'Calibration', fields: [
    ['calCounts', 'Measured on-axis amplitude', 'Amp', 10, 3000, 5],
    ['calDistanceMm', '… at distance', 'mm', 30, 1000, 5],
  ], info: [
    ['Measured on-axis amplitude', 'Amplitude each LED reads in a real static recording with the current VSMY2853G ring (50 mm, 100 mA), detector centred and facing the ring.'],
    ['… at distance', 'The distance that recording was taken at. This pins the model to your hardware, so other LED parts and rings are compared against the real ring.'],
  ] },
  { title: 'Sweep range', fields: [
    ['sweepMinMm', 'Nearest distance', 'mm', 10, 500, 5],
    ['sweepMaxMm', 'Farthest distance', 'mm', 100, 3000, 10],
  ], info: [
    ['Nearest / farthest distance', 'Range of panel distances shown in the charts and searched for the sweet spot.'],
  ] },
];

const ESTIMATION_INFO = [
  ['Optimize sweet spot for', 'Which accuracy the sweet-spot search favours: sideways movement (x, y), depth (z), head rotation, or a blend.'],
  ['Solve jointly for', 'Which motions are worked out together from the six LED amplitudes. Translation is recommended: one photodiode cannot tell head tilt from sideways shift.'],
  ['Estimate overall gain', 'Treat total brightness as unknown (LED ageing, temperature). Depth gets much harder because a brightness change looks like a distance change.'],
];

function infoBubble(title, items) {
  const id = `info-${title.toLowerCase().replace(/[^a-z]+/g, '-')}`;
  const pop = h('div', { class: 'info-pop', id, role: 'tooltip' },
    h('dl', null, items.flatMap(([term, desc]) => [h('dt', null, term), h('dd', null, desc)])));
  const btn = h('button', {
    class: 'info-btn', type: 'button', 'aria-label': `About ${title}`, 'aria-describedby': id, 'aria-expanded': 'false',
    onclick: (e) => {
      e.stopPropagation();
      const open = !wrap.classList.contains('open');
      document.querySelectorAll('.info.open').forEach((el) => el.classList.remove('open'));
      wrap.classList.toggle('open', open);
      btn.setAttribute('aria-expanded', String(open));
    },
  }, icon('info', 'sm'));
  const wrap = h('span', { class: 'info' }, btn, pop);
  return wrap;
}

document.addEventListener('click', (e) => {
  if (e.target.closest?.('.info')) return;
  document.querySelectorAll('.info.open').forEach((el) => {
    el.classList.remove('open');
    el.querySelector('.info-btn')?.setAttribute('aria-expanded', 'false');
  });
});

function groupHead(title, items) {
  return h('h4', { class: 'ctrl-head' }, title, items && infoBubble(title, items));
}

const sync = new Map();
let scheduled = false;

function schedule() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(() => { scheduled = false; render(); writeHash(); });
}

function setParam(key, value) {
  p[key] = value;
  sync.get(key)?.(value);
  schedule();
}

function slider([key, label, unit, min, max, step]) {
  const id = `ctl-${key}`;
  const range = h('input', { type: 'range', min, max, step, 'aria-label': label });
  const num = h('input', { type: 'number', id, step, 'aria-label': `${label} value` });
  const row = h('div', { class: 'slider' },
    h('label', { for: id }, label, unit && h('span', { class: 'unit' }, ` (${unit})`)),
    num, range);
  const show = (v) => {
    range.value = String(Math.min(max, Math.max(min, v)));
    if (document.activeElement !== num) num.value = String(+v.toFixed(4));
    row.classList.toggle('changed', v !== DEFAULTS[key]);
  };
  range.addEventListener('input', () => { p[key] = Number(range.value); num.value = range.value; row.classList.toggle('changed', p[key] !== DEFAULTS[key]); schedule(); });
  num.addEventListener('input', () => {
    const v = Number(num.value);
    if (num.value === '' || !Number.isFinite(v)) return;
    p[key] = v;
    range.value = String(Math.min(max, Math.max(min, v)));
    row.classList.toggle('changed', v !== DEFAULTS[key]);
    schedule();
  });
  num.addEventListener('blur', () => show(p[key]));
  sync.set(key, show);
  show(p[key]);
  return row;
}

function select(key, label, options) {
  const sel = h('select', { class: 'select sm', id: `ctl-${key}` },
    Object.entries(options).map(([v, o]) => h('option', { value: v }, o.label)));
  sel.value = p[key];
  sel.addEventListener('change', () => { p[key] = sel.value; schedule(); });
  sync.set(key, (v) => { sel.value = v; });
  return h('div', { class: 'field' }, h('label', { for: `ctl-${key}` }, label), sel);
}

function checkbox(key, label) {
  const cb = h('input', { type: 'checkbox', checked: !!p[key] });
  cb.addEventListener('change', () => { p[key] = cb.checked; schedule(); });
  sync.set(key, (v) => { cb.checked = !!v; });
  return h('label', { class: 'check' }, cb, label);
}

const controls = h('div', { class: 'card rm-controls' },
  h('div', { class: 'card-head' },
    h('h3', null, 'Parameters'),
    h('div', { class: 'actions' },
      button('Copy link', { size: 'sm', kind: 'ghost', iconName: 'copy', onclick: copyLink }),
      button('Reset', { size: 'sm', onclick: resetAll }),
    ),
  ),
  h('div', { class: 'ctrl-group' },
    groupHead('Estimation', ESTIMATION_INFO),
    select('metric', 'Optimize sweet spot for', METRICS),
    select('unknowns', 'Solve jointly for', UNKNOWNS),
    checkbox('estimateGain', 'Also estimate overall gain (LED / detector drift)'),
  ),
  GROUPS.map((g) => h('div', { class: 'ctrl-group' },
    groupHead(g.title, g.info),
    g.part && partSelect(),
    g.fields.map(slider))),
);

function partSelect() {
  const summary = h('div', { class: 'hint' });
  const show = () => {
    const s = ledSpec(p);
    replace(summary, `±${s.halfAngleDeg}° · ${s.radiantIntensityMwSr} mW/sr at ${s.refCurrentMa} mA · ${s.packageNote} · `,
      h('a', { href: s.datasheet, target: '_blank', rel: 'noopener' }, 'datasheet'));
  };
  const field = select('ledPart', 'LED part', LED_PARTS);
  const sel = field.querySelector('select');
  sel.addEventListener('change', show);
  const base = sync.get('ledPart');
  sync.set('ledPart', (v) => { base(v); show(); });
  show();
  field.append(summary);
  return field;
}

function resetAll() {
  for (const [k, v] of Object.entries(DEFAULTS)) { p[k] = v; sync.get(k)?.(v); }
  schedule();
}

async function copyLink() {
  writeHash();
  try { await navigator.clipboard.writeText(location.href); toast('Link copied.', 'ok'); } catch { toast('Copy failed; use the address bar.', 'fault'); }
}

// ---- URL hash state ---------------------------------------------------------------------

function readHash() {
  const out = {};
  const q = new URLSearchParams(location.hash.slice(1));
  for (const [k, v] of q) {
    if (!(k in DEFAULTS)) continue;
    const d = DEFAULTS[k];
    if (typeof d === 'number') { const n = Number(v); if (Number.isFinite(n)) out[k] = n; } else if (typeof d === 'boolean') out[k] = v === '1' || v === 'true';
    else out[k] = v;
  }
  return out;
}

function writeHash() {
  const q = new URLSearchParams();
  for (const [k, d] of Object.entries(DEFAULTS)) {
    if (p[k] === d) continue;
    q.set(k, typeof d === 'boolean' ? (p[k] ? '1' : '0') : String(p[k]));
  }
  const s = q.toString();
  history.replaceState(null, '', s ? `#${s}` : location.pathname + location.search);
}

// ---- layout -----------------------------------------------------------------------------

const hosts = {
  status: h('div', { class: 'actions rm-status', 'aria-live': 'polite' }),
  stats: h('div', { class: 'stats' }),
  side: h('div'),
  top: h('div'),
  eye: h('div'),
  table: h('div', { style: { overflowX: 'auto' } }),
  sigLegend: h('div'),
  sig: h('div'),
  resLegend: h('div'),
  res: h('div'),
};

const view = document.getElementById('view');
replace(view,
  h('a', { class: 'back', href: '../' }, icon('back', 'sm'), 'Utilities'),
  h('div', { class: 'page-head' },
    h('h1', null, 'Ring geometry model'),
    h('div', { class: 'sub' },
      'Six IR LEDs on the ANCHOR ring and one VEMD5110X01 photodiode on the head. ',
      'Pick an LED part and ring size, then see per-LED amplitude, achievable resolution, and the distance where tracking is best.'),
  ),
  h('div', { class: 'rm-layout' },
    controls,
    h('div', { class: 'rm-main' },
      h('div', { class: 'card' },
        h('div', { class: 'card-head' },
          h('span', { class: 'step' }, '01'),
          h('h3', null, 'At this distance and pose'),
          hosts.status,
        ),
        hosts.stats,
      ),
      h('div', { class: 'card' },
        h('div', { class: 'card-head' }, h('span', { class: 'step' }, '02'), h('h3', null, 'Geometry'),
          h('span', { class: 'muted small' }, 'Shaded wedges: LED half-intensity cones; dashed: 10 % contours; dashed grey at detector: its half-sensitivity cone. Ray width and opacity scale with signal.')),
        h('div', { class: 'views-grid' }, hosts.side, hosts.top),
        h('div', { class: 'eye-row' }, hosts.eye, hosts.table),
      ),
      h('div', { class: 'card' },
        h('div', { class: 'card-head' }, h('span', { class: 'step' }, '03'), h('h3', null, 'Amplitude vs distance'),
          h('span', { class: 'muted small' }, 'Current pose held fixed; green shading marks distances that pass the saturation and floor checks over the travel range.')),
        hosts.sigLegend, hosts.sig,
      ),
      h('div', { class: 'card' },
        h('div', { class: 'card-head' }, h('span', { class: 'step' }, '04'), h('h3', null, 'Resolution vs distance'),
          h('span', { class: 'muted small' }, '1σ Cramér–Rao bound per frame: the best any estimator can do with this noise. Solid: mm; dashed: degrees.')),
        hosts.resLegend, hosts.res,
      ),
      notesCard(),
    ),
  ),
);

// ---- rendering --------------------------------------------------------------------------

function fmtRes(v, unit) {
  if (!Number.isFinite(v)) return '∞';
  if (unit === 'mm' && v < 0.1) return `${Math.round(v * 1000)} µm`;
  const d = v < 1 ? 2 : v < 10 ? 1 : 0;
  return `${v.toFixed(d)} ${unit}`;
}

const fmt = (v, d = 0) => (Number.isFinite(v) ? v.toFixed(d) : '—');

function stat(label, value, sub, cls = '') {
  return h('div', { class: `stat ${cls}` },
    h('div', { class: 'sub' }, label),
    h('div', { class: 'value' }, value),
    sub && h('div', { class: 'sub' }, sub));
}

function render() {
  const ev = evaluate(p);
  const sweep = sweepDistance(p);
  const best = sweep.best;
  const crb = ev.crb;
  const solved = (a) => (ev.jointAxes.has(a) ? 'joint' : 'alone');

  const edge = best && (best.d === sweep.rows[0].d || best.d === sweep.rows[sweep.rows.length - 1].d);
  const metric = METRICS[p.metric] || METRICS.lateral;
  const tiltPct = Math.round(100 * (ev.confusion.yawExplained || 0));

  // Status badges live in the card head so they never push the layout around.
  const statusBits = [];
  if (ev.saturated) {
    statusBits.push(badge('Saturating', 'fault', 'alert'));
  }
  if (ev.starved) {
    statusBits.push(badge('Weak channel', 'warn', 'alert'));
  }
  if (!ev.saturated && !ev.starved) {
    statusBits.push(badge('In range', 'ok', 'check'));
  }
  if (best && !best.inValidBand) {
    statusBits.push(badge('No valid band', 'warn', 'alert'));
  }
  replace(hosts.status, statusBits);

  let signalSub = `Amp; over ±${p.travelMm} mm: ${fmt(ev.range.minS)}–${fmt(ev.range.maxS)}`;
  if (ev.saturated) {
    signalSub = `saturates at ${fmt(ev.range.maxS)} Amp (limit ${p.satCounts}) within ±${p.travelMm} mm`;
  } else if (ev.starved) {
    signalSub = `weakest ${fmt(ev.range.minS, 1)} Amp (needs ${fmt(p.minSnr * p.noiseFloor, 1)}) within ±${p.travelMm} mm`;
  }

  let sweetSub = best
    ? `score ${fmtRes(best.score, metric.unit || '')}${edge ? ' · at sweep edge' : ''}`
    : '';
  if (best && !best.inValidBand) {
    sweetSub = 'best resolution; no distance passes signal checks';
  }

  replace(hosts.stats,
    stat('Distance', `${fmt(p.distanceMm)} mm`, `ring at ${fmt(Math.atan2(p.ringRadiusMm, p.distanceMm) * 180 / Math.PI, 1)}° off axis`),
    stat('Amplitude per LED', `${fmt(ev.minS)}–${fmt(ev.maxS)}`, signalSub, ev.valid ? 'good' : 'bad'),
    stat('Lateral x / y', `${fmtRes(crb.x, 'mm')} / ${fmtRes(crb.y, 'mm')}`, `1σ, ${solved('x')}`),
    stat('Axial z', fmtRes(crb.z, 'mm'), `1σ, ${solved('z')}${p.estimateGain ? ', gain unknown' : ''}`),
    stat('Yaw / pitch', `${fmtRes(crb.yaw, '°')} / ${fmtRes(crb.pitch, '°')}`, `1σ, ${solved('yaw')}`),
    stat('Tilt reads as shift', `${fmt(Math.abs(ev.confusion.yawToX), 2)} mm/°`,
      `${tiltPct}% of a yaw/pitch signal looks like x/y`),
    stat('Gain drift reads as z', `${fmt(Math.abs(ev.confusion.gainToZ), 2)} mm/%`, 'apparent z per 1 % LED or detector gain change'),
    h('div', { class: `stat ${best?.inValidBand ? 'good' : ''}` },
      h('div', { class: 'sub' }, `Sweet spot · ${metric.label}`),
      h('div', { class: 'value' }, best ? `${fmt(best.d, best.d < 100 ? 1 : 0)} mm` : '—'),
      sweetSub && h('div', { class: 'sub' }, sweetSub),
      best && button('Go to sweet spot', { size: 'sm', onclick: () => setParam('distanceMm', best.d) }),
    ),
  );

  replace(hosts.side, planeView(ev, p, 'yz'));
  replace(hosts.top, planeView(ev, p, 'xz'));
  replace(hosts.eye, eyeView(ev, p));
  replace(hosts.table, ledTable(ev));

  replace(hosts.sigLegend, legend(ev.leds.map((l, i) => ({ name: `${l.slot} ${l.ref}`, cls: `s-led${i + 1}` }))));
  signalChart(hosts.sig, sweep, p, ev.leds);
  replace(hosts.resLegend, legend(AXES.map((a) => ({ name: `${a} (${AXIS_UNITS[a]})`, cls: `s-${a}` }))));
  resolutionChart(hosts.res, sweep, p);
}

function ledTable(ev) {
  const low = p.minSnr * p.noiseFloor;
  return h('table', { class: 'led-table' },
    h('thead', null, h('tr', null, ['LED', 'Gate', 'Range', 'LED θ', 'Det ψ', 'Amp', 'SNR'].map((t) => h('th', null, t)))),
    h('tbody', null, ev.leds.map((l, i) => h('tr', null,
      h('td', null, h('i', { class: 'sw', style: { background: `var(--led-${i + 1})` } }), `${l.slot} ${l.ref}`),
      h('td', { class: 'mono' }, l.gate),
      h('td', null, `${fmt(l.r)} mm`),
      h('td', null, `${fmt(l.thetaDeg, 1)}°`),
      h('td', null, `${fmt(l.psiDeg, 1)}°`),
      h('td', { class: l.counts > p.satCounts ? 'sat' : l.counts < low ? 'low' : '' }, fmt(l.counts)),
      h('td', null, fmt(l.snr, 0)),
    ))),
  );
}

function notesCard() {
  const ms = Object.values(LED_PARTS)
    .map((s) => `${s.name.replace('Vishay ', '')} m = ${lambertExponent(s.halfAngleDeg).toFixed(1)} at ±${s.halfAngleDeg}°`)
    .join('; ');
  const n = lambertExponent(PARTS.detector.halfAngleDeg).toFixed(2);
  return h('div', { class: 'card' },
    h('div', { class: 'card-head' }, h('span', { class: 'step' }, '05'), h('h3', null, 'Model and assumptions'), badge('estimate', 'warn')),
    h('div', { class: 'notes' },
      h('ul', null,
        h('li', null, 'Emission and reception are generalized Lambertian: I = I₀·cosᵐθ with m chosen so the pattern halves at the datasheet half-angle (', ms, '; detector n = ', n, ' at 65°). Signal falls as 1/r². Real narrow-beam lenses are lumpier than this smooth fit.'),
        h('li', null, 'Amplitude uses the same units the detector CSV/GUI reports. The calibration pins the detector gain to the current VSMY2853G ring, so switching parts, ring size or drive current changes brightness by the datasheet ratio (e.g. TSHG6200 is 230 vs 50 mW/sr typical, and its spec spread is 100–420).'),
        h('li', null, 'Noise per channel is σ = √(floor² + (cv·S)²)/√N in Amp. Resolution is the Cramér–Rao bound from the Fisher information of all six channels.'),
        h('li', null, h('b', null, 'One photodiode cannot separate tilt from shift near the axis. '),
          'Across the ring it sees, to first order, three patterns: uniform (z, and any gain drift), cos φ (x and yaw), and sin φ (y and pitch). '
          + 'That is why translation is solved by default, and the "tilt reads as shift" tile shows how much a head rotation contaminates x/y.'),
        h('li', null, 'Signal peaks where the LED cone falloff balances 1/r², and axial (z) sensitivity drops to near zero there. Lateral sensitivity improves when the ring sits on the steep part of the LED pattern, which is why the sweet spot can be close in.'),
        h('li', null, 'Not modeled: ambient light, multipath and reflections, enclosure or baffle effects, diffusers, LED-to-LED intensity spread, and detector package shadowing.'),
      ),
      h('div', { class: 'row small' },
        Object.values(LED_PARTS).flatMap((s) => [h('a', { href: s.datasheet, target: '_blank', rel: 'noopener' }, `${s.name} datasheet`), '·']),
        h('a', { href: PARTS.detector.datasheet, target: '_blank', rel: 'noopener' }, `${PARTS.detector.name} datasheet`),
      ),
    ),
  );
}

window.addEventListener('hashchange', () => {
  const next = { ...DEFAULTS, ...readHash() };
  for (const [k, v] of Object.entries(next)) if (p[k] !== v) { p[k] = v; sync.get(k)?.(v); }
  schedule();
});

render();
