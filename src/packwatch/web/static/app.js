/*
 * packwatch dashboard. Plain JavaScript: no dependencies, no build step, no external requests.
 *
 * Loaded as a classic script in <head> so a saved theme applies before the first paint; the rest
 * waits for DOMContentLoaded. All DOM is built with h(), which only ever sets text content, so
 * values from the BMS or the config can never inject markup.
 *
 * Sections: utilities, API and live stream, static demo mode (GitHub Pages, no server), canvas plots
 * (time chart, heatmap), widgets, views (overview, events, health, bms, export, system), router and start-up.
 */
(() => {
'use strict';

/* ================================================================= storage and theme */

const store = {
  get(k) { try { return localStorage.getItem('packwatch.' + k); } catch { return null; } },
  set(k, v) {
    try { v == null || v === '' ? localStorage.removeItem('packwatch.' + k) : localStorage.setItem('packwatch.' + k, v); }
    catch { /* storage disabled: settings last for this page only */ }
  },
};
const root = document.documentElement;
const darkQuery = matchMedia('(prefers-color-scheme: dark)');
const savedTheme = store.get('theme');
if (savedTheme === 'light' || savedTheme === 'dark') root.dataset.theme = savedTheme;

/* ========================================================================= utilities */

const $ = (sel, el = document) => el.querySelector(sel);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const DASH = '–';
const now = () => Date.now() / 1000;

/** Build an element. props: class, style (string), on<event> handlers, html (trusted static markup only). */
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  let value;
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style') el.style.cssText = v;
    else if (k === 'html') el.innerHTML = v;
    else if (k === 'value') value = v;
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  if (value !== undefined) el.value = value; // after children, so a <select> has its options
  return el;
}

const nfCache = new Map();
function fmt(v, d = 1) {
  if (!isNum(v)) return DASH;
  let f = nfCache.get(d);
  if (!f) nfCache.set(d, f = new Intl.NumberFormat(undefined, {minimumFractionDigits: d, maximumFractionDigits: d}));
  return f.format(v);
}
const fmtU = (v, d, unit) => (isNum(v) ? `${fmt(v, d)} ${unit}` : DASH);
const fmtPower = (w) => (!isNum(w) ? [DASH, ''] : Math.abs(w) >= 1000 ? [fmt(Math.abs(w) / 1000, 2), 'kW'] : [fmt(Math.abs(w), 0), 'W']);
const fmtKwh = (kwh) => (!isNum(kwh) ? DASH : kwh < 1 ? `${fmt(kwh * 1000, 0)} Wh` : `${fmt(kwh, 2)} kWh`);
function fmtDuration(hours) {
  if (!isNum(hours) || hours < 0) return DASH;
  const m = Math.round(hours * 60);
  if (m < 60) return `${m} min`;
  if (m < 2880) return `${Math.floor(m / 60)} h ${m % 60} min`;
  return `${Math.floor(m / 1440)} d ${Math.round((m % 1440) / 60)} h`;
}
function fmtAgo(sec) {
  if (!isNum(sec)) return DASH;
  if (sec < 2) return 'just now';
  if (sec < 60) return `${Math.round(sec)} s ago`;
  if (sec < 3600) return `${Math.floor(sec / 60)} min ago`;
  if (sec < 86400) return `${Math.floor(sec / 3600)} h ago`;
  return `${Math.floor(sec / 86400)} d ago`;
}
function fmtBytes(n) {
  if (!isNum(n)) return DASH;
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${fmt(n, i ? 1 : 0)} ${u[i]}`;
}
const DTF = {
  full: {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'},
  short: {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'},
  time: {hour: '2-digit', minute: '2-digit'},
  timeS: {hour: '2-digit', minute: '2-digit', second: '2-digit'},
  day: {month: 'short', day: 'numeric'},
  shortY: {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'},
  dayY: {year: 'numeric', month: 'short', day: 'numeric'},
  wday: {weekday: 'short', month: 'short', day: 'numeric'},
};
for (const k of Object.keys(DTF)) DTF[k] = new Intl.DateTimeFormat(undefined, DTF[k].hour ? {...DTF[k], hourCycle: 'h23'} : DTF[k]); // 24-hour times in every language
const fmtTime = (ts, f = 'full') => (isNum(ts) ? DTF[f].format(new Date(ts * 1000)) : DASH);
/** A stretch of time: days only from a week on, the year only when it is not this one. */
const fmtWindow = (from, to) => DTF[(to - from >= 7 * 86400 ? 'day' : 'short') + (new Date(from * 1000).getFullYear() === new Date().getFullYear() ? '' : 'Y')]
  .formatRange(new Date(from * 1000), new Date(to * 1000));
const toLocalInput = (ts) => new Date(ts * 1000 - new Date(ts * 1000).getTimezoneOffset() * 60000).toISOString().slice(0, 16);
const ACRONYMS = {soc: 'SOC', soh: 'SOH', ocv: 'OCV', can: 'CAN', rs485: 'RS485', bms: 'BMS', mos: 'MOS', fet: 'FET', id: 'ID', up: 'UP', wifi: 'Wi-Fi', rtc: 'RTC', mv: 'mV', ah: 'Ah'};
const humanize = (key) => {
  const s = String(key).replace(/_/g, ' ').replace(/\b[a-z0-9]+\b/g, (w) => ACRONYMS[w] || w);
  return s.charAt(0).toUpperCase() + s.slice(1);
};
const mean = (a) => a.reduce((x, y) => x + y, 0) / a.length;

/** A time element whose relative text the global tick keeps fresh. */
const timeAgo = (ts) => h('time', {class: 'rel', 'data-ts': ts, datetime: new Date(ts * 1000).toISOString(), title: fmtTime(ts)}, fmtAgo(now() - ts));

const ICON = {
  logo: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="2.5" y="6.5" width="17" height="11" rx="2.6" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M21.6 10.2v3.6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M5.8 12h2.6l1.5-3 2.2 6 1.5-3h2.6" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  sun: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4.2" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M12 2.6v2.2M12 19.2v2.2M4.6 4.6l1.6 1.6M17.8 17.8l1.6 1.6M2.6 12h2.2M19.2 12h2.2M4.6 19.4l1.6-1.6M17.8 6.2l1.6-1.6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>',
  moon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.6A8.2 8.2 0 0 1 9.4 4a8.2 8.2 0 1 0 10.6 10.6Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>',
  chevron: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m7 10 5 5 5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  prev: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m14 7-5 5 5 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  next: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m10 7 5 5-5 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  tick: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7.5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  check: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="m8 12.4 2.7 2.6L16.2 9.4" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  info: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M12 11v5.5M12 7.6v.1" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  warning: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5 2.8 19.5h18.4Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M12 9.5v4.5M12 16.8v.1" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  critical: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8.3 3h7.4L21 8.3v7.4L15.7 21H8.3L3 15.7V8.3Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M12 7.5v5.5M12 16.3v.1" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  x: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  balance: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9h14l-3.5-3.5M20 15H6l3.5 3.5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  download: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19.5h14" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>',
};
const icon = (name, cls = 'icon') => h('span', {class: cls, html: ICON[name]});
/** replaceChildren that skips null/false (replaceChildren itself would insert the text "null"). */
const fill = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));

/* ================================================================ toasts and tooltip */

function toast(msg, kind = 'info', ms = 6000) {
  const box = $('#toasts');
  if ([...box.children].some((t) => t.dataset.msg === msg)) return; // the same error from several requests
  const el = h('div', {class: `toast toast-${kind}`, role: kind === 'error' ? 'alert' : 'status', 'data-msg': msg},
    icon(kind === 'error' ? 'critical' : kind === 'warn' ? 'warning' : 'info'), h('span', null, msg),
    h('button', {type: 'button', class: 'icon-btn', 'aria-label': 'Dismiss', html: ICON.x, onclick: () => el.remove()}));
  box.append(el);
  while (box.children.length > 3) box.firstChild.remove(); // keep the corner calm when many events arrive at once
  setTimeout(() => el.remove(), ms);
}

const tipEl = () => $('#tip');
/** Show the shared tooltip near client point (x, y), flipped to stay on screen. */
function showTip(title, rows, x, y) {
  const el = tipEl();
  el.replaceChildren(h('div', {class: 'tip-title'}, title), ...rows.map(([color, name, val]) =>
    h('div', {class: 'tip-row'}, color ? h('i', {class: 'swatch', style: `background:${color}`}) : h('i'), h('span', null, name), h('b', null, val))));
  el.hidden = false;
  const r = el.getBoundingClientRect();
  let left = x + 14, top = y;
  if (left + r.width > innerWidth - 8) left = x - r.width - 14;
  if (top + r.height > innerHeight - 8) top = innerHeight - r.height - 8;
  el.style.transform = `translate(${Math.max(8, left)}px, ${Math.max(8, top)}px)`;
}
const hideTip = () => { tipEl().hidden = true; };

/* ====================================================================== API + state */

// Relative to the page, so the dashboard also works behind a path prefix (reverse proxy, Home Assistant ingress).
const API = new URL('api/v1', location.href.split('#')[0]).pathname;
const S = {
  overview: null, devices: [], device: null, auth: null, live: 'connecting',
  snaps: {}, full: {}, // latest snapshot, and latest one that carried cell voltages, per device
  // the History window: its length (span: seconds, for a custom one) and where it ends (null: now, following new readings)
  range: store.get('range') || '24h', span: null, end: null,
};
let token = store.get('token') || '';
let view = null; // the mounted view: {snapshot, event, state, devices, counters, config, tick, destroy}
const dev = () => S.devices.find((d) => d.id === S.device) || null;
const devName = (id) => S.devices.find((d) => d.id === id)?.name || id;

/** URL with ?token= when the server wants a token for reads too (EventSource and links cannot send headers). */
function withToken(url) {
  if (!token || S.auth?.auth !== 'all') return url;
  return url + (url.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(token);
}

async function api(path, {method = 'GET', body, quiet = false} = {}) {
  if (demo) return demo.request(path, method, quiet);
  const headers = {Accept: 'application/json'};
  if (token) headers.Authorization = 'Bearer ' + token;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch(API + path, {method, headers, cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body)});
  } catch {
    const err = new Error('Cannot reach packwatch. Is it running?');
    if (!quiet) toast(err.message, 'error');
    throw err;
  }
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    const err = new Error(data?.error || `${res.status} ${res.statusText}`);
    err.status = res.status;
    if (res.status === 401) err.message = method === 'GET' ? 'This server needs an access token.' :
      `Changes need an access token (${err.message}). Enter it on the System page.`;
    if (!quiet) toast(err.message, 'error');
    throw err;
  }
  return data;
}

async function loadOverview(quiet = true) {
  const o = await api('/overview', {quiet});
  S.overview = o;
  S.devices = o.devices || [];
  fillDevicePicker();
  return o;
}

/* Live stream: one EventSource for all devices. The browser reconnects by itself on network errors;
   when the server answers with an error the source closes and we retry with backoff. */
let es = null, esRetry = 0, esTimer = 0;
function onSnapshot(s) {
  S.snaps[s.device_id] = s;
  if (s.cells?.length) S.full[s.device_id] = s;
  const d = S.devices.find((x) => x.id === s.device_id);
  if (d) d.last_ok = s.ts;
  view?.snapshot?.(s);
}
function connectStream() {
  if (demo) return demo.stream();
  clearTimeout(esTimer);
  es?.close();
  setLive(S.live === 'live' ? 'reconnecting' : 'connecting');
  es = new EventSource(withToken(API + '/stream'));
  es.onopen = () => {
    if (esRetry || S.live === 'reconnecting') loadOverview().then(() => view?.devices?.()).catch(() => {});
    esRetry = 0;
    setLive('live');
  };
  es.onerror = () => {
    if (es.readyState === EventSource.CLOSED) {
      setLive('offline');
      esTimer = setTimeout(connectStream, Math.min(30000, 2000 * 2 ** esRetry++));
    } else setLive('reconnecting');
  };
  const on = (name, fn) => es.addEventListener(name, (m) => {
    let data;
    try { data = JSON.parse(m.data); } catch { return; }
    fn(data);
  });
  on('snapshot', onSnapshot);
  on('event', (e) => {
    if (e.severity === 'critical') toast(`${devName(e.device_id)}: ${e.message}`, 'error', 10000);
    view?.event?.(e);
  });
  on('state', ({device_id, data}) => {
    const d = S.devices.find((x) => x.id === device_id);
    if (d) Object.assign(d, {state: data.state, error: data.error});
    view?.state?.(device_id);
  });
  for (const t of ['counters', 'config', 'info']) on(t, (p) => view?.[t]?.(p.device_id, p.data));
}
function setLive(state) {
  S.live = state;
  const el = $('#live');
  const text = {live: 'Live', demo: 'Demo', connecting: 'Connecting', reconnecting: 'Reconnecting', offline: 'Offline'}[state];
  el.className = 'live live-' + state;
  el.lastElementChild.textContent = text;
  el.title = state === 'live' ? 'Live updates connected' : state === 'demo' ? 'Demo: recorded simulator readings, replayed in this browser'
    : `Live updates: ${text.toLowerCase()}`;
}

/* ==================================================================== static demo mode */
/*
 * The GitHub Pages demo has no server. scripts/build_pages.py runs packwatch with simulated batteries,
 * stores its API responses and readings in data/*.json and marks index.html with
 * <meta name="packwatch-static" content="data/">. With that marker api() answers from those files:
 * history buckets, daily energy, events and exports are computed here from the recorded readings, the
 * live stream replays recorded readings with the clock moved to now, and changes are refused. All
 * timestamps move by the time since the build, so the newest reading is always "just now".
 * Without the marker (the normal server) none of this runs.
 */

const DEMO_MSG = 'Demo: simulated data, changes are disabled.';
const staticMeta = document.querySelector('meta[name="packwatch-static"]');
const demo = staticMeta ? createDemo(new URL(staticMeta.content || 'data/', location.href.split('#')[0]), staticMeta.dataset.repo) : null;

/* History field names (database columns) and the reading keys they come from. */
const DEMO_COLUMNS = {voltage: 'voltage', current: 'current', power: 'power', soc: 'soc', soh: 'soh', remaining_ah: 'remaining_ah',
  full_ah: 'full_ah', cell_min: 'cell_min', cell_max: 'cell_max', cell_avg: 'cell_avg', cell_spread: 'cell_spread', temp_min: 'temp_min',
  temp_max: 'temp_max', temp_mos: 'temp_mos', temp_ambient: 'temp_ambient', charge_v_limit: 'charge_voltage_limit',
  charge_a_limit: 'charge_current_limit', discharge_v_limit: 'discharge_voltage_limit', discharge_a_limit: 'discharge_current_limit',
  total_charge_ah: 'total_charge_ah', total_discharge_ah: 'total_discharge_ah', cycles: 'cycles'};
const DEMO_BUCKETS = [1, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
const pad2 = (n) => String(n).padStart(2, '0');
const localDay = (ts) => { const d = new Date(ts * 1000); return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`; };
const localClock = (ts) => { const d = new Date(ts * 1000); return `${localDay(ts)} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`; };
const round = (v, d) => Math.round(v * 10 ** d) / 10 ** d;
const httpError = (status, message) => Object.assign(new Error(message), {status});

/** Index of the first reading at or after ts (readings sorted by ts). */
function lowerBound(rows, ts) {
  let lo = 0, hi = rows.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (rows[m].ts < ts) lo = m + 1; else hi = m; }
  return lo;
}

/** Move every timestamp field (names listed by the build) by dt seconds, in place. */
function shiftTimes(v, keys, dt, lo, hi) {
  for (const [k, x] of Object.entries(v)) {
    if (x && typeof x === 'object') shiftTimes(x, keys, dt, lo, hi);
    else if (keys.has(k) && isNum(x) && x > lo && x < hi) v[k] = x + dt;
  }
}

/* Readings are stored by column (see encode_column in scripts/build_pages.py): {r: [[index, value], ...]}
   for values that seldom change, {d: decimals, dv: deltas} or {d, dr: run-length deltas} for numbers,
   {l: [column, ...]} for lists of numbers (one column per position, missing positions null). */
function decodeColumn(c, n) {
  const out = new Array(n);
  if (c.r) {
    for (let i = 0, j = -1; i < n; i++) { if (j + 1 < c.r.length && c.r[j + 1][0] === i) j++; out[i] = c.r[j][1]; }
    return out;
  }
  if (c.l) {
    const parts = c.l.map((p) => decodeColumn(p, n));
    for (let i = 0; i < n; i++) {
      let w = parts.length;
      while (w && parts[w - 1][i] == null) w--;
      out[i] = parts.slice(0, w).map((p) => p[i]);
    }
    return out;
  }
  const deltas = c.dv || decodeColumn({r: c.dr}, n), scale = 10 ** c.d;
  for (let i = 0, acc = 0; i < n; i++) {
    if (deltas[i] == null) { out[i] = null; continue; }
    acc += deltas[i];
    out[i] = c.d ? acc / scale : acc;
  }
  return out;
}

const NONE = Object.freeze([]);
/** Add the derived values the Snapshot class computes (packwatch/model.py, DERIVED), in the same order. */
function deriveReading(s, benign) {
  const c = s.cells?.length ? s.cells : null, t = s.temps?.length ? s.temps : null, x = s.extra || {};
  const lo = c ? Math.min(...c) : x.cell_min ?? null, hi = c ? Math.max(...c) : x.cell_max ?? null;
  const i = s.current, rem = s.remaining_ah;
  const serious = (list) => (list?.some((f) => !benign.has(f)) ? list.filter((f) => !benign.has(f)) : NONE);
  return Object.assign(s, {
    power: isNum(s.voltage) && isNum(i) ? round(s.voltage * i, 1) : null,
    cell_min: lo, cell_max: hi,
    cell_min_index: c ? c.indexOf(lo) + 1 : x.cell_min_index ?? null,
    cell_max_index: c ? c.indexOf(hi) + 1 : x.cell_max_index ?? null,
    cell_avg: c ? round(c.reduce((a, b) => a + b, 0) / c.length, 1) : null,
    cell_spread: lo == null || hi == null ? null : hi - lo,
    temp_min: t ? Math.min(...t) : x.temp_min ?? null,
    temp_max: t ? Math.max(...t) : x.temp_max ?? null,
    remaining_wh: rem == null || s.voltage == null ? null : round(rem * s.voltage, 1),
    time_to_empty_h: rem == null || !i || i >= -0.05 ? null : round(rem / -i, 2),
    time_to_full_h: rem == null || s.full_ah == null || !i || i <= 0.05 ? null : round(Math.max(s.full_ah - rem, 0) / i, 2),
    serious_faults: serious(s.faults), serious_alarms: serious(s.alarms),
  });
}

/** Readings of one file as snapshot dicts (as /now or the stream send them), oldest first. */
function decodeReadings(f, shift, benign) {
  const cols = Object.entries(f.cols).map(([k, c]) => [k, decodeColumn(c, f.n)]);
  const extras = cols.filter(([k]) => k.startsWith('extra.')), plain = new Map(cols.filter(([k]) => !k.startsWith('extra.')));
  const out = new Array(f.n);
  for (let i = 0; i < f.n; i++) {
    const s = {};
    for (const k of f.order) {
      if (k === 'device_id') s[k] = f.device;
      else if (k === 'extra') { s.extra = {}; for (const [name, v] of extras) if (v[i] != null) s.extra[name.slice(6)] = v[i]; }
      else s[k] = plain.has(k) ? plain.get(k)[i] : null;
    }
    s.ts += shift;
    out[i] = deriveReading(s, benign);
  }
  return out;
}

/** Bucketed history, as Database.history in packwatch/storage/db.py: avg/min/max per bucket, cells of each bucket's last reading. */
function demoHistory(rows, from, to, points, fields, withCells) {
  let bucket = Math.max(1, Math.max(to - from, 1) / Math.max(points, 1));
  bucket = DEMO_BUCKETS.find((b) => bucket <= b * 1.01) ?? (Math.floor(bucket / 86400) + 1) * 86400;
  const keys = fields.map((f) => DEMO_COLUMNS[f]), out = [];
  let cur = null, acc = null;
  const close = () => {
    if (!cur) return;
    fields.forEach((f, j) => { const [sum, n, lo, hi] = acc[j]; cur[f] = n ? sum / n : null; cur[f + '_min'] = n ? lo : null; cur[f + '_max'] = n ? hi : null; });
    if (withCells) { cur.cells = cur._cells?.cells || null; cur.balancing = cur._cells?.balancing?.length ? cur._cells.balancing : null; delete cur._cells; }
  };
  for (let i = lowerBound(rows, from); i < rows.length && rows[i].ts <= to; i++) {
    const r = rows[i], t = Math.floor(r.ts / bucket) * bucket;
    if (!cur || cur.t !== t) { close(); cur = {t, n: 0, last_ts: r.ts}; acc = fields.map(() => [0, 0, Infinity, -Infinity]); out.push(cur); }
    cur.n++; cur.last_ts = r.ts;
    keys.forEach((k, j) => {
      const v = r[k], a = acc[j];
      if (isNum(v)) { a[0] += v; a[1]++; if (v < a[2]) a[2] = v; if (v > a[3]) a[3] = v; }
    });
    if (withCells && r.cells?.length) cur._cells = r;
  }
  close();
  return {bucket, source: 'samples', fields, rows: out};
}

/** Per-day energy and extremes, as the hourly rollups and Database.daily compute them. */
function demoDaily(rows, days) {
  const since = Math.floor((now() - days * 86400) / 3600) * 3600, out = new Map();
  const lower = (d, k, v) => { if (isNum(v) && (d[k] == null || v < d[k])) d[k] = v; };
  const upper = (d, k, v) => { if (isNum(v) && (d[k] == null || v > d[k])) d[k] = v; };
  let prev = null;
  for (let i = Math.max(0, lowerBound(rows, since) - 1); i < rows.length; i++) {
    const r = rows[i];
    if (r.ts >= since) {
      const day = localDay(Math.floor(r.ts / 3600) * 3600);
      let d = out.get(day);
      if (!d) out.set(day, d = {day, samples: 0, energy_in_wh: 0, energy_out_wh: 0, ah_in: 0, ah_out: 0, soc_min: null, soc_max: null, v_min: null, v_max: null,
        i_min: null, i_max: null, cell_min: null, cell_max: null, spread_max: null, temp_min: null, temp_max: null, cycles: null});
      d.samples++;
      lower(d, 'soc_min', r.soc); upper(d, 'soc_max', r.soc); lower(d, 'v_min', r.voltage); upper(d, 'v_max', r.voltage);
      lower(d, 'i_min', r.current); upper(d, 'i_max', r.current); lower(d, 'cell_min', r.cell_min); upper(d, 'cell_max', r.cell_max);
      upper(d, 'spread_max', r.cell_spread); lower(d, 'temp_min', r.temp_min); upper(d, 'temp_max', r.temp_max); upper(d, 'cycles', r.cycles);
      const dt = prev ? r.ts - prev.ts : 0; // trapezoid rule; gaps over 10 minutes are not integrated
      if (dt > 0 && dt <= 600 && [prev.voltage, prev.current, r.voltage, r.current].every(isNum)) {
        const p = (prev.voltage * prev.current + r.voltage * r.current) / 2, a = (prev.current + r.current) / 2, hrs = dt / 3600;
        if (p >= 0) d.energy_in_wh += p * hrs; else d.energy_out_wh -= p * hrs;
        if (a >= 0) d.ah_in += a * hrs; else d.ah_out -= a * hrs;
      }
    }
    prev = r;
  }
  return [...out.values()].map((d) => ({...d, energy_in_wh: round(d.energy_in_wh, 1), energy_out_wh: round(d.energy_out_wh, 1),
    ah_in: round(d.ah_in, 2), ah_out: round(d.ah_out, 2)}));
}

/* Exports, as packwatch/storage/export.py writes them. */
const EXPORT_BASE = ['time', 'ts', 'device_id', 'source', 'voltage', 'current', 'power', 'soc', 'soh', 'remaining_ah', 'full_ah', 'rated_ah',
  'remaining_wh', 'cycles', 'status', 'cell_min', 'cell_min_index', 'cell_max', 'cell_max_index', 'cell_avg', 'cell_spread'];
const EXPORT_TAIL = ['temp_min', 'temp_max', 'temp_mos', 'temp_ambient', 'charge_fet', 'discharge_fet', 'balancing', 'faults', 'alarms',
  'fault_bits', 'alarm_bits', 'protection_bits', 'charge_voltage_limit', 'charge_current_limit', 'discharge_voltage_limit',
  'discharge_current_limit', 'total_charge_ah', 'total_discharge_ah', 'packs'];
const INFLUX_FIELDS = ['voltage', 'current', 'power', 'soc', 'soh', 'remaining_ah', 'full_ah', 'cell_min', 'cell_max', 'cell_avg', 'cell_spread',
  'temp_min', 'temp_max', 'temp_mos', 'temp_ambient', 'charge_voltage_limit', 'charge_current_limit', 'discharge_voltage_limit',
  'discharge_current_limit', 'total_charge_ah', 'total_discharge_ah'];
function isoTime(ts, utc) {
  const d = new Date(Math.floor(ts) * 1000);
  if (utc) return d.toISOString().slice(0, 19) + '+00:00';
  return `${localDay(ts)}T${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}
const csvLine = (values) => values.map((v) => {
  if (v == null) return '';
  const s = String(v);
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}).join(',') + '\n';
/** json.dumps with Python's default separators, for dicts inside CSV cells and JSON Lines. */
const pyJson = (v) => (Array.isArray(v) ? `[${v.map(pyJson).join(', ')}]`
  : v && typeof v === 'object' ? `{${Object.entries(v).map(([k, x]) => `${JSON.stringify(k)}: ${pyJson(x)}`).join(', ')}}` : JSON.stringify(v ?? null));
const pyFloat = (v) => (Number.isInteger(v) ? v.toFixed(1) : String(v));
const lpEscape = (s) => s.replace(/[, =]/g, (c) => '\\' + c);
const hexBits = (v, w) => (v == null ? null : '0x' + v.toString(16).padStart(w, '0'));
function flatReading(s, cells, temps, utc) {
  const d = {...s, time: isoTime(s.ts, utc), ts: round(s.ts, 3), charge_fet: s.charge_fet == null ? null : +s.charge_fet,
    discharge_fet: s.discharge_fet == null ? null : +s.discharge_fet, balancing: (s.balancing || []).join(','), faults: (s.faults || []).join('; '),
    alarms: (s.alarms || []).join('; '), fault_bits: hexBits(s.fault_bits, 8), alarm_bits: hexBits(s.alarm_bits, 8), protection_bits: hexBits(s.protection_bits, 4)};
  for (let i = 0; i < cells; i++) d[`cell${i + 1}`] = s.cells?.[i] ?? null;
  for (let i = 0; i < temps; i++) d[`temp${i + 1}`] = s.temps?.[i] ?? null;
  return d;
}
function influxLine(s) {
  const f = [];
  for (const k of INFLUX_FIELDS) if (isNum(s[k])) f.push(`${k}=${pyFloat(s[k])}`);
  if (s.cycles != null) f.push(`cycles=${s.cycles}i`);
  for (const k of ['charge_fet', 'discharge_fet']) if (s[k] != null) f.push(`${k}=${s[k] ? 'true' : 'false'}`);
  for (const k of ['fault_bits', 'alarm_bits']) if (s[k] != null) f.push(`${k}=${s[k]}i`);
  (s.cells || []).forEach((mv, i) => f.push(`cell${i + 1}=${mv}i`));
  (s.temps || []).forEach((t, i) => f.push(`temp${i + 1}=${pyFloat(t)}`));
  if (!f.length) return '';
  return `battery,device=${lpEscape(s.device_id)} ${f.join(',')} ${(BigInt(Math.round(s.ts * 1000)) * 1000000n).toString()}\n`;
}
function tableText(rows, format, utc) {
  if (format === 'json') return JSON.stringify(rows, null, 1);
  if (format === 'jsonl') return rows.map((r) => pyJson(r) + '\n').join('');
  if (!rows.length) return '';
  const cols = Object.keys(rows[0]);
  if (cols.includes('ts')) cols.unshift('time');
  return csvLine(cols) + rows.map((r) => csvLine(cols.map((c) => (c === 'time' ? isoTime(r.ts, utc)
    : r[c] && typeof r[c] === 'object' ? pyJson(r[c]) : r[c])))).join('');
}

function createDemo(base, repo) {
  let data = null, loading = null, appended = 0;
  const readings = {}, replay = {}, last = {}; // per device: readings oldest first, replay state, last replayed reading
  const copy = (v) => structuredClone(v);

  async function fetchJson(name) {
    let res;
    try { res = await fetch(new URL(name, base), {cache: 'no-cache'}); } catch { res = null; }
    if (!res?.ok) throw new Error(`Cannot load the demo data (${name}${res ? ': ' + res.status : ''}).`);
    return res.json();
  }
  async function load() {
    const index = await fetchJson('index.json'), v = Math.round(index.built), shift = Math.round(now() - index.built);
    shiftTimes(index, new Set(index.ts_keys), shift, index.built - 400 * 86400, index.built + 400 * 86400);
    const benign = new Set(index.benign_flags);
    await Promise.all(Object.entries(index.devices).map(async ([id, d]) => {
      const [hist, rec] = await Promise.all([fetchJson(`${d.samples}?v=${v}`), fetchJson(`${d.live}?v=${v}`)]);
      readings[id] = decodeReadings(hist, shift, benign);
      replay[id] = {rows: decodeReadings(rec, 0, benign), next: 0, interval: rec.interval, timer: 0};
      const cfg = d.config; // the BMS clock follows the moved clock too
      for (const x of [cfg.latest?.clock, ...cfg.history.filter((h2) => h2.kind === 'clock')]) if (x?.data?.clock) x.data.clock = localClock(x.ts);
    }));
    data = index;
  }
  const ready = () => (loading ??= load().catch((e) => { loading = null; throw e; }));

  const lastOk = (x) => ({...x, last_ok: last[x.id]?.ts ?? x.last_ok});
  const current = (id) => last[id] || readings[id][readings[id].length - 1] || null;

  /** One API answer; path and query as the real server takes them (docs/api.md). */
  function answer(path, method) {
    if (method !== 'GET') throw Object.assign(httpError(403, DEMO_MSG), {kind: 'warn'});
    const u = new URL(path, 'http://demo.invalid/'), q = u.searchParams, p = u.pathname;
    const num = (k, d) => (q.has(k) ? Number(q.get(k)) : d);
    const range = (hours) => {
      const to = num('to', now()), from = q.has('from') ? num('from') : to - num('hours', hours) * 3600;
      if (!(from < to)) throw httpError(400, 'from must be before to');
      return [from, to];
    };
    const events = (id) => {
      const sev = {info: 0, warning: 1, critical: 2}, min = sev[q.get('severity')] ?? 0, kinds = (q.get('kinds') || '').split(',').filter(Boolean);
      const from = num('from', 0), to = num('to', now() + 1);
      return data.events.filter((e) => (!id || e.device_id === id) && e.ts >= from && e.ts <= to && sev[e.severity] >= min && (!kinds.length || kinds.includes(e.kind)))
        .slice(0, Math.min(num('limit', 300), 100000)).map(copy);
    };
    if (p === '/auth') return copy(data.auth);
    if (p === '/overview') { const o = copy(data.overview); o.devices = o.devices.map(lastOk); return o; }
    if (p === '/devices') return copy(data.devices_view).map(lastOk);
    if (p === '/events') return events(q.get('device'));
    if (p === '/stats') {
      const st = copy(data.stats);
      st.samples += appended;
      st.last_sample = Math.max(...Object.values(readings).map((r) => r[r.length - 1]?.ts || 0));
      return st;
    }
    const m = p.match(/^\/devices\/([^/]+)(?:\/([a-z]+))?$/);
    const id = m && decodeURIComponent(m[1]), d = m && data.devices[id];
    if (m && !d) throw httpError(404, `no device '${id}'`);
    switch (m && (m[2] || 'view')) {
      case 'view': return lastOk(copy(data.devices_view.find((x) => x.id === id)));
      case 'now': { const s = current(id); return {...copy(d.now), snapshot: copy(s), age: s ? round(now() - s.ts, 1) : null}; }
      case 'history': {
        const [from, to] = range(24), fields = (q.get('fields') || 'voltage,current,power,soc,cell_min,cell_max,cell_spread,temp_max,temp_mos').split(',');
        const h2 = demoHistory(readings[id], from, to, clamp(Math.trunc(num('points', 600)), 10, 5000), fields.filter((f) => Object.hasOwn(DEMO_COLUMNS, f)), q.get('cells') === '1');
        return {device: id, from, to, ...h2};
      }
      case 'samples': { const [from, to] = range(1), r = readings[id]; return r.slice(lowerBound(r, from), lowerBound(r, to + 1e-9)).slice(0, Math.min(num('limit', 2000), 20000)).map(copy); }
      case 'events': return events(id);
      case 'counters': return copy(d.counters);
      case 'config': return copy(d.config);
      case 'daily': return demoDaily(readings[id], Math.min(num('days', 30), 3650));
      case 'analytics': { // captured for the Health page's periods; the nearest one for any other
        const hours = num('hours', 168), k = Object.keys(d.analytics).reduce((a, b) => (Math.abs(b - hours) < Math.abs(a - hours) ? b : a));
        return copy(d.analytics[k]);
      }
      case 'raw': return [];
      case 'cloud': if (!d.cloud) throw httpError(400, 'cloud relay is for Wi-Fi module devices'); return copy(d.cloud);
      default: throw httpError(404, 'not found');
    }
  }

  /** Replay one recorded reading as if it had just arrived; readings loop when the recording ends. */
  function emit(id) {
    const r = replay[id], src = r.rows[r.next++ % r.rows.length];
    const s = {...src, cells: [...src.cells], temps: [...src.temps], extra: {...src.extra}, ts: now()};
    readings[id].push(s);
    appended++;
    last[id] = s;
    onSnapshot(copy(s));
  }

  /** The export the server would stream, built from the recorded readings. */
  function exportFile({device, table, format, range: period, utc, from, to}) {
    let start = 0, end = now();
    if (period === 'custom') [start, end] = [from, to];
    else if (period !== 'all') start = end - Number(period) * 3600;
    let text;
    if (table === 'samples') {
      const rows = (device ? [device] : Object.keys(readings)).flatMap((id) => readings[id].slice(lowerBound(readings[id], start), lowerBound(readings[id], end + 1e-9)));
      if (!device) rows.sort((a, b) => a.ts - b.ts);
      if (format === 'csv') {
        const cells = Math.max(0, ...rows.map((s) => s.cells?.length || 0)), temps = Math.max(0, ...rows.map((s) => s.temps?.length || 0));
        const cols = [...EXPORT_BASE, ...Array.from({length: cells}, (_, i) => `cell${i + 1}`), ...Array.from({length: temps}, (_, i) => `temp${i + 1}`), ...EXPORT_TAIL];
        text = csvLine(cols) + rows.map((s) => { const f = flatReading(s, cells, temps, utc); return csvLine(cols.map((c) => f[c])); }).join('');
      } else if (format === 'jsonl') text = rows.map((s) => JSON.stringify(s) + '\n').join('');
      else if (format === 'json') text = '[' + rows.map((s) => '\n' + JSON.stringify(s)).join(',') + '\n]\n';
      else text = rows.map(influxLine).join('');
    } else {
      if (format === 'influx') throw httpError(400, 'influx export is for samples only');
      if (table !== 'events' && !device) throw httpError(400, `${table} export needs a device`);
      const rows = table === 'events' ? data.events.filter((e) => (!device || e.device_id === device) && e.ts >= start && e.ts <= end).reverse()
        : table === 'counters' ? data.devices[device].counters.history.slice().reverse() : demoDaily(readings[device], Math.floor((end - start) / 86400) + 1);
      text = tableText(rows, format, utc);
    }
    const ext = {csv: 'csv', jsonl: 'jsonl', json: 'json', influx: 'lp'}[format];
    const type = {csv: 'text/csv', jsonl: 'application/x-ndjson', json: 'application/json', influx: 'text/plain'}[format];
    const e = new Date(end * 1000), stamp = `${localDay(end).replace(/-/g, '')}-${pad2(e.getHours())}${pad2(e.getMinutes())}`;
    return {name: `packwatch-${device || 'all'}-${table}-${stamp}.${ext}`, type, text};
  }

  return {
    async request(path, method, quiet) {
      try {
        await ready();
        return answer(path, method);
      } catch (err) {
        if (!quiet) toast(err.message, err.kind || 'error');
        throw err;
      }
    },
    stream() {
      setLive('demo');
      for (const [id, r] of Object.entries(replay)) {
        clearInterval(r.timer);
        emit(id); // as the server sends the latest reading on connect
        r.timer = setInterval(() => emit(id), clamp(r.interval, 2, 5) * 1000);
      }
    },
    download(st) {
      try {
        const f = exportFile(st), url = URL.createObjectURL(new Blob([f.text], {type: `${f.type};charset=utf-8`}));
        const a = h('a', {href: url, download: f.name, hidden: true});
        document.body.append(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
      } catch (err) { toast(err.message, 'error'); }
    },
    banner: () => h('aside', {class: 'demo-banner', 'aria-label': 'About this demo'}, icon('info'),
      h('span', null, 'Demo with simulated batteries — install: ', h('code', null, 'pip install packwatch')),
      repo ? h('a', {href: repo, rel: 'noopener'}, 'Source on GitHub') : null),
  };
}

/* ===================================================================== canvas plots */

/* Colours come from CSS variables so charts follow the theme; re-read when it changes. */
let colors = null;
const COLOR_VARS = ['text', 'text-2', 'text-3', 'grid', 'axis', 'surface', 'charge', 'discharge', 'heat-neg', 'heat-mid', 'heat-pos',
  's1', 's2', 's3', 's4', 's5', 's6', 's7', 's8'];
function palette() {
  if (!colors) {
    const cs = getComputedStyle(root);
    colors = Object.fromEntries(COLOR_VARS.map((k) => [k, cs.getPropertyValue('--' + k).trim()]));
  }
  return colors;
}
const rgb = (hex) => { const n = parseInt(hex.slice(1), 16); return [n >> 16, (n >> 8) & 255, n & 255]; };
const alpha = (hex, a) => `rgba(${rgb(hex).join(',')},${a})`;
const FONT = '11px system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

const plots = new Set();
const cursor = {t: null, src: null}; // shared crosshair: every plot on the page shows the same moment
function setCursor(t, src) {
  cursor.t = t; cursor.src = src;
  if (t == null) hideTip();
  for (const p of plots) p.schedule();
}
function redrawAll() { colors = null; for (const p of plots) p.schedule(); }
darkQuery.addEventListener('change', redrawAll);
document.addEventListener('pointerdown', (e) => { if (cursor.t != null && !(e.target instanceof HTMLCanvasElement)) setCursor(null, null); });

/** Round tick values for a y axis. */
function niceTicks(lo, hi, count) {
  if (!(hi > lo)) { const d = Math.abs(lo) * 0.05 || 1; lo -= d; hi += d; }
  const raw = (hi - lo) / count, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw * 0.999);
  const min = Math.floor(lo / step + 1e-9) * step, max = Math.ceil(hi / step - 1e-9) * step;
  const ticks = [];
  for (let v = min; v <= max + step / 2; v += step) ticks.push(+v.toPrecision(12));
  const s = String(+step.toPrecision(6)), dot = s.indexOf('.');
  return {min, max, ticks, decimals: dot < 0 ? 0 : s.length - dot - 1};
}

/** Time ticks aligned to the local clock (whole hours, local midnight, ...). */
const TIME_STEPS = [60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800];
function timeTicks(from, to, maxTicks) {
  const span = to - from;
  const step = TIME_STEPS.find((s) => span / s <= maxTicks) || Math.ceil(span / maxTicks / 86400) * 86400;
  const off = new Date(from * 1000).getTimezoneOffset() * 60;
  const ticks = [];
  for (let t = Math.ceil((from - off) / step) * step + off; t <= to; t += step) ticks.push(t);
  return ticks.map((t) => {
    const d = new Date(t * 1000);
    const midnight = d.getHours() === 0 && d.getMinutes() === 0;
    return [t, step >= 86400 || (midnight && span > 86400) ? fmtTime(t, 'day') : fmtTime(t, 'time'), midnight];
  });
}

const HOLD_MS = 350; // a finger resting this long reads values instead of moving the window

/**
 * Base for canvas plots: HiDPI sizing, resize, pointer and keyboard handling, time scale. A plot can hold more rows
 * (all) than its window from..to shows (rows), so the window can move at once. onPan(end) asks to move it.
 */
class CanvasPlot {
  constructor(host, height, label) {
    this.height = height;
    this.pad = {l: 40, r: 12, t: 10, b: 22};
    this.from = 0; this.to = 1; this.bucket = 1;
    this.all = []; this.rows = []; this.line = [];
    this.pending = false; // the window's rows are still on their way
    this.onPan = () => {};
    this.canvas = h('canvas', {tabindex: 0, role: 'img', 'aria-label': label});
    this.body = h('div', {class: 'plot-body'}, this.canvas);
    host.append(this.body);
    this.ctx = this.canvas.getContext('2d');
    this.ro = new ResizeObserver(() => this.schedule());
    this.ro.observe(this.body);
    this.pointers();
    this.canvas.addEventListener('blur', () => { if (cursor.src === this) setCursor(null, null); });
    this.canvas.addEventListener('keydown', (e) => this.key(e));
    plots.add(this);
  }
  /**
   * A mouse reads values while it hovers and moves the window while it drags. A finger moves the window with a swipe
   * and reads with a tap, or along the chart after resting on it. A sideways scroll (trackpad) moves the window too.
   */
  pointers() {
    const cv = this.canvas;
    let press = null; // {x, end, scale: where the drag began, mode: null (undecided), 'pan' or 'read', hold: timer}
    const read = (e) => { const r = cv.getBoundingClientRect(); this.hover(e.clientX - r.left, e.clientY - r.top); };
    const pan = (end) => { if (cursor.t != null) setCursor(null, null); this.onPan(end); };
    cv.addEventListener('pointerdown', (e) => {
      const touch = e.pointerType === 'touch';
      if (!touch) read(e);
      if (!e.isPrimary || e.button !== 0) return;
      cv.setPointerCapture(e.pointerId); // a drag goes on outside the chart
      press = {x: e.clientX, end: this.to, scale: this.secondsPerPixel(), mode: null};
      if (touch) press.hold = setTimeout(() => { press.mode = 'read'; read(e); }, HOLD_MS);
    });
    cv.addEventListener('pointermove', (e) => {
      if (!e.isPrimary) return;
      if (press && !press.mode) {
        if (Math.abs(e.clientX - press.x) < (e.pointerType === 'touch' ? 8 : 4)) return;
        clearTimeout(press.hold);
        press.mode = 'pan';
        cv.classList.add('is-panning');
      }
      if (press?.mode === 'pan') pan(press.end - (e.clientX - press.x) * press.scale); else read(e);
    });
    cv.addEventListener('pointerup', (e) => { if (press && !press.mode && e.pointerType === 'touch') read(e); });
    cv.addEventListener('lostpointercapture', () => { clearTimeout(press?.hold); press = null; cv.classList.remove('is-panning'); });
    cv.addEventListener('pointerleave', (e) => { if (e.pointerType !== 'touch' && cursor.src === this) setCursor(null, null); });
    cv.addEventListener('contextmenu', (e) => { if (press?.mode === 'read') e.preventDefault(); }); // a long press on a phone
    cv.addEventListener('wheel', (e) => {
      if (Math.abs(e.deltaX) <= Math.abs(e.deltaY)) return;
      e.preventDefault(); // else the browser goes a page back
      pan(this.to + e.deltaX * (e.deltaMode ? 16 : 1) * this.secondsPerPixel());
    }, {passive: false});
  }
  destroy() { this.ro.disconnect(); plots.delete(this); }
  schedule() {
    if (!this.raf) this.raf = requestAnimationFrame(() => { this.raf = 0; if (this.canvas.isConnected) this.draw(); });
  }
  /** Back the canvas with device pixels and draw in CSS pixels. */
  size() {
    const w = this.body.clientWidth, H = this.height, dpr = window.devicePixelRatio || 1;
    if (this.canvas.width !== Math.round(w * dpr) || this.canvas.height !== Math.round(H * dpr)) {
      this.canvas.width = Math.round(w * dpr); this.canvas.height = Math.round(H * dpr);
      this.canvas.style.height = H + 'px';
    }
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.ctx.clearRect(0, 0, w, H);
    this.ctx.font = FONT;
    this.w = w;
    return w;
  }
  x(t) { return this.pad.l + ((t - this.from) / (this.to - this.from)) * (this.w - this.pad.l - this.pad.r); }
  secondsPerPixel() { return (this.to - this.from) / Math.max(1, this.w - this.pad.l - this.pad.r); }
  tAt(px) { return this.from + ((px - this.pad.l) / (this.w - this.pad.l - this.pad.r)) * (this.to - this.from); }
  drawTimeAxis(c, P, grid = true) {
    const bottom = this.height - this.pad.b;
    c.fillStyle = P['text-3']; c.textAlign = 'center'; c.textBaseline = 'top';
    c.strokeStyle = P.axis; c.lineWidth = 1;
    c.beginPath(); c.moveTo(this.pad.l, bottom + 0.5); c.lineTo(this.w - this.pad.r, bottom + 0.5); c.stroke();
    let lastRight = -Infinity;
    for (const [t, text, midnight] of timeTicks(this.from, this.to, Math.max(2, Math.floor((this.w - this.pad.l) / 80)))) {
      const x = Math.round(this.x(t)) + 0.5, tw = c.measureText(text).width;
      if (x - tw / 2 < lastRight + 6 || x + tw / 2 > this.w - this.pad.r + 12) continue;
      if (grid) {
        c.strokeStyle = midnight ? P.axis : P.grid;
        c.beginPath(); c.moveTo(x, this.pad.t); c.lineTo(x, bottom); c.stroke();
      }
      c.fillText(text, x, bottom + 5);
      lastRight = x + tw / 2;
    }
  }
  /** Index of the row nearest to time t (rows sorted by _x). */
  nearest(t) {
    const r = this.rows;
    if (!r.length || t == null) return -1;
    let lo = 0, hi = r.length - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (r[m]._x < t) lo = m; else hi = m; }
    return Math.abs(r[lo]._x - t) <= Math.abs(r[hi]._x - t) ? lo : hi;
  }
  hover(px, py) {
    if (!this.rows.length) return;
    this.hoverY = py;
    setCursor(clamp(this.tAt(px), this.from, this.to), this);
  }
  key(e) {
    if (!this.rows.length) return;
    let i = this.nearest(cursor.t);
    const last = this.rows.length - 1;
    if (e.key === 'ArrowLeft') i = i < 0 ? last : Math.max(0, i - 1);
    else if (e.key === 'ArrowRight') i = i < 0 ? last : Math.min(last, i + 1);
    else if (e.key === 'Home') i = 0;
    else if (e.key === 'End') i = last;
    else if (e.key === 'Escape') return setCursor(null, null);
    else return;
    e.preventDefault();
    this.hoverY = null;
    setCursor(this.rows[i]._x, this);
  }
  setData(rows, bucket) {
    for (const r of rows) r._x = r.t + bucket / 2; // plot each bucket at its middle
    this.all = rows; this.bucket = bucket;
    // Break lines at gaps: over three times the usual spacing of the readings around (or the bucket). Around, not of
    // all: one chart can hold a stick's uploads every 5 minutes and a relay's readings every 30 seconds.
    const d = rows.map((r, i) => (i ? r.t - rows[i - 1].t : 0));
    rows.forEach((r, i) => {
      const near = d.slice(Math.max(1, i - 5), i + 6).sort((a, b) => a - b);
      r._gap = i > 0 && d[i] > 3 * Math.max(bucket, near[near.length >> 1]);
    });
  }
  /** Show from..to of the rows held. */
  setView(from, to) {
    const index = (test) => { const i = this.all.findIndex(test); return i < 0 ? this.all.length : i; };
    const a = index((r) => r.t + this.bucket > from), b = index((r) => r.t > to);
    this.from = from; this.to = to;
    this.rows = this.all.slice(a, b);
    this.line = this.all.slice(Math.max(0, a - 1), b + 1); // and a neighbour on each side: lines run to the edges
    this.schedule();
  }
  segments(rows = this.line) {
    const out = [];
    let cur = [];
    for (const r of rows) {
      if (cur.length && r._gap) { out.push(cur); cur = []; }
      cur.push(r);
    }
    if (cur.length) out.push(cur);
    return out;
  }
}

/**
 * Time series chart. opts: title, unit, digits, height, zero (include 0), min/max (fixed range), span (the least the
 * y axis covers, so that a sensor flickering by its last digit does not fill the chart),
 * series: [{key, label, color (CSS variable name), band (min/max band from <key>_min/_max), sign}].
 * A `sign` series is drawn green above zero and orange below (charging / discharging).
 */
class TimeChart extends CanvasPlot {
  constructor(host, opts) {
    const legend = h('div', {class: 'legend'});
    const fig = h('figure', {class: 'chart'}, h('figcaption', {class: 'chart-head'}, h('span', {class: 'chart-title'}, opts.title), legend));
    host.append(fig);
    super(fig, opts.height || 168, `${opts.title} chart. Use the arrow keys to read values.`);
    this.o = opts;
    this.vals = {};
    for (const s of opts.series) {
      this.vals[s.key] = h('b', {class: 'num'}, DASH);
      const sw = s.sign ? 'background:linear-gradient(90deg,var(--charge) 50%,var(--discharge) 50%)' : `background:var(--${s.color})`;
      legend.append(h('span', {class: 'legend-item'}, h('i', {class: 'swatch', style: sw}), h('span', null, s.label), this.vals[s.key]));
    }
  }
  draw() {
    const c = this.ctx, w = this.size(), H = this.height, P = palette(), o = this.o;
    let lo = Infinity, hi = -Infinity;
    for (const r of this.rows) for (const s of o.series) for (const k of s.band ? [s.key + '_min', s.key + '_max', s.key] : [s.key]) {
      const v = r[k];
      if (isNum(v)) { if (v < lo) lo = v; if (v > hi) hi = v; }
    }
    const has = lo <= hi;
    if (!has) { lo = o.min ?? 0; hi = o.max ?? 1; }
    if (o.zero) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
    if (o.min != null) lo = Math.min(lo, o.min);
    if (o.max != null) hi = Math.max(hi, o.max);
    if (hi - lo < o.span) {
      const more = o.span - (hi - lo), up = !o.zero || (lo < 0 && hi > 0) ? 0.5 : lo < 0 ? 0 : 1; // around the values, or away from 0
      lo -= more * (1 - up); hi += more * up;
    }
    const yt = niceTicks(lo, hi, Math.max(2, Math.round(H / 42)));
    const labels = yt.ticks.map((v) => fmt(v, yt.decimals));
    this.pad.l = Math.ceil(Math.max(...labels.map((l) => c.measureText(l).width))) + 12;
    const top = this.pad.t, bottom = H - this.pad.b;
    const y = (v) => top + (1 - (v - yt.min) / (yt.max - yt.min)) * (bottom - top);
    c.textAlign = 'right'; c.textBaseline = 'middle'; c.lineWidth = 1;
    yt.ticks.forEach((v, i) => {
      const yy = Math.round(y(v)) + 0.5;
      c.strokeStyle = v === 0 && yt.min < 0 ? P.axis : P.grid;
      c.beginPath(); c.moveTo(this.pad.l, yy); c.lineTo(w - this.pad.r, yy); c.stroke();
      c.fillStyle = P['text-3']; c.fillText(labels[i], this.pad.l - 7, yy);
    });
    this.drawTimeAxis(c, P);
    if (!has) {
      c.fillStyle = P['text-3']; c.textAlign = 'center'; c.textBaseline = 'middle';
      c.fillText(this.rows.length ? 'No values in this range' : this.pending ? 'Loading' : 'No data in this range', (this.pad.l + w) / 2, (top + bottom) / 2);
      this.legend(-1);
      return;
    }
    c.save();
    c.beginPath(); c.rect(this.pad.l, top, w - this.pad.l - this.pad.r, bottom - top); c.clip();
    const segs = this.segments(), zeroY = y(clamp(0, yt.min, yt.max));
    for (const s of o.series) {
      const paint = (color, clipTop, clipBottom) => {
        c.save();
        if (clipTop != null) { c.beginPath(); c.rect(0, clipTop, w, clipBottom - clipTop); c.clip(); }
        for (const seg of segs) {
          const pts = seg.filter((r) => isNum(r[s.key]));
          if (!pts.length) continue;
          if (s.band) { // min/max of each bucket as a soft band behind the average line
            c.beginPath();
            pts.forEach((r, i) => c[i ? 'lineTo' : 'moveTo'](this.x(r._x), y(r[s.key + '_max'] ?? r[s.key])));
            for (let i = pts.length - 1; i >= 0; i--) c.lineTo(this.x(pts[i]._x), y(pts[i][s.key + '_min'] ?? pts[i][s.key]));
            c.closePath(); c.fillStyle = alpha(color, 0.16); c.fill();
          }
          if (s.sign) { // area to zero, so charging and discharging read at a glance
            c.beginPath(); c.moveTo(this.x(pts[0]._x), zeroY);
            for (const r of pts) c.lineTo(this.x(r._x), y(r[s.key]));
            c.lineTo(this.x(pts[pts.length - 1]._x), zeroY); c.closePath();
            c.fillStyle = alpha(color, 0.12); c.fill();
          }
          c.beginPath();
          pts.forEach((r, i) => c[i ? 'lineTo' : 'moveTo'](this.x(r._x), y(r[s.key])));
          if (pts.length === 1) c.arc(this.x(pts[0]._x), y(pts[0][s.key]), 1.5, 0, 7);
          c.strokeStyle = color; c.lineWidth = 1.75; c.lineJoin = 'round'; c.stroke();
        }
        c.restore();
      };
      if (s.sign) { paint(P.charge, 0, zeroY); paint(P.discharge, zeroY, H); } else paint(P[s.color]);
    }
    c.restore();
    // crosshair
    const i = this.nearest(cursor.t);
    if (i >= 0) {
      const r = this.rows[i], cx = Math.round(this.x(r._x)) + 0.5;
      c.strokeStyle = P['text-2']; c.lineWidth = 1; c.setLineDash([3, 3]);
      c.beginPath(); c.moveTo(cx, top); c.lineTo(cx, bottom); c.stroke(); c.setLineDash([]);
      for (const s of o.series) {
        const v = r[s.key];
        if (!isNum(v)) continue;
        c.beginPath(); c.arc(cx, y(v), 3.5, 0, 7);
        c.fillStyle = s.sign ? (v >= 0 ? P.charge : P.discharge) : P[s.color]; c.fill();
        c.strokeStyle = P.surface; c.lineWidth = 2; c.stroke();
      }
      if (cursor.src === this) {
        const rect = this.canvas.getBoundingClientRect();
        const rows = o.series.map((s) => {
          const v = r[s.key];
          const band = s.band && isNum(r[s.key + '_min']) && r[s.key + '_min'] !== r[s.key + '_max']
            ? ` (${fmt(r[s.key + '_min'], s.digits ?? o.digits)} to ${fmt(r[s.key + '_max'], s.digits ?? o.digits)})` : '';
          return [s.sign ? (v >= 0 ? P.charge : P.discharge) : P[s.color], s.label, fmtU(v, s.digits ?? o.digits, o.unit) + band];
        });
        const label = this.bucket > 60 ? `${fmtTime(r.t, 'short')} to ${fmtTime(r.t + this.bucket, 'time')}` : fmtTime(r.t, 'full');
        showTip(label, rows, rect.left + cx, rect.top + top + 6);
      }
    }
    this.legend(i);
  }
  /** Legend values: at the crosshair, else the latest bucket. */
  legend(i) {
    const r = this.rows[i >= 0 ? i : this.rows.length - 1];
    for (const s of this.o.series) this.vals[s.key].textContent = r ? fmtU(r[s.key], s.digits ?? this.o.digits, this.o.unit) : DASH;
  }
}

/** Cells x time heatmap. Colour = deviation of a cell from the pack average at that moment. */
class Heatmap extends CanvasPlot {
  constructor(host) { super(host, 160, 'Cell deviation heatmap. Use the arrow keys to read values.'); this.n = 0; }
  setData(rows, bucket) {
    rows = rows.filter((r) => r.cells?.length);
    this.n = rows.reduce((m, r) => Math.max(m, r.cells.length), 0);
    for (const r of rows) {
      const avg = mean(r.cells);
      r._avg = avg;
      r._dev = r.cells.map((v) => v - avg);
    }
    this.height = clamp(this.n * 15, 120, 480) + this.pad.t + this.pad.b;
    super.setData(rows, bucket);
  }
  setView(from, to) {
    super.setView(from, to);
    const devs = this.rows.flatMap((r) => r._dev.map(Math.abs)).sort((a, b) => a - b);
    // Scale to the 98th percentile so one outlier does not wash out the rest; at least 5 mV.
    this.scale = Math.max(5, Math.ceil(devs[Math.floor(devs.length * 0.98)] || 0));
  }
  draw() {
    const c = this.ctx, w = this.size(), P = palette();
    this.pad.l = 34;
    const top = this.pad.t, bottom = this.height - this.pad.b, n = this.n;
    if (!this.rows.length) {
      this.drawTimeAxis(c, P);
      c.fillStyle = P['text-3']; c.textAlign = 'center'; c.textBaseline = 'middle';
      c.fillText(this.pending ? 'Loading' : 'No cell voltages in this range', w / 2, (top + bottom) / 2);
      return;
    }
    const rh = (bottom - top) / n;
    // 2 x 32 step colour table between the poles and a neutral middle
    const neg = rgb(P['heat-neg']), mid = rgb(P['heat-mid']), pos = rgb(P['heat-pos']);
    const lut = [];
    for (let k = -32; k <= 32; k++) {
      const f = Math.abs(k) / 32, end = k < 0 ? neg : pos;
      lut.push(`rgb(${mid.map((m, j) => Math.round(m + (end[j] - m) * f)).join(',')})`);
    }
    c.save();
    c.beginPath(); c.rect(this.pad.l, top, w - this.pad.l - this.pad.r, bottom - top); c.clip();
    this.line.forEach((r, i) => {
      const x0 = Math.floor(this.x(r.t));
      const next = this.line[i + 1];
      const tEnd = next && !next._gap ? next.t : r.t + this.bucket;
      const x1 = Math.max(x0 + 1, Math.ceil(this.x(tEnd)));
      r._dev.forEach((d, j) => {
        c.fillStyle = lut[32 + Math.round(clamp(d / this.scale, -1, 1) * 32)];
        c.fillRect(x0, Math.floor(top + j * rh), x1 - x0, Math.ceil(rh));
      });
    });
    c.restore();
    // cell numbers; every row when there is room
    c.fillStyle = P['text-3']; c.textAlign = 'right'; c.textBaseline = 'middle';
    const every = rh >= 11 ? 1 : rh >= 6 ? 2 : 4;
    for (let j = 0; j < n; j++) if (j % every === 0 || j === n - 1) c.fillText(String(j + 1), this.pad.l - 7, top + (j + 0.5) * rh);
    this.drawTimeAxis(c, P, false);
    const i = this.nearest(cursor.t);
    if (i < 0) return;
    const r = this.rows[i], cx = Math.round(this.x(r._x)) + 0.5;
    c.strokeStyle = P.text; c.lineWidth = 1; c.setLineDash([3, 3]);
    c.beginPath(); c.moveTo(cx, top); c.lineTo(cx, bottom); c.stroke(); c.setLineDash([]);
    if (cursor.src !== this) return;
    const j = this.hoverY == null ? null : clamp(Math.floor((this.hoverY - top) / rh), 0, n - 1);
    const rect = this.canvas.getBoundingClientRect();
    const rows = [['', 'Average', fmtU(r._avg / 1000, 3, 'V')]];
    if (j != null && r.cells[j] != null) {
      c.strokeStyle = P.text; c.lineWidth = 1.5;
      c.strokeRect(this.pad.l, Math.floor(top + j * rh) + 0.5, w - this.pad.l - this.pad.r, Math.ceil(rh) - 1);
      rows.unshift(['', `Cell ${j + 1}`, `${fmt(r.cells[j] / 1000, 3)} V (${r._dev[j] >= 0 ? '+' : ''}${fmt(r._dev[j], 0)} mV)`]);
      if (r.balancing?.includes(j + 1)) rows.push(['', 'Balancing', 'yes']);
    } else {
      const lo = Math.min(...r.cells), hi = Math.max(...r.cells);
      rows.push(['', 'Lowest', `cell ${r.cells.indexOf(lo) + 1}, ${fmt(lo / 1000, 3)} V`], ['', 'Highest', `cell ${r.cells.indexOf(hi) + 1}, ${fmt(hi / 1000, 3)} V`]);
    }
    showTip(fmtTime(r.t, 'full'), rows, rect.left + cx, rect.top + (j == null ? top : top + j * rh));
  }
}

/* ========================================================================== widgets */

function card({title, actions, cls = '', sub} = {}, ...kids) {
  return h('section', {class: `card ${cls}`},
    title ? h('header', {class: 'card-head'}, h('div', null, h('h2', null, title), sub ? h('p', {class: 'card-sub'}, sub) : null),
      actions ? h('div', {class: 'card-actions'}, actions) : null) : null, kids);
}
const empty = (text, sub) => h('div', {class: 'empty'}, h('p', null, text), sub ? h('p', {class: 'muted small'}, sub) : null);
const chip = (text, cls = '') => h('span', {class: `chip ${cls}`}, text);

/** Segmented control (radio buttons under the hood: arrow keys and screen readers work). */
function segmented(name, options, value, onChange, labelText) {
  const g = h('div', {class: 'seg', role: 'radiogroup', 'aria-label': labelText});
  for (const [v, text] of options) {
    const id = `${name}-${v}`;
    g.append(h('input', {type: 'radio', name, id, value: v, checked: v === value, onchange: () => onChange(v)}), h('label', {for: id}, text));
  }
  return g;
}

function kvTable(rows) {
  return h('table', {class: 'kv'}, h('tbody', null, rows.filter(Boolean).map(([k, v]) => h('tr', null, h('th', {scope: 'row'}, k), h('td', null, v ?? DASH)))));
}
/**
 * A labelled date and 24-hour time (datetime-local would show AM and PM where the browser's language does).
 * el.ts: epoch seconds, NaN while it holds no time.
 */
function momentInput(label, ts) {
  const day = h('input', {type: 'date', required: true, 'aria-label': `${label}, date`});
  const time = h('input', {type: 'text', class: 'clock', required: true, maxlength: 5, placeholder: 'HH:MM', autocomplete: 'off',
    pattern: '([01]?[0-9]|2[0-3]):?[0-5][0-9]', title: '24-hour time, such as 17:30', 'aria-label': `${label}, time`});
  const el = h('div', {class: 'field', role: 'group', 'aria-label': label}, h('span', null, label), h('div', {class: 'moment'}, day, time));
  Object.defineProperty(el, 'ts', {
    get() {
      const [, hh, mm] = time.validity.valid && time.value.match(/^(\d{1,2}):?(\d\d)$/) || [];
      return mm ? new Date(`${day.value}T${hh.padStart(2, '0')}:${mm}`).getTime() / 1000 : NaN;
    },
    set(v) { [day.value, time.value] = toLocalInput(v).split('T'); },
  });
  el.ts = ts;
  return el;
}
/** A .grid table. Each heading takes the alignment of the cells below it, so a right-aligned number sits under its heading. */
function gridTable(cls, labels, rows) {
  const body = h('tbody', null, rows), first = body.rows[0]?.cells || [];
  return h('table', {class: cls}, h('thead', null, h('tr', null, labels.map((t, i) => h('th', {scope: 'col', class: first[i]?.classList.contains('num') ? 'num' : null}, t)))), body);
}

/* Readable rendering of nested settings: units from key suffixes, nested groups, tables, hex dumps. */
const UNIT_SUFFIX = [['_micro_ohm', 'µΩ'], ['_mohm', 'mΩ'], ['_mv', 'mV'], ['_ah', 'Ah'], ['_pct', '%'], ['_us', 'µs'], ['_min', 'min'],
  ['_c', '°C'], ['_a', 'A'], ['_v', 'V'], ['_s', 's'], ['_voltage', 'V', true], ['_current', 'A', true]]; // true: keep the word in the label
const isHex = (v, key) => typeof v === 'string' && (key.endsWith('_raw') || /^[0-9a-f]{40,}$/i.test(v)) && /^([0-9a-f]{2})+$/i.test(v);
/** A collapsed hex dump, 16 bytes a line. With a label, the label leads the summary (a full-width row in a .kv table). */
function hexBlock(hex, label = null) {
  const bytes = hex.match(/../g) || [];
  const lines = [];
  for (let i = 0; i < bytes.length; i += 16) lines.push(i.toString(16).padStart(4, '0') + '  ' + bytes.slice(i, i + 16).join(' '));
  const size = `${bytes.length} bytes${bytes.every((b) => b === '00') ? ', all zero' : ''}`;
  return h('details', {class: 'hex'}, h('summary', null, label ? [label, h('span', {class: 'hex-size'}, size)] : size), h('pre', null, lines.join('\n')));
}
function renderValue(v, key = '') {
  if (v == null) return DASH;
  if (typeof v === 'boolean') return v ? 'yes' : 'no';
  if (typeof v === 'number') {
    const u = UNIT_SUFFIX.find(([s]) => key.endsWith(s));
    return u ? `${v} ${u[1]}` : String(v);
  }
  if (typeof v === 'string') return isHex(v, key) ? hexBlock(v) : v;
  if (Array.isArray(v)) {
    if (!v.length) return 'none';
    if (v.every((x) => x === null || typeof x !== 'object')) return v.map((x) => x ?? DASH).join(', ');
    const cols = [...new Set(v.flatMap((x) => Object.keys(x || {})))];
    return h('div', {class: 'table-wrap'}, h('table', {class: 'grid small'}, h('thead', null, h('tr', null, cols.map((c) => h('th', {scope: 'col'}, humanize(c))))),
      h('tbody', null, v.map((x) => h('tr', null, cols.map((c) => h('td', null, renderValue(x?.[c], c))))))));
  }
  return kvObject(v);
}
function kvObject(obj) {
  return h('table', {class: 'kv'}, h('tbody', null, Object.entries(obj).map(([k, v]) => {
    const u = typeof v === 'number' ? UNIT_SUFFIX.find(([s]) => k.endsWith(s)) : null;
    const name = humanize(u && !u[2] ? k.slice(0, -u[0].length) : k);
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      return h('tr', null, h('td', {colspan: 2, class: 'nest'}, h('details', {open: true}, h('summary', null, name), kvObject(v))));
    }
    if (isHex(v, k)) return h('tr', null, h('td', {colspan: 2, class: 'nest'}, hexBlock(v, name))); // a dump needs the whole width
    return h('tr', null, h('th', {scope: 'row'}, name), h('td', null, renderValue(v, k)));
  })));
}

/** Settings as a grid of groups: each nested object becomes its own column, loose values go last. */
function kvGroups(obj) {
  const isGroup = ([, v]) => v && typeof v === 'object' && !Array.isArray(v);
  const groups = Object.entries(obj).filter(isGroup), loose = Object.entries(obj).filter((e) => !isGroup(e));
  if (!groups.length) return kvObject(obj);
  return h('div', {class: 'kv-groups'}, groups.map(([k, v]) => h('div', {class: 'kv-group'}, h('h3', null, humanize(k)), kvObject(v))),
    loose.length ? h('div', {class: 'kv-group'}, h('h3', null, 'Other'), kvObject(Object.fromEntries(loose))) : null);
}

/* ---- dropdowns ----
   Every <select> is shown as an app-styled dropdown: a button and a list drawn by the page. The <select> stays,
   hidden, as the source of truth, so code that reads .value or listens for "change" works unchanged. Any select
   added to the page later is enhanced automatically (see watchSelects). */

let ddSeq = 0;
let ddOpen = null;  // the open dropdown's close function

function enhanceSelect(sel) {
  if (sel.dataset.dd) return;
  sel.dataset.dd = '1';
  const id = `dd${++ddSeq}`;
  const label = h('span', {class: 'dd-label'});
  const btn = h('button', {type: 'button', class: 'dd-btn', id: `${id}-btn`, 'aria-haspopup': 'listbox', 'aria-expanded': 'false',
    'aria-controls': `${id}-list`}, label, icon('chevron', 'dd-chev'));
  const list = h('ul', {class: 'dd-list', id: `${id}-list`, role: 'listbox', tabindex: '-1', hidden: true});
  const wrap = h('div', {class: 'dd'});
  if (sel.getAttribute('aria-label')) btn.setAttribute('aria-label', sel.getAttribute('aria-label'));
  sel.replaceWith(wrap);
  wrap.append(btn, sel, list);  // the button first, so a wrapping <label> activates it
  sel.classList.add('dd-native');
  sel.tabIndex = -1;
  sel.setAttribute('aria-hidden', 'true');
  if (sel.id) for (const l of document.querySelectorAll(`label[for="${sel.id}"]`)) l.htmlFor = btn.id;

  let active = -1;
  const options = () => [...sel.options].filter((o) => !o.hidden);
  const sync = () => { const o = sel.options[sel.selectedIndex]; label.textContent = o ? o.textContent : ''; btn.disabled = sel.disabled; };
  // programmatic changes of value / selectedIndex / options keep the button in step
  for (const prop of ['value', 'selectedIndex']) {
    const d = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, prop);
    Object.defineProperty(sel, prop, {configurable: true, get() { return d.get.call(this); }, set(v) { d.set.call(this, v); sync(); }});
  }
  new MutationObserver(sync).observe(sel, {childList: true, subtree: true, attributes: true, characterData: true});
  sel.addEventListener('change', sync);

  const setActive = (i) => {
    const items = [...list.children];
    if (!items.length) return;
    active = Math.max(0, Math.min(items.length - 1, i));
    items.forEach((li, k) => li.classList.toggle('is-active', k === active));
    btn.setAttribute('aria-activedescendant', items[active].id);
    items[active].scrollIntoView({block: 'nearest'});
  };
  const close = (focus = true) => {
    if (list.hidden) return;
    list.hidden = true;
    wrap.classList.remove('is-open', 'opens-up');
    btn.setAttribute('aria-expanded', 'false');
    btn.removeAttribute('aria-activedescendant');
    if (ddOpen === close) ddOpen = null;
    if (focus) btn.focus();
  };
  const choose = (i) => {
    const o = options()[i];
    if (o && o.value !== sel.value) { sel.value = o.value; sel.dispatchEvent(new Event('change', {bubbles: true})); }
    close();
  };
  const open = () => {
    if (ddOpen) ddOpen(false);
    const opts = options();
    list.replaceChildren(...opts.map((o, i) => h('li', {role: 'option', id: `${id}-o${i}`, class: o.selected ? 'is-selected' : '',
      'aria-selected': o.selected ? 'true' : 'false', onclick: () => choose(i),
      onmousemove: () => setActive(i)}, icon('tick', 'dd-tick'), h('span', null, o.textContent))));
    list.hidden = false;
    wrap.classList.add('is-open');
    const r = btn.getBoundingClientRect();
    wrap.classList.toggle('opens-up', window.innerHeight - r.bottom < Math.min(list.offsetHeight, 320) + 12 && r.top > window.innerHeight - r.bottom);
    // shift a list that would leave the right edge; it must be in view before setActive scrolls to the item
    list.style.left = '';
    list.style.left = `${Math.min(0, document.documentElement.clientWidth - 8 - list.getBoundingClientRect().right)}px`;
    btn.setAttribute('aria-expanded', 'true');
    setActive(Math.max(0, opts.findIndex((o) => o.selected)));
    ddOpen = close;
  };
  btn.addEventListener('click', (e) => { e.stopPropagation(); list.hidden ? open() : close(); });
  // A click in the list must not reach a wrapping <label>: its default action would click the button and reopen the list.
  list.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); });
  btn.addEventListener('keydown', (e) => {
    const isOpen = !list.hidden, n = list.children.length;
    if (['ArrowDown', 'ArrowUp'].includes(e.key)) {
      e.preventDefault();
      if (!isOpen) open(); else setActive(active + (e.key === 'ArrowDown' ? 1 : -1));
    } else if (e.key === 'Home' && isOpen) { e.preventDefault(); setActive(0); }
    else if (e.key === 'End' && isOpen) { e.preventDefault(); setActive(n - 1); }
    else if ((e.key === 'Enter' || e.key === ' ') && isOpen) { e.preventDefault(); choose(active); }
    else if (e.key === 'Escape' && isOpen) { e.preventDefault(); close(); }
    else if (e.key === 'Tab' && isOpen) close(false);
    else if (e.key.length === 1 && /\S/.test(e.key)) {  // type-ahead: jump to the next option starting with that letter
      const opts = options(), from = isOpen ? active : sel.selectedIndex;
      for (let k = 1; k <= opts.length; k++) {
        const i = (from + k) % opts.length;
        if (opts[i].textContent.trim().toLowerCase().startsWith(e.key.toLowerCase())) {
          if (isOpen) setActive(i); else { sel.value = opts[i].value; sel.dispatchEvent(new Event('change', {bubbles: true})); }
          break;
        }
      }
    }
  });
  sync();
}

function watchSelects() {
  document.querySelectorAll('select').forEach(enhanceSelect);
  new MutationObserver((records) => {
    for (const r of records) for (const n of r.addedNodes) {
      if (n.nodeType !== 1) continue;
      if (n.tagName === 'SELECT') enhanceSelect(n); else n.querySelectorAll?.('select').forEach(enhanceSelect);
    }
  }).observe(document.body, {childList: true, subtree: true});
  document.addEventListener('click', () => ddOpen && ddOpen(false));
  window.addEventListener('resize', () => ddOpen && ddOpen(false));
}

/* ---- events in plain words ----
   Each event gets a title that says what happened, a tone (good / warn / crit / neutral) for its icon, and a
   short context line (the pack's state at that moment). Titles come from the event's structured data; older
   events without it fall back to their message. */

const cap = (t) => (t ? t[0].toUpperCase() + t.slice(1) : t);
const LIMIT_NAME = {charge_current_limit: 'Charge current', discharge_current_limit: 'Discharge current',
  charge_voltage_limit: 'Charge voltage', discharge_voltage_limit: 'Discharge voltage'};

/** The pack's state at the event: from data.at, else parsed from the "(54.81 V, -5.71 A, 96.9 %, cells …)" tail. */
function eventContext(e) {
  let at = e.data?.at;
  if (!at) {
    const m = /\(([-\d.]+) V, ([-+\d.]+) A, ([\d.]+) %, cells (\d+)-(\d+) mV \(low #(\d+), high #(\d+)\)\)\s*$/.exec(e.message || '');
    if (m) at = {voltage: +m[1], current: +m[2], soc: +m[3], cell_min: +m[4], cell_max: +m[5], cell_min_index: +m[6], cell_max_index: +m[7]};
  }
  if (!at) return null;
  const parts = [];
  if (isNum(at.soc)) parts.push(`${fmt(at.soc, at.soc % 1 ? 1 : 0)} %`);
  if (isNum(at.current)) {
    const a = at.current;
    parts.push(Math.abs(a) < 0.05 ? 'idle' : `${a > 0 ? 'charging' : 'discharging'} ${fmt(Math.abs(a), 1)} A`);
  }
  if (isNum(at.voltage)) parts.push(`${fmt(at.voltage, 2)} V`);
  if (isNum(at.cell_min) && isNum(at.cell_max)) {
    parts.push(`cells ${fmt(at.cell_min / 1000, 3)}–${fmt(at.cell_max / 1000, 3)} V` +
      (isNum(at.cell_min_index) ? ` (low #${at.cell_min_index}, high #${at.cell_max_index})` : ''));
  }
  return parts.join(' · ');
}

const stripContext = (msg) => (msg || '').replace(/\s*\([-\d.]+ V, .*\)\s*$/, '');  // the '(54.8 V, …)' tail only
const fmtDrift = (s) => { const m = Math.round(Math.abs(s) / 60); const t = m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`; return `${t} ${s > 0 ? 'ahead' : 'behind'}`; };

function describeEvent(e) {
  const d = e.data || {}, msg = stripContext(e.message);
  let title = cap(msg), tone = 'neutral', note = null;
  switch (e.kind) {
    case 'limit': {
      const name = LIMIT_NAME[d.limit] || humanize(d.limit || 'limit'), unit = String(d.limit).includes('voltage') ? 'V' : 'A';
      if (isNum(d.old) && isNum(d.new)) {
        note = `was ${fmt(d.old, d.old % 1 ? 1 : 0)} ${unit}`;
        if (d.limit === 'discharge_current_limit' && d.new === 0) { title = 'BMS cut off discharging (limit 0 A)'; tone = 'crit'; }
        else if (d.limit === 'charge_current_limit' && d.new === 0) { title = 'BMS stopped charging (limit 0 A)'; tone = 'warn'; }
        else { title = `${name} limit ${d.new > d.old ? 'raised' : 'lowered'} to ${fmt(d.new, d.new % 1 ? 1 : 0)} ${unit}`; tone = d.new > d.old ? 'good' : 'neutral'; }
      }
      break;
    }
    case 'switch': {
      const which = d.switch === 'discharge_fet' ? 'Discharge' : 'Charge';
      title = `${which} switch ${d.state ? 'on' : 'off'}`;
      tone = d.state ? 'good' : which === 'Discharge' ? 'crit' : 'warn';
      break;
    }
    case 'protection':
    case 'alarm': {
      const name = d.name || msg.split(': ').slice(1).join(': ');
      const label = e.kind === 'protection' ? 'Protection' : 'Alarm';
      if (name === 'full-charge protection') { title = d.state === 'off' ? 'No longer full' : 'Battery full'; tone = d.state === 'off' ? 'neutral' : 'good'; }
      else if (d.state === 'off') { title = `${label} cleared: ${name}`; tone = 'good'; }
      else { title = `${label}: ${name}`; tone = e.kind === 'protection' ? 'crit' : 'warn'; }
      break;
    }
    case 'counter':
      title = `Protection tripped: ${d.name || ''}`.trim(); tone = 'crit';
      if (isNum(d.old) && isNum(d.new)) note = `count ${d.old} → ${d.new}`;
      break;
    case 'cycles':
      if (isNum(d.new)) title = `Cycle ${d.new} completed`;
      break;
    case 'health':
      if (isNum(d.new)) { title = `Health ${fmt(d.new, 0)} %`; note = `was ${fmt(d.old, 0)} %`; tone = d.new < d.old ? 'warn' : 'good'; }
      break;
    case 'packs':
      title = `Packs online: ${d.new}`; note = `was ${d.old}`; tone = 'warn';
      break;
    case 'link':
      if (/^connected/.test(msg)) { title = 'Connected'; tone = 'good'; }
      else if (/^connection lost/.test(msg)) { title = 'Connection lost'; tone = 'warn'; note = d.error || null; }
      else if (/^no data/.test(msg)) { title = cap(msg.replace(/\s*\(state.*\)$/, '')); tone = 'warn'; }
      else if (/logged in/.test(msg)) { title = 'Wi-Fi module logged in'; note = d.module_firmware ? `firmware ${d.module_firmware}` : null; }
      else if (/^error/.test(msg)) { title = 'Error'; tone = 'crit'; note = d.error || null; }
      break;
    case 'clock':
      if (isNum(d.drift_s)) { title = `BMS clock ${fmtDrift(d.drift_s)}`; tone = 'warn'; }
      break;
    case 'alert':
      if (d.state === 'resolved') { title = `Resolved: ${d.rule}`; tone = 'good'; }
      else { title = d.state === 'repeat' ? `${d.rule} (still)` : d.rule || title; tone = e.severity === 'critical' ? 'crit' : 'warn';
        note = msg.includes(': ') ? msg.split(': ').slice(1).join(': ') : null; }
      break;
    case 'config':
      title = /settings changed/.test(msg) ? 'BMS settings changed' : title; tone = /settings changed/.test(msg) ? 'warn' : 'neutral';
      break;
    case 'cloud':
      tone = /dropped/.test(msg) ? 'warn' : 'neutral';
      break;
    case 'app':
      title = msg.replace('device(s)', /with 1 device/.test(msg) ? 'device' : 'devices');
      break;
    case 'battery-log':
      title = cap(e.message); note = 'from battery-log';
      break;
  }
  if (e.severity === 'critical') tone = 'crit';
  else if (e.severity === 'warning' && (tone === 'neutral' || tone === 'good')) tone = 'warn';
  return {title, tone, note, context: eventContext(e)};
}

const TONE_ICON = {good: 'check', warn: 'warning', crit: 'critical', neutral: 'info'};

function eventItem(e, showDevice) {
  const ev = describeEvent(e);
  const extra = Array.isArray(e.data?.changes) && e.data.changes.length ? e.data.changes : null;
  const sub = [ev.note, ev.context].filter(Boolean).join(' · ');
  return h('li', {class: `ev tone-${ev.tone}`},
    h('span', {class: 'ev-badge'}, icon(TONE_ICON[ev.tone] in ICON ? TONE_ICON[ev.tone] : 'info')),
    h('div', {class: 'ev-main'},
      h('div', {class: 'ev-head'},
        h('span', {class: 'ev-title'}, ev.title),
        showDevice ? h('span', {class: 'ev-device'}, devName(e.device_id)) : null,
        h('span', {class: 'ev-when', title: fmtTime(e.ts)}, timeAgo(e.ts))),
      sub ? h('div', {class: 'ev-sub'}, sub) : null,
      extra ? h('ul', {class: 'ev-changes'}, extra.map((c) => h('li', null, c))) : null));
}

const STATE = {online: ['Online', 'good'], offline: ['Offline', 'crit'], error: ['Error', 'crit'], waiting: ['Waiting', 'warn'],
  sleeping: ['Sleeping', 'muted'], connecting: ['Connecting', 'muted'], probing: ['Probing', 'muted'], starting: ['Starting', 'muted']};
const statePill = (state) => { const [t, c] = STATE[state] || [state || 'Unknown', 'muted']; return h('span', {class: `pill pill-${c}`}, h('i', {class: 'dot'}), t); };

function flowOf(s) {
  const i = s?.current;
  if (isNum(i) && i > 0.05) return {cls: 'charge', word: 'Charging'};
  if (isNum(i) && i < -0.05) return {cls: 'discharge', word: 'Discharging'};
  if (!isNum(i) && s?.status === 'charging') return {cls: 'charge', word: 'Charging'};
  if (!isNum(i) && s?.status === 'discharging') return {cls: 'discharge', word: 'Discharging'};
  return {cls: 'idle', word: 'Idle'};
}
function spreadClass(mv) {
  if (!isNum(mv)) return ['', ''];
  if (mv < 20) return ['good', 'Well balanced'];
  if (mv < 50) return ['ok', 'Fine'];
  if (mv < 100) return ['warn', 'Drifting apart'];
  return ['crit', 'Imbalanced'];
}

function tile(label, value, {unit, sub, cls = ''} = {}) {
  return h('div', {class: `tile ${cls}`}, h('div', {class: 'tile-label'}, label),
    h('div', {class: 'tile-value'}, value, unit ? h('span', {class: 'unit'}, unit) : null), sub ? h('div', {class: 'tile-sub'}, sub) : null);
}
function tileList(label, pairs, cls = '') {
  return h('div', {class: `tile ${cls}`}, h('div', {class: 'tile-label'}, label),
    h('dl', {class: 'mini-kv'}, pairs.filter(Boolean).map(([k, v]) => [h('dt', null, k), h('dd', null, v)])));
}
function socTile(s) {
  const soc = s.soc, r = 34, circ = 2 * Math.PI * r, p = clamp(soc ?? 0, 0, 100);
  const cls = !isNum(soc) ? '' : soc < 15 ? 'crit' : soc < 30 ? 'warn' : 'good';
  const ring = h('div', {class: `ring ring-${cls}`, role: 'img', 'aria-label': `State of charge ${fmt(soc, 0)} percent`,
    html: `<svg viewBox="0 0 80 80" aria-hidden="true"><circle cx="40" cy="40" r="${r}" class="ring-track"/>` +
      `<circle cx="40" cy="40" r="${r}" class="ring-fill" stroke-dasharray="${(circ * p / 100).toFixed(2)} ${circ.toFixed(2)}" transform="rotate(-90 40 40)"/></svg>`},
  h('span', {class: 'ring-text'}, h('b', null, fmt(soc, 0)), h('small', null, '%')));
  return h('div', {class: 'tile tile-soc'}, ring, h('div', null, h('div', {class: 'tile-label'}, 'State of charge'),
    h('div', {class: 'tile-sub'}, `${fmt(s.remaining_ah, 1)} of ${fmt(s.full_ah, 0)} Ah`),
    h('div', {class: 'tile-sub'}, isNum(s.remaining_wh) ? `${fmtKwh(s.remaining_wh / 1000)} stored` : null)));
}

function renderTiles(s, d) {
  const flow = flowOf(s), [pv, pu] = fmtPower(s.power), [scls, sword] = spreadClass(s.cell_spread);
  const ttf = s.time_to_full_h, tte = s.time_to_empty_h;
  const temps = [isNum(s.temp_mos) && ['MOSFET', fmtU(s.temp_mos, 1, '°C')], isNum(s.temp_ambient) && ['Ambient', fmtU(s.temp_ambient, 1, '°C')],
    ...(s.temps || []).map((t, i) => [`Sensor ${i + 1}`, fmtU(t, 1, '°C')])];
  if (temps.filter(Boolean).length === 0 && isNum(s.temp_max)) temps.push(['Highest', fmtU(s.temp_max, 1, '°C')], ['Lowest', fmtU(s.temp_min, 1, '°C')]);
  const e = d?.energy_kwh || {};
  return [h('div', {class: 'tile-row'},
    socTile(s),
    tile('Power', pv, {unit: pu, cls: `flow-${flow.cls}`, sub: `${flow.word} · ${fmtU(isNum(s.current) ? Math.abs(s.current) : null, 1, 'A')}`}),
    tile('Voltage', fmt(s.voltage, 2), {unit: 'V', sub: isNum(s.cell_avg) ? `Cell average ${fmt(s.cell_avg / 1000, 3)} V` : null}),
    tile(isNum(ttf) ? 'Time to full' : isNum(tte) ? 'Time to empty' : 'Time remaining', isNum(ttf) ? fmtDuration(ttf) : isNum(tte) ? fmtDuration(tte) : DASH,
      {sub: isNum(ttf) || isNum(tte) ? 'At the present rate' : 'Not charging or discharging'}),
    tile('Cell spread', fmt(s.cell_spread, 0), {unit: 'mV', cls: `level-${scls}`, sub: [h('span', {class: 'level-word'}, sword),
      isNum(s.cell_min) ? h('span', {class: 'block'}, `Lowest #${s.cell_min_index ?? '?'} ${fmt(s.cell_min / 1000, 3)} V · Highest #${s.cell_max_index ?? '?'} ${fmt(s.cell_max / 1000, 3)} V`) : null]})),
  h('div', {class: 'tile-row more'},
    tileList('Temperatures', temps.length ? temps : [['Sensors', DASH]]),
    tileList('Health', [['Cycles', fmt(s.cycles, 0)], ['State of health', fmtU(s.soh, 0, '%')], ['Full capacity', fmtU(s.full_ah, 1, 'Ah')],
      isNum(s.rated_ah) && ['Rated capacity', fmtU(s.rated_ah, 1, 'Ah')]]),
    tileList('BMS limits', [['Charge voltage', fmtU(s.charge_voltage_limit, 1, 'V')], ['Charge current', fmtU(s.charge_current_limit, 0, 'A')],
      ['Discharge voltage', fmtU(s.discharge_voltage_limit, 1, 'V')], ['Discharge current', fmtU(s.discharge_current_limit, 0, 'A')]]),
    tileList('Energy', [['In', fmtKwh(e.in ?? s.extra?.energy_in_kwh)], ['Out', fmtKwh(e.out ?? s.extra?.energy_out_kwh)],
      isNum(s.total_charge_ah) && ['Charged, lifetime', fmtU(s.total_charge_ah, 0, 'Ah')], isNum(s.total_discharge_ah) && ['Discharged, lifetime', fmtU(s.total_discharge_ah, 0, 'Ah')]]))];
}

/* A summary-only reading (some Wi-Fi modules send these between full ones) lacks temperatures, limits and
   so on. For display, fill those gaps from the last full reading if it is recent; the age shown stays the new one. */
const NO_FILL = new Set(['faults', 'alarms', 'balancing', 'cells', 'source', 'ts', 'extra']);
function withFallback(s, full) {
  if (!s || !full || s.cells?.length || s.ts - full.ts > 600) return s;
  const out = {...s};
  for (const [k, v] of Object.entries(full)) if (!NO_FILL.has(k) && (out[k] == null || (Array.isArray(out[k]) && !out[k].length))) out[k] = v;
  return out;
}

/** One bar per cell, scaled to min-20 .. max+20 mV so small differences are visible. */
function renderCells(host, s, fallback) {
  const src = s?.cells?.length ? s : fallback;
  const out = [];
  if (!src) return host.replaceChildren(empty('Cell voltages are not in this reading.', 'They appear with the next full status reading.'));
  const cells = src.cells, lo = Math.min(...cells), hi = Math.max(...cells), avg = mean(cells);
  const a = lo - 20, b = hi + 20, pct = (v) => ((v - a) / (b - a)) * 100;
  const minI = hi > lo ? cells.indexOf(lo) : -1, maxI = hi > lo ? cells.indexOf(hi) : -1;
  const bal = new Set(src.balancing || []);
  const rows = host.clientWidth / cells.length < 38; // too narrow for vertical bars: one row per cell
  const wrap = h('div', {class: `cells ${rows ? 'cells-rows' : 'cells-cols'}`, role: 'list', style: `--n:${cells.length};--avg:${pct(avg).toFixed(1)}%`});
  cells.forEach((mv, i) => {
    const n = i + 1, d = mv - avg;
    const what = [i === minI && 'lowest', i === maxI && 'highest', bal.has(n) && 'balancing'].filter(Boolean).join(', ');
    const text = `Cell ${n}: ${fmt(mv / 1000, 3)} V, ${Math.round(d) === 0 ? '±0' : (d > 0 ? '+' : '') + fmt(d, 0)} mV from average${what ? ', ' + what : ''}`;
    wrap.append(h('div', {class: `cell${i === minI ? ' is-min' : ''}${i === maxI ? ' is-max' : ''}${bal.has(n) ? ' is-bal' : ''}`, role: 'listitem', title: text, 'aria-label': text},
      h('span', {class: 'cell-v'}, fmt(mv / 1000, 3)),
      h('span', {class: 'cell-track'}, h('span', {class: 'cell-fill', style: `--p:${pct(mv).toFixed(1)}%`})),
      h('span', {class: 'cell-n'}, bal.has(n) ? icon('balance', 'bal-icon') : null, String(n))));
  });
  out.push(wrap, h('div', {class: 'cells-legend'},
    src !== s ? h('span', {class: 'warn-text'}, `Not in this reading; showing ${fmtTime(src.ts, 'timeS')}`) : null,
    h('span', null, h('i', {class: 'swatch sw-min'}), 'Lowest'), h('span', null, h('i', {class: 'swatch sw-max'}), 'Highest'),
    h('span', null, h('i', {class: 'swatch sw-bal'}), 'Balancing'), h('span', null, h('i', {class: 'swatch sw-avg'}), `Average ${fmt(avg / 1000, 3)} V`),
    h('span', {class: 'muted'}, `Spread ${hi - lo} mV · ${cells.length} cells`)));
  host.replaceChildren(...out);
}

/* ============================================================================ views */

const RANGES = [['1h', '1 h', 1], ['6h', '6 h', 6], ['24h', '24 h', 24], ['7d', '7 d', 168], ['30d', '30 d', 720], ['custom', 'Custom']];
const HISTORY_FIELDS = 'voltage,current,power,soc,cell_min,cell_max,cell_spread,temp_min,temp_max,temp_mos,temp_ambient';
const CHARTS = [
  {title: 'Power', unit: 'W', digits: 0, zero: true, span: 100, series: [{key: 'power', label: 'Power', band: true, sign: true}]},
  {title: 'Current', unit: 'A', digits: 1, zero: true, span: 5, series: [{key: 'current', label: 'Current', band: true, sign: true}]},
  {title: 'State of charge', unit: '%', digits: 1, min: 0, max: 100, series: [{key: 'soc', label: 'SOC', color: 's1'}]},
  {title: 'Pack voltage', unit: 'V', digits: 2, span: 1, series: [{key: 'voltage', label: 'Voltage', color: 's7', band: true}]},
  {title: 'Lowest and highest cell', unit: 'mV', digits: 0, span: 50, series: [{key: 'cell_max', label: 'Highest', color: 's8'}, {key: 'cell_min', label: 'Lowest', color: 's1'}]},
  {title: 'Cell spread', unit: 'mV', digits: 0, zero: true, span: 20, series: [{key: 'cell_spread', label: 'Spread', color: 's2', band: true}]},
  {title: 'Temperatures', unit: '°C', digits: 1, span: 10, series: [{key: 'temp_mos', label: 'MOSFET', color: 's1'}, {key: 'temp_max', label: 'Cells max', color: 's2'},
    {key: 'temp_min', label: 'Cells min', color: 's3'}, {key: 'temp_ambient', label: 'Ambient', color: 's4'}]},
];

const rangeSpan = () => (S.range === 'custom' && S.span) || (RANGES.find((r) => r[0] === S.range && r[2]) || RANGES[2])[2] * 3600;
function rangeBounds() {
  const to = S.end ?? now();
  return [to - rangeSpan(), to];
}

function noDevices(main) {
  main.append(card({title: 'No batteries yet'}, empty('packwatch has no devices configured.',
    'Add a [[devices]] entry (Bluetooth, serial, TCP or Wi-Fi module) to the config file and restart packwatch.')));
  return {};
}

function overviewView(main) {
  const d = dev();
  if (!d) return noDevices(main);
  const banner = h('section', {class: 'banner card', 'aria-label': 'Battery status'});
  const tiles = h('section', {class: 'tiles', 'aria-label': 'Readings'});
  const cellsHost = h('div', {class: 'cells-host'});
  const chartGrid = h('div', {class: 'chart-grid'});
  const heatHost = h('div');
  const heatScale = h('span', {class: 'heat-scale'});
  const evList = h('ul', {class: 'events compact'});
  const custom = h('form', {class: 'custom-range', hidden: S.range !== 'custom'});
  const rangeInfo = h('span', {class: 'muted small'});
  const [fromIn, toIn] = ['From', 'To'].map((label, i) => momentInput(label, rangeBounds()[i]));
  custom.append(fromIn, toIn, h('button', {type: 'submit', class: 'btn'}, 'Show'));
  custom.addEventListener('submit', (e) => {
    e.preventDefault();
    const f = fromIn.ts, t = toIn.ts;
    if (!(t > f)) return toast('The end must be after the start.', 'error');
    S.span = t - f; S.end = t;
    loadHistory();
  });
  const syncCustom = () => { [fromIn.ts, toIn.ts] = rangeBounds(); };
  const seg = segmented('range', RANGES.map(([v, t]) => [v, t]), S.range, (v) => {
    const was = rangeSpan();
    S.range = v;
    store.set('range', v === 'custom' ? null : v);
    custom.hidden = v !== 'custom';
    if (v === 'custom') { S.span = was; syncCustom(); return; } // starts from the window on screen
    moveTo(S.end == null ? now() : S.end + (rangeSpan() - was) / 2); // zoom around the middle of an earlier window
  }, 'Time range');
  const navButton = (name, label, dir) => h('button', {type: 'button', class: 'icon-btn', 'aria-label': label, title: label, html: ICON[name],
    onclick: () => moveTo(rangeBounds()[1] + dir * rangeSpan())});
  const prevBtn = navButton('prev', 'Earlier', -1), nextBtn = navButton('next', 'Later', 1);
  const nowBtn = h('button', {type: 'button', class: 'btn', title: 'Back to the latest readings', onclick: () => moveTo(now())}, 'Now');
  const windowText = h('span', {class: 'history-window', title: 'Drag a chart sideways to move through time'});

  main.append(banner, tiles,
    card({title: 'Cells', cls: 'cells-card'}, cellsHost),
    card({title: 'History', actions: seg, cls: 'history-card'}, custom,
      h('div', {class: 'history-bar'}, prevBtn, nextBtn, nowBtn, windowText, rangeInfo), chartGrid),
    card({title: 'Cell balance over time', sub: 'Each row is a cell; colour shows how far it sits from the pack average at that moment. A cell that is always blue under load or red when full has less capacity than the rest.',
      actions: heatScale}, heatHost),
    card({title: 'Recent events', actions: h('a', {href: `#/events`, class: 'link'}, 'All events')}, evList));

  const charts = CHARTS.map((spec) => new TimeChart(chartGrid, spec));
  const heat = new Heatmap(heatHost), plotsHere = [...charts, heat];
  for (const x of plotsHere) x.onPan = (end) => moveTo(end, true);
  let snap = S.snaps[d.id] || null, timer = 0, ageEl = null, cellsW = 0;
  const cur = () => dev() || d; // device objects are replaced on every overview refresh

  function renderBanner() {
    const s = snap, flow = flowOf(s), x = cur();
    const chips = [];
    // Full-charge protection is how the BMS ends a normal charge: show it once, as good news, and never as a fault.
    const faults = s?.serious_faults ?? s?.faults ?? [], alarms = (s?.serious_alarms ?? s?.alarms ?? []).filter((a) => !faults.includes(a));
    const benign = [...new Set([...(s?.faults || []), ...(s?.alarms || [])])].filter((f) => !faults.includes(f) && !alarms.includes(f));
    const full = benign.includes('full-charge protection');
    if (s) {
      if (s.charge_fet != null) chips.push(chip(`Charge switch ${s.charge_fet ? 'on' : 'off'}`, s.charge_fet ? 'chip-on' : full ? '' : 'chip-crit'));
      if (s.discharge_fet != null) chips.push(chip(`Discharge switch ${s.discharge_fet ? 'on' : 'off'}`, s.discharge_fet ? 'chip-on' : 'chip-crit'));
      for (const f of faults) chips.push(h('span', {class: 'chip chip-crit'}, icon('critical', 'chip-icon'), f));
      for (const a of alarms) chips.push(h('span', {class: 'chip chip-warn'}, icon('warning', 'chip-icon'), a));
      for (const b of benign) {
        chips.push(h('span', {class: 'chip chip-on', title: `The BMS reports "${b}". This is normal, not a fault.`}, icon('check', 'chip-icon'), b === 'full-charge protection' ? 'Battery full' : b));
      }
      if (s.balancing?.length) chips.push(chip(`Balancing ${s.balancing.length} cell${s.balancing.length > 1 ? 's' : ''}`, 'chip-info'));
    }
    if (x.cloud) chips.push(h('a', {class: 'chip chip-link', href: `#/bms/${encodeURIComponent(d.id)}`}, `Cloud relay: ${(CLOUD_MODES.find((m) => m[0] === x.cloud.mode) || [0, x.cloud.mode])[1]}`));
    ageEl = h('span', {class: 'age'});
    banner.className = `banner card flow-${s ? flow.cls : 'idle'}${faults.length ? ' has-fault' : ''}`;
    fill(banner,
      h('div', {class: 'banner-main'},
        h('div', {class: 'banner-title'}, h('h1', null, x.name), statePill(x.state)),
        h('div', {class: 'banner-flow'}, s ? flow.word : 'No reading yet', ageEl)),
      chips.length ? h('div', {class: 'chips'}, chips) : null,
      x.error && x.state !== 'online' ? h('p', {class: `banner-error ${x.state === 'waiting' ? 'is-warn' : ''}`}, x.error) : null);
    tickAge();
  }
  function tickAge() {
    if (!ageEl) return;
    const ts = snap?.ts;
    const age = isNum(ts) ? now() - ts : null;
    const stale = age != null && age > Math.max(60, (cur().interval || 10) * 4);
    ageEl.className = 'age' + (stale ? ' is-stale' : '');
    ageEl.textContent = age == null ? '' : `Updated ${fmtAgo(age)}${snap.source ? ' · ' + snap.source : ''}`;
    ageEl.title = isNum(ts) ? fmtTime(ts) : '';
  }
  function render() {
    renderBanner();
    tiles.replaceChildren(...(snap ? renderTiles(withFallback(snap, S.full[d.id]), cur()) : [h('div', {class: 'tile tile-empty'}, cur().state === 'waiting' ?
      'Waiting for the battery to connect. Readings appear here as soon as it does.' : 'No reading yet.')]));
    cellsW = cellsHost.clientWidth;
    renderCells(cellsHost, snap, S.full[d.id]);
  }
  // re-render the cells when the width crosses the bars/rows threshold
  const ro = new ResizeObserver(() => { if (Math.abs(cellsHost.clientWidth - cellsW) > 20) { cellsW = cellsHost.clientWidth; renderCells(cellsHost, snap, S.full[d.id]); } });
  ro.observe(cellsHost);

  /*
   * The charts hold the window alone while it follows new readings. Once it has moved back they hold as much again on
   * each side, so a drag or a step shows at once, and the next stretch is fetched when half of that is used up.
   */
  let loading = 0, asked = null, held = null; // the stretch last asked for and the one the charts have: {span, live, from, to, latest}
  function covers(x, margin) {
    const live = S.end == null, [from, to] = rangeBounds();
    if (!x || x.span !== rangeSpan() || x.live !== live) return false;
    return live || (x.from <= from - margin && x.to >= (x.latest ? to : to + margin)); // latest: nothing newer to fetch
  }
  function showNav() {
    windowText.textContent = fmtWindow(...rangeBounds());
    nowBtn.disabled = S.end == null;
    nextBtn.disabled = S.end == null || S.end >= now();
  }
  function showWindow() {
    const [from, to] = rangeBounds(), pending = !covers(held, 0);
    for (const x of plotsHere) { x.pending = pending; x.setView(from, to); }
    heatScale.replaceChildren(h('span', null, `−${heat.scale} mV`), h('i', {class: 'heat-bar'}), h('span', null, `+${heat.scale} mV`));
  }
  /** Move the window to end at `end`, at most now; there it follows new readings again. */
  function moveTo(end, dragging = false) {
    const t = now();
    end = Math.min(end, Math.max(t, S.end ?? t)); // a custom window may end later than now
    S.end = Math.abs(end - t) < rangeSpan() / 200 ? null : end;
    showNav();
    if (S.range === 'custom') syncCustom();
    if (dragging || covers(held, 0)) showWindow(); // else the charts change when the readings are here
    if (!covers(asked, rangeSpan() / 2)) loadHistory();
  }
  async function loadHistory() {
    clearTimeout(timer);
    const [from, to] = rangeBounds(), span = rangeSpan(), live = S.end == null, side = live ? 0 : span;
    const last = Math.max(to, now()), n = ++loading;
    const want = asked = {span, live, from: Math.floor(from - side), to: Math.ceil(Math.min(to + side, last)), latest: to + side >= last};
    showNav();
    if (!covers(held, 0)) rangeInfo.textContent = 'Loading';
    try {
      const q = new URLSearchParams({from: want.from, to: want.to, points: Math.round(500 * (want.to - want.from) / span), fields: HISTORY_FIELDS, cells: 1});
      const data = await api(`/devices/${encodeURIComponent(d.id)}/history?${q}`);
      if (n !== loading) return;
      held = want;
      for (const x of plotsHere) x.setData(data.rows.map((r) => ({...r})), data.bucket);
      showWindow();
      const b = data.bucket;
      rangeInfo.textContent = `${data.rows.length ? (b >= 3600 ? `${b / 3600} h` : b >= 60 ? `${b / 60} min` : `${b} s`) + ' steps' : ''}${data.source === 'hourly' ? ' · hourly summary' : ''}`;
      if (live) timer = setTimeout(loadHistory, clamp(b * 1000, 15000, 300000)); // about once per bucket
    } catch {
      if (n !== loading) return;
      rangeInfo.textContent = 'Could not load, trying again';
      showWindow();
      timer = setTimeout(loadHistory, 30000);
    }
  }
  async function loadEvents() {
    try {
      const rows = await api(`/devices/${encodeURIComponent(d.id)}/events?limit=6`, {quiet: true});
      evList.replaceChildren(...(rows.length ? rows.map((e) => eventItem(e, false)) : [h('li', {class: 'empty small'}, 'No events yet.')]));
    } catch { /* the list stays as it is */ }
  }

  render();
  loadHistory();
  loadEvents();
  if (!snap) api(`/devices/${encodeURIComponent(d.id)}/now`, {quiet: true}).then((r) => {
    if (r?.snapshot && !snap) { snap = r.snapshot; if (snap.cells?.length && !S.full[d.id]) S.full[d.id] = snap; render(); }
  }).catch(() => {});

  return {
    snapshot(s) { if (s.device_id === d.id) { snap = s; render(); } },
    state(id) { if (id === d.id) renderBanner(); },
    devices: renderBanner,
    event(e) {
      if (e.device_id !== d.id) return;
      evList.querySelector('.empty')?.remove();
      evList.prepend(eventItem(e, false));
      while (evList.children.length > 6) evList.lastChild.remove();
    },
    tick: tickAge,
    destroy() { clearTimeout(timer); ro.disconnect(); },
  };
}

/* ----------------------------------------------------------------------------- events */

const KNOWN_KINDS = ['alarm', 'alert', 'app', 'clock', 'cloud', 'config', 'counter', 'cycles', 'health', 'limit', 'link', 'packs', 'protection', 'switch'];
function eventsView(main) {
  const f = {severity: store.get('ev.severity') || 'info', kind: '', device: ''};
  const list = h('ul', {class: 'events'});
  const more = h('button', {type: 'button', class: 'btn', hidden: true}, 'Load older events');
  const count = h('span', {class: 'muted small', 'aria-live': 'polite'});
  const sev = h('select', {id: 'f-sev'}, h('option', {value: 'info'}, 'All'), h('option', {value: 'warning'}, 'Warnings and critical'), h('option', {value: 'critical'}, 'Critical only'));
  const kind = h('select', {id: 'f-kind'}, h('option', {value: ''}, 'All kinds'), KNOWN_KINDS.map((k) => h('option', {value: k}, humanize(k))));
  const devSel = h('select', {id: 'f-dev'}, h('option', {value: ''}, 'All sources'), S.devices.map((x) => h('option', {value: x.id}, x.name)), h('option', {value: 'packwatch'}, 'packwatch itself'));
  sev.value = f.severity;
  const onF = () => { f.severity = sev.value; f.kind = kind.value; f.device = devSel.value; store.set('ev.severity', f.severity === 'info' ? null : f.severity); load(); };
  for (const el of [sev, kind, devSel]) el.addEventListener('change', onF);
  main.append(card({title: 'Events', actions: count},
    h('div', {class: 'filters'}, h('label', {for: 'f-sev'}, 'Severity', sev), h('label', {for: 'f-kind'}, 'Kind', kind), h('label', {for: 'f-dev'}, 'Source', devSel)),
    list, h('div', {class: 'center'}, more)));
  const SEV = {info: 0, warning: 1, critical: 2};
  const matches = (e) => SEV[e.severity] >= SEV[f.severity] && (!f.kind || e.kind === f.kind) && (!f.device || e.device_id === f.device);
  let oldest = null;
  const PAGE = 200;
  async function load(append = false) {
    const q = new URLSearchParams({limit: PAGE, severity: f.severity});
    if (f.kind) q.set('kinds', f.kind);
    if (f.device) q.set('device', f.device);
    if (append && oldest != null) q.set('to', oldest - 1e-6);
    try {
      const rows = await api(`/events?${q}`);
      if (!append) list.replaceChildren();
      list.append(...rows.map((e) => eventItem(e, true)));
      if (rows.length) oldest = rows[rows.length - 1].ts;
      for (const e of rows) if (![...kind.options].some((o) => o.value === e.kind)) kind.append(h('option', {value: e.kind}, humanize(e.kind)));
      more.hidden = rows.length < PAGE;
      if (!list.children.length) list.append(h('li', {class: 'empty'}, 'No events match these filters.'));
      count.textContent = `${list.querySelectorAll('.ev').length} shown`;
    } catch { /* toast shown */ }
  }
  more.addEventListener('click', () => load(true));
  load();
  return {
    event(e) {
      if (!matches(e)) return;
      list.querySelector('.empty')?.remove();
      const li = eventItem(e, true);
      li.classList.add('is-new');
      list.prepend(li);
      count.textContent = `${list.querySelectorAll('.ev').length} shown`;
    },
  };
}

/* ----------------------------------------------------------------------------- health */

function bar(pct, cls = '', title) {
  return h('span', {class: `hbar ${cls}`, title}, h('span', {style: `width:${clamp(pct, 0, 100).toFixed(1)}%`}));
}
function healthView(main) {
  const d = dev();
  if (!d) return noDevices(main);
  let hours = Number(store.get('health.hours')) || 168;
  const body = h('div', {class: 'stack'}, h('p', {class: 'muted'}, 'Loading'));
  const seg = segmented('hrange', [['24', '24 h'], ['168', '7 d'], ['720', '30 d']], String(hours), (v) => { hours = Number(v); store.set('health.hours', v); load(); }, 'Analysis period');
  main.append(h('div', {class: 'page-head'}, h('h1', null, `Pack health · ${d.name}`), seg), body);
  const id = encodeURIComponent(d.id);

  async function load() {
    const [an, ctr, daily] = await Promise.all([
      api(`/devices/${id}/analytics?hours=${hours}`).catch(() => null),
      api(`/devices/${id}/counters?limit=1000`, {quiet: true}).catch(() => null),
      api(`/devices/${id}/daily?days=${Math.max(30, Math.round(hours / 24))}`, {quiet: true}).catch(() => null),
    ]);
    body.replaceChildren(summaryCard(an), cellsCard(an), resistanceCard(an), countersCard(ctr), dailyCard(daily || []));
  }
  function summaryCard(an) {
    if (!an || !an.samples) return card({title: 'Summary'}, empty('No samples in this period.'));
    const sp = an.spread || {}, r = an.resistance || {};
    return h('section', {class: 'tiles health'},
      tile('Samples analysed', fmt(an.samples, 0), {sub: `${fmt(an.with_cells, 0)} with cell voltages`}),
      tile('Cell spread', fmt(sp.mean, 0), {unit: 'mV avg', cls: `level-${spreadClass(sp.mean)[0]}`, sub: `95th percentile ${fmt(sp.p95, 0)} mV · max ${fmt(sp.max, 0)} mV`}),
      tile('Pack resistance', fmt(r.pack_mohm, 1), {unit: 'mΩ', sub: r.steps ? `Estimate from ${r.steps} load steps` : 'Needs load steps of 5 A or more'}),
      tile('Throughput', fmt(an.throughput_ah?.out, 0), {unit: 'Ah out', sub: `${fmt(an.throughput_ah?.in, 0)} Ah in`}),
      tile('Equivalent cycles', fmt(an.equivalent_cycles, 2), {sub: `Over ${fmtDuration((an.to - an.from) / 3600)}`}));
  }
  function cellsCard(an) {
    if (!an?.cells?.length) return card({title: 'Cells'}, empty('No cell voltages in this period.', 'Summary-only readings carry no per-cell data.'));
    const maxOff = Math.max(1, ...an.cells.map((c) => Math.abs(c.offset_mean)));
    const weak = an.cells.reduce((w, c) => (c.lowest_pct > (w?.lowest_pct ?? -1) ? c : w), null);
    return card({title: 'Cells', sub: 'Offset is the mean distance from the pack average. "Lowest" and "highest" count how often a cell was the extreme one (ties within 3 mV are ignored).'},
      weak && weak.lowest_pct >= 25 ? h('p', {class: 'note'}, `Cell ${weak.cell} was the lowest cell ${fmt(weak.lowest_pct, 0)} % of the time. If it is also lowest under load, it likely has the least capacity.`) : null,
      h('div', {class: 'table-wrap'}, gridTable('grid', ['Cell', 'Mean', 'Min', 'Max', 'Offset', 'Lowest', 'Highest', 'Balancing'],
        an.cells.map((c) => h('tr', {class: c === weak && weak.lowest_pct >= 25 ? 'is-hl' : ''},
          h('th', {scope: 'row'}, String(c.cell)), h('td', {class: 'num'}, fmt(c.mean / 1000, 3)), h('td', {class: 'num'}, fmt(c.min / 1000, 3)), h('td', {class: 'num'}, fmt(c.max / 1000, 3)),
          h('td', null, h('span', {class: 'offset'}, h('span', {class: `offset-bar ${c.offset_mean < 0 ? 'neg' : 'pos'}`, style: `--w:${(Math.abs(c.offset_mean) / maxOff * 50).toFixed(1)}%`}), h('span', {class: 'num'}, `${c.offset_mean > 0 ? '+' : ''}${fmt(c.offset_mean, 1)} mV`))),
          ...[['lowest_pct', 'b-low'], ['highest_pct', 'b-high'], ['balancing_pct', 'b-bal']].map(([k, cls]) => h('td', null, h('span', {class: 'pct'}, bar(c[k], cls), h('span', {class: 'num'}, `${fmt(c[k], 1)} %`)))))))));
  }
  function resistanceCard(an) {
    const r = an?.resistance;
    if (!r?.cells_mohm?.length) return card({title: 'Resistance estimate'}, empty('Not enough load steps in this period.', 'Needs current steps of 5 A or more between readings less than a minute apart.'));
    const vals = r.cells_mohm, max = Math.max(...vals.filter(isNum)), avg = mean(vals.filter(isNum));
    return card({title: 'Resistance estimate per cell', sub: `Median of ${r.steps} load steps; includes busbars and cables. Compare it with itself over months, not with datasheets. Pack: ${fmtU(r.pack_mohm, 2, 'mΩ')}.`},
      h('div', {class: 'colbars', style: `--n:${vals.length}`, role: 'list'}, vals.map((v, i) => {
        const text = `Cell ${i + 1}: ${fmtU(v, 3, 'mΩ')}`;
        return h('div', {class: `colbar${v === max && vals.length > 1 ? ' is-max' : ''}`, role: 'listitem', title: text, 'aria-label': text},
          h('span', {class: 'colbar-v'}, fmt(v, 2)), h('span', {class: 'colbar-track'}, h('span', {style: `height:${(v / max * 100).toFixed(1)}%`})), h('span', {class: 'colbar-n'}, String(i + 1)));
      })), h('p', {class: 'muted small'}, `Average ${fmtU(avg, 3, 'mΩ')} per cell; the highest is marked.`));
  }
  function countersCard(c) {
    if (!c?.latest) return card({title: 'Protection counters'}, empty('This BMS has not reported protection counters.'));
    const first = c.first.counts, last = c.latest.counts;
    const keys = Object.keys(last).sort((a, b) => ((last[b] - (first[b] ?? 0)) - (last[a] - (first[a] ?? 0))) || last[b] - last[a]);
    return card({title: 'Protection counters', sub: `How often each protection tripped since the BMS was made. Change since ${fmtTime(c.first.ts)} (${c.history.length} readings).`},
      h('div', {class: 'table-wrap'}, gridTable('grid', ['Protection', 'First reading', 'Now', 'Change'],
        keys.map((k) => {
          const dlt = last[k] - (first[k] ?? 0);
          return h('tr', {class: dlt > 0 ? 'is-up' : ''}, h('th', {scope: 'row'}, humanize(k)), h('td', {class: 'num'}, fmt(first[k], 0)), h('td', {class: 'num'}, fmt(last[k], 0)),
            h('td', {class: 'num'}, dlt > 0 ? h('b', {class: 'up'}, `+${dlt}`) : '0'));
        }))));
  }
  function dailyCard(days) {
    if (!days.length) return card({title: 'Daily energy'}, empty('No daily summaries yet.', 'They are built from hourly rollups.'));
    const max = Math.max(1, ...days.flatMap((x) => [x.energy_in_wh || 0, x.energy_out_wh || 0]));
    const tot = days.reduce((a, x) => [a[0] + (x.energy_in_wh || 0), a[1] + (x.energy_out_wh || 0)], [0, 0]);
    const tipFor = (x, ev) => showTip(fmtTime(new Date(x.day + 'T12:00').getTime() / 1000, 'wday'), [
      [palette().charge, 'In', `${fmtKwh(x.energy_in_wh / 1000)} · ${fmtU(x.ah_in, 1, 'Ah')}`], [palette().discharge, 'Out', `${fmtKwh(x.energy_out_wh / 1000)} · ${fmtU(x.ah_out, 1, 'Ah')}`],
      ['', 'SOC', `${fmt(x.soc_min, 0)} to ${fmt(x.soc_max, 0)} %`], ['', 'Max spread', fmtU(x.spread_max, 0, 'mV')], ['', 'Temperature', `${fmt(x.temp_min, 1)} to ${fmt(x.temp_max, 1)} °C`]], ev.clientX, ev.clientY);
    return card({title: 'Daily energy', sub: `Last ${days.length} days: ${fmtKwh(tot[0] / 1000)} in, ${fmtKwh(tot[1] / 1000)} out.`,
      actions: h('div', {class: 'cells-legend'}, h('span', null, h('i', {class: 'swatch', style: 'background:var(--charge)'}), 'In'), h('span', null, h('i', {class: 'swatch', style: 'background:var(--discharge)'}), 'Out'))},
    h('div', {class: `daybars${days.length <= 10 ? ' day-few' : ''}`, 'aria-hidden': 'true'}, days.map((x, i) => h('div', {class: 'day', onpointermove: (ev) => tipFor(x, ev), onpointerleave: hideTip},
      h('div', {class: 'day-bars'}, h('span', {class: 'b-in', style: `height:${((x.energy_in_wh || 0) / max * 100).toFixed(1)}%`}), h('span', {class: 'b-out', style: `height:${((x.energy_out_wh || 0) / max * 100).toFixed(1)}%`})),
      h('span', {class: 'day-n'}, days.length <= 10 ? fmtTime(new Date(x.day + 'T12:00').getTime() / 1000, 'day') : i % Math.ceil(days.length / 15) === 0 ? x.day.slice(8) : '')))),
    h('details', {class: 'more'}, h('summary', null, 'Show as table'), h('div', {class: 'table-wrap'}, gridTable('grid small',
      ['Day', 'In', 'Out', 'Ah in', 'Ah out', 'SOC', 'Voltage', 'Lowest cell', 'Max spread', 'Temperature'],
      days.slice().reverse().map((x) => h('tr', null, h('th', {scope: 'row'}, x.day), h('td', {class: 'num'}, fmtKwh(x.energy_in_wh / 1000)), h('td', {class: 'num'}, fmtKwh(x.energy_out_wh / 1000)),
        h('td', {class: 'num'}, fmt(x.ah_in, 1)), h('td', {class: 'num'}, fmt(x.ah_out, 1)), h('td', {class: 'num'}, `${fmt(x.soc_min, 0)}–${fmt(x.soc_max, 0)} %`),
        h('td', {class: 'num'}, `${fmt(x.v_min, 2)}–${fmt(x.v_max, 2)} V`), h('td', {class: 'num'}, fmtU(x.cell_min / 1000, 3, 'V')), h('td', {class: 'num'}, fmtU(x.spread_max, 0, 'mV')),
        h('td', {class: 'num'}, `${fmt(x.temp_min, 1)}–${fmt(x.temp_max, 1)} °C`)))))));
  }
  load();
  let pending = 0;
  return {counters(id2) { if (id2 === d.id) { clearTimeout(pending); pending = setTimeout(load, 1000); } }, destroy() { clearTimeout(pending); }};
}

/* -------------------------------------------------------------------------------- bms */

const CLOUD_MODES = [
  ['off', 'Off', 'The module never reaches the vendor cloud. The vendor app cannot see this battery remotely; packwatch keeps logging locally.'],
  ['readonly', 'Read-only', 'packwatch relays the module to the vendor cloud, so the vendor app keeps working. Only read requests from the cloud reach the BMS; commands from the portal or app are dropped.'],
  ['mirror', 'Mirror', 'Full trust: everything the vendor cloud sends reaches the BMS, including commands that change settings or switch the battery off.'],
];
function cloudCard(d) {
  const status = h('div');
  const host = h('div', {class: 'cloud'});
  let mode = d.cloud.mode, busy = false;
  function draw(state) {
    mode = state.mode;
    fill(host,
      segmented('cloud', CLOUD_MODES.map(([v, t]) => [v, t]), mode, change, 'Cloud relay mode'),
      h('ul', {class: 'modes'}, CLOUD_MODES.map(([v, t, text]) => h('li', {class: v === mode ? 'is-active' : ''}, h('b', null, t), ' ', text,
        v === 'mirror' ? h('span', {class: 'warn-text block'}, icon('warning', 'chip-icon'), 'Use only if you trust the vendor cloud with full control of the BMS.') : null))));
    const modeName = (CLOUD_MODES.find((m) => m[0] === state.mode) || [0, state.mode])[1];
    status.replaceChildren(kvTable([['Relay', state.state || DASH], ['Mode', modeName], state.host && ['Cloud host', state.host], ['To cloud', fmt(state.to_cloud, 0)], ['From cloud', fmt(state.from_cloud, 0)],
      ['Dropped', state.dropped ? h('b', {class: 'warn-text'}, fmt(state.dropped, 0)) : fmt(state.dropped, 0)], state.error && ['Error', h('span', {class: 'crit-text'}, state.error)]]));
  }
  async function change(v) {
    if (busy || v === mode) return;
    if (demo) { toast(DEMO_MSG, 'warn'); return draw({...d.cloud, mode}); }
    if (v === 'mirror' && !confirm('Mirror lets the vendor cloud send any command to the BMS, including settings changes. Turn it on?')) return draw({...d.cloud, mode});
    busy = true;
    try {
      const st = await api(`/devices/${encodeURIComponent(d.id)}/cloud`, {method: 'PUT', body: {mode: v}});
      d.cloud = st; draw(st);
      toast(`Cloud relay set to ${CLOUD_MODES.find((m) => m[0] === v)[1]}.`, 'ok');
    } catch { draw({...d.cloud, mode}); } finally { busy = false; }
  }
  draw(d.cloud);
  const refresh = async () => { try { const st = await api(`/devices/${encodeURIComponent(d.id)}/cloud`, {quiet: true}); d.cloud = st; if (!busy) draw(st); } catch { /* keep last */ } };
  return {el: card({title: 'Vendor cloud relay', sub: 'The Wi-Fi module talks only to packwatch. Choose whether packwatch passes it on to the vendor cloud.'}, h('div', {class: 'split'}, host, status)), refresh};
}

function bmsView(main) {
  const d = dev();
  if (!d) return noDevices(main);
  const id = encodeURIComponent(d.id);
  const identity = h('div'), link = h('div'), settings = h('div', {class: 'stack'}), result = h('div', {class: 'read-result'});
  const cloud = d.cloud ? cloudCard(d) : null;
  const READS = [['status', 'Status'], ['settings', 'Settings'], ['info', 'Identity'], ['counters', 'Counters'], ['totals', 'Totals'], ['clock', 'Clock']];
  const buttons = READS.map(([what, text]) => h('button', {type: 'button', class: 'btn', 'data-what': what, onclick: () => read(what)}, text));
  main.append(h('div', {class: 'page-head'}, h('h1', null, `BMS · ${d.name}`)),
    ...(cloud ? [cloud.el] : []), // append() would show a missing card as the text "undefined"
    h('div', {class: 'two-col'}, card({title: 'Identity'}, identity), card({title: 'Connection'}, link)),
    card({title: 'Read now', sub: 'Ask the BMS for fresh data now. Reads only: packwatch never writes to the BMS.'}, h('div', {class: 'btn-row'}, buttons), result),
    settings);

  function drawIdentity() {
    const x = dev() || d, i = x.info || {};
    identity.replaceChildren(kvTable([['Model', i.model], ['Manufacturer', i.manufacturer], ['Firmware', i.firmware], ['Hardware', i.hardware], ['Serial number', i.serial],
      ['Production date', i.production_date], ['Cells', i.cell_count], ['Temperature sensors', i.temp_count], i.module_firmware && ['Wi-Fi module firmware', i.module_firmware],
      ['Protocol', x.protocol], ['Capabilities', x.capabilities?.length ? h('span', {class: 'chips'}, x.capabilities.map((c) => chip(c))) : DASH],
      ...Object.entries(i.extra || {}).map(([k, v]) => [humanize(k), renderValue(v, k)])]));
    const l = x.link || {};
    link.replaceChildren(kvTable([['State', statePill(x.state)], x.error && ['Detail', x.error], ['Transport', x.transport], ['Poll interval', fmtU(x.interval, 0, 's')],
      ['Last reading', x.last_ok ? [timeAgo(x.last_ok), ' · ', fmtTime(x.last_ok)] : DASH], ['Connected', l.connected == null ? DASH : l.connected ? 'yes' : 'no'],
      ['Requests', fmt(l.requests, 0)], ['Replies', fmt(l.replies, 0)], ['Timeouts', l.timeouts ? h('b', {class: 'warn-text'}, fmt(l.timeouts, 0)) : fmt(l.timeouts, 0)],
      ['Unsolicited frames', fmt(l.unsolicited, 0)], x.stored?.first_seen && ['First seen', fmtTime(x.stored.first_seen)]]));
  }
  async function loadConfig() {
    try {
      const cfg = await api(`/devices/${id}/config?limit=30`, {quiet: true});
      const L = cfg.latest || {};
      const block = (kind, title, sub) => L[kind] ? card({title, sub: `${sub ? sub + ' · ' : ''}Read ${fmtTime(L[kind].ts)}`}, kvGroups(L[kind].data)) : null;
      const hist = cfg.history || [];
      fill(settings,
        block('settings', 'Settings', 'As stored in the BMS') || card({title: 'Settings'}, empty('No settings read yet.', 'Use "Read now: Settings" above.')),
        h('div', {class: 'two-col'}, block('totals', 'Totals') || card({title: 'Totals'}, empty('Not read yet.')), block('clock', 'Clock') || card({title: 'Clock'}, empty('Not read yet.'))),
        hist.length ? card({title: 'Configuration history', sub: 'A new entry is stored only when something changed.'}, h('ul', {class: 'plain-list'},
          hist.map((x) => h('li', null, chip(x.kind), ' ', timeAgo(x.ts), h('span', {class: 'muted'}, ` · ${fmtTime(x.ts)}`))))) : null);
    } catch { settings.replaceChildren(card({title: 'Settings'}, empty('Could not load the stored settings.'))); }
  }
  async function read(what) {
    for (const b of buttons) b.disabled = true;
    const btn = buttons.find((b) => b.dataset.what === what);
    btn.classList.add('is-busy');
    result.replaceChildren(h('p', {class: 'muted', role: 'status'}, `Reading ${what}… this can take up to a minute.`));
    try {
      const r = await api(`/devices/${id}/read`, {method: 'POST', body: {what}});
      const v = r.result;
      result.replaceChildren(h('p', {class: 'ok-text', role: 'status'}, `${humanize(what)} read at ${fmtTime(now(), 'timeS')}`),
        v && typeof v === 'object' ? kvObject(v) : h('p', null, String(v ?? 'No data')));
      if (['settings', 'totals', 'clock', 'info'].includes(what)) loadConfig();
    } catch (e) {
      result.replaceChildren(h('p', {class: 'crit-text', role: 'alert'}, e.message));
    } finally {
      for (const b of buttons) b.disabled = false;
      btn.classList.remove('is-busy');
    }
  }
  drawIdentity();
  loadConfig();
  const t = cloud ? setInterval(cloud.refresh, 10000) : 0;
  let pending = 0;
  const reloadSoon = (id2) => { if (id2 === d.id) { clearTimeout(pending); pending = setTimeout(loadConfig, 800); } };
  return {
    devices: drawIdentity, state: drawIdentity, config: reloadSoon,
    info(id2) { if (id2 === d.id) { loadOverview().then(drawIdentity).catch(() => {}); reloadSoon(id2); } },
    destroy() { clearInterval(t); clearTimeout(pending); },
  };
}

/* ----------------------------------------------------------------------------- export */

function exportView(main) {
  const st = {device: S.device || '', table: 'samples', format: 'csv', range: '24', utc: false, from: now() - 86400, to: now()};
  const link = h('a', {class: 'btn btn-primary', download: ''}, icon('download'), 'Download');
  const urlBox = h('code', {class: 'url'});
  const problem = h('p', {class: 'crit-text', role: 'alert'});
  const fromIn = momentInput('From', st.from), toIn = momentInput('To', st.to);
  const customBox = h('div', {class: 'custom-range', hidden: true}, fromIn, toIn);
  const sel = (idv, opts, value, onchange) => h('select', {id: idv, value, onchange}, opts.map(([v, t]) => h('option', {value: v}, t)));
  const FORMATS = {csv: 'CSV for spreadsheets; one column per cell and sensor', jsonl: 'JSON Lines: one object per line, good for scripts', json: 'One JSON array', influx: 'InfluxDB line protocol, ready to import'};
  const TABLES = {samples: 'Every reading', events: 'Events and alerts', counters: 'Protection counter readings', daily: 'Per-day energy and extremes (one device)'};
  const fmtHelp = h('p', {class: 'muted small'}), tableHelp = h('p', {class: 'muted small'});
  function update() {
    const q = new URLSearchParams({format: st.format, table: st.table});
    if (st.device) q.set('device', st.device);
    if (st.range === 'custom') { q.set('from', Math.floor(st.from)); q.set('to', Math.ceil(st.to)); } else if (st.range === 'all') q.set('from', 0);
    else q.set('hours', st.range);
    if (st.utc) q.set('utc', 1);
    const url = withToken(`${API}/export?${q}`);
    let err = '';
    if (st.table === 'daily' && !st.device) err = 'Daily summaries need one device.';
    if (st.range === 'custom' && !(st.to > st.from)) err = isNum(st.from) && isNum(st.to) ? 'The end must be after the start.' : 'Enter dates and 24-hour times, such as 17:30.';
    problem.textContent = err;
    if (err) link.setAttribute('aria-disabled', 'true'); else link.removeAttribute('aria-disabled');
    link.classList.toggle('is-disabled', !!err);
    if (err) link.removeAttribute('href'); else link.href = demo ? '#/export' : url; // the demo builds the file in the browser
    urlBox.textContent = demo ? `http://localhost:8080/api/v1/export?${q}` : location.origin + url.replace(/token=[^&]+/, 'token=…');
    fmtHelp.textContent = FORMATS[st.format];
    tableHelp.textContent = TABLES[st.table];
  }
  const devSel = sel('x-dev', [['', 'All devices'], ...S.devices.map((x) => [x.id, x.name])], st.device, (e) => { st.device = e.target.value; update(); });
  const form = h('form', {class: 'form-grid', onsubmit: (e) => e.preventDefault()},
    h('label', {for: 'x-dev'}, 'Device', devSel),
    h('div', null, h('label', {for: 'x-table'}, 'Data', sel('x-table', Object.keys(TABLES).map((k) => [k, humanize(k)]), st.table, (e) => { st.table = e.target.value; update(); })), tableHelp),
    h('div', null, h('label', {for: 'x-format'}, 'Format', sel('x-format', [['csv', 'CSV'], ['jsonl', 'JSON Lines'], ['json', 'JSON'], ['influx', 'InfluxDB line protocol']], st.format, (e) => { st.format = e.target.value; update(); })), fmtHelp),
    h('div', {class: 'full'}, h('span', {class: 'label'}, 'Period'),
      segmented('xrange', [['1', '1 h'], ['24', '24 h'], ['168', '7 d'], ['720', '30 d'], ['all', 'All'], ['custom', 'Custom']], st.range, (v) => { st.range = v; customBox.hidden = v !== 'custom'; update(); }, 'Period'),
      customBox),
    h('label', {class: 'check full'}, h('input', {type: 'checkbox', onchange: (e) => { st.utc = e.target.checked; update(); }}), 'Timestamps in UTC (otherwise the server\'s local time)'),
    h('div', {class: 'full btn-row'}, link), problem,
    h('div', {class: 'full'}, h('span', {class: 'label'}, 'Same export from a script'), urlBox));
  customBox.addEventListener('change', () => { st.from = fromIn.ts; st.to = toIn.ts; update(); });
  link.addEventListener('click', (e) => {
    if (link.classList.contains('is-disabled') || demo) e.preventDefault();
    if (demo && !link.classList.contains('is-disabled')) demo.download(st);
  });
  const stats = h('div', null, h('p', {class: 'muted'}, 'Loading'));
  main.append(h('div', {class: 'page-head'}, h('h1', null, 'Export')),
    h('div', {class: 'two-col wide-left'}, card({title: 'Download data', sub: 'Exports stream straight from the database, so large ranges work. Parquet and SQLite copies are available from the command line (packwatch export).'}, form),
      card({title: 'Database'}, stats)));
  update();
  api('/stats').then((s) => stats.replaceChildren(kvTable([['Size', fmtBytes(s.size_bytes)], ['Readings', fmt(s.samples, 0)], ['Events', fmt(s.events, 0)],
    ['Counter readings', fmt(s.counters, 0)], ['Configuration snapshots', fmt(s.config_history, 0)], ['Hourly rollups', fmt(s.rollup_hourly, 0)], ['Raw frames', fmt(s.raw_frames, 0)],
    ['Devices', fmt(s.devices, 0)], ['First reading', fmtTime(s.first_sample)], ['Last reading', fmtTime(s.last_sample)], ['Schema version', s.schema], ['File', h('code', {class: 'wrap'}, s.path)]]))).catch(() => {});
  return {};
}

/* ----------------------------------------------------------------------------- system */

function systemView(main) {
  const o = S.overview || {};
  const sinks = h('div'), alerts = h('div'), access = h('div');
  function drawSinks() {
    const entries = Object.entries(S.overview?.sinks || {});
    sinks.replaceChildren(entries.length ? h('ul', {class: 'toggles'}, entries.map(([name, s]) => {
      const id = `sink-${name}`;
      const input = h('input', {type: 'checkbox', role: 'switch', id, checked: !!s.enabled});
      input.addEventListener('change', async () => {
        input.disabled = true;
        try {
          await api(`/sinks/${encodeURIComponent(name)}`, {method: 'PUT', body: {enabled: input.checked}});
          s.enabled = input.checked;
          toast(`${humanize(name)} ${input.checked ? 'enabled' : 'disabled'}.`, 'ok');
        } catch { input.checked = !input.checked; } finally { input.disabled = false; }
      });
      const rest = Object.entries(s).filter(([k]) => k !== 'enabled');
      return h('li', null, h('div', null, h('label', {for: id, class: 'toggle-name'}, humanize(name)),
        rest.length ? h('p', {class: 'muted small'}, rest.map(([k, v]) => `${humanize(k)}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · ')) : null),
      h('span', {class: 'switch'}, input, h('span', {class: 'switch-ui', 'aria-hidden': 'true'})));
    })) : empty('No outputs configured.', 'Enable MQTT (Home Assistant discovery) or InfluxDB in the config file; they show up here to switch on and off.'));
  }
  function drawAlerts() {
    const rules = S.overview?.alerts || [];
    alerts.replaceChildren(rules.length ? h('div', {class: 'table-wrap'}, gridTable('grid rules', ['Rule', 'Condition', 'For', 'Severity', 'Notify', 'Active on'],
      rules.map((r) => h('tr', {class: r.active?.length ? 'is-up' : ''}, h('th', {scope: 'row'}, r.name), h('td', null, h('code', null, r.when)), h('td', null, r.for),
        h('td', null, chip(r.severity, r.severity === 'critical' ? 'chip-crit' : r.severity === 'warning' ? 'chip-warn' : '')), h('td', null, r.notify?.length ? r.notify.join(', ') : DASH),
        h('td', null, r.active?.length ? h('span', {class: 'chips'}, r.active.map((x) => chip(devName(x), 'chip-crit'))) : h('span', {class: 'muted'}, 'not active')))))) : empty('No alert rules.'));
  }
  function drawAccess() {
    const a = S.auth || {};
    const input = h('input', {type: 'password', id: 'token', autocomplete: 'off', spellcheck: 'false', placeholder: token ? 'A token is saved in this browser' : 'Paste the web token'});
    const save = async (e) => {
      e.preventDefault();
      if (demo) return toast(DEMO_MSG, 'warn');
      token = input.value.trim();
      store.set('token', token || null);
      try { S.auth = await api('/auth', {quiet: true}); } catch { /* shown below */ }
      toast(token ? (S.auth?.changes_allowed ? 'Token saved. Changes are allowed.' : 'Token saved, but the server did not accept it.') : 'Token removed.', S.auth?.changes_allowed || !token ? 'ok' : 'error');
      if (S.auth?.auth === 'all') connectStream();
      drawAccess();
    };
    access.replaceChildren(kvTable([['Protection', {none: 'Open: no token needed', changes: 'Token needed for changes', all: 'Token needed for everything'}[a.auth] || DASH],
      ['Token on the server', a.token_set ? 'set' : 'not set'], ['Changes from this browser', a.changes_allowed ? h('span', {class: 'ok-text'}, 'allowed') : h('span', {class: 'warn-text'}, 'not allowed')]]),
    h('form', {class: 'inline-form', onsubmit: save}, h('label', {for: 'token'}, 'Access token'), input, h('button', {type: 'submit', class: 'btn'}, 'Save'),
      token ? h('button', {type: 'button', class: 'btn btn-quiet', onclick: (e) => { input.value = ''; save(e); }}, 'Forget') : null),
    h('p', {class: 'muted small'}, 'The token is kept in this browser only (local storage) and sent with change requests.'));
  }
  const theme = segmented('theme-pick', [['auto', 'Match system'], ['light', 'Light'], ['dark', 'Dark']], root.dataset.theme || 'auto', setTheme, 'Theme');
  main.append(h('div', {class: 'page-head'}, h('h1', null, 'System')),
    h('div', {class: 'two-col'},
      card({title: 'packwatch'}, kvTable([['Version', o.version], ['Running since', o.started ? [fmtTime(o.started), ' (', timeAgo(o.started), ')'] : DASH],
        ['Devices', fmt(S.devices.length, 0)], ['Wi-Fi module server', o.wifi?.enabled ? `${o.wifi.mode}, listening on ${o.wifi.listen}` : 'off'],
        o.wifi?.enabled && ['Modules connected', fmt(o.wifi.modules?.length, 0)]])),
      card({title: 'Appearance'}, theme)),
    card({title: 'Devices'}, h('div', {class: 'table-wrap'}, gridTable('grid', ['Device', 'State', 'Transport', 'Interval', 'Last reading', 'Cloud relay'],
      S.devices.map((x) => h('tr', null, h('th', {scope: 'row'}, h('a', {href: `#/overview/${encodeURIComponent(x.id)}`}, x.name)), h('td', null, statePill(x.state)), h('td', null, x.transport),
        h('td', {class: 'num'}, fmtU(x.interval, 0, 's')), h('td', null, x.last_ok ? timeAgo(x.last_ok) : DASH), h('td', null, x.cloud ? x.cloud.mode : DASH)))))),
    card({title: 'Outputs', sub: 'Turn a configured output on or off without a restart. Local logging to the database always stays on.'}, sinks),
    card({title: 'Alert rules', sub: 'Rules come from the config file. A rule is active while its condition holds.'}, alerts),
    card({title: 'Access'}, access));
  drawSinks(); drawAlerts(); drawAccess();
  // redraw only when something changed, so a focused switch keeps its focus
  let last = JSON.stringify([S.overview?.sinks, S.overview?.alerts]);
  return {devices() { const now2 = JSON.stringify([S.overview?.sinks, S.overview?.alerts]); if (now2 !== last) { last = now2; drawSinks(); drawAlerts(); } }};
}

/* =========================================================================== router */

const VIEWS = {overview: ['Overview', overviewView], events: ['Events', eventsView], health: ['Health', healthView], bms: ['BMS', bmsView], export: ['Export', exportView], system: ['System', systemView]};

function setTheme(mode) {
  if (mode === 'light' || mode === 'dark') root.dataset.theme = mode; else delete root.dataset.theme;
  store.set('theme', mode === 'auto' ? null : mode);
  updateThemeButton();
  redrawAll();
}
function updateThemeButton() {
  const dark = root.dataset.theme ? root.dataset.theme === 'dark' : darkQuery.matches;
  const b = $('#theme');
  b.innerHTML = dark ? ICON.sun : ICON.moon;
  b.setAttribute('aria-label', dark ? 'Switch to light theme' : 'Switch to dark theme');
  b.title = b.getAttribute('aria-label');
}

function fillDevicePicker() {
  const sel = $('#device');
  const ids = S.devices.map((d) => d.id).join();
  if (sel.dataset.ids !== ids) {
    sel.replaceChildren(...S.devices.map((d) => h('option', {value: d.id}, d.name)));
    sel.dataset.ids = ids;
  }
  sel.closest('label').hidden = S.devices.length < 2;
  if (S.device) sel.value = S.device;
}

function route() {
  const m = location.hash.match(/^#\/([\w-]+)(?:\/([^/?#]+))?/);
  const name = m && VIEWS[m[1]] ? m[1] : 'overview';
  let id = m?.[2] ? decodeURIComponent(m[2]) : S.device || store.get('device');
  if (!S.devices.some((d) => d.id === id)) id = S.devices[0]?.id || null;
  const changed = id !== S.device || name !== route.current;
  S.device = id;
  if (id) store.set('device', id);
  fillDevicePicker();
  for (const a of document.querySelectorAll('.tabs a')) {
    a.href = `#/${a.dataset.view}${id ? '/' + encodeURIComponent(id) : ''}`;
    if (a.dataset.view === name) { a.setAttribute('aria-current', 'page'); a.scrollIntoView({block: 'nearest', inline: 'nearest'}); } else a.removeAttribute('aria-current');
  }
  if (!changed && view) return;
  route.current = name;
  view?.destroy?.();
  for (const p of [...plots]) p.destroy();
  setCursor(null, null);
  const main = $('#main');
  main.replaceChildren();
  if (name !== route.shown) window.scrollTo(0, 0);
  route.shown = name;
  const [title, fn] = VIEWS[name];
  document.title = `${title}${dev() ? ' · ' + dev().name : ''} · packwatch`;
  try { view = fn(main) || {}; } catch (e) {
    console.error(e);
    view = {};
    main.replaceChildren(card({title: 'Something went wrong'}, empty('This page failed to draw.', String(e.message || e))));
  }
}

function tickAll() {
  view?.tick?.();
  for (const el of document.querySelectorAll('time.rel')) {
    const t = fmtAgo(now() - Number(el.dataset.ts));
    if (el.textContent !== t) el.textContent = t;
  }
}

async function refresh() {
  try {
    await loadOverview();
    view?.devices?.();
  } catch { /* stream state shows the problem */ }
}

function tokenGate(err) {
  $('#main').replaceChildren(card({title: err.status === 401 ? 'Access token needed' : 'packwatch is not reachable'},
    err.status === 401 ? h('form', {class: 'inline-form', onsubmit: (e) => {
      e.preventDefault();
      token = $('#gate-token').value.trim();
      store.set('token', token);
      start();
    }}, h('label', {for: 'gate-token'}, 'Token'), h('input', {type: 'password', id: 'gate-token', autocomplete: 'off', required: true}), h('button', {type: 'submit', class: 'btn btn-primary'}, 'Open'))
      : h('div', null, h('p', null, err.message), h('button', {type: 'button', class: 'btn', onclick: start}, 'Try again'))));
}

let started = false;
async function start() {
  try {
    S.auth = await api('/auth', {quiet: true}).catch(() => null);
    await loadOverview();
  } catch (e) {
    setLive('offline');
    return tokenGate(e);
  }
  connectStream();
  route();
  if (started) return;
  started = true;
  window.addEventListener('hashchange', route);
  setInterval(tickAll, 1000);
  setInterval(refresh, 15000);
}

document.addEventListener('DOMContentLoaded', () => {
  watchSelects();
  if (demo) $('#main').before(demo.banner());
  updateThemeButton();
  darkQuery.addEventListener('change', updateThemeButton);
  $('#theme').addEventListener('click', () => setTheme((root.dataset.theme ? root.dataset.theme === 'dark' : darkQuery.matches) ? 'light' : 'dark'));
  $('#device').addEventListener('change', (e) => { location.hash = `#/${route.current || 'overview'}/${encodeURIComponent(e.target.value)}`; });
  // focus the page content after choosing a section, for keyboard and screen reader users
  for (const a of document.querySelectorAll('.tabs a')) a.addEventListener('click', () => requestAnimationFrame(() => $('#main').focus({preventScroll: true})));
  start();
});
})();
