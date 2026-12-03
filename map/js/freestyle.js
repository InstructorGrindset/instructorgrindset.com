// Freestyle layer (docs/map/FREESTYLE.md; ROADMAP item 27): terrain parks at resorts, off snow progression venues
// and freeski and snowboard clubs, with a park report for each resort. app.js loads this module, freestyle.css and
// data/build/freestyle.json the first time the Freestyle checkbox in the Layers panel is turned on, or after the
// first paint with a ?park=1, ?parkat=, ?offsnow= or ?club= link. It owns the box body (the venue and club
// checkboxes, the filters, the lists), the park report, venue card and club card in the side panel, the legend
// items, and the marks on the WebGL map and on the 2D picture before the map starts: an orange sign above each
// resort with parks (the letters are the largest feature size its sources label, the tag beside it the number of
// parks), a square for an off snow venue and a shield for a club. Every id, label and color comes from the file.
import { config } from './config.js';
import { schemas } from './data.js';
import { hrefFor } from './router.js';
import { addPreviewOverlay } from './preview.js';
import { dateSpan } from './eventshere.js';
import { h, clear, plural, fmtInt, fmt1, safeUrl, joinAnd } from './ui.js';

const RESORTS = 'park-resorts';
const VENUES = 'park-offsnow';
const CLUBS = 'park-clubs';
export const LAYERS = ['park-halo', 'park-offsnow-halo', 'park-clubs-halo', CLUBS, VENUES, RESORTS, 'park-count'];
const NEW_TAB = { target: '_blank', rel: 'noopener noreferrer' };
const NO_SIZE = 'none';
const INK = '#0a0a0a';
/** A state list opens by itself when the lists hold this many resorts or fewer. */
const OPEN_ALL_MAX = 12;
const KM_PER_MILE = 1.609344;
/**
 * The facts every named park is asked for (the owner's list); the ones a park lacks are named as "Not yet verified".
 * Limits and insurance appear only when an operator or a source states them, so a park without them lacks nothing.
 */
const CORE = [['theme', 'theme'], ['difficulty', 'feature sizes'], ['size', 'size'], ['uphill', 'uphill method'], ['jump_shape', 'jump shape'],
  ['feature_style', 'feature style']];

// ── Transforms (pure; tests/map/browser_test.mjs parkChecks imports them) ──

/** The date line of an event: dates, "Runs ..." for a program, or what is known. Matches events.js whenText. */
export function whenText(e, season) {
  if (e.program) return e.usual_timing ? `Runs ${e.usual_timing.value}` : 'Runs all season';
  const ed = e.edition_2026_27;
  if (ed) return ed.end ? dateSpan(ed.start, ed.end) : `Starts ${dateSpan(ed.start)}`;
  const le = e.last_edition;
  const unpublished = `${season || 'This season'} date not yet published.`;
  if (le && le.start) return `Last held ${dateSpan(le.start, le.end)}. ${unpublished}`;
  if (le && le.season) return `Last held in the ${le.season} season. ${unpublished}`;
  return unpublished;
}

/** The cited block behind an event's date line. */
export function whenCite(e) {
  if (e.program) return e.usual_timing || e.season_long;
  return e.edition_2026_27 || e.last_edition || null;
}

/** Whole miles for a distance in km, at least 1: 9.0 km is 6, 0.4 km is 1. */
export const miles = (km) => Math.max(1, Math.round(km / KM_PER_MILE));

/** "Small, medium and large" from label words. */
export function listWords(labels) {
  return joinAnd(labels.map((l, i) => (i ? l.toLowerCase() : l)));
}

/**
 * What a resort's park records say together (its parks and its summary), for the mark and the filters:
 * { top (the largest size label id, or null), difficulties, styles, uphill (Sets of ids), halfpipe, night }.
 * rank: Map of size label id to its order, smallest first.
 */
export function resortTraits(r, rank) {
  const t = { top: null, difficulties: new Set(), styles: new Set(), uphill: new Set(), halfpipe: false, night: false };
  for (const p of [...r.parks, ...r.summary]) {
    for (const d of p.difficulty ? p.difficulty.value : []) if (rank.has(d)) t.difficulties.add(d);
    for (const s of p.feature_style ? p.feature_style.value : []) t.styles.add(s);
    if (p.uphill && p.uphill.method) t.uphill.add(p.uphill.method);
    if (p.halfpipe || (p.feature_style && p.feature_style.value.includes('halfpipe'))) t.halfpipe = true;
    if (p.night && p.night.value === true) t.night = true;
  }
  for (const d of t.difficulties) if (t.top == null || rank.get(d) > rank.get(t.top)) t.top = d;
  return t;
}

/**
 * Does the resort pass the filters? f: { difficulties, styles, uphill (Sets of chosen ids; empty: any), halfpipe,
 * night, events (true: only resorts that have one), query }. Each chosen group is met when some park of the resort
 * meets it. r.traits is resortTraits; state(code) gives the state name for the search.
 */
export function matchesResort(r, f, state = () => '') {
  const t = r.traits;
  const any = (chosen, have) => !chosen.size || [...chosen].some((x) => have.has(x));
  if (!any(f.difficulties, t.difficulties) || !any(f.styles, t.styles) || !any(f.uphill, t.uphill)) return false;
  if (f.halfpipe && !t.halfpipe) return false;
  if (f.night && !t.night) return false;
  if (f.events && !r.events.length) return false;
  const q = (f.query || '').trim().toLowerCase();
  if (q) {
    const hay = `${r.name} ${r.state} ${state(r.state)} ${r.parks.map((p) => p.name).join(' ')}`.toLowerCase();
    if (!q.split(/\s+/).every((w) => hay.includes(w))) return false;
  }
  return true;
}

/** Resorts grouped by state name (alphabetical), each group's resorts by name. */
export function groupByState(resorts, stateName) {
  const groups = new Map();
  for (const r of resorts) {
    if (!groups.has(r.state)) groups.set(r.state, { code: r.state, name: stateName(r.state), resorts: [] });
    groups.get(r.state).resorts.push(r);
  }
  const out = [...groups.values()].sort((a, b) => a.name.localeCompare(b.name));
  for (const g of out) g.resorts.sort((a, b) => a.name.localeCompare(b.name));
  return out;
}

/** "3 terrain parks", or "Terrain parks" for a resort whose sources describe its parks as a group. */
export const parkCountText = (r) => (r.park_count ? plural(r.park_count, 'terrain park', 'terrain parks') : 'Terrain parks, count unknown');

/** GeoJSON Points of the resorts with parks. labels.size(id) gives the size label; rank the order of sizes. */
export function resortFeatures(resorts, labels, rank) {
  return {
    type: 'FeatureCollection',
    features: resorts.map((r) => {
      const top = r.traits.top;
      return {
        type: 'Feature', geometry: { type: 'Point', coordinates: [r.lon, r.lat] },
        properties: {
          id: r.id, name: r.name, size: top || NO_SIZE, count: r.park_count || 0,
          scale: top ? 0.92 + 0.05 * rank.get(top) : 0.88,
          tip: `${r.name}: ${parkCountText(r).toLowerCase()}${top ? `, features up to ${labels.size(top).toLowerCase()}` : ''}. Park report.`,
        },
      };
    }),
  };
}

/** GeoJSON Points of the off snow venues. */
export function venueFeatures(venues, labels) {
  return {
    type: 'FeatureCollection',
    features: venues.map((v) => ({
      type: 'Feature', geometry: { type: 'Point', coordinates: [v.point.lon, v.point.lat] },
      properties: { id: v.id, name: v.name, tip: `${v.name}: off snow venue (${listWords(v.kind.map(labels.venueKind)).toLowerCase()})` },
    })),
  };
}

/** Clubs that have a point, grouped by place: one mark per point. The group's id is its first club's id. */
export function clubGroups(clubs) {
  const groups = new Map();
  for (const k of clubs) {
    if (!k.point) continue;
    const key = `${k.point.lat.toFixed(4)}_${k.point.lon.toFixed(4)}`;
    if (!groups.has(key)) groups.set(key, { id: k.id, lat: k.point.lat, lon: k.point.lon, precision: k.point.precision, clubs: [] });
    groups.get(key).clubs.push(k);
  }
  return [...groups.values()];
}

/** GeoJSON Points of the club marks. */
export function clubFeatures(groups) {
  return {
    type: 'FeatureCollection',
    features: groups.map((g) => ({
      type: 'Feature', geometry: { type: 'Point', coordinates: [g.lon, g.lat] },
      properties: { id: g.id, name: g.clubs[0].name, count: g.clubs.length,
        tip: g.clubs.length === 1 ? `${g.clubs[0].name}: club or team` : `${g.clubs[0].name} and ${plural(g.clubs.length - 1, 'more club', 'more clubs')}` },
    })),
  };
}

/** "40 features, 6 jumps, 20 rails, 12.5 acres, 2,600 ft long", or null when the block holds a note only. */
export function sizeText(s) {
  const bits = [
    s.features != null ? plural(s.features, 'feature', 'features') : null,
    s.jumps != null ? plural(s.jumps, 'jump', 'jumps') : null,
    s.rails != null ? plural(s.rails, 'rail', 'rails') : null,
    s.acres != null ? `${fmt1(s.acres)} acres` : null,
    s.length_ft != null ? `${fmtInt(s.length_ft)} ft long` : null,
  ].filter(Boolean);
  return bits.length ? bits.join(', ') : null;
}

// ── Data ──

async function loadModel() {
  let res;
  try { res = await fetch(`${config.dataBase}freestyle.json`, { credentials: 'same-origin' }); } catch { return { error: 'failed' }; }
  if (res.status === 404) return { error: 'missing' };
  if (!res.ok) return { error: 'failed' };
  let raw;
  try { raw = await res.json(); } catch { return { error: 'failed' }; }
  const sch = await schemas();
  const parsed = sch.FreestyleFile.safeParse(raw);
  if (!parsed.success) { console.warn('[map] freestyle.json failed validation', parsed.error.issues.slice(0, 5)); return { error: 'failed' }; }
  const file = parsed.data;
  const uniq = (list) => { const seen = new Set(); return list.filter((x) => !seen.has(x.id) && seen.add(x.id)); };
  const rank = new Map(file.difficulties.map((d, i) => [d.id, i]));
  const resorts = uniq(file.resorts).map((r) => ({ ...r, traits: resortTraits(r, rank) }));
  const given = Array.isArray(raw.resorts) ? raw.resorts.length : 0;
  if (resorts.length < given) console.warn(`[map] freestyle.json: ${given - resorts.length} of ${given} resorts skipped`);
  const venues = uniq(file.venues);
  const clubs = uniq(file.clubs);
  const events = uniq(file.events);
  const groups = clubGroups(clubs);
  const groupOfClub = new Map();
  for (const g of groups) for (const k of g.clubs) groupOfClub.set(k.id, g);
  const label = (list) => { const m = new Map(list.map((x) => [x.id, x.label])); return (id) => m.get(id) || String(id).replace(/_/g, ' '); };
  return {
    file, rank, resorts, venues, clubs, events, groups, groupOfClub,
    resortById: new Map(resorts.map((r) => [r.id, r])),
    venueById: new Map(venues.map((v) => [v.id, v])),
    clubById: new Map(clubs.map((k) => [k.id, k])),
    eventById: new Map(events.map((e) => [e.id, e])),
    short: new Map(file.difficulties.map((d) => [d.id, d.short])),
    labels: { size: label(file.difficulties), uphill: label(file.uphill_methods), style: label(file.feature_styles),
      venueKind: label(file.venue_kinds), clubKind: label(file.club_kinds), discipline: label([...file.club_disciplines, ...file.event_disciplines]) },
    colors: file.colors, season: file.season,
  };
}

// ── Canvas drawn marks (the style has no glyph or sprite server) ──

const FONT = "Inter, system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif";
function canvas(w, hgt, ratio = 2) {
  const c = document.createElement('canvas');
  c.width = Math.ceil(w * ratio); c.height = Math.ceil(hgt * ratio);
  const ctx = c.getContext('2d', { willReadFrequently: true });
  ctx.scale(ratio, ratio);
  ctx.lineJoin = 'round'; ctx.lineCap = 'round';
  return { c, ctx };
}
const imageOf = ({ c, ctx }) => { const d = ctx.getImageData(0, 0, c.width, c.height); return { width: c.width, height: c.height, data: new Uint8Array(d.data.buffer) }; };
function pill(ctx, x, y, w, hgt) {
  const r = hgt / 2;
  ctx.beginPath(); ctx.moveTo(x + r, y); ctx.lineTo(x + w - r, y); ctx.arc(x + w - r, y + r, r, -Math.PI / 2, Math.PI / 2);
  ctx.lineTo(x + r, y + hgt); ctx.arc(x + r, y + r, r, Math.PI / 2, -Math.PI / 2); ctx.closePath();
}
/** Width in px of the park sign for its letters: none 15, "S" 17, "XL" 22, "PRO" 28. */
export const signWidth = (text) => (text ? 11 + 5.6 * text.length : 15);

/** The park sign: an orange oval like the signs at a park entrance, with the largest size label in dark letters. */
function signImage(color, text) {
  const w = signWidth(text) + 2; const hgt = 14;
  const k = canvas(w, hgt);
  pill(k.ctx, 1, 1, w - 2, hgt - 2);
  k.ctx.fillStyle = color; k.ctx.fill(); k.ctx.strokeStyle = INK; k.ctx.lineWidth = 1.5; k.ctx.stroke();
  if (text) {
    k.ctx.font = `800 8.5px ${FONT}`; k.ctx.fillStyle = INK; k.ctx.textAlign = 'center'; k.ctx.textBaseline = 'middle';
    k.ctx.fillText(text, w / 2, hgt / 2 + 0.6);
  } else {
    k.ctx.beginPath(); k.ctx.arc(w / 2, hgt / 2, 1.7, 0, Math.PI * 2); k.ctx.fillStyle = INK; k.ctx.fill();
  }
  return imageOf(k);
}
/** An off snow venue: a square with an upward arc, the path of a jump onto a bag. */
function venueImage(color) {
  const k = canvas(14, 14);
  const { ctx } = k;
  ctx.beginPath(); ctx.roundRect(1, 1, 12, 12, 2.5); ctx.fillStyle = color; ctx.fill(); ctx.strokeStyle = INK; ctx.lineWidth = 1.5; ctx.stroke();
  ctx.beginPath(); ctx.moveTo(3.6, 9.6); ctx.quadraticCurveTo(7, 0.8, 10.4, 9.6); ctx.strokeStyle = INK; ctx.lineWidth = 1.5; ctx.stroke();
  return imageOf(k);
}
/** A club or team: a shield. */
function clubImage(color) {
  const k = canvas(14, 15);
  const { ctx } = k;
  ctx.beginPath(); ctx.moveTo(1.5, 1.5); ctx.lineTo(12.5, 1.5); ctx.lineTo(12.5, 7.4); ctx.quadraticCurveTo(12.5, 11.4, 7, 13.8);
  ctx.quadraticCurveTo(1.5, 11.4, 1.5, 7.4); ctx.closePath();
  ctx.fillStyle = color; ctx.fill(); ctx.strokeStyle = INK; ctx.lineWidth = 1.5; ctx.stroke();
  ctx.beginPath(); ctx.moveTo(4.3, 5.2); ctx.lineTo(9.7, 5.2); ctx.strokeStyle = INK; ctx.lineWidth = 1.4; ctx.stroke();
  return imageOf(k);
}
/** A count tag: white digits on a near black tag with a thin border in the mark's color. */
function countImage(n, color) {
  const ratio = 2;
  const text = String(n);
  const c = document.createElement('canvas');
  const ctx = c.getContext('2d', { willReadFrequently: true });
  const font = `700 ${10 * ratio}px ${FONT}`;
  ctx.font = font;
  c.width = Math.max(Math.ceil(ctx.measureText(text).width + 8 * ratio), 15 * ratio);
  c.height = 14 * ratio;
  ctx.font = font;
  ctx.fillStyle = 'rgba(10,10,10,0.94)'; ctx.strokeStyle = color; ctx.lineWidth = ratio;
  ctx.beginPath(); ctx.rect(ratio / 2, ratio / 2, c.width - ratio, c.height - ratio); ctx.fill(); ctx.stroke();
  ctx.fillStyle = '#ffffff'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.fillText(text, c.width / 2, c.height / 2 + ratio / 2);
  const d = ctx.getImageData(0, 0, c.width, c.height);
  return { width: c.width, height: c.height, data: new Uint8Array(d.data.buffer) };
}

const ZOOM_SIZE = ['interpolate', ['linear'], ['zoom'], 3, 0.9, 7, 1.1, 11, 1.35];

/**
 * The Freestyle layer. opts: { index, box (the Freestyle details), legend, announce(text), setOn(bool) (the address
 * bar state), onChange() (the address bar and the 2D picture follow), initialOn, current() (the view) }.
 */
export function createFreestyle(opts) {
  const { index, box } = opts;
  const body = box.querySelector('.park-body');
  const toggle = box.querySelector('input[data-park-toggle]');
  const summaryEl = box.querySelector('summary');
  let model = null;
  let loading = null;
  let on = false;
  let mapCtl = null;
  let mapUp = false;
  let mapReady = false;
  let drawn = { resorts: [], venues: [], clubs: [] };   // the ids on the map (tests read them)
  const filters = { difficulties: new Set(), styles: new Set(), uphill: new Set(), halfpipe: false, night: false, events: false, query: '' };
  let venuesOn = true;
  let clubsOn = true;
  const onBadge = h('span', { class: 'park-on', hidden: true }, 'ON');
  if (summaryEl) summaryEl.append(onBadge);
  const stateName = (code) => (model && model.file.states[code]) || (index.states.get(code) || {}).name || code;
  const reportHref = (r) => hrefFor({ level: 'park', parkResortId: r.id });
  const venueHref = (v) => hrefFor({ level: 'park', offsnowId: v.id });
  const clubHref = (k) => hrefFor({ level: 'park', clubId: k.id });
  const layerHref = () => hrefFor({ level: 'national' });
  /** The resort page of a resort the map knows, or null. */
  function resortPageHref(id) {
    const r = index.resorts.get(id);
    const c = r && index.clusters.get(r.cluster_id);
    if (!c) return null;
    return hrefFor({ level: 'resort', stateCode: c.states.includes(r.state) ? r.state : c.states[0], clusterId: c.id, resortId: r.id });
  }
  const resortName = (id) => (model.resortById.get(id) || index.resorts.get(id) || { name: id }).name;

  const visibleResorts = () => (model && model.resorts ? model.resorts.filter((r) => matchesResort(r, filters, stateName)) : []);
  const filtered = () => Boolean(filters.difficulties.size || filters.styles.size || filters.uphill.size || filters.halfpipe
    || filters.night || filters.events || filters.query.trim());

  // ── The box body ──
  const status = h('p', { class: 'park-status', role: 'status' });
  const layerSlot = h('div', { class: 'park-layers' });
  const filterSlot = h('div', { class: 'park-filters' });
  const listSlot = h('div', { class: 'park-list' });
  const venueSlot = h('div', { class: 'park-venues' });
  const clubSlot = h('div', { class: 'park-clubs' });
  const searchInput = h('input', { type: 'search', id: 'park-search', class: 'park-search', autocomplete: 'off', spellcheck: 'false', placeholder: 'Park, resort or state' });
  const searchBox = h('div', { class: 'park-search-box' },
    h('label', { for: 'park-search', class: 'lp-legend park-search-label' }, 'Find a park'), searchInput);
  const resetBtn = h('button', { type: 'button', class: 'park-reset', hidden: true }, 'Show every park');
  const controls = h('div', { class: 'park-controls', hidden: true }, layerSlot, searchBox, filterSlot, resetBtn, status, listSlot, venueSlot, clubSlot);
  body.append(controls);

  const swatch = (kind, extra = '') => h('span', { class: `park-swatch park-swatch-${kind} ${extra}`.trim(), style: `--c:${model.colors[kind]}`, 'aria-hidden': 'true' });
  const countWith = (test) => model.resorts.filter((r) => test(r.traits, r)).length;

  /** A filter chip: a toggle button with its count. data-group and data-id name what it switches. */
  function chip(group, id, text, n, label) {
    const b = h('button', { type: 'button', class: 'park-chip', 'aria-pressed': 'false', dataset: { group, id }, 'aria-label': `${label || text}, ${plural(n, 'resort', 'resorts')}`,
      disabled: n === 0, title: n === 0 ? 'No resort in this build lists it yet' : null },
    h('span', { class: 'park-chip-text' }, text), h('span', { class: 'park-chip-n', 'aria-hidden': 'true' }, String(n)));
    b.addEventListener('click', () => {
      if (group === 'only') filters[id] = !filters[id];
      else if (filters[group].has(id)) filters[group].delete(id); else filters[group].add(id);
      syncChips();
      refresh({ say: true });
    });
    return b;
  }
  /** Every chip shows the filter state; the Rope tow chip under Show only and under Uphill are one switch. */
  function syncChips() {
    for (const b of filterSlot.querySelectorAll('.park-chip')) {
      const { group, id } = b.dataset;
      b.setAttribute('aria-pressed', String(group === 'only' ? Boolean(filters[id]) : filters[group].has(id)));
    }
  }
  const group = (legend, cls, chips) => (chips.length ? h('fieldset', { class: `lp-group park-group ${cls}` }, h('legend', { class: 'lp-legend' }, legend), h('div', { class: 'park-chips' }, chips)) : null);

  function buildControls() {
    const f = model.file;
    const quick = f.uphill_methods.find((m) => m.id === f.quick_uphill);
    const only = [
      quick ? chip('uphill', quick.id, quick.label, countWith((t) => t.uphill.has(quick.id)), `${quick.label} laps`) : null,
      chip('only', 'halfpipe', 'Halfpipe', countWith((t) => t.halfpipe)),
      chip('only', 'night', 'Night park', countWith((t) => t.night)),
      chip('only', 'events', 'Has events', countWith((t, r) => r.events.length > 0), 'Has rail jams or comps'),
    ].filter(Boolean);
    const sizes = f.difficulties.filter((d) => countWith((t) => t.difficulties.has(d.id)))
      .map((d) => chip('difficulties', d.id, d.short, countWith((t) => t.difficulties.has(d.id)), `${d.label} features`));
    const styles = f.feature_styles.filter((s) => countWith((t) => t.styles.has(s.id)))
      .map((s) => chip('styles', s.id, s.label, countWith((t) => t.styles.has(s.id))));
    const lifts = f.uphill_methods.filter((m) => countWith((t) => t.uphill.has(m.id)))
      .map((m) => chip('uphill', m.id, m.label, countWith((t) => t.uphill.has(m.id))));
    filterSlot.replaceChildren(...[group('Show only', 'park-only', only), group('Feature size', 'park-sizes', sizes),
      group('Feature style', 'park-styles', styles), group('Uphill', 'park-uphill', lifts)].filter(Boolean));
    searchInput.addEventListener('input', () => { filters.query = searchInput.value; refresh({ say: true }); });
    searchInput.addEventListener('keydown', (e) => { if (e.key === 'Escape' && searchInput.value) { searchInput.value = ''; filters.query = ''; refresh({ say: true }); } });
    resetBtn.addEventListener('click', () => {
      filters.difficulties.clear(); filters.styles.clear(); filters.uphill.clear();
      filters.halfpipe = false; filters.night = false; filters.events = false; filters.query = ''; searchInput.value = '';
      syncChips();
      refresh({ say: true });
    });
    // The venue and club marks each have their own checkbox.
    const layerBox = (id, kind, text, n, get, set, word) => {
      const input = h('input', { type: 'checkbox', id, checked: get() });
      input.addEventListener('change', () => {
        set(input.checked);
        renderLegend();
        refreshMap();
        opts.onChange();
        opts.announce(input.checked ? `${word} on. ${plural(n, 'mark', 'marks')}.` : `${word} off.`);
      });
      return h('label', { class: 'lp-opt lp-checkbox park-opt', for: id }, input, swatch(kind), h('span', { class: 'lp-text' }, text), h('span', { class: 'park-n' }, String(n)));
    };
    layerSlot.replaceChildren(...[
      model.venues.length ? layerBox('park-venues-toggle', 'offsnow', 'Off snow venues', model.venues.length, () => venuesOn, (v) => { venuesOn = v; }, 'Off snow venues') : null,
      model.groups.length ? layerBox('park-clubs-toggle', 'club', 'Clubs and teams', model.clubs.length, () => clubsOn, (v) => { clubsOn = v; }, 'Clubs and teams') : null,
    ].filter(Boolean));
  }

  /** "3 parks, up to large", "Park count unknown". */
  function resortMeta(r) {
    const bits = [r.park_count ? plural(r.park_count, 'park', 'parks') : 'Park count unknown'];
    if (r.traits.top) bits.push(`up to ${model.labels.size(r.traits.top).toLowerCase()}`);
    if (r.events.length) bits.push(plural(r.events.length, 'event', 'events'));
    return bits.join(', ');
  }
  const stateBox = (title, count, rows, cls, open) => h('details', { class: `park-state-box ${cls}`, open },
    h('summary', { class: 'park-state-name' }, h('span', null, title), h('span', { class: 'park-n' }, count)), h('ul', { class: 'park-rows' }, rows));
  function renderList() {
    const rs = visibleResorts();
    const groups = groupByState(rs, stateName);
    const open = rs.length <= OPEN_ALL_MAX || Boolean(filters.query.trim());
    const cur = opts.current ? opts.current() : null;
    const curId = cur && cur.level === 'park' ? cur.parkResortId : null;
    if (!groups.length) { listSlot.replaceChildren(h('p', { class: 'park-none' }, 'No resort matches these filters.')); return; }
    listSlot.replaceChildren(h('ol', { class: 'park-states' }, groups.map((g) => h('li', { class: 'park-state' },
      stateBox(g.name, plural(g.resorts.length, 'resort', 'resorts'), g.resorts.map((r) => h('li', { class: 'park-row', dataset: { park: r.id } },
        swatch('park'), h('a', { href: reportHref(r), 'data-nav': '', class: 'park-link' }, r.name), h('span', { class: 'park-meta' }, resortMeta(r)))),
      '', open || g.resorts.some((r) => r.id === curId))))));
    highlight(cur);
  }
  const place = (x) => [x.town, x.state ? stateName(x.state) : null].filter(Boolean).join(', ');
  function renderPlaces() {
    venueSlot.replaceChildren(model.venues.length ? stateBox('Off snow venues', plural(model.venues.length, 'venue', 'venues'),
      model.venues.map((v) => h('li', { class: 'park-row', dataset: { offsnow: v.id } }, swatch('offsnow'),
        h('a', { href: venueHref(v), 'data-nav': '', class: 'park-link' }, v.name), h('span', { class: 'park-meta' }, place(v)))), 'park-extra-box', false) : '');
    clubSlot.replaceChildren(model.clubs.length ? stateBox('Clubs and teams', plural(model.clubs.length, 'club', 'clubs'),
      model.clubs.map((k) => h('li', { class: 'park-row', dataset: { club: k.id } }, swatch('club'),
        h('a', { href: clubHref(k), 'data-nav': '', class: 'park-link' }, k.name),
        h('span', { class: 'park-meta' }, [model.labels.clubKind(k.kind), place(k)].filter(Boolean).join(', ') + (k.point ? '' : '. Listed only.')))), 'park-extra-box', false) : '');
  }
  function highlight(view) {
    for (const a of body.querySelectorAll('[aria-current]')) a.removeAttribute('aria-current');
    if (!view || view.level !== 'park') return;
    const sel = view.parkResortId ? `li[data-park="${CSS.escape(view.parkResortId)}"] a` : view.offsnowId ? `li[data-offsnow="${CSS.escape(view.offsnowId)}"] a`
      : view.clubId ? `li[data-club="${CSS.escape(view.clubId)}"] a` : null;
    const a = sel ? body.querySelector(sel) : null;
    if (a) a.setAttribute('aria-current', 'page');
  }
  function summaryLine() {
    const all = model.resorts.length;
    if (filtered()) return `Showing ${fmtInt(visibleResorts().length)} of ${plural(all, 'resort', 'resorts')} with parks.`;
    const parks = model.resorts.reduce((n, r) => n + (r.park_count || 0), 0);
    const extra = [model.venues.length ? plural(model.venues.length, 'off snow venue', 'off snow venues') : null,
      model.clubs.length ? plural(model.clubs.length, 'club', 'clubs') : null].filter(Boolean);
    return `${plural(all, 'resort', 'resorts')} with ${plural(parks, 'named terrain park', 'named terrain parks')} in ${plural(new Set(model.resorts.map((r) => r.state)).size, 'state', 'states')}.${extra.length ? ` ${joinAnd(extra)}.` : ''}`;
  }
  function refresh({ say = false } = {}) {
    if (!model || model.error) return;
    status.textContent = summaryLine();
    resetBtn.hidden = !filtered();
    renderList();
    refreshMap();
    opts.onChange();
    if (say) opts.announce(summaryLine());
  }

  function build() {
    box.removeAttribute('aria-busy');
    body.querySelector('.park-note')?.remove();
    if (model.error) {
      controls.hidden = true;
      if (model.error === 'missing') body.append(h('p', { class: 'park-note' }, 'The terrain parks arrive with the next data build.'));
      else {
        const again = h('button', { type: 'button', class: 'park-reset park-retry' }, 'Try again');
        again.addEventListener('click', () => api.retry());
        body.append(h('div', { class: 'park-note' }, h('p', { role: 'status' }, 'The terrain parks could not load. Try again.'), again));
      }
      return;
    }
    buildControls();
    renderPlaces();
    status.textContent = summaryLine();
    renderList();
    controls.hidden = !on;
  }

  // ── The side panel: park report, off snow venue, club ──
  const crumbs = (items) => h('nav', { class: 'crumbs', 'aria-label': 'Breadcrumb' }, h('ol', null, items.map((it, i) => h('li', null,
    i === items.length - 1 ? h('span', { 'aria-current': 'page' }, it.label) : h('a', { href: it.href, 'data-nav': '' }, it.label)))));
  const baseCrumbs = () => [{ label: 'United States', href: hrefFor({ level: 'national' }) }, { label: 'Freestyle', href: layerHref() }];
  const facts = (...rows) => h('dl', { class: 'facts park-facts' }, rows.flat().filter(Boolean));
  const link = (url) => { const u = safeUrl(url); return u ? h('a', { href: u, ...NEW_TAB }, url.replace(/^https?:\/\/(www\.)?/, '').replace(/\/$/, '')) : url; };
  const back = () => h('p', { class: 'park-back' }, h('a', { href: layerHref(), 'data-nav': '' }, 'Back to the freestyle layer'));
  const text = (v) => v;

  /** One park (or the resort's park summary) as fact rows: every value with its badge, date and source. */
  function parkFacts(p, kit, { summary = false } = {}) {
    const L = model.labels;
    const u = p.uphill;
    const rows = [
      p.theme ? kit.fact('Theme', p.theme, text) : null,
      p.difficulty ? kit.fact('Feature sizes', p.difficulty, (v) => listWords(v.map(L.size))) : null,
      p.size ? kit.fact('Size', { ...p.size, value: sizeText(p.size) || 'Described in words' }, text) : null,
      p.halfpipe ? kit.fact('Halfpipe', p.halfpipe, text) : null,
      u ? kit.fact('Uphill', { ...u, value: [u.method ? L.uphill(u.method) : null, u.name].filter(Boolean).join(': ') || 'Lift laps',
        note: [u.lap_note, u.note].filter(Boolean).join(' ') || null }, text) : null,
      p.jump_shape ? kit.fact('Jump shape', p.jump_shape, text) : null,
      p.feature_style ? kit.fact('Feature style', p.feature_style, (v) => listWords(v.map(L.style))) : null,
      p.limits ? kit.fact('Limits', p.limits, text) : null,
      p.insurance ? kit.fact('Insurance', p.insurance, text) : null,
      p.park_pass ? kit.fact('Park pass', p.park_pass, text) : null,
      p.builder ? kit.fact('Builder', { ...p.builder, value: p.builder.name }, () => (p.builder.url && safeUrl(p.builder.url)
        ? h('a', { href: safeUrl(p.builder.url), ...NEW_TAB }, p.builder.name) : p.builder.name)) : null,
      p.night ? kit.fact('Night riding', p.night, (v) => (v ? 'Open at night' : 'Daytime only')) : null,
      p.website ? kit.fact('Website', p.website, link) : null,
    ];
    const missing = summary ? [] : CORE.filter(([key]) => !p[key]).map(([, word]) => word);
    if (missing.length) {
      rows.push(h('div', { class: 'fact park-missing' }, h('dt', null, 'Not yet verified'),
        h('dd', null, h('span', { class: 'not-verified' }, listWords(missing.map((w) => w.charAt(0).toUpperCase() + w.slice(1)))))));
    }
    return facts(rows);
  }
  function overview(p, kit) {
    if (!p.overview) return null;
    return h('div', { class: 'park-overview' }, h('h4', { class: 'sub' }, 'Overview'), h('p', { class: 'park-summary' }, p.overview.summary),
      h('p', { class: 'fact-meta' }, 'Written from: ', p.overview.source_ids.flatMap((id, i) => [i ? ', ' : '', kit.sourceLink(id)]), '.'));
  }

  function eventCard(e, kit) {
    const cite = whenCite(e);
    const when = whenText(e, model.season);
    const su = e.signup && e.signup.url;
    const kinds = [e.discipline, ...e.disciplines_also].map(model.labels.discipline);
    return h('article', { class: 'event-card park-event', 'aria-labelledby': `pev-${e.id}` },
      h('h4', { id: `pev-${e.id}`, class: 'park-card-title' }, e.name),
      h('p', { class: 'park-card-kind' }, listWords(kinds)),
      facts(
        h('div', { class: 'fact' }, h('dt', null, 'Dates'), h('dd', null, cite ? kit.sourcedValue({ ...cite, value: when, note: null }, text) : h('span', { class: 'fact-value' }, when))),
        e.format ? kit.fact('Format', e.format, text) : null,
        e.organizer ? kit.fact('Organizer', { ...e.organizer, value: e.organizer.name }, () => (e.organizer.url && safeUrl(e.organizer.url)
          ? h('a', { href: safeUrl(e.organizer.url), ...NEW_TAB }, e.organizer.name) : e.organizer.name)) : null,
        e.website ? kit.fact('Website', e.website, link) : null),
      su ? h('p', { class: 'park-signup' }, h('a', { class: 'btn btn-sm', href: safeUrl(su.value) || '#', ...NEW_TAB, 'aria-label': `Sign up for ${e.name} (opens in a new tab)` }, 'Sign up'),
        ' ', kit.badge(su.confidence), h('span', { class: 'fact-meta' }, ' ', kit.sourceLink(su.source_id))) : h('p', { class: 'fact-meta' }, 'Sign up details are not published yet.'),
      h('p', { class: 'park-more' }, h('a', { href: hrefFor({ level: 'events', venueId: e.resort_id, eventId: e.id }), 'data-nav': '' }, 'See it on the events map')));
  }

  const noteFacts = (x, kit) => x.notes.map((n) => kit.fact('Note', n, text));
  function clubCard(k, kit, { title = true } = {}) {
    const bits = [model.labels.clubKind(k.kind), k.disciplines.length ? listWords(k.disciplines.map(model.labels.discipline)) : null].filter(Boolean);
    return h('article', { class: 'event-card park-club', 'aria-labelledby': title ? `pclub-${k.id}` : null },
      title ? h('h4', { id: `pclub-${k.id}`, class: 'park-card-title' }, swatch('club'), h('a', { href: clubHref(k), 'data-nav': '' }, k.name)) : null,
      h('p', { class: 'park-card-kind' }, bits.join(': ')),
      facts(k.ages ? kit.fact('Ages', k.ages, text) : null, k.sanctioning ? kit.fact('Sanctioning', k.sanctioning, text) : null,
        noteFacts(k, kit), k.website ? kit.fact('Website', k.website, link) : null));
  }
  /** "About 6 miles from the base area in a straight line." and what ties the venue to the resort. */
  function distanceLine(item, v, r) {
    const here = v.resort_id === r.id;
    const bits = [];
    if (here) bits.push('At this resort.');
    else if (item.km != null) bits.push(`About ${plural(miles(item.km), 'mile', 'miles')} from the base area in a straight line.`);
    if (item.tied && !here) bits.push('A source ties it to this resort.');
    return bits.join(' ');
  }
  function venueCard(v, kit, { item = null, resort = null } = {}) {
    return h('article', { class: 'event-card park-venue', 'aria-labelledby': `pven-${v.id}` },
      h('h4', { id: `pven-${v.id}`, class: 'park-card-title' }, swatch('offsnow'), h('a', { href: venueHref(v), 'data-nav': '' }, v.name)),
      h('p', { class: 'park-card-kind' }, [listWords(v.kind.map(model.labels.venueKind)), place(v)].filter(Boolean).join(' · ')),
      item && resort ? h('p', { class: 'park-distance' }, distanceLine(item, v, resort)) : null,
      facts(v.programs ? kit.fact('Programs', v.programs, text) : null, v.website ? kit.fact('Website', v.website, link) : null));
  }

  function parkReport(r, kit) {
    const page = resortPageHref(r.id);
    const top = r.traits.top;
    const out = [
      crumbs([...baseCrumbs(), { label: r.name, href: reportHref(r) }]),
      h('span', { class: 'eyebrow' }, 'Park report'),
      h('h2', { id: 'panel-heading', tabindex: '-1' }, `Terrain parks at ${r.name}`),
      h('p', { class: 'park-tags' },
        h('span', { class: 'tier park-tag', style: `--c:${model.colors.park}` }, r.park_count ? plural(r.park_count, 'park', 'parks') : 'Park count unknown'),
        top ? h('span', { class: 'tier tier-facility' }, `Up to ${model.labels.size(top).toLowerCase()} features`) : null,
        h('span', { class: 'tier tier-b' }, stateName(r.state))),
      h('p', { class: 'park-resort' }, 'Resort page: ', page ? h('a', { href: page, 'data-nav': '' }, r.name) : r.name),
    ];
    if (!r.park_count) {
      out.push(h('p', { class: 'notice park-group-note', role: 'note' }, 'The parks here are unnamed in the sources, so the count is unknown. The facts below cover all the parks together.'));
    }
    for (const s of r.summary) {
      out.push(h('section', { class: 'panel-section park-section park-summary-section', dataset: { park: s.id } },
        h('h3', null, r.park_count ? 'All parks together' : 'The parks together'), parkFacts(s, kit, { summary: true }), overview(s, kit)));
    }
    for (const p of r.parks) {
      out.push(h('section', { class: 'panel-section park-section', dataset: { park: p.id } }, h('h3', null, p.name), parkFacts(p, kit), overview(p, kit)));
    }
    const evs = r.events.map((id) => model.eventById.get(id)).filter(Boolean);
    out.push(h('section', { class: 'panel-section park-section park-events-section' }, h('h3', null, 'Rail jams and comps'),
      evs.length ? evs.map((e) => eventCard(e, kit)) : h('p', { class: 'park-none' }, 'No rail jam or comp is listed for this resort yet.')));
    const clubs = r.clubs.map((id) => model.clubById.get(id)).filter(Boolean);
    out.push(h('section', { class: 'panel-section park-section park-clubs-section' }, h('h3', null, 'Clubs and teams'),
      clubs.length ? clubs.map((k) => clubCard(k, kit)) : h('p', { class: 'park-none' }, 'No club or team is listed for this resort yet.')));
    const near = r.offsnow.map((item) => ({ item, v: model.venueById.get(item.id) })).filter((x) => x.v);
    const reach = model.file.offsnow_km ? `${fmtInt(miles(model.file.offsnow_km))} miles` : 'reach';
    out.push(h('section', { class: 'panel-section park-section park-offsnow-section' }, h('h3', null, 'Off snow progression nearby'),
      near.length ? near.map(({ item, v }) => venueCard(v, kit, { item, resort: r }))
        : h('p', { class: 'park-none' }, `No off snow venue is listed within ${reach} yet.`)));
    out.push(back());
    return out;
  }

  /** A map point row: a venue's or club's own sourced point, or the resort it sits at. */
  function pointFact(x, kit) {
    if (x.location) {
      const note = x.location.precision === 'town' ? 'The center of the town' : 'The venue itself';
      return kit.fact('Map point', { ...x.location, value: `${x.location.lat.toFixed(3)}, ${x.location.lon.toFixed(3)}`, note: [note, x.location.note].filter(Boolean).join('. ') }, text);
    }
    return null;
  }
  const resortLinks = (ids) => ids.flatMap((id, i) => {
    const r = model.resortById.get(id);
    const href = r ? reportHref(r) : resortPageHref(id);
    return [i ? ', ' : '', href ? h('a', { href, 'data-nav': '' }, resortName(id)) : resortName(id)];
  });
  function venueView(v, kit) {
    const near = model.resorts.map((r) => ({ r, item: r.offsnow.find((o) => o.id === v.id) })).filter((x) => x.item)
      .sort((a, b) => (a.item.km ?? 1e9) - (b.item.km ?? 1e9));
    return [
      crumbs([...baseCrumbs(), { label: v.name, href: venueHref(v) }]),
      h('span', { class: 'eyebrow' }, 'Off snow progression'),
      h('h2', { id: 'panel-heading', tabindex: '-1' }, v.name),
      h('p', { class: 'park-tags' }, ...v.kind.map((k) => h('span', { class: 'tier park-tag', style: `--c:${model.colors.offsnow}` }, model.labels.venueKind(k))),
        h('span', { class: 'tier tier-b' }, place(v))),
      v.resort_id ? h('p', { class: 'park-resort' }, 'At ', resortLinks([v.resort_id]), '.') : null,
      h('section', { class: 'panel-section park-section' }, h('h3', null, 'Venue facts'),
        facts(kit.fact('Programs', v.programs, text), noteFacts(v, kit), v.website ? kit.fact('Website', v.website, link) : null, pointFact(v, kit))),
      h('section', { class: 'panel-section park-section' }, h('h3', null, 'Resorts with parks nearby'),
        near.length ? h('ul', { class: 'park-near' }, near.map(({ r, item }) => h('li', null, h('a', { href: reportHref(r), 'data-nav': '' }, r.name), ' ',
          h('span', { class: 'fact-meta' }, distanceLine(item, v, r)))))
          : h('p', { class: 'park-none' }, 'No resort with a park record lies within reach yet.')),
      back(),
    ];
  }
  function clubView(k, kit) {
    const others = k.point ? model.groupOfClub.get(k.id).clubs.filter((x) => x.id !== k.id) : [];
    return [
      crumbs([...baseCrumbs(), { label: k.name, href: clubHref(k) }]),
      h('span', { class: 'eyebrow' }, model.labels.clubKind(k.kind)),
      h('h2', { id: 'panel-heading', tabindex: '-1' }, k.name),
      h('p', { class: 'park-tags' }, ...k.disciplines.map((d) => h('span', { class: 'tier park-tag', style: `--c:${model.colors.club}` }, model.labels.discipline(d))),
        place(k) ? h('span', { class: 'tier tier-b' }, place(k)) : null),
      k.resort_ids.length ? h('p', { class: 'park-resort' }, k.resort_ids.length === 1 ? 'Home hill: ' : 'Home hills: ', resortLinks(k.resort_ids), '.') : null,
      !k.point ? h('p', { class: 'notice', role: 'note' }, 'Listed only. This club has a place on the map once a source gives its home hill.') : null,
      h('section', { class: 'panel-section park-section' }, h('h3', null, 'Club facts'),
        facts(kit.fact('Ages', k.ages, text), kit.fact('Sanctioning', k.sanctioning, text), noteFacts(k, kit),
          k.website ? kit.fact('Website', k.website, link) : null, pointFact(k, kit))),
      others.length ? h('section', { class: 'panel-section park-section' }, h('h3', null, 'Also based here'),
        h('ul', { class: 'park-near' }, others.map((x) => h('li', null, h('a', { href: clubHref(x), 'data-nav': '' }, x.name), ' ',
          h('span', { class: 'fact-meta' }, model.labels.clubKind(x.kind)))))) : null,
      back(),
    ];
  }
  function missingView() {
    return [
      crumbs(baseCrumbs()),
      h('span', { class: 'eyebrow' }, 'Freestyle'),
      h('h2', { id: 'panel-heading', tabindex: '-1' }, 'Terrain parks, off snow venues and clubs'),
      h('p', { class: 'notice', role: 'note' }, 'That park report, venue or club is missing from this build. The layer is on, so every resort with a park record shows on the map.'),
      h('p', { class: 'intro' }, status.textContent || ''),
    ];
  }
  function renderPanel(view, kit) {
    if (!model || model.error) return null;
    if (view.parkResortId && model.resortById.has(view.parkResortId)) return parkReport(model.resortById.get(view.parkResortId), kit);
    if (view.offsnowId && model.venueById.has(view.offsnowId)) return venueView(model.venueById.get(view.offsnowId), kit);
    if (view.clubId && model.clubById.has(view.clubId)) return clubView(model.clubById.get(view.clubId), kit);
    return missingView();
  }
  /** What a park level view shows: { kind, name, item } or null. */
  function selected(view) {
    if (!view || view.level !== 'park' || !model || model.error) return null;
    const r = view.parkResortId && model.resortById.get(view.parkResortId);
    if (r) return { kind: 'park', name: `Terrain parks at ${r.name}`, item: r };
    const v = view.offsnowId && model.venueById.get(view.offsnowId);
    if (v) return { kind: 'offsnow', name: v.name, item: v };
    const k = view.clubId && model.clubById.get(view.clubId);
    return k ? { kind: 'club', name: k.name, item: k } : null;
  }
  function select(view) {
    highlight(view);
    const s = selected(view);
    if (mapReady) {
      const id = (kind) => (s && s.kind === kind ? (kind === 'club' ? (model.groupOfClub.get(s.item.id) || {}).id || '' : s.item.id) : '');
      mapCtl.map.setFilter('park-halo', ['==', ['get', 'id'], id('park')]);
      mapCtl.map.setFilter('park-offsnow-halo', ['==', ['get', 'id'], id('offsnow')]);
      mapCtl.map.setFilter('park-clubs-halo', ['==', ['get', 'id'], id('club')]);
    }
    if (s) document.title = `${s.name} • Freestyle • Instructor Grindset`;
  }

  // ── Legend strip ──
  const legendItems = opts.legend ? h('ul', { class: 'ml-items ml-park' }) : null;
  const legendRow = legendItems ? h('div', { class: 'ml-park-row', hidden: true }, legendItems) : null;
  if (legendRow) opts.legend.append(legendRow);
  function renderLegend() {
    if (!legendItems) return;
    legendRow.hidden = !on || !model || Boolean(model.error);
    opts.legend.classList.toggle('has-park', !legendRow.hidden);
    if (opts.legend.parentElement) opts.legend.parentElement.classList.toggle('park-legend', !legendRow.hidden);
    if (legendRow.hidden) { clear(legendItems); return; }
    legendItems.replaceChildren(h('li', { class: 'ml-park-title' }, 'Freestyle'),
      h('li', null, h('span', { class: 'park-swatch park-swatch-park park-swatch-sign', style: `--c:${model.colors.park}`, 'aria-hidden': 'true' }, 'L'), 'Terrain parks, largest feature size'),
      model.venues.length && venuesOn ? h('li', null, swatch('offsnow'), 'Off snow venue') : null,
      model.groups.length && clubsOn ? h('li', null, swatch('club'), 'Club or team') : null);
  }

  // ── WebGL map ──
  const sizeImage = (id) => `park-sign-${id}`;
  function addLayers() {
    const map = mapCtl.map;
    if (map.getSource(RESORTS)) return;
    const empty = { type: 'FeatureCollection', features: [] };
    for (const id of [RESORTS, VENUES, CLUBS]) map.addSource(id, { type: 'geojson', data: empty, promoteId: 'id' });
    const c = model.colors;
    for (const d of model.file.difficulties) if (!map.hasImage(sizeImage(d.id))) map.addImage(sizeImage(d.id), signImage(c.park, d.short), { pixelRatio: 2 });
    if (!map.hasImage(sizeImage(NO_SIZE))) map.addImage(sizeImage(NO_SIZE), signImage(c.park, ''), { pixelRatio: 2 });
    if (!map.hasImage('park-venue')) map.addImage('park-venue', venueImage(c.offsnow), { pixelRatio: 2 });
    if (!map.hasImage('park-club')) map.addImage('park-club', clubImage(c.club), { pixelRatio: 2 });
    const ring = (id, source, translate) => map.addLayer({ id, type: 'circle', source, filter: ['==', ['get', 'id'], ''],
      paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 3, 11, 11, 16], 'circle-color': 'rgba(0,0,0,0)', 'circle-stroke-color': config.basemap.colors.ring,
        'circle-stroke-width': 2, 'circle-translate': translate } });
    // Above the resort dots: the sign floats over its resort's dot, so the dot still opens the resort page. A club
    // sits to the left of its point and an off snow venue to the right, so marks at one resort stay apart.
    // The resort dot grows with zoom, so the sign, its ring and its count tag climb with it; the club and venue marks
    // step out to the sides the same way.
    const zoomed = (stops) => ['interpolate', ['linear'], ['zoom'], ...stops.flatMap(([z, v]) => [z, ['literal', v]])];
    ring('park-halo', RESORTS, zoomed([[3, [0, -12]], [7, [0, -22]], [11, [0, -34]]]));
    ring('park-offsnow-halo', VENUES, zoomed([[3, [13, 0]], [7, [21, 0]], [11, [33, 0]]]));
    ring('park-clubs-halo', CLUBS, zoomed([[3, [-13, 0]], [7, [-21, 0]], [11, [-33, 0]]]));
    const icon = { 'icon-allow-overlap': true, 'icon-ignore-placement': true };
    map.addLayer({ id: CLUBS, type: 'symbol', source: CLUBS, layout: { ...icon, 'icon-image': 'park-club', 'icon-size': ZOOM_SIZE, 'icon-anchor': 'right', 'icon-offset': zoomed([[3, [-6, 0]], [7, [-12, 0]], [11, [-17, 0]]]) } });
    map.addLayer({ id: VENUES, type: 'symbol', source: VENUES, layout: { ...icon, 'icon-image': 'park-venue', 'icon-size': ZOOM_SIZE, 'icon-anchor': 'left', 'icon-offset': zoomed([[3, [6, 0]], [7, [12, 0]], [11, [17, 0]]]) } });
    map.addLayer({ id: RESORTS, type: 'symbol', source: RESORTS,
      layout: { ...icon, 'icon-image': ['concat', 'park-sign-', ['get', 'size']], 'icon-anchor': 'bottom', 'icon-offset': zoomed([[3, [0, -6]], [7, [0, -13]], [11, [0, -18]]]),
        'icon-size': ['interpolate', ['linear'], ['zoom'], 3, ['*', 0.9, ['get', 'scale']], 7, ['*', 1.1, ['get', 'scale']], 11, ['*', 1.35, ['get', 'scale']]],
        'symbol-sort-key': ['get', 'scale'] } });
    map.addLayer({ id: 'park-count', type: 'symbol', source: RESORTS, minzoom: 4.5, filter: ['>=', ['get', 'count'], 2],
      layout: { ...icon, 'icon-image': ['concat', 'park-n-', ['to-string', ['get', 'count']]], 'icon-anchor': 'bottom-left', 'icon-offset': zoomed([[4.5, [9, -16]], [7, [10, -26]], [11, [13, -40]]]) } });
  }
  function refreshMap() {
    if (!mapReady) return;
    const map = mapCtl.map;
    const rs = visibleResorts();
    const show = on && !document.body.classList.contains('events-mode');
    for (const r of rs) {
      const n = r.park_count || 0;
      if (n >= 2 && !map.hasImage(`park-n-${n}`)) map.addImage(`park-n-${n}`, countImage(n, model.colors.park), { pixelRatio: 2 });
    }
    const vs = venuesOn ? model.venues : [];
    const gs = clubsOn ? model.groups : [];
    map.getSource(RESORTS).setData(resortFeatures(rs, model.labels, model.rank));
    map.getSource(VENUES).setData(venueFeatures(vs, model.labels));
    map.getSource(CLUBS).setData(clubFeatures(gs));
    for (const id of LAYERS) if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', show ? 'visible' : 'none');
    mapCtl.setExtraPick(show ? pick : null, 'park');
    drawn = { resorts: rs.map((r) => r.id).sort(), venues: vs.map((v) => v.id).sort(), clubs: gs.map((g) => g.id).sort() };
  }
  /** The mark under the pointer (map.js pick): a park sign first, then a venue, then a club. */
  function pick(point, boxPx) {
    const map = mapCtl.map;
    for (const [layer, kind] of [[RESORTS, 'park'], ['park-count', 'park'], [VENUES, 'offsnow'], [CLUBS, 'club']]) {
      const f = map.queryRenderedFeatures(boxPx, { layers: [layer] });
      if (f.length) return { kind, id: f[0].properties.id, name: f[0].properties.name, tip: f[0].properties.tip };
    }
    return null;
  }
  function setupMap() {
    if (mapReady || !mapUp || !model || model.error) return;
    try {
      addLayers();
      mapReady = true;
      refreshMap();
      select(opts.current ? opts.current() : null);
    } catch (err) { console.warn('[map] freestyle map', err.message); }
  }

  // ── 2D picture before the WebGL map starts ──
  function drawPreview(svg) {
    if (!on || !model || model.error || !svg) return;
    addPreviewOverlay(svg, (px, cam) => {
      const over = cam.el('g', { fill: 'none', 'stroke-linejoin': 'round' });
      const k = Math.min(1.25, 0.82 + (cam.zoom - 3) * 0.06);
      const inside = (x, y) => x > -14 && y > -14 && x < cam.w + 14 && y < cam.hgt + 14;
      const n1 = (v) => v.toFixed(1);
      const c = model.colors;
      const cur = selected(opts.current ? opts.current() : null);
      for (const g of clubsOn ? model.groups : []) {
        const [x0, y] = px(g.lon, g.lat);
        if (!inside(x0, y)) continue;
        const s = 6 * k; const x = x0 - 6 * k - s;
        over.append(cam.el('path', { d: `M${n1(x - s)} ${n1(y - s)}L${n1(x + s)} ${n1(y - s)}L${n1(x + s)} ${n1(y)}Q${n1(x + s)} ${n1(y + s * 0.8)} ${n1(x)} ${n1(y + s * 1.2)}Q${n1(x - s)} ${n1(y + s * 0.8)} ${n1(x - s)} ${n1(y)}Z`,
          fill: c.club, stroke: INK, 'stroke-width': 1.3, 'data-club': g.id }));
      }
      for (const v of venuesOn ? model.venues : []) {
        const [x0, y] = px(v.point.lon, v.point.lat);
        if (!inside(x0, y)) continue;
        const s = 5.5 * k; const x = x0 + 6 * k + s;
        over.append(cam.el('rect', { x: n1(x - s), y: n1(y - s), width: n1(s * 2), height: n1(s * 2), rx: 2, fill: c.offsnow, stroke: INK, 'stroke-width': 1.3, 'data-offsnow': v.id }));
      }
      for (const r of visibleResorts()) {
        const [x, y0] = px(r.lon, r.lat);
        if (!inside(x, y0)) continue;
        const letters = r.traits.top ? model.short.get(r.traits.top) : '';
        const w = signWidth(letters) * k; const hgt = 12 * k; const y = y0 - 5 * k - hgt;
        const sel = cur && cur.kind === 'park' && cur.item.id === r.id;
        over.append(cam.el('rect', { x: n1(x - w / 2), y: n1(y), width: n1(w), height: n1(hgt), rx: n1(hgt / 2), fill: c.park, stroke: sel ? '#ffffff' : INK, 'stroke-width': sel ? 2.2 : 1.3, 'data-park': r.id }));
        if (letters) {
          const t = cam.el('text', { x: n1(x), y: n1(y + hgt * 0.74), fill: INK, 'text-anchor': 'middle', 'font-size': n1(8.5 * k), 'font-weight': 800, 'font-family': 'system-ui, sans-serif' });
          t.textContent = letters;
          over.append(t);
        }
        if (r.park_count >= 2 && cam.zoom >= 4.5) {
          const t = cam.el('text', { x: n1(x + w / 2 + 2), y: n1(y + hgt * 0.5), fill: '#ffffff', stroke: INK, 'stroke-width': 2.6, 'paint-order': 'stroke', 'font-size': 10, 'font-weight': 700, 'font-family': 'system-ui, sans-serif' });
          t.textContent = String(r.park_count);
          over.append(t);
        }
      }
      return { over };
    }, 'park');
  }

  // ── State changes ──
  function setOn(next, { say = false } = {}) {
    if (next === on) return;
    on = next;
    if (toggle) toggle.checked = on;
    onBadge.hidden = !on;
    controls.hidden = !on || !model || Boolean(model.error);
    box.classList.toggle('is-on', on);
    renderLegend();
    refreshMap();
    opts.setOn(on);
    opts.onChange();
    if (say && model && !model.error) opts.announce(on ? `Freestyle layer on. ${summaryLine()}` : 'Freestyle layer off.');
  }

  function load() {
    if (loading) return loading;
    box.setAttribute('aria-busy', 'true');
    if (!model || model.error) { body.querySelector('.park-note')?.remove(); body.prepend(h('p', { class: 'park-note park-loading' }, 'Loading the terrain parks.')); }
    loading = loadModel().catch((err) => { console.warn('[map] freestyle', err.message); return { error: 'failed' }; }).then((m) => {
      model = m;
      loading = null;
      body.querySelector('.park-loading')?.remove();
      build();
      if (m.error) return api;
      index.park = api.indexHook;
      on = false;
      setOn(Boolean(opts.initialOn));
      setupMap();
      return api;
    });
    return loading;
  }

  const api = {
    ready: load(),
    get loaded() { return Boolean(model); },
    get failed() { return Boolean(model && model.error === 'failed'); },
    get model() { return model; },
    get on() { return on; },
    get drawn() { return drawn; },
    get filters() { return filters; },
    set: setOn,
    renderPanel,
    select,
    drawPreview,
    highlight,
    refresh,
    retry() { return load(); },
    /** The title of a park level view for the sub bar. */
    titleOf(view) { const s = selected(view); return s ? s.name : null; },
    summary(view) {
      const s = selected(view);
      if (!s) return 'Showing the freestyle layer.';
      return s.kind === 'park' ? `Showing the park report for ${s.item.name}.` : s.kind === 'offsnow' ? `Showing the off snow venue ${s.name}.` : `Showing ${s.name}.`;
    },
    indexHook: {
      /** For camera.js viewFrame: the point of a park report, venue or club view, or null. */
      pointOf(view) {
        const s = selected(view);
        if (!s) return null;
        if (s.kind === 'park') return { lat: s.item.lat, lon: s.item.lon, precision: 'venue' };
        return s.item.point ? { lat: s.item.point.lat, lon: s.item.point.lon, precision: s.item.point.precision } : null;
      },
    },
    /** Events mode hides the layer with the resorts; leaving it brings it back. */
    syncMode() { refreshMap(); renderLegend(); },
    attachMap(ctl) {
      if (mapCtl === ctl) return;
      mapCtl = ctl;
      ctl.whenReady(() => { mapUp = true; setupMap(); });
    },
  };
  return api;
}
