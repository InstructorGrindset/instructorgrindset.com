// Ideal snowkite zones (docs/map/SNOWKITE.md "Ideal zones (phase 25)"; ROADMAP item 25): zones a model computes from
// wind, snow, terrain and access data, ranked in three lists (flat ice, flat land, freeride). kite.js loads this
// module and data/build/snowkite_ideal.json the first time a list in the "Ideal zones (computed)" group is turned on,
// or with a ?ideal= or ?izone= link; the file of the wider tier loads only when that tier is asked for. Every value
// here is an estimate: the panel says so in each block, with the date and the sources of the terrain files. The marks
// are hollow shapes, one shape and color for each list, apart from the kite marks of the established zones and the
// pink video pins. Outlines draw through kite.js drawOutlineSet. The page states no rule about any land.
import { config } from './config.js';
import { schemas } from './data.js';
import { hrefFor } from './router.js';
import { h, plural, fmtInt, fmt1, monthShort, formatIsoDate } from './ui.js';
import { drawOutlineSet, outlineFrame, pointInRings, ringsBounds, formatMonths, OUTLINE_STYLE } from './kite.js';

const SRC = 'kite-ideal';
const OUTLINES = 'kite-ideal-outlines';
export const IDEAL_LAYERS = [`${OUTLINES}-fill`, `${OUTLINES}-line`, `${OUTLINES}-sel-fill`, `${OUTLINES}-sel-line`, 'kite-ideal-halo', 'kite-ideal-2', 'kite-ideal'];
/** The mark layers: the first tier always draws; the second gives way where marks crowd, so the national view stays light. */
const MARKS = ['kite-ideal', 'kite-ideal-2'];
/** The standing caution of every ideal zone panel. */
export const CAUTION = 'A computed estimate from wind, snow, terrain and access data. Check ice thickness, avalanche conditions and land rules on site.';
const COMPASS = { N: 'north', NE: 'northeast', E: 'east', SE: 'southeast', S: 'south', SW: 'southwest', W: 'west', NW: 'northwest' };
const INPUTS = [['wind', 'Wind'], ['surface', 'Surface'], ['terrain', 'Terrain'], ['access', 'Access'], ['season', 'Season']];
const FT = 3.28084;
const MI = 0.621371;
/** The dashed, fainter look of a computed outline (kite.js OUTLINE_STYLE holds the rest). */
const IDEAL_OUTLINE = { fill: 0.09, selectedFill: 0.24, lineOpacity: 0.9, dash: [3, 2] };

// ── Transforms (pure; tests/map/browser_test.mjs idealChecks imports them) ──

/**
 * The list entry a zone shows under: among its lists that are on (`lists`, a Set) and ranked in a tier of `tiers`
 * (ids, best first), the best tier, then the best rank. Null: the zone is not shown.
 */
export function idealHit(zone, lists, tiers) {
  let best = null;
  for (const [list, e] of Object.entries(zone.lists)) {
    const t = tiers.indexOf(e.tier);
    if (t < 0 || !lists.has(list)) continue;
    if (!best || t < best.t || (t === best.t && e.rank < best.rank)) best = { list, t, tier: e.tier, rank: e.rank, score: e.score };
  }
  return best;
}

/** The entry that turns a zone on when a link opens it: its best tier, then its best rank, whatever is on. */
export function bestEntry(zone, tiers) {
  return idealHit(zone, new Set(Object.keys(zone.lists)), tiers);
}

/** A month's kite size in words: [9.8, 13.3] is "9.8 to 13.3 m²", "light" the largest kites, null no estimate. */
export function kiteText(v) {
  if (v == null) return null;
  if (v === 'light') return 'Largest kites, light wind';
  if (typeof v === 'string') return v;
  return v[0] === v[1] ? `${fmt1(v[0])} m²` : `${fmt1(v[0])} to ${fmt1(v[1])} m²`;
}

/** Feet from metres, to the nearest 10. */
export const feet = (m) => Math.round((m * FT) / 10) * 10;

/** "12 km (7.5 mi)". */
export const kmText = (km) => `${fmt1(km)} km (${fmt1(km * MI)} mi)`;

/**
 * One row for each month with an estimate: { month, inSeason, usable (0 to 1), from, kite, kiteFace }. A zone whose
 * wind direction never leaves the prevailing one has no `from` list; a row of all light wind is the word "light".
 */
export function monthRows(zone, months) {
  const cell = (row, i) => (row == null ? null : typeof row === 'string' ? row : row[i]);
  return months.map((month, i) => {
    const usable = zone.wind.usable[i];
    if (usable == null) return null;
    return { month, inSeason: zone.season.includes(month), usable, from: zone.wind.from ? zone.wind.from[i] : zone.prevailing,
      kite: cell(zone.kite, i), kiteFace: cell(zone.kite_face, i) };
  }).filter(Boolean);
}

/**
 * The score block of a zone: { list, total, bars: [{ key, label, value, max }], freeride }. The list shown is the one
 * where the zone ranks best (a list with a tier before one without, then the better tier, then the better rank).
 * The Freeride list counts the freeride face in place of terrain, so its bars show the face; a zone shown under a
 * flat list that also ranks in Freeride gets `freeride`, the Freeride score and its face input. tiers: ids, best first.
 */
export function scoreBlock(zone, weights, tiers = ['outstanding', 'good']) {
  const order = (e) => (e.tier && tiers.includes(e.tier) ? tiers.indexOf(e.tier) : tiers.length);
  const [list] = Object.entries(zone.lists).sort((a, b) => order(a[1]) - order(b[1]) || a[1].rank - b[1].rank)[0];
  const free = zone.lists.freeride || null;
  const face = zone.score.face;
  const useFace = list === 'freeride' && face != null;
  const bars = INPUTS.map(([key, label]) => (key === 'terrain' && useFace
    ? { key: 'face', label: 'Terrain, freeride face', value: face, max: weights.terrain }
    : { key, label, value: zone.score[key], max: weights[key] }));
  return { list, total: zone.lists[list].score, bars,
    freeride: list !== 'freeride' && free && face != null ? { total: free.score, face, max: weights.terrain } : null };
}

/** The wind basis in plain words. */
export function windBasisText(zone, labels) {
  const st = zone.station;
  if (zone.wind_basis === 'station' && st) {
    return st.stations && st.stations > 1
      ? `Measured at ${st.stations} weather stations. The nearest is ${st.name}, ${kmText(st.km)} away.`
      : `Measured at the weather station ${st.name}, ${kmText(st.km)} away.`;
  }
  return `${labels[zone.wind_basis] || zone.wind_basis}.`;
}

/** The land note: a park unit the zone lies in or near. A note only; the page states no rule. */
export function landNoteText(note) {
  return note.relation === 'inside' ? `Inside ${note.unit}. Check the unit's rules.` : `${note.unit} is about ${fmtInt(note.km)} km away.`;
}

/** GeoJSON Points of the shown zones: { id, name, icon, sort, tip }. shown: [{ zone, hit }]. */
export function idealFeatures(shown, listLabel, tierLabel) {
  return {
    type: 'FeatureCollection',
    features: shown.map(({ zone, hit }) => ({
      type: 'Feature', geometry: { type: 'Point', coordinates: [zone.lon, zone.lat] },
      properties: { id: zone.id, name: zone.name, icon: `ki-${hit.list}-${hit.t}`, t: hit.t, sort: 1000 - hit.score,
        tip: `${zone.name}, ${zone.state}: ideal zone, ${listLabel(hit.list)}, ${tierLabel(hit.tier).toLowerCase()}. Computed estimate.` },
    })),
  };
}

/** One Polygon feature for each shown zone, in its list color. */
export function idealOutlineFeatures(shown, colorOf) {
  return {
    type: 'FeatureCollection',
    features: shown.map(({ zone, hit }) => ({
      type: 'Feature', geometry: { type: 'Polygon', coordinates: [[...zone.outline, zone.outline[0]]] },
      properties: { id: zone.id, name: zone.name, color: colorOf(hit.list), acres: zone.acres },
    })),
  };
}

// ── The marks (canvas drawn; the style has no sprite server) ──

function shapePath(ctx, shape, c, r) {
  ctx.beginPath();
  if (shape === 'square') ctx.rect(c - r * 0.86, c - r * 0.86, r * 1.72, r * 1.72);
  else if (shape === 'triangle') { ctx.moveTo(c, c - r); ctx.lineTo(c + r * 0.98, c + r * 0.74); ctx.lineTo(c - r * 0.98, c + r * 0.74); ctx.closePath(); } else ctx.arc(c, c, r, 0, Math.PI * 2);
}

/** A hollow ring, square or triangle in the list color with a dark edge; the first tier is larger and holds a dot. */
function markImage(shape, color, tierIndex, mark) {
  const ratio = 2;
  const size = mark.size_px * (tierIndex ? mark.second_tier_scale : 1);
  const stroke = mark.stroke_px * (tierIndex ? 0.85 : 1);
  const box = Math.ceil(size + 4);
  const c = document.createElement('canvas');
  c.width = box * ratio; c.height = box * ratio;
  const ctx = c.getContext('2d', { willReadFrequently: true });
  ctx.scale(ratio, ratio);
  ctx.lineJoin = 'round';
  const mid = box / 2;
  const r = size / 2 - stroke / 2;
  shapePath(ctx, shape, mid, r);
  ctx.fillStyle = 'rgba(10,10,10,0.34)'; ctx.fill();
  ctx.strokeStyle = '#0a0a0a'; ctx.lineWidth = stroke + 2; ctx.stroke();
  ctx.strokeStyle = color; ctx.lineWidth = stroke; ctx.stroke();
  if (!tierIndex) { ctx.beginPath(); ctx.arc(mid, mid + (shape === 'triangle' ? r * 0.16 : 0), 1.7, 0, Math.PI * 2); ctx.fillStyle = color; ctx.fill(); }
  const d = ctx.getImageData(0, 0, c.width, c.height);
  return { width: c.width, height: c.height, data: new Uint8Array(d.data.buffer) };
}

/** The same shape as an inline swatch for the box, the legend and the panel. */
export function idealSwatch(list, { second = false } = {}) {
  return h('span', { class: `kite-ideal-swatch is-${list.shape}${second ? ' is-second' : ''}`, style: `--c:${list.color}`, 'aria-hidden': 'true' });
}

/** The SVG path of a mark at (x, y) for the 2D picture. */
function svgShape(shape, x, y, r) {
  const f = (n) => n.toFixed(1);
  if (shape === 'square') return `M${f(x - r)} ${f(y - r)}H${f(x + r)}V${f(y + r)}H${f(x - r)}Z`;
  if (shape === 'triangle') return `M${f(x)} ${f(y - r * 1.15)}L${f(x + r * 1.12)} ${f(y + r * 0.85)}L${f(x - r * 1.12)} ${f(y + r * 0.85)}Z`;
  return `M${f(x - r)} ${f(y)}a${f(r)} ${f(r)} 0 1 0 ${f(r * 2)} 0a${f(r)} ${f(r)} 0 1 0 ${f(-r * 2)} 0Z`;
}

async function fetchFile(name) {
  let res;
  try { res = await fetch(`${config.dataBase}${name}`, { credentials: 'same-origin' }); } catch { return { error: 'failed' }; }
  if (!res.ok) return { error: res.status === 404 ? 'missing' : 'failed' };
  let raw;
  try { raw = await res.json(); } catch { return { error: 'failed' }; }
  const sch = await schemas();
  const r = sch.SnowkiteIdealFile.safeParse(raw);
  if (!r.success) { console.warn(`[map] ${name} failed validation`, r.error.issues.slice(0, 5)); return { error: 'failed' }; }
  const given = Array.isArray(raw.zones) ? raw.zones.length : 0;
  if (r.data.zones.length < given) console.warn(`[map] ${name}: ${given - r.data.zones.length} of ${given} ideal zones skipped`);
  return { file: r.data };
}

/**
 * The ideal zones. ctx: { head (snowkite.json `ideal`: lists, tiers, files, mark), monthOrder, stateName(code),
 * zoneById (the established zones), zoneHref(zone), layerHref(), crumbs(items), current() }.
 */
export function createIdeal(ctx) {
  const { head } = ctx;
  const tierIds = head.tiers.map((t) => t.id);
  const listById = new Map(head.lists.map((l) => [l.id, l]));
  const tierLabel = (id) => (head.tiers.find((t) => t.id === id) || { label: id }).label;
  const listLabel = (id) => (listById.get(id) || { label: id }).label;
  const colorOf = (id) => (listById.get(id) || { color: '#ffffff' }).color;
  const href = (z) => hrefFor({ level: 'kite', idealId: z.id });
  const byId = new Map();
  const files = new Map();     // file name -> promise of { file } | { error }
  let meta = null;             // the header of the first file in: months, weights, labels, sources, date
  let lists = new Set();
  let tiers = [tierIds[0]];
  let shown = [];
  let map = null;
  let outlineSet = null;
  let selectedId = null;

  function loadFile(name) {
    if (!files.has(name)) {
      files.set(name, fetchFile(name).then((r) => {
        if (r.error) { files.delete(name); return r; }   // a later toggle tries again
        if (!meta) meta = r.file;
        for (const z of r.file.zones) if (!byId.has(z.id)) { z.bounds = ringsBounds([z.outline]); byId.set(z.id, z); }
        return r;
      }));
    }
    return files.get(name);
  }
  const fileOf = (tier) => head.files[tier] || head.files[tierIds[0]];
  /** Load the files of these tiers (each once). Resolves to null, or 'missing' | 'failed'. */
  async function load(wanted = tiers) {
    const names = [...new Set(wanted.map(fileOf).filter(Boolean))];
    const res = await Promise.all(names.map(loadFile));
    const bad = res.find((r) => r.error);
    return bad ? bad.error : null;
  }
  /** The zone of a link: the first tier's file, then the next, until one holds it. */
  async function find(id) {
    for (const t of tierIds) {
      if (byId.has(id)) break;
      await load([t]);
    }
    return byId.get(id) || null;
  }

  function compute() {
    shown = [];
    if (!lists.size) return;
    for (const zone of byId.values()) {
      const hit = idealHit(zone, lists, tiers);
      if (hit) shown.push({ zone, hit });
    }
  }
  function setShown(nextLists, nextTiers) {
    lists = new Set(nextLists);
    tiers = nextTiers.filter((t) => tierIds.includes(t));
    compute();
  }

  // ── WebGL map ──
  function attach(m, before) {
    if (map === m) return;
    map = m;
    const empty = { type: 'FeatureCollection', features: [] };
    outlineSet = drawOutlineSet(map, OUTLINES, empty, { ...IDEAL_OUTLINE, before });
    if (!map.getSource(SRC)) map.addSource(SRC, { type: 'geojson', data: empty, promoteId: 'id' });
    for (const l of head.lists) for (let t = 0; t < tierIds.length; t++) {
      const name = `ki-${l.id}-${t}`;
      if (!map.hasImage(name)) map.addImage(name, markImage(l.shape, l.color, t, head.mark), { pixelRatio: 2 });
    }
    if (!map.getLayer('kite-ideal-halo')) {
      map.addLayer({ id: 'kite-ideal-halo', type: 'circle', source: SRC, filter: ['==', ['get', 'id'], ''],
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 3, 11, 11, 17], 'circle-color': 'rgba(0,0,0,0)', 'circle-stroke-color': config.basemap.colors.ring, 'circle-stroke-width': 2 } }, before);
    }
    // Small at the national view, where hundreds of marks share the screen. The second tier draws first and hides
    // where marks crowd (the best score is placed first); the first tier always draws, on top.
    const size = ['interpolate', ['linear'], ['zoom'], 3, 0.6, 6, 0.9, 9, 1.15, 12, 1.3];
    if (!map.getLayer('kite-ideal-2')) {
      map.addLayer({ id: 'kite-ideal-2', type: 'symbol', source: SRC, filter: ['>', ['get', 't'], 0],
        layout: { 'icon-image': ['get', 'icon'], 'icon-size': size, 'icon-allow-overlap': false, 'icon-ignore-placement': false,
          'icon-padding': 1, 'symbol-sort-key': ['get', 'sort'] } }, before);
    }
    if (!map.getLayer('kite-ideal')) {
      map.addLayer({ id: 'kite-ideal', type: 'symbol', source: SRC, filter: ['==', ['get', 't'], 0],
        layout: { 'icon-image': ['get', 'icon'], 'icon-size': size, 'icon-allow-overlap': true,
          'icon-ignore-placement': true, 'symbol-sort-key': ['get', 'sort'] } }, before);
    }
    refreshMap(false);
  }
  function refreshMap(show) {
    if (!map || !map.getSource(SRC)) return;
    const on = Boolean(show && shown.length);
    map.getSource(SRC).setData(idealFeatures(on ? shown : [], listLabel, tierLabel));
    outlineSet.setData(idealOutlineFeatures(on ? shown : [], colorOf));
    for (const id of IDEAL_LAYERS) if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');
    select(selectedId);
  }
  function select(id) {
    selectedId = id || null;
    if (!map || !map.getLayer('kite-ideal-halo')) return;
    map.setFilter('kite-ideal-halo', ['==', ['get', 'id'], selectedId || '']);
    outlineSet.setSelected(selectedId || '');
  }
  /** The mark under the pointer. The kind is 'zone' (map.js hover and click plumbing) with `ideal` set. */
  function pick(boxPx) {
    if (!map || !shown.length || !map.getLayer('kite-ideal') || map.getLayoutProperty('kite-ideal', 'visibility') === 'none') return null;
    const f = map.queryRenderedFeatures(boxPx, { layers: MARKS });
    return f.length ? { kind: 'zone', ideal: true, id: f[0].properties.id, name: f[0].properties.name, tip: f[0].properties.tip } : null;
  }
  /** A point inside an outline: the smallest zone wins. */
  function pickOutline(lng, lat) {
    if (!map || !shown.length || map.getZoom() < OUTLINE_STYLE.minzoom || map.getLayoutProperty('kite-ideal', 'visibility') === 'none') return null;
    let best = null;
    for (const { zone } of shown) {
      const [w, s, e, n] = zone.bounds;
      if (lng < w || lng > e || lat < s || lat > n || !pointInRings(lng, lat, [zone.outline])) continue;
      if (!best || zone.acres < best.acres) best = zone;
    }
    return best ? { kind: 'zone', ideal: true, id: best.id, name: best.name, tip: `${best.name}: ideal zone outline, computed estimate` } : null;
  }

  /** Marks and outlines for the 2D picture before the WebGL map starts. */
  function drawPreview(cam, px, over, under, curId) {
    const inside = (x, y) => x > -12 && y > -12 && x < cam.w + 12 && y < cam.hgt + 12;
    const k = Math.min(1.25, 0.62 + (cam.zoom - 3) * 0.1);
    for (const { zone, hit } of shown) {
      const [x, y] = px(zone.lon, zone.lat);
      if (!inside(x, y)) continue;
      const l = listById.get(hit.list);
      const sel = zone.id === curId;
      if (cam.zoom >= OUTLINE_STYLE.minzoom) {
        const d = `${zone.outline.map(([lon, lat], i) => { const [ox, oy] = px(lon, lat); return `${i ? 'L' : 'M'}${ox.toFixed(1)} ${oy.toFixed(1)}`; }).join('')}Z`;
        under.append(cam.el('path', { d, fill: l.color, 'fill-opacity': sel ? IDEAL_OUTLINE.selectedFill : IDEAL_OUTLINE.fill, stroke: l.color, 'stroke-width': sel ? 2.4 : 1.2,
          'stroke-dasharray': '4 3', 'data-ideal-outline': zone.id }));
      }
      const r = (head.mark.size_px / 2) * (hit.t ? head.mark.second_tier_scale : 1) * k;
      const d = svgShape(l.shape, x, y, r);
      over.append(cam.el('path', { d, fill: 'rgba(10,10,10,0.34)', stroke: '#0a0a0a', 'stroke-width': head.mark.stroke_px + 1.6, 'stroke-linejoin': 'round' }));
      over.append(cam.el('path', { d, fill: 'none', stroke: l.color, 'stroke-width': head.mark.stroke_px * (hit.t ? 0.8 : 1), 'stroke-linejoin': 'round', 'data-ideal': zone.id }));
    }
  }

  // ── The box: a list by state that reaches every shown zone from the keyboard ──
  function listBox() {
    if (!shown.length) return null;
    const groups = new Map();
    for (const s of shown) {
      const code = s.zone.state;
      if (!groups.has(code)) groups.set(code, { name: ctx.stateName(code), rows: [] });
      groups.get(code).rows.push(s);
    }
    const states = [...groups.values()].sort((a, b) => a.name.localeCompare(b.name));
    const cur = ctx.current();
    const curId = cur && cur.level === 'kite' ? cur.idealId : null;
    return h('details', { class: 'kite-state-box kite-ideal-box' },
      h('summary', { class: 'kite-state-name' }, h('span', null, 'Ideal zones on the map'), h('span', { class: 'kite-n' }, plural(shown.length, 'zone', 'zones'))),
      h('ol', { class: 'kite-states kite-ideal-states' }, states.map((g) => {
        g.rows.sort((a, b) => a.hit.t - b.hit.t || b.hit.score - a.hit.score);
        const ul = h('ul', { class: 'kite-zones' });
        const fill = () => {   // the rows of a state are built when it first opens: a list can hold over a thousand zones
          if (ul.childElementCount) return;
          ul.append(...g.rows.map(({ zone, hit }) => h('li', { class: 'kite-zone', dataset: { izone: zone.id } },
            idealSwatch(listById.get(hit.list), { second: hit.t > 0 }),
            h('a', { href: href(zone), 'data-nav': '', class: 'kite-zone-link', 'aria-current': zone.id === curId ? 'page' : null }, zone.name),
            h('span', { class: 'kite-meta' }, `${listLabel(hit.list)}, rank ${fmtInt(hit.rank)}, ${tierLabel(hit.tier).toLowerCase()}`))));
        };
        const open = g.rows.some((s) => s.zone.id === curId);
        const box = h('details', { class: 'kite-state-box', open },
          h('summary', { class: 'kite-state-name' }, h('span', null, g.name), h('span', { class: 'kite-n' }, plural(g.rows.length, 'zone', 'zones'))), ul);
        box.addEventListener('toggle', () => { if (box.open) fill(); });
        if (open) fill();
        return h('li', { class: 'kite-state' }, box);
      })));
  }

  // ── The panel ──
  /** The line every block ends with: a computed estimate, its date and its sources. */
  function estimateLine(kit) {
    return h('p', { class: 'fact-meta kite-ideal-est' }, kit.badge(meta.confidence), ` Computed estimate, ${formatIsoDate(meta.as_of)} · From `,
      meta.source_ids.flatMap((id, i) => [i ? ', ' : '', kit.sourceLink(id)]));
  }
  const row = (label, ...value) => h('div', { class: 'fact' }, h('dt', null, label), h('dd', null, h('span', { class: 'fact-value' }, ...value)));
  const facts = (...rows) => h('dl', { class: 'facts kite-facts kite-ideal-facts' }, rows.filter(Boolean));
  const section = (title, ...body) => h('section', { class: 'panel-section kite-section kite-ideal-section' }, h('h3', null, title), ...body);
  const lbl = (group, id) => ((meta.labels[group] || {})[id]) || id;

  function panel(z, kit) {
    const est = z.established_zone_id ? ctx.zoneById.get(z.established_zone_id) : null;
    const sb = scoreBlock(z, meta.weights, tierIds);
    const entries = Object.entries(z.lists).sort((a, b) => (tierIds.indexOf(a[1].tier) + 9) % 9 - (tierIds.indexOf(b[1].tier) + 9) % 9 || a[1].rank - b[1].rank);
    const rows = monthRows(z, meta.months);
    const hasFace = rows.some((r) => r.kiteFace != null);
    const dir = (c) => (c ? h('abbr', { title: COMPASS[c] }, c) : '');
    const [lo, mid, hi] = z.elev_m;
    const f = z.face;
    const a = z.access;
    return [
      ctx.crumbs([{ label: 'United States', href: hrefFor({ level: 'national' }) }, { label: 'Snowkite zones', href: ctx.layerHref() }, { label: z.name, href: href(z) }]),
      h('span', { class: 'eyebrow' }, 'Ideal snowkite zone, computed'),
      h('h2', { id: 'panel-heading', tabindex: '-1' }, z.name),
      h('p', { class: 'kite-tags' },
        h('span', { class: 'tier tier-b' }, ctx.stateName(z.state)),
        ...entries.filter(([, e]) => e.tier).map(([id, e]) => h('span', { class: 'tier kite-surface-tag', style: `--c:${colorOf(id)}` }, `${listLabel(id)}: ${tierLabel(e.tier)}`)),
        h('span', { class: 'tier tier-facility' }, 'Estimate')),
      h('p', { class: 'notice kite-ideal-caution', role: 'note' }, CAUTION),
      est ? h('p', { class: 'kite-eventzone kite-ideal-established' }, 'Established zone here: ', h('a', { href: ctx.zoneHref(est), 'data-nav': '' }, est.name), '.') : null,

      section('Rank and score',
        h('ul', { class: 'kite-ideal-ranks' }, entries.map(([id, e]) => h('li', { dataset: { list: id } },
          idealSwatch(listById.get(id) || { shape: 'ring', color: '#ffffff' }, { second: e.tier !== tierIds[0] }),
          h('span', { class: 'kite-ideal-rank' }, `${listLabel(id)}: rank ${fmtInt(e.rank)}${(listById.get(id) || {}).ranked ? ` of ${fmtInt(listById.get(id).ranked)}` : ''}.`,
            e.tier ? ` ${tierLabel(e.tier)}.` : '', ` Score ${fmt1(e.score)} of 100.`)))),
        h('p', { class: 'kite-ideal-total' }, `${listLabel(sb.list)} score: `, h('strong', null, `${fmt1(sb.total)} of 100`)),
        h('ul', { class: 'kite-ideal-bars' }, sb.bars.map((b) => h('li', { class: 'kite-ideal-bar', dataset: { input: b.key } },
          h('span', { class: 'kite-ideal-bar-label' }, b.label), h('span', { class: 'kite-ideal-bar-value' }, `${fmt1(b.value)} of ${fmt1(b.max)}`),
          h('span', { class: 'kite-ideal-meter', 'aria-hidden': 'true' }, h('span', { style: `width:${Math.max(0, Math.min(100, (b.value / b.max) * 100)).toFixed(1)}%` }))))),
        sb.freeride ? h('p', { class: 'fact-note kite-ideal-freeride' }, `Freeride score: ${fmt1(sb.freeride.total)} of 100. The Freeride list counts the freeride face, ${fmt1(sb.freeride.face)} of ${fmt1(sb.freeride.max)}, in place of terrain.`) : null,
        estimateLine(kit)),

      section('Wind and kite size',
        facts(
          row('Season', z.season.length ? formatMonths(z.season, ctx.monthOrder) : 'No month passes'),
          z.prevailing ? row('Prevailing wind', `From the ${COMPASS[z.prevailing]}`) : null,
          row('Wind basis', windBasisText(z, meta.labels.wind_basis || {}))),
        h('table', { class: 'kite-ideal-months' },
          h('caption', null, `Usable wind and kite size by month, for a rider of ${fmtInt(meta.rider_kg)} kg`),
          h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'Month'), h('th', { scope: 'col' }, 'Usable wind'), h('th', { scope: 'col' }, 'From'),
            h('th', { scope: 'col' }, 'Kite size'), hasFace ? h('th', { scope: 'col' }, 'Kite on the face') : null)),
          h('tbody', null, rows.map((r) => h('tr', { class: r.inSeason ? 'is-season' : null },
            h('th', { scope: 'row' }, monthShort(r.month), r.inSeason ? null : h('span', { class: 'kite-ideal-off' }, ' out of season')),
            h('td', null, `${Math.round(r.usable * 100)}%`), h('td', null, dir(r.from)), h('td', null, kiteText(r.kite) || ''),
            hasFace ? h('td', null, kiteText(r.kiteFace) || '') : null)))),
        h('p', { class: 'fact-note' }, 'Usable wind is the share of daylight hours with kite wind.'),
        estimateLine(kit)),

      section('Terrain',
        facts(
          z.classes.length ? row('Rider class', z.classes.map((c) => lbl('classes', c)).join(', ')) : null,
          row('Ground', `${lbl('surfaces', z.surface)}, ${lbl('bands', z.band).toLowerCase()}`),
          row('Area', `${fmtInt(z.acres)} acres`, z.size ? `. Size rating: ${lbl('sizes', z.size)}.` : ''),
          z.expanse_acres ? row('Connected open ground', `${fmtInt(z.expanse_acres)} acres`) : null,
          row('Elevation', `${fmtInt(feet(lo))} to ${fmtInt(feet(hi))} ft (${fmtInt(lo)} to ${fmtInt(hi)} m). Middle ${fmtInt(feet(mid))} ft.`),
          f ? row('Freeride face', `Faces ${COMPASS[f.aspect]}`) : null,
          f ? row('Face vertical', `${fmtInt(f.relief_m)} m (${fmtInt(feet(f.relief_m))} ft)`) : null,
          f ? row('Face slope', `${fmt1(f.slope_deg)} degrees`) : null,
          f ? row('Upslope wind', `${Math.round(f.upslope_share * 100)}% of the face`) : null),
        estimateLine(kit)),

      section('Access and land',
        facts(
          row('Nearest road', a.road_km < 0.05 ? 'Under 0.1 km' : kmText(a.road_km)),
          a.airport ? row('Nearest airport', `${a.airport}, ${kmText(a.airport_km)}`) : null,
          z.land_note ? row('Land note', landNoteText(z.land_note)) : null),
        estimateLine(kit)),

      h('p', { class: 'kite-back' }, h('a', { href: ctx.layerHref(), 'data-nav': '' }, 'Back to the snowkite layer')),
    ];
  }

  return {
    load, find, setShown, attach, refreshMap, select, pick, pickOutline, drawPreview, listBox, panel,
    has: (id) => byId.has(id),
    get: (id) => byId.get(id) || null,
    get shown() { return shown; },
    get meta() { return meta; },
    get loadedFiles() { return [...files.keys()]; },
    frame: (z) => outlineFrame([z.outline]),
    href,
  };
}
