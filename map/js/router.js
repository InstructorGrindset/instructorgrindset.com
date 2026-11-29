// History API routing: /map/{state}/{cluster}/{resort}/ plus ?compare=a,b,c on a cluster, and EVENTS mode at
// /map/events/ with ?venue=<id>&event=<id> (the venue and the event the panel shows; checked once events.json loads).
// Overlay state that holds across views rides along in the address bar: ?jet=<layer>,<layer> (the jet stream paths
// on, the active one last; docs/map/JETSTREAM.md). Links in the page leave it out; the router adds it to every
// history entry, so the Link button and the address bar carry it. ?kite=1 turns the Snowkite layer on (docs/map/
// SNOWKITE.md); ?zone=<id> shows one zone's report, ?kevent=<id> one snowkite event and ?kpin=<lat>_<lon> the videos at one pin (level 'kite' at /map/), and
// both imply the layer. ?park=1 turns the Freestyle layer on (docs/map/FREESTYLE.md); ?parkat=<resort id> shows a
// resort's park report, ?offsnow=<id> an off snow venue and ?club=<id> a club or team (level 'park' at /map/), and
// each implies the layer.
import { config } from './config.js';

/** The first path segment of EVENTS mode (pipeline/routes.py EVENTS_PATH). */
export const EVENTS_SEGMENT = 'events';

const SLUG = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const PIN = /^-?\d{1,3}\.\d{4}_-?\d{1,3}\.\d{4}$/;

export function parsePath(pathname) {
  let p = pathname;
  if (p.startsWith(config.mapBase)) p = p.slice(config.mapBase.length);
  else if (p === config.mapBase.replace(/\/$/, '')) p = '';
  p = p.replace(/index\.html$/, '');
  return p.split('/').map((s) => {
    try { return decodeURIComponent(s).toLowerCase(); } catch { return ''; }
  }).filter(Boolean);
}

/**
 * Resolve URL segments to the nearest valid view.
 * Returns { level, stateCode, clusterId, resortId, compare, fellBack }.
 */
export function resolve(index, segments, search = '') {
  const [s, c, r] = segments;
  const view = { level: 'national', stateCode: null, clusterId: null, resortId: null, compare: [], venueId: null, eventId: null, zoneId: null, kiteEventId: null, pinId: null, parkResortId: null, offsnowId: null, clubId: null, fellBack: false };
  if (segments.length > 3) view.fellBack = true;
  if (!s) {
    // The Snowkite layer's zone report or event card: the national path with ?zone= or ?kevent=. The ids are shape
    // checked here; kite.js checks them against snowkite.json and falls back to the layer with a note.
    const q = new URLSearchParams(search);
    const slug = (k) => { const v = (q.get(k) || '').trim().toLowerCase(); return SLUG.test(v) ? v : null; };
    // A computed ideal zone (docs/map/SNOWKITE.md "Ideal zones"): ?izone=<id>, checked against snowkite_ideal.json by kiteideal.js.
    const idealId = slug('izone');
    if (idealId) { view.level = 'kite'; view.idealId = idealId; return view; }
    const zoneId = slug('zone');
    const kiteEventId = zoneId ? null : slug('kevent');
    // A video pin: ?kpin=<lat>_<lon>, the pin's point to 4 decimals (-93.6000_46.2000 style, lat first).
    const pin = (q.get('kpin') || '').trim();
    const pinId = zoneId || kiteEventId || !PIN.test(pin) ? null : pin;
    if (zoneId || kiteEventId || pinId) { view.level = 'kite'; view.zoneId = zoneId; view.kiteEventId = kiteEventId; view.pinId = pinId; return view; }
    // The Freestyle layer's park report, off snow venue or club: shape checked here, then checked against
    // freestyle.json by freestyle.js, which falls back to the layer with a note.
    const parkResortId = slug('parkat');
    const offsnowId = parkResortId ? null : slug('offsnow');
    const clubId = parkResortId || offsnowId ? null : slug('club');
    if (parkResortId || offsnowId || clubId) { view.level = 'park'; view.parkResortId = parkResortId; view.offsnowId = offsnowId; view.clubId = clubId; }
    return view;
  }
  if (s === EVENTS_SEGMENT) {
    // EVENTS mode. The ids are only shape checked here: events.json loads with the mode, then events.js checks them.
    view.level = 'events';
    if (segments.length > 1) view.fellBack = true;
    const q = new URLSearchParams(search);
    const slug = (k) => { const v = (q.get(k) || '').trim().toLowerCase(); return SLUG.test(v) ? v : null; };
    view.venueId = slug('venue');
    view.eventId = slug('event');
    return view;
  }

  const code = SLUG.test(s) ? s.toUpperCase() : null;
  if (!code || !index.states.has(code)) { view.fellBack = true; return view; }
  view.level = 'state';
  view.stateCode = code;
  if (!c) return view;

  const cluster = SLUG.test(c) ? index.clusters.get(c) : null;
  if (!cluster) { view.fellBack = true; return view; }
  if (!cluster.states.includes(code)) {
    // Right cluster, wrong state segment: correct the state.
    view.stateCode = index.states.has(cluster.states[0]) ? cluster.states[0] : code;
    view.fellBack = true;
  }
  view.level = 'cluster';
  view.clusterId = cluster.id;

  if (r) {
    const resort = SLUG.test(r) ? index.resorts.get(r) : null;
    if (!resort || resort.cluster_id !== cluster.id) { view.fellBack = true; return view; }
    view.level = 'resort';
    view.resortId = resort.id;
    return view;
  }

  const raw = new URLSearchParams(search).get('compare');
  if (raw) {
    const ids = [...new Set(raw.split(',').map((x) => x.trim().toLowerCase()))]
      .filter((id) => cluster.resort_ids.includes(id))
      .slice(0, config.compare.max);
    if (ids.length >= config.compare.min) {
      view.level = 'compare';
      view.compare = ids;
    } else view.fellBack = true;
  }
  return view;
}

export function pathFor(view) {
  if (view.level === 'events') return `${config.mapBase}${EVENTS_SEGMENT}/`;
  const parts = [];
  if (view.stateCode) parts.push(view.stateCode.toLowerCase());
  if (view.stateCode && view.clusterId) parts.push(view.clusterId);
  if (view.stateCode && view.clusterId && view.resortId) parts.push(view.resortId);
  return config.mapBase + (parts.length ? parts.join('/') + '/' : '');
}

/** Full href for a view, keeping dev params such as ?data=. */
export function hrefFor(view) {
  const q = new URLSearchParams(config.preservedParams);
  if (view.level === 'compare' && view.compare && view.compare.length) q.set('compare', view.compare.join(','));
  if (view.level === 'events') {
    if (view.venueId) q.set('venue', view.venueId);
    if (view.eventId) q.set('event', view.eventId);
  }
  if (view.level === 'kite') {
    if (view.idealId) q.set('izone', view.idealId);
    else if (view.zoneId) q.set('zone', view.zoneId);
    else if (view.kiteEventId) q.set('kevent', view.kiteEventId);
    else if (view.pinId) q.set('kpin', view.pinId);
  }
  if (view.level === 'park') {
    if (view.parkResortId) q.set('parkat', view.parkResortId);
    else if (view.offsnowId) q.set('offsnow', view.offsnowId);
    else if (view.clubId) q.set('club', view.clubId);
  }
  const qs = q.toString().replace(/%2C/g, ',').replace(/%2F/g, '/');
  return pathFor(view) + (qs ? `?${qs}` : '');
}

const LAYER_ID = /^[a-z0-9]+(?:_[a-z0-9]+)*$/;
/** The jet stream layer ids of a query string (?jet=el_nino,la_nina), shape checked only; jetstream.js checks them against the data. */
export function parseJet(search) {
  let raw = '';
  try { raw = new URLSearchParams(search).get('jet') || ''; } catch { raw = ''; }
  return [...new Set(raw.split(',').map((x) => x.trim().toLowerCase()).filter((x) => LAYER_ID.test(x)))].slice(0, 12);
}
let jetParam = '';
/** The jet stream layers on, in the order they were turned on (the active one last). */
export function jetLayers() { return jetParam ? jetParam.split(',') : []; }
export function setJetLayers(ids) { jetParam = (ids || []).filter((x) => LAYER_ID.test(x)).join(','); }

// Ideal snowkite zones (docs/map/SNOWKITE.md "Ideal zones"): ?ideal=<list>,<list> turns lists of computed zones on,
// &itier=<tier> widens the tier (itier=good: outstanding and good), ?izone=<id> opens one zone. Ids are shape checked
// here; kite.js checks them against the lists and tiers of the build.
let idealParam = { lists: [], tier: '' };
export function parseIdeal(search) {
  try {
    const q = new URLSearchParams(search);
    const lists = [...new Set((q.get('ideal') || '').split(',').map((x) => x.trim().toLowerCase()).filter((x) => LAYER_ID.test(x)))].slice(0, 8);
    const tier = (q.get('itier') || '').trim().toLowerCase();
    return { lists, tier: lists.length && LAYER_ID.test(tier) ? tier : '' };
  } catch { return { lists: [], tier: '' }; }
}
/** The ideal zone lists that are on and the widest tier asked for ('' for the default tier). */
export function idealState() { return { lists: [...idealParam.lists], tier: idealParam.tier }; }
export function setIdealState(lists, tier = '') {
  const ids = (lists || []).filter((x) => LAYER_ID.test(x));
  idealParam = { lists: ids, tier: ids.length && LAYER_ID.test(tier || '') ? tier : '' };
}

let kiteParam = false;
/** True when the Snowkite layer is on (?kite=1, or a zone or event link). */
export function kiteOn() { return kiteParam; }
export function setKiteOn(on) { kiteParam = Boolean(on); }
/** The Snowkite layer state of a query string: ?kite=1, or a ?zone= or ?kevent= link. */
export function parseKite(search) {
  try {
    const q = new URLSearchParams(search);
    return q.get('kite') === '1' || q.has('zone') || q.has('kevent') || q.has('kpin') || q.has('izone') || parseIdeal(search).lists.length > 0;
  } catch { return false; }
}

let parkParam = false;
/** True when the Freestyle layer is on (?park=1, or a park report, off snow venue or club link). */
export function parkOn() { return parkParam; }
export function setParkOn(on) { parkParam = Boolean(on); }
/** The Freestyle layer state of a query string: ?park=1, or a ?parkat=, ?offsnow= or ?club= link. */
export function parsePark(search) {
  try {
    const q = new URLSearchParams(search);
    return q.get('park') === '1' || q.has('parkat') || q.has('offsnow') || q.has('club');
  } catch { return false; }
}

/** The address bar URL of a view: hrefFor plus the overlay state. */
export function locationFor(view) {
  let href = hrefFor(view);
  const add = (kv) => { href += `${href.includes('?') ? '&' : '?'}${kv}`; };
  if (kiteParam || view.level === 'kite') add('kite=1');
  if (parkParam || view.level === 'park') add('park=1');
  if (jetParam) add(`jet=${jetParam}`);
  if ((kiteParam || view.level === 'kite') && idealParam.lists.length) add(`ideal=${idealParam.lists.join(',')}${idealParam.tier ? `&itier=${idealParam.tier}` : ''}`);
  return href;
}

export function sameView(a, b) {
  return a && b && a.level === b.level && a.stateCode === b.stateCode && a.clusterId === b.clusterId && (a.idealId || null) === (b.idealId || null)
    && a.resortId === b.resortId && (a.compare || []).join() === (b.compare || []).join()
    && (a.venueId || null) === (b.venueId || null) && (a.eventId || null) === (b.eventId || null)
    && (a.zoneId || null) === (b.zoneId || null) && (a.kiteEventId || null) === (b.kiteEventId || null)
    && (a.pinId || null) === (b.pinId || null) && (a.parkResortId || null) === (b.parkResortId || null)
    && (a.offsnowId || null) === (b.offsnowId || null) && (a.clubId || null) === (b.clubId || null);
}

export function createRouter(index, onChange) {
  let current = null;
  { const i = parseIdeal(window.location.search); setIdealState(i.lists, i.tier); }
  setJetLayers(parseJet(window.location.search));
  setKiteOn(parseKite(window.location.search));
  setParkOn(parsePark(window.location.search));

  function fromLocation() {
    return resolve(index, parsePath(window.location.pathname), window.location.search);
  }

  function apply(view, { initial = false, fromPop = false } = {}) {
    if (initial || fromPop) {
      // Rewrite unknown or non canonical paths (and /map/index.html) to the resolved view. Back and forward keep
      // the overlays as they are, so an older entry's ?jet= is rewritten to the current one.
      if (view.level === 'kite') setKiteOn(true);
      if (view.level === 'park') setParkOn(true);
      const href = locationFor(view);
      if (view.fellBack || window.location.pathname !== href.split('?')[0]
        || (view.level === 'events' && window.location.search !== (href.includes('?') ? href.slice(href.indexOf('?')) : ''))
        || (view.level === 'kite' && window.location.search !== (href.includes('?') ? href.slice(href.indexOf('?')) : ''))
        || parseKite(window.location.search) !== kiteParam
        || (view.level === 'park' && window.location.search !== (href.includes('?') ? href.slice(href.indexOf('?')) : ''))
        || parsePark(window.location.search) !== parkParam
        || parseJet(window.location.search).join(',') !== jetParam) {
        window.history.replaceState({ href }, '', href);
      }
    }
    const prev = current;
    current = { ...view };
    onChange(current, { initial, fromPop, prev, fellBack: view.fellBack });
  }

  window.addEventListener('popstate', () => apply(fromLocation(), { fromPop: true }));

  return {
    start() { apply(fromLocation(), { initial: true }); },
    get current() { return current; },
    /** Navigate to a view object. */
    go(view, { replace = false } = {}) {
      const next = { ...view, fellBack: false };
      if (next.level === 'kite') setKiteOn(true);
      if (next.level === 'park') setParkOn(true);
      if (sameView(next, current)) return;
      const href = locationFor(next);
      if (replace) window.history.replaceState({ href }, '', href);
      else window.history.pushState({ href }, '', href);
      apply(next);
    },
    /** Rewrite the address bar for the current view after an overlay change (no new history entry). */
    syncUrl() {
      if (!current) return;
      const href = locationFor(current);
      if (window.location.pathname + window.location.search !== href) window.history.replaceState({ href }, '', href);
    },
    /** Navigate to an in-app href (from a link). */
    goHref(href) {
      const u = new URL(href, window.location.origin);
      const view = resolve(index, parsePath(u.pathname), u.search);
      this.go(view);
    },
  };
}
