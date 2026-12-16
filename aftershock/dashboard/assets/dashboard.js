// Aftershock dashboard: draws the JSON that export_snapshot.py writes.
//
// Each build that passes publishes fresh data to this repository's aftershock-data branch, and the page reads it from there.
// If that fails, it falls back to the copy saved beside the page and says so. Nothing here talks to AWS.
// No framework and no chart library. Text from the data goes in as text, never as HTML.

const SCHEMA = 1;
const LIVE = 'https://raw.githubusercontent.com/jdoan5/Databases-and-Data-Platforms/aftershock-data/snapshot.json';
const SAVED = 'data/snapshot.json';
const MIN_QUAKES = 30; // the review curve needs this many quakes watched for a day
const MIN_NETWORK = 10; // and the table this many from a network

const NETWORKS = {
  ak: 'Alaska Earthquake Center', av: 'Alaska Volcano Observatory', ci: 'Southern California', hv: 'Hawaii',
  mb: 'Montana', nc: 'Northern California', nm: 'New Madrid', nn: 'Nevada', ok: 'Oklahoma', pr: 'Puerto Rico',
  se: 'Southeastern US', tx: 'Texas', us: 'USGS national center', uu: 'Utah', uw: 'Pacific Northwest',
};

// --- helpers -------------------------------------------------------------------------------------------------------

const $ = (selector) => document.querySelector(selector);

function build(node, attrs, children) {
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined) continue;
    if (key === 'text') node.textContent = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined));
  return node;
}
const h = (tag, attrs, ...children) => build(document.createElement(tag), attrs, children);
const s = (tag, attrs, ...children) => build(document.createElementNS('http://www.w3.org/2000/svg', tag), attrs, children);

const int = (n) => new Intl.NumberFormat('en-US').format(n);
const plural = (n, one) => `${int(n)} ${one}${n === 1 ? '' : 's'}`;
const pct = (part, whole) => `${Math.round((100 * part) / whole)}%`;
const signed = (x, digits = 1) => `${x > 0 ? '+' : x < 0 ? '−' : ''}${Math.abs(x).toFixed(digits)}`;
const mag = (x) => (x < 0 ? signed(x, 2) : x.toFixed(2)).replace(/0$/, '');
const when = (iso, { year = true } = {}) => `${new Intl.DateTimeFormat('en-GB', {
  day: 'numeric', month: 'short', year: year ? 'numeric' : undefined, hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'UTC',
}).format(new Date(iso))} UTC`;
const duration = (minutes) => (minutes < 90 ? `${Math.round(minutes)} min` : `${(minutes / 60).toFixed(1)} h`);

function table(headers, rows) {
  // a header starting with # is a column of numbers
  const numeric = headers.map((t) => t.startsWith('#'));
  return h('table', {},
    h('thead', {}, h('tr', {}, headers.map((t, i) => h('th', { scope: 'col', class: numeric[i] ? 'num' : null, text: t.replace(/^#/, '') })))),
    h('tbody', {}, rows.map((row) => h('tr', {}, row.map((cell, i) => h(i ? 'td' : 'th', {
      scope: i ? null : 'row', class: numeric[i] ? 'num' : null,
    }, cell instanceof Node ? cell : String(cell)))))));
}

const quakeLink = (id, text) => h('a', { href: `https://earthquake.usgs.gov/earthquakes/eventpage/${encodeURIComponent(id)}`, text });

// Draw now, and again whenever the container's width changes.
function responsive(container, draw) {
  let last = 0;
  const redraw = () => {
    const width = Math.floor(container.clientWidth);
    if (width && width !== last) { last = width; draw(width); }
  };
  redraw();
  new ResizeObserver(redraw).observe(container);
}

function tooltip(container) {
  const el = h('div', { class: 'tooltip', hidden: '', 'aria-hidden': 'true' });
  return {
    el,
    show(value, label, x, y) {
      el.replaceChildren(h('strong', { text: value }), h('span', { text: label }));
      el.hidden = false;
      const left = x + 12 + el.offsetWidth > container.clientWidth ? x - el.offsetWidth - 12 : x + 12;
      el.style.left = `${Math.max(0, left)}px`;
      el.style.top = `${Math.max(0, y - el.offsetHeight - 10)}px`;
    },
    hide() { el.hidden = true; },
  };
}

// Round steps for a count axis, so that the top gridline is at or above max.
function countTicks(max) {
  const step = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000].find((n) => max / n <= 4) || 10000;
  return Array.from({ length: Math.ceil(max / step) + 1 }, (_, i) => i * step);
}

// --- sections ------------------------------------------------------------------------------------------------------

function renderStamp(data, saved) {
  const { started_at: from, as_of: to } = data.totals;
  $('#stamp').replaceChildren(
    h('span', {}, h('strong', { text: 'Data up to ' }), h('time', { datetime: to, text: when(to) })),
    h('span', { text: `Collecting since ${when(from)}` }),
    h('span', { text: saved ? 'Saved copy: the latest data could not be loaded' : 'From the last build that passed' }),
  );
}

function renderTiles(t) {
  const tiles = [
    ['Events tracked', int(t.quakes), 'everything the feed listed'],
    ['Changes recorded', int(t.changes), `to ${plural(t.changed_quakes, 'event')}`],
    ['Withdrawn by USGS', int(t.withdrawn), 'left the feed before 24 hours'],
    ['Copies of the feed', int(t.snapshots), `longest gap ${duration(t.longest_gap_minutes)}`],
  ];
  $('#tiles').replaceChildren(...tiles.map(([label, value, sub]) => h('div', { class: 'tile' },
    h('dt', { text: label }),
    h('dd', {}, h('span', { class: 'value', text: value }), h('span', { class: 'sub', text: sub })))));
}

// Both wait for quakes that have been watched for a whole day.
function waiting(totals, needs) {
  const ready = new Date(Date.parse(totals.started_at) + 24 * 3600e3).toISOString();
  return h('p', { class: 'waiting', text: `To be fair, this only counts quakes watched for their full 24 hours. The first ones reach that at ${when(ready)}, and this fills in with the first build that has at least ${needs}.` });
}

function renderReview(points, totals) {
  const end = points.at(-1);
  const enough = end && end.listed >= MIN_QUAKES;
  const chart = $('#review-chart');
  $('#review-table').hidden = !enough;
  $('#review-caption').hidden = !enough;
  if (!enough) {
    chart.replaceChildren(waiting(totals, `${MIN_QUAKES} of them`));
    return;
  }
  const shown = points.filter((p) => p.listed);
  $('#review-table').append(h('div', { class: 'table-wrap' }, table(
    ['Age', '#Listed', '#Reviewed', '#Share'],
    shown.map((p) => [`${p.hours} h`, int(p.listed), int(p.reviewed), pct(p.reviewed, p.listed)]),
  )));
  $('#review-finding').replaceChildren(
    h('strong', { text: pct(end.reviewed, end.listed) }), ` had been reviewed by ${end.hours} hours old, when they leave the feed. `,
    `At ${plural(shown[0].hours, 'hour')} old, it was ${pct(shown[0].reviewed, shown[0].listed)}.`);

  const tip = tooltip(chart);
  const readout = (p) => [`${pct(p.reviewed, p.listed)} reviewed`, `At ${p.hours} h: ${int(p.reviewed)} of ${int(p.listed)} listed`];
  chart.setAttribute('tabindex', '0');
  chart.setAttribute('role', 'img');
  chart.setAttribute('aria-label', `Line chart: ${pct(shown[0].reviewed, shown[0].listed)} of quakes reviewed at ${shown[0].hours} h, ${pct(end.reviewed, end.listed)} at ${end.hours} h. Use the left and right arrow keys to read each hour.`);
  let move = () => {};
  let at = -1;
  responsive(chart, (width) => {
    const box = { left: 38, right: 14, top: 18, bottom: 40, height: 260 };
    const x = (hours) => box.left + ((hours - 1) / 23) * (width - box.left - box.right);
    const y = (share) => box.height - box.bottom - share * (box.height - box.top - box.bottom);
    const path = shown.map((p, i) => `${i ? 'L' : 'M'}${x(p.hours).toFixed(1)},${y(p.reviewed / p.listed).toFixed(1)}`).join('');
    const hair = s('line', { class: 'crosshair', y1: box.top, y2: y(0), visibility: 'hidden' });
    const dot = s('circle', { class: 'dot', r: 5, visibility: 'hidden' });
    const endY = y(end.reviewed / end.listed);
    chart.replaceChildren(s('svg', { viewBox: `0 0 ${width} ${box.height}`, height: box.height, 'aria-hidden': 'true' },
      [0, 0.25, 0.5, 0.75, 1].map((v) => [
        s('line', { class: v ? 'gridline' : 'baseline', x1: box.left, x2: width - box.right, y1: y(v), y2: y(v) }),
        s('text', { class: 'tick', x: box.left - 8, y: y(v) + 4, 'text-anchor': 'end', text: `${v * 100}%` }),
      ]),
      [1, 6, 12, 18, 24].map((v) => s('text', { class: 'tick', x: x(v), y: y(0) + 16, 'text-anchor': 'middle', text: v })),
      s('text', { class: 'axis-label', x: (box.left + width - box.right) / 2, y: box.height - 4, 'text-anchor': 'middle', text: 'Hours since the quake' }),
      s('path', { class: 'area', d: `${path}L${x(end.hours)},${y(0)}L${x(shown[0].hours)},${y(0)}Z` }),
      s('path', { class: 'line', d: path }),
      s('circle', { class: 'dot', r: 5, cx: x(end.hours), cy: endY }),
      s('text', { class: 'value-label', x: x(end.hours), y: endY - 11, 'text-anchor': end.hours > 21 ? 'end' : 'middle', text: pct(end.reviewed, end.listed) }),
      hair, dot), tip.el);
    move = (i) => {
      at = i;
      const p = shown[i];
      for (const el of [hair, dot]) el.setAttribute('visibility', 'visible');
      hair.setAttribute('x1', x(p.hours));
      hair.setAttribute('x2', x(p.hours));
      dot.setAttribute('cx', x(p.hours));
      dot.setAttribute('cy', y(p.reviewed / p.listed));
      tip.show(...readout(p), x(p.hours), y(p.reviewed / p.listed));
    };
    chart.onpointermove = chart.onclick = (event) => { // a tap sends a click but no move
      const px = event.clientX - chart.getBoundingClientRect().left;
      move(shown.reduce((best, p, i) => (Math.abs(x(p.hours) - px) < Math.abs(x(shown[best].hours) - px) ? i : best), 0));
    };
    chart.onpointerleave = chart.onblur = () => {
      at = -1;
      tip.hide();
      for (const el of [hair, dot]) el.setAttribute('visibility', 'hidden');
    };
  });
  chart.addEventListener('keydown', (event) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    move(Math.min(shown.length - 1, Math.max(0, at < 0 ? (step > 0 ? 0 : shown.length - 1) : at + step)));
    $('#review-live').textContent = readout(shown[at]).join('. ');
  });
}

function renderMagnitude(m) {
  const chart = $('#magnitude-chart');
  const counts = new Map(m.bins.map((b) => [Math.round(b.change * 10), b.changes]));
  const bins = Array.from({ length: 21 }, (_, i) => ({ tenth: i - 10, n: counts.get(i - 10) || 0 }));
  const name = ({ tenth }) => (tenth === 0 ? 'Under 0.05 either way' : Math.abs(tenth) === 10 ? `About ${signed(tenth / 10)} or more` : `About ${signed(tenth / 10)}`);
  $('#magnitude-table').append(h('div', { class: 'table-wrap' }, table(['Change', '#Times'], bins.filter((b) => b.n).map((b) => [name(b), int(b.n)]))));
  if (!m.same_scale) {
    chart.replaceChildren(h('p', { class: 'waiting', text: 'No magnitude has changed yet.' }));
    return;
  }
  $('#magnitude-finding').replaceChildren(
    h('strong', { text: `${int(m.within_0_3)} of ${int(m.same_scale)}` }), ' changes were about 0.3 or smaller. ',
    `${int(m.raised)} raised the magnitude and ${int(m.same_scale - m.raised)} lowered it.`);

  const tip = tooltip(chart);
  const ticks = countTicks(Math.max(...bins.map((b) => b.n)));
  const top = ticks.at(-1);
  const tallest = bins.reduce((a, b) => (b.n > a.n ? b : a));
  responsive(chart, (width) => {
    const box = { left: 38, right: 6, top: 18, bottom: 40, height: 260 };
    const slot = (width - box.left - box.right) / bins.length;
    const thick = Math.min(24, slot - 2);
    const x = (i) => box.left + slot * (i + 0.5);
    const y = (n) => box.height - box.bottom - (n / top) * (box.height - box.top - box.bottom);
    const bar = (i, n) => {
      const r = Math.min(4, thick / 2, y(0) - y(n));
      const [l, t] = [x(i) - thick / 2, y(n)];
      return `M${l},${y(0)}V${t + r}Q${l},${t} ${l + r},${t}H${l + thick - r}Q${l + thick},${t} ${l + thick},${t + r}V${y(0)}Z`;
    };
    chart.replaceChildren(s('svg', { viewBox: `0 0 ${width} ${box.height}`, height: box.height, role: 'group', 'aria-label': 'Bar chart of magnitude changes by size' },
      ticks.map((v) => [
        s('line', { class: v ? 'gridline' : 'baseline', x1: box.left, x2: width - box.right, y1: y(v), y2: y(v) }),
        s('text', { class: 'tick', x: box.left - 8, y: y(v) + 4, 'text-anchor': 'end', text: int(v) }),
      ]),
      [-10, -5, 0, 5, 10].map((v) => s('text', { class: 'tick', x: x(v + 10), y: y(0) + 16, 'text-anchor': 'middle', text: v ? signed(v / 10) : '0' })),
      s('text', { class: 'axis-label', x: box.left, y: box.height - 4, text: '← Lowered' }),
      s('text', { class: 'axis-label', x: width - box.right, y: box.height - 4, 'text-anchor': 'end', text: 'Raised →' }),
      bins.map((b, i) => {
        if (!b.n) return null;
        const hit = s('rect', { class: 'hit', x: x(i) - slot / 2, y: box.top, width: slot, height: y(0) - box.top, rx: 4 });
        const mark = s('g', { class: 'mark', tabindex: 0, role: 'img', 'aria-label': `${name(b)}: ${plural(b.n, 'change')}` }, s('path', { class: 'bar', d: bar(i, b.n) }), hit);
        const show = () => tip.show(plural(b.n, 'change'), name(b), x(i), y(b.n));
        for (const type of ['pointerenter', 'focus']) mark.addEventListener(type, show);
        for (const type of ['pointerleave', 'blur']) mark.addEventListener(type, () => tip.hide());
        return mark;
      }),
      s('text', { class: 'value-label', x: x(tallest.tenth + 10), y: y(tallest.n) - 6, 'text-anchor': 'middle', text: int(tallest.n) }),
    ), tip.el);
  });
}

function renderExample(versions) {
  $('#example').replaceChildren(table(
    ['Version', 'Listed by', 'USGS id', 'Status', '#Magnitude', '#Moved', 'Seen in the feed'],
    versions.map((v, i) => [
      i + 1, NETWORKS[v.network] || v.network, quakeLink(v.usgs_id, v.usgs_id), v.review_status, mag(v.magnitude),
      v.moved_km === null ? '–' : `${v.moved_km.toFixed(1)} km`, `${when(v.first_seen_at, { year: false })} to ${when(v.last_seen_at, { year: false })}`,
    ]),
  ));
}

function renderNetworks(rows, totals) {
  const box = $('#networks');
  const big = rows.filter((r) => r.quakes >= MIN_NETWORK);
  if (!big.length) {
    box.replaceChildren(waiting(totals, `${MIN_NETWORK} from one network`));
    return;
  }
  const quakes = rows.reduce((sum, r) => sum + r.quakes, 0);
  const left = quakes - big.reduce((sum, r) => sum + r.quakes, 0);
  box.replaceChildren(
    h('div', { class: 'table-wrap', tabindex: 0, role: 'region', 'aria-label': 'Table of networks' }, table(
      ['Network', '#Quakes', '#Typical time to list', '#Already reviewed when listed', '#Reviewed within 24 h', '#Changed within 24 h'],
      big.map((r) => [
        NETWORKS[r.network] || r.network, int(r.quakes), duration(r.median_minutes_to_list),
        pct(r.reviewed_when_listed, r.quakes), pct(r.reviewed, r.quakes), pct(r.changed, r.quakes),
      ]),
    )),
    h('p', { class: 'note', text: `${plural(quakes, 'earthquake')} watched for their full 24 hours. A quake counts for the network that listed it first. Typical time is the median.${left ? ` Networks with fewer than ${MIN_NETWORK} are left out (${plural(left, 'quake')}).` : ''}` }));
}

function renderBiggest(rows) {
  $('#biggest').replaceChildren(table(
    ['Where', '#From', '#To', '#Change', 'USGS updated it'],
    rows.map((r) => [quakeLink(r.usgs_id, r.place), mag(r.before), mag(r.after), signed(r.after - r.before, 2).replace(/0$/, ''), when(r.changed_at)]),
  ));
}

function themeToggle() {
  const button = $('#theme-toggle');
  const root = document.documentElement;
  const system = window.matchMedia('(prefers-color-scheme: dark)');
  const modes = ['auto', 'light', 'dark'];
  const title = (m) => m[0].toUpperCase() + m.slice(1);
  const apply = (mode) => {
    root.setAttribute('data-theme-mode', mode);
    root.setAttribute('data-theme', mode === 'auto' ? (system.matches ? 'dark' : 'light') : mode);
    button.querySelector('.theme-label').textContent = title(mode);
    button.setAttribute('aria-label', `Theme mode: ${title(mode)}. Activate to switch to ${title(modes[(modes.indexOf(mode) + 1) % 3])}.`);
  };
  apply(root.getAttribute('data-theme-mode') || 'auto');
  button.addEventListener('click', () => {
    const next = modes[(modes.indexOf(root.getAttribute('data-theme-mode')) + 1) % 3];
    try { localStorage.setItem('theme-mode', next); } catch { /* private browsing: the choice lasts for this page */ }
    apply(next);
  });
  system.addEventListener('change', () => { if (root.getAttribute('data-theme-mode') === 'auto') apply('auto'); });
}

// --- start ---------------------------------------------------------------------------------------------------------

async function read(url) {
  const response = await fetch(url, { signal: AbortSignal.timeout(6000) });
  if (!response.ok) throw new Error(`${url}: ${response.status}`);
  const data = await response.json();
  if (data.schema !== SCHEMA) throw new Error(`${url}: schema ${data.schema}, expected ${SCHEMA}`);
  return data;
}

themeToggle();
try {
  let saved = false;
  const data = await read(LIVE).catch(() => { saved = true; return read(SAVED); });
  renderStamp(data, saved);
  renderTiles(data.totals);
  renderReview(data.review, data.totals);
  renderMagnitude(data.magnitude);
  renderExample(data.example);
  renderNetworks(data.networks, data.totals);
  renderBiggest(data.magnitude.biggest);
} catch (error) {
  console.error(error);
  $('#stamp').textContent = '';
  $('#load-error').textContent = 'The data could not be loaded. Please try again later.';
  $('#load-error').hidden = false;
}
