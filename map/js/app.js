// Career Map entry point.
//
// Load order (Phase 8 performance, see docs/map/ARCHITECTURE.md "Frontend"):
// 1. map-index.json, clusters.geojson and states.json, then the panel and the list view render.
// 2. A 2D picture of the view (preview.js) with "Click (Tap) to explore the map". The first click or tap runs
//    MapLibre (preloaded by the page head) and builds the WebGL map (owner decision 9).
// 3. After the load event and the first paint, when idle: map.js and MapLibre download, sources.json loads when the
//    panel shows source links, and resorts.json is only prefetched (a resort or comparison view loads it at once).
//    After the WebGL map loads: the full data, the recolor control and the state outlines.
import { config, isPhone, savedTone } from './config.js';
import { isFiltered, loadAll, loadOptional, loadStateOutlines, matchesFilter, NO_FILTER, postingsRaw, whenPainted } from './data.js';
import { createRouter, jetLayers, setJetLayers, kiteOn, setKiteOn, parkOn, setParkOn } from './router.js';
import { createPanel, isoDay, officialMapFile } from './panel.js';
import { createSheet } from './sheet.js';
import { createListView } from './listview.js';
import { applyMeta } from './meta.js';
import { h, joinOr, monthShort, plural } from './ui.js';
import { FILTERS, PASS_LABEL } from './labels.js';
import { drawPreview, addPreviewUnderlay, previewUnderlayUrls, wantsUnderlay } from './preview.js';

// ── Header and sub bar parts the first paint uses (the rest of the chrome: controls.js, after the first paint) ──
const pad2 = (n) => String(n).padStart(2, '0');
const WEEKDAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

/** "Fri, 16 Oct 2026" for the sub bar (the viewer's own date), with its ISO date. */
function todayText(d = new Date()) {
  return {
    text: `${WEEKDAY[d.getDay()]}, ${pad2(d.getDate())} ${monthShort(d.getMonth() + 1)} ${d.getFullYear()}`,
    iso: `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`,
  };
}

/** [kind, name] for the sub bar: ['Resort', 'Vail'], ['National view', 'United States']. */
function viewTitle(index, view) {
  switch (view.level) {
    case 'events': {
      const v = eventsApi && eventsApi.venueOf(view);
      return ['Events', v ? v.name : 'United States'];
    }
    case 'kite': {
      const z = kiteApi && kiteApi.loaded ? kiteApi.titleOf(view) : null;
      return ['Snowkite', z || 'Zones and events'];
    }
    case 'park': {
      const t = parkApi && parkApi.loaded ? parkApi.titleOf(view) : null;
      return ['Freestyle', t || 'Terrain parks'];
    }
    case 'state': return ['State', index.states.get(view.stateCode).name];
    case 'cluster': return ['Cluster', index.clusters.get(view.clusterId).name];
    case 'resort': return ['Resort', index.resorts.get(view.resortId).name];
    case 'compare': return ['Compare', `${view.compare.length} resorts in ${index.clusters.get(view.clusterId).name}`];
    default: return ['National view', 'United States'];
  }
}

/**
 * Phones keep the header to the wordmark, search and LAYERS: the region menu and Link move to the top of the layers
 * sheet and List view to the sub bar. Each control keeps one element, moved back on wider screens.
 */
function placeForViewport(moves) {
  const homes = new Map();
  const place = () => {
    const phone = isPhone();
    for (const [el, target, before] of moves) {
      if (!el || !target) continue;
      if (!homes.has(el)) { const mark = document.createComment(''); el.before(mark); homes.set(el, mark); }
      if (phone) { if (el.parentElement !== target) target.insertBefore(el, before || null); } else if (el.previousSibling !== homes.get(el)) homes.get(el).after(el);
    }
  };
  place();
  const mq = window.matchMedia(`(max-width: ${config.phoneMaxWidth}px)`);
  if (mq.addEventListener) mq.addEventListener('change', place);
  return place;
}

const $ = (id) => document.getElementById(id);

const els = {
  stage: $('map-stage'),
  map: $('map'),
  panel: $('panel'),
  content: $('panel-content'),
  scroll: $('panel-scroll'),
  handle: $('sheet-handle'),
  status: $('panel-status'),
  list: $('list-view'),
  listToggle: $('list-toggle'),
  filter: $('facility-filter'),
  recolor: $('recolor'),
  detailLayers: $('detail-layers'),
  devBadge: $('dev-badge'),
  // World Monitor style chrome (see the header chrome functions above): the layers panel, header widgets and sub bar.
  layers: $('layers-panel'),
  layersBox: $('layers-box'),
  layersToggle: $('layers-toggle'),
  layersClose: $('layers-close'),
  lpView: $('lp-view'),
  heatLegend: $('heat-legend'),
  region: $('map-region'),
  link: $('map-link'),
  pill: $('hiring-pill'),
  eventsPill: $('events-pill'),
  mode: $('lp-mode'),
  legend: $('map-legend'),
  live: $('feed-live'),
  viewTitle: $('view-title'),
  today: $('today-date'),
  tone: $('tone-toggle'),
  subRight: $('mh-sub-right'),
};

// Stylesheets beside map.css that the first paint does not need: the running map's (map-live.css: MapLibre
// controls, the hiring pulse, Color by, the heat legend, the detail layers) and the trail map dialog's.
const LIVE_CSS = 'map-live.css?v=1';
const TRAIL_CSS = 'trailmap.css?v=2';
const EVENTS_CSS = 'events.css?v=1';   // EVENTS mode: the event panel, filters and calendar list
const JET_CSS = 'jetstream.css?v=1';   // the Jet stream box, its card and legend items
const KITE_CSS = 'kite.css?v=1';       // the Snowkite box, its list, the zone report and legend items
const PARK_CSS = 'freestyle.css?v=1';  // the Freestyle box, its lists, the park report and legend items
const cssLoads = new Map();
/** Add a stylesheet from map/css once; resolves when it has loaded (or failed). */
function loadCss(name) {
  if (!cssLoads.has(name)) {
    cssLoads.set(name, new Promise((resolve) => {
      const l = h('link', { rel: 'stylesheet', href: new URL(`../css/${name}`, import.meta.url).href });
      l.onload = resolve;
      l.onerror = resolve;
      document.head.append(l);
    }));
  }
  return cssLoads.get(name);
}

// The WebGL map starts on the first click (owner decision 9). MapLibre and the map module download once the page
// has loaded and gone idle, so they never compete with the first paint; a click before then fetches them at once.
let mapModulePromise = null;
const mapModule = () => (mapModulePromise ||= import('./map.js'));
/** Resolves once the MapLibre preload has finished (or failed, or after 10 s). */
function prefetchMap() {
  mapModule().catch(() => { mapModulePromise = null; });
  loadCss(LIVE_CSS);
  const l = document.createElement('link');
  l.rel = 'preload'; l.as = 'script'; l.href = MAPLIBRE_URL;
  const done = new Promise((resolve) => { l.onload = resolve; l.onerror = resolve; setTimeout(resolve, 10000); });
  document.head.append(l);
  return done;
}

if (config.isDevData && els.devBadge) {
  els.devBadge.hidden = false;
  els.devBadge.textContent = 'Test fixture data';
}

let mapCtl = null;
const sheet = createSheet(els.panel, els.handle, els.stage, { onChange: () => mapCtl && mapCtl.refit() });

// Today's date in the sub bar (the viewer's own clock).
if (els.today) {
  const t = todayText();
  els.today.textContent = t.text;
  els.today.dateTime = t.iso;
}

function announce(text) {
  els.status.textContent = '';
  // Next frame so repeated messages are still announced.
  requestAnimationFrame(() => { els.status.textContent = text; });
}

let listView = null;
let listOn = false;
// EVENTS mode (ROADMAP item 22): events.js and events.json load only when the mode or an events link is used.
let eventsMode = false;
let kiteApi = null;   // the Snowkite layer (kite.js), once loaded
let parkApi = null;   // the Freestyle layer (freestyle.js), once loaded
let eventsApi = null;
function setListView(on) {
  listOn = on;
  if (on && listView && !eventsMode) listView.show();
  document.body.classList.toggle('list-mode', on);
  els.listToggle.setAttribute('aria-pressed', String(on));
  els.listToggle.textContent = on ? 'Map view' : 'List view';
  // In EVENTS mode the list view is the event calendar (events.js), once it has loaded.
  els.listToggle.setAttribute('aria-controls', eventsMode && eventsApi && eventsApi.loaded ? 'events-list' : 'list-view');
  els.list.hidden = !on || eventsMode;
  if (eventsApi) eventsApi.showList(on && eventsMode);
  els.map.hidden = on;
  if (!on && mapCtl) requestAnimationFrame(() => { mapCtl.resize(); mapCtl.refit(); });
}

function panelWidth(view) {
  return view.level === 'compare' ? config.comparePanelWidth : config.desktopPanelWidth;
}

/**
 * The map's padding: the open map area is what is left. Phones: the legend strip on top, the zoom column on the
 * right and the sheet below. Wider screens: the side panel and the zoom column on the right, the legend strip below,
 * and on the left the layers panel (config.layersPanel, kept in step with --lp-w in map.css) when the stage is wide
 * enough to keep it beside the map; narrower stages fold the layers list and start the map below the panel.
 */
function padding(view) {
  if (isPhone()) return { top: 56, left: 12, right: 12, bottom: sheet.visible() + 16 };
  const stageW = els.stage.clientWidth;
  const w = Math.min(panelWidth(view), stageW * 0.6);
  const lp = config.layersPanel;
  // An open Jet stream box is tall: narrow desktops then keep the map beside the panel too, so the West stays clear.
  const jet = document.getElementById('jet-box');
  const beside = stageW >= lp.besideFrom || Boolean(jet && jet.open);
  return { top: beside ? 48 : lp.foldedHeight + 24, left: beside ? lp.inset + lp.width + 12 : 56, right: w + 36, bottom: 60 };
}

function summary(index, view) {
  switch (view.level) {
    case 'events': return eventsApi && eventsApi.loaded ? eventsApi.summary(view) : 'Showing events.';
    case 'kite': return kiteApi && kiteApi.loaded ? kiteApi.summary(view) : 'Showing the snowkite layer.';
    case 'park': return parkApi && parkApi.loaded ? parkApi.summary(view) : 'Showing the freestyle layer.';
    case 'state': return `Showing ${index.states.get(view.stateCode).name}.`;
    case 'cluster': return `Showing the ${index.clusters.get(view.clusterId).name} cluster.`;
    case 'resort': return `Showing ${index.resorts.get(view.resortId).name}.`;
    case 'compare': return `Comparing ${view.compare.length} resorts.`;
    default: return 'Showing the national view.';
  }
}

/**
 * Runs MapLibre (preloaded by the page head) once the panel has painted, so its parse and the WebGL setup
 * never delay the first paint. Resolves with window.maplibregl.
 */
const MAPLIBRE_URL = '/map/vendor/maplibre-gl/maplibre-gl.js';
let mapLibrePromise = null;
function whenMapLibre() {
  if (window.maplibregl) return Promise.resolve(window.maplibregl);
  if (mapLibrePromise) return mapLibrePromise;
  mapLibrePromise = new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = MAPLIBRE_URL;
    const done = () => (window.maplibregl ? resolve(window.maplibregl) : reject(new Error('MapLibre failed to load')));
    s.onload = done;
    s.onerror = done;
    afterFirstPaint(() => document.head.append(s));
  });
  mapLibrePromise.catch(() => { mapLibrePromise = null; });
  return mapLibrePromise;
}

/** Run fn once the browser has painted content (first-contentful-paint), or after 1.5 s at the latest. */
function afterFirstPaint(fn) {
  let fired = false;
  const go = () => { if (!fired) { fired = true; setTimeout(fn, 0); } };
  try {
    if (performance.getEntriesByName('first-contentful-paint').length) { go(); return; }
    const po = new PerformanceObserver((list) => {
      if (list.getEntries().some((e) => e.name === 'first-contentful-paint')) { po.disconnect(); go(); }
    });
    po.observe({ type: 'paint', buffered: true });
  } catch { /* no paint timing: fall back to the timer */ }
  setTimeout(go, 1500);
}

/** A new task, so long startup work splits into short tasks and the browser can paint in between. */
const nextTask = () => new Promise((resolve) => { setTimeout(resolve, 0); });

const idle = (fn) => (window.requestIdleCallback ? window.requestIdleCallback(fn, { timeout: 1500 }) : setTimeout(fn, 200));

async function main() {
  let index;
  performance.mark('careermap:start');
  try {
    index = await loadAll();
    performance.mark('careermap:data');
    await nextTask();
  } catch (err) {
    console.warn('[map] data load failed:', err.message);
    const panel = createPanel(els.content, null, { onCompare: () => {} });
    panel.renderError(err.message);
    els.panel.setAttribute('aria-busy', 'false');
    window.__careerMap = { ready: true, panelReady: true, error: err.message };
    return;
  }

  let router;
  let onViewChange = () => {};
  let detailControls = null;
  let detailFor = null;
  let detailData = null;
  let filter = NO_FILTER; // the chips' state (data.js matchesFilter)
  let idleReached = false; // the first idle time after the load event and the first paint has come
  let sourcesWanted = false; // the panel showed a source placeholder before then

  async function showDetailControls(groups) {
    if (!detailControls) {
      const { createDetailControls } = await import('./detailcontrols.js');
      detailControls = detailControls || createDetailControls(els.detailLayers, { onToggle: (g, on) => mapCtl && mapCtl.setLayerGroup(g, on) });
    }
    if (detailFor && groups.length) detailControls.show(groups); else detailControls.hide();
  }

  async function applyDetail() {
    if (!mapCtl) return;
    const groups = await mapCtl.setDetail(detailFor ? detailData : null);
    if (detailFor || detailControls) showDetailControls(groups);
  }

  // "Show on the detail map" (Employee housing): start the WebGL map when needed, switch the housing layer on and fit
  // the map to the housing pins. Phones drop the sheet to its peek so the map shows.
  async function showHousing(resortId, n) {
    if (!els.list.hidden) setListView(false);
    const start = window.__careerMap && window.__careerMap.startMap;
    const ctl = mapCtl || (start ? await start() : null);
    if (!ctl) return;   // no WebGL: the list view and its message are up
    ctl.whenReady(() => {
      if (detailFor !== resortId || !detailData) return;
      if (detailControls) detailControls.ensure('housing'); else ctl.setLayerGroup('housing', true);
      if (isPhone()) {
        sheet.set('peek');
        ctl.map.getCanvas().focus({ preventScroll: true });   // the button scrolls away with the sheet
      }
      const shown = ctl.fitHousing() || n;
      const pins = detailData.housing.filter((s) => s.precision === 'building').length;
      const key = pins === 0 ? 'Circles mark neighborhood areas.' : pins === detailData.housing.length ? 'Pins mark listed addresses.'
        : 'Pins mark listed addresses and circles mark neighborhood areas.';
      announce(`Showing ${plural(shown, 'housing site', 'housing sites')} on the detail map. ${key}`);
    });
  }

  // Trail map dialog: module, data and its stylesheet (kept off the first paint) load on first open.
  let trail = null;
  let trailFor = null; // resort record whose map control is up (or waiting for the map)
  async function openTrail(r, from) {
    try {
      const [{ createTrailMap }] = await Promise.all([import('./trailmap.js'), index.loadDetails().catch(() => null),
        loadCss(LIVE_CSS), loadCss(TRAIL_CSS)]);
      if (!trail) trail = createTrailMap({ getMapLibre: whenMapLibre, sourceTitle: (id) => index.sources.get(id) });
      trail.open(r, from);
      window.__careerMap.trail = trail;
    } catch (err) {
      console.warn('[map] trail map', err.message);
      announce('The trail map could not open. Try reloading the page.');
    }
  }
  function setTrailControl(r) {
    trailFor = r && (r.trailmap_available || officialMapFile(r)) ? r : null;
    if (mapCtl) mapCtl.setTrailControl(trailFor ? (btn) => openTrail(trailFor, btn) : null);
  }

  const panel = createPanel(els.content, index, {
    onTrailMap: (r, btn) => openTrail(r, btn),
    onResort: (r) => setTrailControl(r),
    onCompare: (view) => router.go(view),
    onDetail: (resortId, detail) => {
      detailFor = detail ? resortId : null;
      detailData = detail;
      applyDetail();
    },
    onSiteSelect: (id) => mapCtl && mapCtl.selectSite(id),
    onShowHousing: (resortId, n) => showHousing(resortId, n),
    onSourcesNeeded: () => { if (idleReached) loadSources(); else sourcesWanted = true; },
    renderEvents: (view, kit) => (eventsApi && eventsApi.loaded ? eventsApi.renderPanel(view, kit) : null),
    renderKite: (view, kit) => (kiteApi && kiteApi.loaded ? kiteApi.renderPanel(view, kit) : null),
    renderPark: (view, kit) => (parkApi && parkApi.loaded ? parkApi.renderPanel(view, kit) : null),
    // The jet stream line under the heading of a state, cluster or resort while a path is on.
    onRendered: (view) => { if (jetApi && jetApi.loaded) jetApi.panelNote(view); },
  });
  const list = createListView(els.list, index);
  listView = list;

  // Source records for the panel's source links, and the full data (resort records too).
  const sourcesFailed = () => {
    for (const el of document.querySelectorAll('.src-pending')) el.textContent = 'Source record pending';
  };
  const fillAll = () => { panel.fillSources(); if (eventsApi) eventsApi.fillSources(); };
  const loadSources = () => index.loadSources().then(fillAll).catch(sourcesFailed);
  const loadDetails = () => index.loadDetails().then(fillAll).catch(sourcesFailed);

  // ── EVENTS mode ──
  let lastResortsView = { level: 'national' };
  let eventsPromise = null;
  const ensureEvents = () => (eventsPromise ||= Promise.all([import('./events.js'), loadCss(EVENTS_CSS)]).then(([m]) => {
    eventsApi = m.createEvents({
      index, layersBox: els.layersBox, legend: els.legend, stage: els.stage, announce,
      current: () => router.current, kit: () => panel.kit(),
      onFilter: () => onViewChange(), onList: (on) => setListView(on),
    });
    return eventsApi.ready;
  }).then((api) => {
    if (mapCtl) api.attachMap(mapCtl);
    return api;
  }).catch((err) => { eventsPromise = null; throw err; }));
  /** The Layers panel switch and the header pill follow the mode. */
  const syncModeControls = () => {
    for (const input of els.mode ? els.mode.querySelectorAll('input[name="map-mode"]') : []) input.checked = (input.value === 'events') === eventsMode;
    if (els.eventsPill) els.eventsPill.setAttribute('aria-pressed', String(eventsMode));
  };
  function setEventsMode(on) {
    if (on === eventsMode) return;
    eventsMode = on;
    document.body.classList.toggle('events-mode', on);
    syncModeControls();
    if (eventsApi) eventsApi.setActive(on);
    else if (mapCtl) mapCtl.setMode(on ? 'events' : 'resorts');
    if (kiteApi && kiteApi.loaded) kiteApi.syncMode();
    if (parkApi && parkApi.loaded) parkApi.syncMode();
    if (listOn) setListView(true);
  }
  /** Render an events view once events.json is in (the panel shows "Loading events" or the stub's list until then). */
  function showEventsView(view, { initial = false, focus = true } = {}) {
    ensureEvents().then((api) => {
      const cur = router.current;
      if (!cur || cur.level !== 'events' || cur !== view) return;
      api.setActive(true);
      const headingEl = panel.render(cur);
      api.select(cur);
      if (listOn) setListView(true);
      setViewTitle(cur);
      announce(summary(index, cur));
      if (mapCtl) mapCtl.show(cur, { animate: !initial });
      else onViewChange();
      setEventsCount(api.upcomingCount(), api.model.events.length);
      if (cur.eventId && api.focusEvent(cur.eventId, { focus: focus && !initial })) return;
      if (focus && !initial && headingEl) headingEl.focus({ preventScroll: true });
    }).catch((err) => {
      console.warn('[map] events', err.message);
      announce('The events could not load. Try reloading the page.');
    });
  }
  /** The header pill: events of the season still ahead by the viewer's date; shown once some event exists. */
  function setEventsCount(n, total) {
    if (!els.eventsPill || !total) return;
    els.eventsPill.querySelector('.mh-count').textContent = String(n);
    els.eventsPill.title = `${n} events with dates still ahead this season, ${total} events in all. Shows the events map.`;
    els.eventsPill.hidden = false;
  }

  // The rest of the header chrome (controls.js: region menu, Link, layers sheet, tone buttons, LIVE) loads after the
  // first paint, so the first paint needs no request for it. Until then these stand in; the controls are shown with
  // the rest of the header (nothing shifts) and come alive with the module.
  let region = { update() {} };
  let layersSheet = { open: false, set() {} };
  let tone = savedTone();
  const syncTone = () => {
    for (const b of els.tone ? els.tone.querySelectorAll('button[data-tone]') : []) b.setAttribute('aria-pressed', String(b.dataset.tone === tone));
    document.body.dataset.tone = tone;
  };
  const setTone = (t) => {
    tone = t;
    syncTone();
    if (jetApi) jetApi.setTone(t);
    if (mapCtl) mapCtl.setTone(t); else onViewChange();
  };
  let chromeReady = false;
  const chrome = new Promise((resolve) => afterFirstPaint(resolve)).then(() => import('./controls.js')).then((m) => {
    region = m.createRegionMenu(els.region, index);
    if (router.current) region.update(router.current);
    m.createLinkButton(els.link, announce);
    layersSheet = m.createLayersSheet(els.layers, els.layersToggle, els.layersClose);
    m.createToneToggle(els.tone, { current: () => tone, onChange: setTone, announce });
    chromeReady = true;
    return m;
  }).catch((err) => { console.warn('[map] controls', err.message); return null; });
  router = createRouter(index, (view, { initial, fellBack }) => {
    const toEvents = view.level === 'events';
    if (!toEvents && view.level !== 'kite' && view.level !== 'park') lastResortsView = view;
    setEventsMode(toEvents);
    if (trailFor && (view.level !== 'resort' || view.resortId !== trailFor.id)) setTrailControl(null);
    if (trail) trail.close();
    if (detailFor && (view.level !== 'resort' || view.resortId !== detailFor)) {
      detailFor = null;
      detailData = null;
      applyDetail();
    }
    els.panel.classList.toggle('is-wide', view.level === 'compare');
    els.stage.classList.toggle('is-wide', view.level === 'compare');
    const headingEl = panel.render(view);
    if (!initial) els.scroll.scrollTop = 0; // a fresh page is at the top already; setting it forces a layout
    applyMeta(index, view);
    list.highlight(view);
    region.update(view);
    setViewTitle(view);
    if (toEvents && eventsApi && eventsApi.loaded) eventsApi.select(view);
    if (mapCtl) {
      if (!isPhone()) mapCtl.resize();
      mapCtl.show(view, { animate: !initial });
    } else onViewChange();
    let msg = summary(index, view);
    if (fellBack) {
      msg = `That link points to a page we could not find, so here is the closest match. ${msg}`;
      els.content.prepend(h('p', { class: 'notice', role: 'note' }, 'That link points to a page we could not find, so here is the closest match.'));
    }
    announce(msg);
    if (!initial) {
      // A region picked in the phone layers sheet shows the map and the panel it opens.
      if (isPhone() && layersSheet.open) layersSheet.set(false, { focus: false });
      sheet.reveal();
      if (toEvents && view.eventId && eventsApi && eventsApi.loaded && eventsApi.focusEvent(view.eventId)) { /* the event card has focus */ } else if (headingEl) headingEl.focus({ preventScroll: true });
    }
    if (toEvents && !(eventsApi && eventsApi.loaded)) showEventsView(view, { initial });
    if (view.level === 'kite') {
      if (kiteApi && kiteApi.loaded) kiteApi.select(view); else showKiteView(view, { initial });
    } else if (kiteApi && kiteApi.loaded) kiteApi.select(view);
    if (view.level === 'park') {
      if (parkApi && parkApi.loaded) parkApi.select(view); else showParkView(view, { initial });
    } else if (parkApi && parkApi.loaded) parkApi.select(view);
  });
  function setViewTitle(view) {
    if (!els.viewTitle) return;
    const [kind, name] = viewTitle(index, view);
    els.viewTitle.replaceChildren(h('span', { class: 'mh-kind' }, kind), h('span', { class: 'mh-name' }, name));
  }

  // ── Snowkite layer (docs/map/SNOWKITE.md) ── A closed box with one checkbox, off by default. kite.js, its stylesheet
  // and snowkite.json load the first time the checkbox is turned on, or after the first paint with a ?kite=1, ?zone=
  // or ?kevent= link. The layer on stays in the address bar (router.js) across views.
  const narrowStage = () => isPhone() || els.stage.clientWidth < config.layersPanel.besideFrom;
  let kitePromise = null;
  const kiteBox = els.layersBox ? h('details', { id: 'kite-box', class: 'lp-box kite-box' },
    h('summary', { class: 'lp-summary' }, h('span', null, 'Snowkite')),
    h('div', { class: 'kite-switch' }, h('label', { class: 'lp-opt lp-checkbox', for: 'kite-toggle' },
      h('input', { type: 'checkbox', id: 'kite-toggle', dataset: { kiteToggle: '' } }), h('span', { class: 'lp-text' }, 'Zones and events'))),
    h('div', { class: 'kite-body', id: 'kite-body' })) : null;
  const ensureKite = () => (kitePromise ||= Promise.all([import('./kite.js'), loadCss(KITE_CSS)]).then(([m]) => {
    kiteApi = m.createKite({
      index, box: kiteBox, legend: els.legend, announce, initialOn: true, tone,
      current: () => router.current, setOn: setKiteOn,
      onChange: () => { router.syncUrl(); onViewChange(); },
      showView: (view) => showKiteView(view, { initial: true }),   // an ideal zone link, once its file is in
    });
    return kiteApi.ready;
  }).then((api) => {
    if (mapCtl) api.attachMap(mapCtl);
    if (mapCtl) { mapCtl.setExtraPick(null); mapCtl.setLowPick(null); }
    if (api.model && api.model.error) throw new Error(`snowkite ${api.model.error}`);
    fillAll();
    return api;
  }).catch((err) => {
    kitePromise = null;
    console.warn('[map] snowkite', err.message);
    const t = kiteBox && kiteBox.querySelector('#kite-toggle');
    if (t && !kiteApi) { t.checked = false; setKiteOn(false); }
    if (kiteBox && !kiteApi) $('kite-body').replaceChildren(h('p', { class: 'kite-note', role: 'status' }, 'The snowkite zones could not load. Try again.'));
    return null;
  }));
  /** Render a zone or event view once snowkite.json is in (the panel shows "Loading the zone report" until then). */
  function showKiteView(view, { initial = false } = {}) {
    ensureKite().then((api) => {
      if (!api || router.current !== view) return;
      const headingEl = panel.render(view);
      api.select(view);
      setViewTitle(view);
      announce(summary(index, view));
      if (mapCtl) mapCtl.show(view, { animate: !initial }); else onViewChange();
      if (!initial && headingEl) headingEl.focus({ preventScroll: true });
    });
  }
  if (kiteBox) {
    (els.layersBox).after(kiteBox);
    const kiteToggle = kiteBox.querySelector('#kite-toggle');
    kiteToggle.addEventListener('change', () => {
      if (kiteToggle.checked) {
        if (kiteApi && kiteApi.loaded) { kiteApi.set(true, { say: true }); return; }
        kiteBox.open = true;
        kiteBox.setAttribute('aria-busy', 'true');
        ensureKite().then((api) => { if (api) { api.set(true, { say: true }); reveal(); } });
      } else {
        if (kiteApi) kiteApi.set(false, { say: true });
        setKiteOn(false);
        router.syncUrl();
        if (router.current && router.current.level === 'kite') router.go({ level: 'national' });
      }
    });
    const reveal = () => {
      if (isPhone() && els.layers.scrollHeight > els.layers.clientHeight) {
        const head = els.layers.querySelector('.lp-sheet-head');
        els.layers.scrollTop = kiteBox.offsetTop - (head ? head.offsetHeight : 0);
      }
    };
    kiteBox.addEventListener('toggle', () => {
      if (kiteBox.open && !isPhone() && narrowStage() && els.layersBox.open) els.layersBox.open = false;
      if (!isPhone() && narrowStage()) { if (mapCtl) mapCtl.refit(); else onViewChange(); }
    });
    if (kiteOn()) {
      kiteToggle.checked = true;
      if (!narrowStage()) kiteBox.open = true;
      afterFirstPaint(ensureKite);
    }
  }

  // ── Freestyle layer (docs/map/FREESTYLE.md) ── A closed box with one checkbox, off by default. freestyle.js, its
  // stylesheet and freestyle.json load the first time the checkbox is turned on, or after the first paint with a
  // ?park=1, ?parkat=, ?offsnow= or ?club= link (the stylesheet alone when the closed box is opened). The layer on
  // stays in the address bar (router.js) across views.
  let parkPromise = null;
  const parkBox = els.layersBox ? h('details', { id: 'park-box', class: 'lp-box park-box' },
    h('summary', { class: 'lp-summary' }, h('span', null, 'Freestyle')),
    h('div', { class: 'park-switch' }, h('label', { class: 'lp-opt lp-checkbox', for: 'park-toggle' },
      h('input', { type: 'checkbox', id: 'park-toggle', dataset: { parkToggle: '' } }), h('span', { class: 'lp-text' }, 'Terrain parks, off snow and clubs'))),
    h('div', { class: 'park-body', id: 'park-body' })) : null;
  const ensurePark = () => (parkPromise ||= Promise.all([import('./freestyle.js'), loadCss(PARK_CSS)]).then(([m]) => {
    parkApi = m.createFreestyle({
      index, box: parkBox, legend: els.legend, announce, initialOn: true,
      current: () => router.current, setOn: setParkOn,
      onChange: () => { router.syncUrl(); onViewChange(); },
    });
    return parkApi.ready;
  }).then((api) => {
    if (mapCtl) api.attachMap(mapCtl);
    if (api.model && api.model.error) throw new Error(`freestyle ${api.model.error}`);
    fillAll();
    return api;
  }).catch((err) => {
    parkPromise = null;
    console.warn('[map] freestyle', err.message);
    const t = parkBox && parkBox.querySelector('#park-toggle');
    if (t && !parkApi) { t.checked = false; setParkOn(false); }
    if (parkBox && !parkApi) $('park-body').replaceChildren(h('p', { class: 'park-note', role: 'status' }, 'The terrain parks could not load. Try again.'));
    return null;
  }));
  /** Render a park report, venue or club view once freestyle.json is in (the panel shows "Loading the park report" until then). */
  function showParkView(view, { initial = false } = {}) {
    const t = parkBox && parkBox.querySelector('#park-toggle');
    if (t) t.checked = true;
    ensurePark().then((api) => {
      if (!api || router.current !== view) return;
      const headingEl = panel.render(view);
      api.select(view);
      setViewTitle(view);
      announce(summary(index, view));
      if (mapCtl) mapCtl.show(view, { animate: !initial }); else onViewChange();
      if (!initial && headingEl) headingEl.focus({ preventScroll: true });
    });
  }
  if (parkBox) {
    (kiteBox || els.layersBox).after(parkBox);
    const parkToggle = parkBox.querySelector('#park-toggle');
    const revealPark = () => {
      if (isPhone() && els.layers.scrollHeight > els.layers.clientHeight) {
        const head = els.layers.querySelector('.lp-sheet-head');
        els.layers.scrollTop = parkBox.offsetTop - (head ? head.offsetHeight : 0);
      }
    };
    parkToggle.addEventListener('change', () => {
      if (parkToggle.checked) {
        if (parkApi && parkApi.loaded) { parkApi.set(true, { say: true }); return; }
        parkBox.open = true;
        parkBox.setAttribute('aria-busy', 'true');
        ensurePark().then((api) => { if (api) { api.set(true, { say: true }); revealPark(); } });
      } else {
        if (parkApi) parkApi.set(false, { say: true });
        setParkOn(false);
        router.syncUrl();
        if (router.current && router.current.level === 'park') router.go({ level: 'national' });
      }
    });
    parkBox.addEventListener('toggle', () => {
      if (parkBox.open) loadCss(PARK_CSS);   // the switch row's own style, before the layer is used
      if (parkBox.open && !isPhone() && narrowStage() && els.layersBox.open) els.layersBox.open = false;
      if (!isPhone() && narrowStage()) { if (mapCtl) mapCtl.refit(); else onViewChange(); }
    });
    if (parkOn()) {
      parkToggle.checked = true;
      if (!narrowStage()) parkBox.open = true;
      afterFirstPaint(ensurePark);
    }
  }

  // ── Jet stream overlay (docs/map/JETSTREAM.md) ── A closed box in the Layers panel. jetstream.js, its stylesheet and
  // jetstream.json load the first time it opens, or after the first paint with a ?jet= link (which opens the box only
  // where the panel sits beside the map; phones and narrow desktops show the paths and keep the box closed). The
  // layers on stay in the address bar (router.js) across views.
  let jetApi = null;
  let jetPromise = null;
  const jetBox = els.layersBox ? h('details', { id: 'jet-box', class: 'lp-box jet-box' },
    h('summary', { class: 'lp-summary' }, h('span', null, 'Jet stream')), h('div', { class: 'jet-body', id: 'jet-body' })) : null;
  const ensureJet = () => (jetPromise ||= Promise.all([import('./jetstream.js'), loadCss(JET_CSS)]).then(([m]) => {
    jetApi = m.createJetStream({
      index, box: jetBox, legend: els.legend, announce, initial: jetLayers(), tone, panelRoot: els.content,
      filter: () => filter, current: () => router.current,
      setLayers: setJetLayers, onChange: () => { router.syncUrl(); onViewChange(); },
    });
    return jetApi.ready;
  }).then((api) => {
    if (mapCtl) api.attachMap(mapCtl);
    return api;
  }).catch((err) => {
    jetPromise = null;
    console.warn('[map] jet stream', err.message);
    if (!jetApi) $('jet-body').replaceChildren(h('p', { class: 'jet-note' }, 'The jet stream paths could not load. Try reloading the page.'));
  }));
  if (jetBox) {
    (parkBox || kiteBox || els.layersBox).after(jetBox);
    jetBox.addEventListener('toggle', () => {
      if (jetBox.open) {
        // Narrow desktops: fold LAYERS so the open box stays short. Phones: the sheet scrolls to the box.
        if (!isPhone() && narrowStage() && els.layersBox.open) els.layersBox.open = false;
        if (isPhone() && els.layers.scrollHeight > els.layers.clientHeight) {
          const head = els.layers.querySelector('.lp-sheet-head');
          els.layers.scrollTop = jetBox.offsetTop - (head ? head.offsetHeight : 0);
        }
      }
      if (!isPhone() && narrowStage()) { if (mapCtl) mapCtl.refit(); else onViewChange(); }
      if (!jetBox.open) return;
      if (jetApi) { if (jetApi.failed) jetApi.retry(); return; }
      $('jet-body').replaceChildren(h('p', { class: 'jet-note' }, 'Loading the jet stream paths.'));
      afterFirstPaint(ensureJet);
    });
    if (jetLayers().length) {
      if (narrowStage()) afterFirstPaint(ensureJet); else jetBox.open = true;
    }
  }

  // In-app links: History API navigation, real hrefs for new tabs and crawlers.
  document.addEventListener('click', (e) => {
    const a = e.target.closest && e.target.closest('a[data-nav]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    router.goHref(a.getAttribute('href'));
  });

  // Filters (labels.js FILTERS) in the layers panel: a Type radio group (All, Ski areas, Indoor and training) and
  // three checkboxes (Hiring now, Epic, Ikon), combined with AND; "Show every resort" clears them all. They apply to
  // the map and the list view. hiring.js counts Hiring now after the first paint (or on its first use); a disabled
  // option only announces its title. The header pill turns Hiring now on and off too.
  const onlyIds = (f) => (f.hiring || f.passes.length
    ? index.resortList.filter((r) => matchesFilter(r, { ...f, facility: 'all' })).map((r) => r.id) : null);
  const applyFilter = (next = filter) => {
    filter = next;
    if (mapCtl) mapCtl.setFilter(filter, onlyIds(filter));
    list.setFilter(filter);
    if (jetApi) jetApi.refilter();
  };
  let hiringMod = null;
  const hiring = () => (hiringMod ||= import('./hiring.js').then((m) => { m.markHiring(index, null, hiringCount); return m; },
    (err) => { hiringMod = null; throw err; }));
  /** "Showing 3 resorts hiring now.", "Showing 37 resorts on the Epic Pass.", "Showing every resort." */
  const filterSummary = (f) => {
    if (!isFiltered(f)) return 'Showing every resort.';
    const n = index.resortList.filter((r) => matchesFilter(r, f)).length;
    const noun = f.facility === 'ski_area' ? ['ski area', 'ski areas']
      : f.facility === 'facility' ? ['indoor or training facility', 'indoor and training facilities'] : ['resort', 'resorts'];
    const passes = f.passes.length ? ` on the ${joinOr(f.passes.map((p) => PASS_LABEL[p]))}` : '';
    return `Showing ${plural(n, ...noun)}${f.hiring ? ' hiring now' : ''}${passes}.`;
  };
  /** The filter after choosing f: a Type option, or a checkbox switched to `on`; null f clears everything. */
  const next = (f, on) => {
    if (!f) return NO_FILTER;
    if (f.key === 'all' || f.group === 'facility') return { ...filter, facility: f.key === 'all' ? 'all' : f.key };
    if (f.key === 'hiring') return { ...filter, hiring: on };
    const passes = on ? [...new Set([...filter.passes, f.key])] : filter.passes.filter((p) => p !== f.key);
    return { ...filter, passes: FILTERS.filter((x) => x.group === 'pass' && passes.includes(x.key)).map((x) => x.key) };
  };
  const options = [];
  const syncFilters = () => {
    for (const { f, input } of options) {
      input.checked = f.key === 'all' || f.group === 'facility' ? filter.facility === (f.key === 'all' ? 'all' : f.key)
        : f.key === 'hiring' ? filter.hiring : filter.passes.includes(f.key);
    }
    if (els.pill) els.pill.setAttribute('aria-pressed', String(filter.hiring));
    resetBtn.hidden = !isFiltered(filter);
  };
  const select = (f, on) => {
    applyFilter(next(f, on));
    syncFilters();
    announce(filterSummary(filter));
    onViewChange(); // redraws the 2D picture until the WebGL map runs
  };
  const disabled = (el) => el.getAttribute('aria-disabled') === 'true';
  // Hiring now waits for hiring.js; at 0 it only announces its title, or turns an active filter off.
  const pickHiring = (on) => hiring().then(() => {
    if (on && disabled(hiringInput) && !filter.hiring) { syncFilters(); announce(hiringInput.title); return; }
    select(HIRING, on);
  }, (err) => { syncFilters(); console.warn('[map] hiring', err.message); });
  // A pass with no resort on it in this build stays listed and disabled.
  const passCount = (key) => index.resortList.filter((r) => r.passes.includes(key)).length;
  const option = (f, type) => {
    const id = `filter-${f.key}`;
    const empty = f.group === 'pass' && !passCount(f.key);
    const title = empty ? `No resort lists the ${PASS_LABEL[f.key]} yet.` : f.title || null;
    const input = h('input', {
      type, id, name: type === 'radio' ? 'filter-type' : null, value: f.key, checked: f.key === 'all',
      title, 'aria-disabled': empty ? 'true' : null, dataset: { filter: f.key, group: f.group },
    });
    const text = h('span', { class: 'lp-text' }, f.label);
    options.push({ f, input, text });
    return h('label', { class: `lp-opt lp-${type}`, for: id, title },
      input, text, f.key === 'hiring' ? h('span', { class: 'lp-ring', 'aria-hidden': 'true' }) : null);
  };
  const HIRING = FILTERS.find((f) => f.key === 'hiring');
  const resetBtn = h('button', { type: 'button', class: 'lp-reset', hidden: true, onclick: () => select(null) }, 'Show every resort');
  const typeGroup = h('fieldset', { class: 'lp-group' }, h('legend', { class: 'lp-legend' }, 'Type'),
    FILTERS.filter((f) => f.key === 'all' || f.group === 'facility').map((f) => option(f, 'radio')));
  const onlyGroup = h('fieldset', { class: 'lp-group' }, h('legend', { class: 'lp-legend' }, 'Show only'),
    FILTERS.filter((f) => f.group === 'hiring' || f.group === 'pass').map((f) => option(f, 'checkbox')));
  const hiringInput = options.find((o) => o.f.key === 'hiring').input;
  const hiringText = options.find((o) => o.f.key === 'hiring').text;
  /** hiring.js reports the count: the option and the pill read "Hiring now (n)"; at 0 both stay, disabled. */
  function hiringCount(n, noneTitle) {
    hiringText.textContent = `Hiring now (${n})`;
    const label = hiringInput.closest('label');
    for (const el of [hiringInput, label, els.pill].filter(Boolean)) {
      if (n) { el.removeAttribute('title'); if (el !== label) el.removeAttribute('aria-disabled'); } else {
        el.title = noneTitle;
        if (el !== label) el.setAttribute('aria-disabled', 'true');
      }
    }
    if (els.pill) {
      els.pill.querySelector('.mh-count').textContent = String(n);
      els.pill.hidden = false;
    }
    if (mapCtl) mapCtl.setHiring(index.hiringIds);
  }
  if (els.filter) {
    els.filter.append(typeGroup, onlyGroup, resetBtn);
    // A disabled option keeps its state and says why (Space and clicks alike).
    els.filter.addEventListener('click', (e) => {
      const input = e.target.closest && e.target.closest('input[data-filter]');
      if (input && disabled(input) && !(input === hiringInput && filter.hiring)) { e.preventDefault(); announce(input.title); }
    });
    els.filter.addEventListener('change', (e) => {
      const input = e.target.closest && e.target.closest('input[data-filter]');
      if (!input) return;
      const f = FILTERS.find((x) => x.key === input.dataset.filter);
      if (f.key === 'hiring') pickHiring(input.checked); else select(f, input.checked);
    });
    els.filter.hidden = false;
  }
  if (els.pill) {
    els.pill.addEventListener('click', () => {
      if (disabled(els.pill) && !filter.hiring) { announce(els.pill.title); return; }
      // From EVENTS mode the pill goes back to the resorts, hiring now.
      if (eventsMode) { router.go(lastResortsView); pickHiring(true); return; }
      pickHiring(!filter.hiring);
    });
  }
  // RESORTS / EVENTS: the switch at the top of the Layers panel and the header EVENTS pill.
  const goMode = (events) => router.go(events ? { level: 'events' } : lastResortsView);
  if (els.mode) {
    els.mode.addEventListener('change', (e) => {
      const input = e.target.closest('input[name="map-mode"]');
      if (input && input.checked) goMode(input.value === 'events');
    });
    els.mode.hidden = false;
  }
  if (els.eventsPill) els.eventsPill.addEventListener('click', () => goMode(!eventsMode));
  // Phones: the layers panel is a sheet behind the LAYERS button; narrow desktops fold the layers list.
  if (els.layersBox && !isPhone() && els.stage.clientWidth < config.layersPanel.besideFrom) els.layersBox.open = false;
  if (els.layers) els.layers.hidden = false;
  placeForViewport([[els.region, els.lpView, null], [els.link, els.lpView, null], [els.listToggle, els.subRight, els.tone]]);
  syncTone();
  for (const el of [els.tone, els.link, els.layersToggle]) if (el) el.hidden = false;

  // listOn: in EVENTS mode the resort list stays hidden behind the event calendar.
  els.listToggle.addEventListener('click', () => setListView(!listOn));
  els.listToggle.hidden = false;

  // Search: search.js and its events index (events-search.json) load on first focus; a result goes through the
  // router, as a click does (an event opens EVENTS mode like an events link). On phones its list stays above the
  // bottom sheet (a fully open sheet drops to half first).
  const searchEl = $('map-search');
  if (searchEl) {
    let searchMod = null;
    const showListRow = () => {
      const cur = listOn && document.querySelector(`${eventsMode ? '#events-list' : '#list-view'}:not([hidden]) [aria-current="page"]`);
      if (cur) cur.scrollIntoView({ block: 'center' });
    };
    const loadSearch = () => {
      searchMod ||= import('./search.js').then(({ createSearch }) => createSearch(searchEl, index, {
        current: () => router.current,
        events: () => loadOptional('events-search.json'),
        parks: () => loadOptional('freestyle-search.json'),
        onSelect: (view) => {
          router.go(view);
          if (view.level !== 'events') { showListRow(); return; }
          if (eventsApi && eventsApi.loaded) eventsApi.focusEvent(view.eventId); // also when it was shown already
          ensureEvents().then(() => requestAnimationFrame(showListRow)).catch(() => {});
        },
        listBottom: () => {
          if (!isPhone()) return window.innerHeight - 16;
          if (sheet.state === 'full') sheet.set('half');
          return els.stage.getBoundingClientRect().bottom - sheet.visible();
        },
      })).catch((err) => { searchMod = null; console.warn('[map] search', err.message); });
      return searchMod;
    };
    const input = $('map-search-input');
    if (!isPhone()) input.placeholder = 'Resorts and events';
    input.addEventListener('focus', loadSearch);
    input.addEventListener('pointerdown', loadSearch, { passive: true });
    searchEl.hidden = false;
  }

  router.start();
  performance.mark('careermap:panel');
  els.panel.setAttribute('aria-busy', 'false');
  await nextTask();

  // The WebGL map starts on the first click or tap over the map (owner decision 9, 2026-10-13). Until then a 2D
  // picture of the current view (preview.js) fills the map area with a button that starts it.
  let preview = null;
  let underlay = null; // the satellite style underlay (underlay.js), once loaded after the first paint
  let underlayStarted = false;
  let mapPrefetched = false;
  const drawFrame = () => {
    if (mapCtl || els.map.hidden || !router.current) return;
    const keep = !eventsMode && isFiltered(filter) ? (r) => matchesFilter(r, filter) : null;
    // EVENTS mode draws the venue dots the event filters keep (none until events.json is in).
    const points = eventsMode ? (eventsApi && eventsApi.loaded ? eventsApi.previewPoints() : []) : null;
    const pic = (() => { try { return drawPreview(els.map, index, router.current, padding(router.current), keep, underlay, tone, points); } catch (err) { console.warn('[map] preview', err.message); return null; } })();
    if (pic && jetApi) jetApi.drawPreview(pic, keep, { rings: !eventsMode });
    if (pic && kiteApi && kiteApi.loaded && !eventsMode) kiteApi.drawPreview(pic);
    if (pic && parkApi && parkApi.loaded && !eventsMode) parkApi.drawPreview(pic);
    if (preview) preview.remove();
    preview = pic;
    if (preview) els.map.insertBefore(preview, startBtn);
    startUnderlay();
  };
  const dropPreview = () => { if (preview) { preview.remove(); preview = null; } };
  const coarse = window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
  const startLabel = coarse ? 'Tap to explore the map' : 'Click to explore the map';
  const startBtn = h('button', { type: 'button', class: 'btn map-start', id: 'map-start' }, startLabel);
  els.map.append(startBtn);
  els.map.classList.add('map-waiting');
  drawFrame();
  const state = { index, router, mapCtl: null, panelReady: true, ready: true, mapStarted: false,
    get layersSheet() { return layersSheet; }, get chromeReady() { return chromeReady; },
    get events() { return eventsApi; }, get eventsMode() { return eventsMode; }, get jet() { return jetApi; }, get kite() { return kiteApi; }, get park() { return parkApi; } };
  window.__careerMap = state;
  onViewChange = () => { if (!mapCtl) drawFrame(); };
  let resizeTimer = null;
  window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (!mapCtl) drawFrame(); }, 150); });

  // Background work waits for the window load event and the first contentful paint, then for idle time, so it
  // never competes with the first paint (a slow first frame used to let 600 KB of it start before the paint).
  const loaded = new Promise((resolve) => {
    if (document.readyState === 'complete') resolve(); else window.addEventListener('load', resolve, { once: true });
  });
  const afterLoad = (fn) => Promise.all([loaded, whenPainted()]).then(() => idle(fn));
  // When idle: source records if the panel shows source links, and only a cache warming download of the rest
  // (resorts.json is 2.6 MB; parsing it is a long task). A view that needs full records loads them (panel.js).
  afterLoad(() => { idleReached = true; if (sourcesWanted) loadSources(); index.prefetchDetails(); });
  afterLoad(() => prefetchMap().then(() => { mapPrefetched = true; startUnderlay(); }));
  // The underlay joins the picture after the first paint at low priority, once the MapLibre download is done so a
  // quick click keeps the bandwidth, and only for a picture that draws it (national to cluster zooms; a resort
  // picture skips it). The images it needs (the 38 KB quarter size copies at national zooms) decode off the main
  // thread first.
  function startUnderlay() {
    if (underlayStarted || !mapPrefetched || mapCtl || !wantsUnderlay(preview)) return;
    underlayStarted = true;
    import('./underlay.js').then((m) => m.loadUnderlay()
      .then((u) => (u ? m.decodeUnderlay(previewUnderlayUrls(preview, u)).then(() => u) : null)))
      .then((u) => {
        underlay = u;
        if (u && preview && !mapCtl) addPreviewUnderlay(preview, u);
      }).catch((err) => console.warn('[map] underlay', err.message));
  }
  // Hiring now: the windows count, then the open roles once jobs/postings.json is in. The same file gives the LIVE
  // indicator its time, shown only when the feed has a real fetch time.
  afterLoad(() => hiring().then(async (m) => {
    const file = await m.feedPostings(index);
    const before = index.hiringIds.join();
    if (file) m.markHiring(index, file, hiringCount);
    if (filter.hiring && index.hiringIds.join() !== before) { applyFilter(); onViewChange(); }
  }).catch((err) => console.warn('[map] hiring', err.message)));
  afterLoad(() => postingsRaw().then((f) => chrome.then((m) => m && m.showFeedTime(els.live, f && f.fetched_at))).catch(() => {}));
  // The EVENTS pill: a few hundred bytes (events-summary.json) at idle; events.json itself waits for the mode.
  afterLoad(() => loadOptional('events-summary.json').then((s) => {
    if (!s || !Array.isArray(s.dated_ends) || !Number.isInteger(s.events) || (eventsApi && eventsApi.loaded)) return;
    const today = isoDay();
    setEventsCount(s.dated_ends.filter((d) => typeof d === 'string' && d >= today).length, s.events);
  }));

  let starting = null;
  function startMap() {
    if (!starting) starting = createWebGLMap();
    return starting;
  }
  els.map.addEventListener('click', (e) => { if (!state.mapStarted && ((preview && preview.contains(e.target)) || e.target === els.map || e.target === startBtn)) startMap(); });
  state.startMap = startMap;

  async function createWebGLMap() {
    state.mapStarted = true;
    performance.mark('careermap:start-map');
    const hadFocus = document.activeElement === startBtn;
    startBtn.textContent = 'Loading the map';
    startBtn.setAttribute('aria-disabled', 'true');
    els.map.setAttribute('aria-busy', 'true');
    try {
      const [maplibregl, { createMap }] = await Promise.all([whenMapLibre().then((m) => {
        performance.mark('careermap:maplibre');
        // Start the worker threads before the map constructor occupies the main thread.
        if (typeof m.prewarm === 'function') m.prewarm();
        return m;
      }), mapModule(), loadCss(LIVE_CSS)]);
      mapCtl = createMap(els.map, index, maplibregl, {
        getPadding: padding,
        tone,
        onHome: () => router.go({ level: 'national' }),
        onPick(target, current) {
          const cur = current || { level: 'national' };
          if (target.kind === 'housing') { panel.selectSite(target.id); return; }
          if (target.kind === 'venue') { router.go({ level: 'events', venueId: target.id }); return; }
          if (target.kind === 'zone') { router.go({ level: 'kite', zoneId: target.id }); return; }
          if (target.kind === 'kevent') { router.go({ level: 'kite', kiteEventId: target.id }); return; }
          if (target.kind === 'kpin') { router.go({ level: 'kite', pinId: target.id }); return; }
          if (target.kind === 'izone') { router.go({ level: 'kite', idealId: target.id }); return; }
          if (target.kind === 'park') { router.go({ level: 'park', parkResortId: target.id }); return; }
          if (target.kind === 'offsnow') { router.go({ level: 'park', offsnowId: target.id }); return; }
          if (target.kind === 'club') { router.go({ level: 'park', clubId: target.id }); return; }
          if (target.kind === 'state') {
            if (cur.stateCode === target.id && cur.level === 'state') return;
            router.go({ level: 'state', stateCode: target.id });
          } else if (target.kind === 'cluster') {
            const c = index.clusters.get(target.id);
            const st = cur.stateCode && c.states.includes(cur.stateCode) ? cur.stateCode : c.states[0];
            router.go({ level: 'cluster', stateCode: st, clusterId: c.id });
          } else {
            const r = index.resorts.get(target.id);
            const c = index.clusters.get(r.cluster_id);
            if (!c) return;
            const st = cur.stateCode && c.states.includes(cur.stateCode) ? cur.stateCode
              : (c.states.includes(r.state) ? r.state : c.states[0]);
            router.go({ level: 'resort', stateCode: st, clusterId: c.id, resortId: r.id });
          }
        },
      });
    } catch (err) {
      console.warn('[map] map unavailable, showing list view:', err.message);
      startBtn.remove();
      els.map.classList.remove('map-waiting');
      els.map.removeAttribute('aria-busy');
      els.map.append(h('p', { class: 'map-fallback' }, 'The interactive map needs WebGL. The list view shows every resort.'));
      dropPreview();
      setListView(true);
      return null;
    }

    state.mapCtl = mapCtl;
    if (eventsMode) mapCtl.setMode('events');
    if (eventsApi && eventsApi.loaded) eventsApi.attachMap(mapCtl);
    if (jetApi && jetApi.loaded) jetApi.attachMap(mapCtl);
    if (kiteApi && kiteApi.loaded) kiteApi.attachMap(mapCtl);
    if (parkApi && parkApi.loaded) parkApi.attachMap(mapCtl);
    if (isFiltered(filter)) mapCtl.setFilter(filter, onlyIds(filter));
    if (index.hiringIds) mapCtl.setHiring(index.hiringIds);
    if (detailFor) applyDetail();
    if (trailFor) setTrailControl(trailFor);
    if (router.current) mapCtl.show(router.current, { animate: false });

    mapCtl.whenReady(() => {
      performance.mark('careermap:map');
      dropPreview();
      startBtn.remove();
      els.map.classList.remove('map-waiting');
      els.map.removeAttribute('aria-busy');
      announce('The map is ready. Drag to pan and use the zoom buttons or the plus and minus keys.');
      if (hadFocus || document.activeElement === document.body) mapCtl.map.getCanvas().focus({ preventScroll: true });
      // Off the critical path: full data, the recolor control, then state outlines.
      loadDetails();
      if (els.recolor) {
        import('./recolor.js').then(({ createRecolor }) => createRecolor(els.recolor, index, { onChange: (r) => mapCtl.setRecolor(r), announce, legendRoot: els.heatLegend }))
          .then(() => { if (jetApi) jetApi.reveal(); }) // Color by pushes the Jet stream box down
          .catch((err) => console.warn('[map] recolor', err.message));
      }
      idle(() => loadStateOutlines(index).then((fc) => {
        if (fc) mapCtl.setStates(fc);
        state.statesReady = true;
      }));
    });
    return mapCtl;
  }
}

main();
