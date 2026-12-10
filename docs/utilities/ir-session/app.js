/**
 * IR session viewer — skeleton.
 *
 * Target input: IR_Detector_v2 CSV rows
 *   millis,F1,F2,F3,F4,F5,F6
 * Slot order: D1, D8, D4, D9, D7, D10 (50 mm ring, D10 north).
 */

import {
  badge,
  clear,
  fmtBytes,
  h,
  icon,
  initTheme,
  notice,
  replace,
  toast,
} from '../shared/js/ui-helpers.js';

const CHANNELS = ['F1/D1', 'F2/D8', 'F3/D4', 'F4/D9', 'F5/D7', 'F6/D10'];

initTheme();

const view = document.getElementById('view');
const fileInput = h('input', {
  type: 'file',
  accept: '.csv,text/csv,text/plain',
  class: 'sr-only',
  id: 'csv-file',
});

const drop = h('label', {
  class: 'dropzone',
  for: 'csv-file',
  ondragover: (e) => { e.preventDefault(); drop.classList.add('over'); },
  ondragleave: () => drop.classList.remove('over'),
  ondrop: (e) => {
    e.preventDefault();
    drop.classList.remove('over');
    const f = e.dataTransfer?.files?.[0];
    if (f) loadFile(f);
  },
},
  icon('upload', 'lg'),
  h('div', null, h('b', null, 'Drop a detector CSV'), ' or click to choose'),
  h('div', { class: 'small' }, 'Expects header ', h('code', null, 'millis,F1,F2,F3,F4,F5,F6')),
);

fileInput.addEventListener('change', () => {
  const f = fileInput.files?.[0];
  if (f) loadFile(f);
  fileInput.value = '';
});

const statusHost = h('div', { class: 'stack', id: 'status' });

replace(view,
  h('a', { class: 'back', href: '../' }, icon('back', 'sm'), 'Utilities'),
  h('div', { class: 'page-head' },
    h('h1', null, 'IR session'),
    h('div', { class: 'sub' },
      'Skeleton for reviewing TDMA detector exports. Plots and ring geometry come next.',
    ),
  ),
  h('div', { class: 'card' },
    h('div', { class: 'card-head' },
      h('span', { class: 'step' }, '01'),
      h('h3', null, 'Load session'),
      badge('local', '', 'check'),
    ),
    drop,
    fileInput,
  ),
  statusHost,
);

function loadFile(file) {
  const reader = new FileReader();
  reader.onerror = () => toast('Could not read that file.', 'fault');
  reader.onload = () => {
    try {
      const text = String(reader.result || '');
      const summary = summarizeCsv(text);
      renderSummary(file, summary);
      toast(`Loaded ${summary.rows} frames.`, 'ok');
    } catch (err) {
      toast(err.message || 'Invalid CSV.', 'fault');
      replace(statusHost, notice('fault', 'Could not parse CSV', err.message));
    }
  };
  reader.readAsText(file);
}

function summarizeCsv(text) {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (!lines.length) throw new Error('File is empty.');

  let start = 0;
  if (/^millis\s*,/i.test(lines[0])) start = 1;

  const rows = [];
  for (let i = start; i < lines.length; i++) {
    if (lines[i].startsWith('#')) continue;
    const parts = lines[i].split(',');
    if (parts.length < 7) continue;
    const vals = parts.slice(0, 7).map(Number);
    if (vals.some((v) => Number.isNaN(v))) continue;
    rows.push(vals);
  }
  if (!rows.length) {
    throw new Error('No data rows found. Need millis,F1..F6 (optional header).');
  }

  const means = CHANNELS.map((_, i) => {
    const sum = rows.reduce((a, r) => a + r[i + 1], 0);
    return sum / rows.length;
  });
  const t0 = rows[0][0];
  const t1 = rows[rows.length - 1][0];
  const dt = rows.length > 1 ? (t1 - t0) / (rows.length - 1) : 0;

  return {
    rows: rows.length,
    durationMs: Math.max(0, t1 - t0),
    meanDtMs: dt,
    means,
  };
}

function renderSummary(file, summary) {
  clear(statusHost);
  statusHost.append(
    notice('ok', 'Session loaded', `${file.name} · ${fmtBytes(file.size)}`),
    h('div', { class: 'card' },
      h('div', { class: 'card-head' },
        h('span', { class: 'step' }, '02'),
        h('h3', null, 'Summary'),
      ),
      h('div', { class: 'stats' },
        stat('Frames', String(summary.rows)),
        stat('Duration', `${(summary.durationMs / 1000).toFixed(1)} s`),
        stat('Mean Δt', summary.meanDtMs ? `${summary.meanDtMs.toFixed(1)} ms` : '—',
          summary.meanDtMs ? `~${(1000 / summary.meanDtMs).toFixed(1)} Hz` : ''),
      ),
      h('hr', { class: 'divider' }),
      h('dl', { class: 'kv' },
        ...CHANNELS.flatMap((name, i) => [
          h('dt', null, name),
          h('dd', { class: 'num' }, summary.means[i].toFixed(2)),
        ]),
      ),
    ),
    notice('warn', 'Next',
      'Ring plot, Zero baseline, and amplitude traces will land here — shared chrome and CSV ingest are ready.'),
  );
}

function stat(label, value, sub = '') {
  return h('div', { class: 'stat' },
    h('div', { class: 'sub' }, label),
    h('div', { class: 'value' }, value),
    sub && h('div', { class: 'sub' }, sub),
  );
}
