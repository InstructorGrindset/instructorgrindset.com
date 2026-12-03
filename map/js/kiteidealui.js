// Ideal snowkite zones in the Snowkite box (docs/map/SNOWKITE.md "Ideal zones (phase 25)"; ROADMAP item 25). kite.js
// builds this group when snowkite.json names an `ideal` block: one checkbox for each list (Flat ice, Flat land,
// Freeride, all off by default) and a tier choice (Outstanding, or Outstanding and good). kiteideal.js and
// snowkite_ideal.json load the first time a list is turned on or a ?ideal= or ?izone= link asks; the file of the wider
// tier loads only when that tier is chosen. The lists and tier on stay in the address bar (router.js idealState).
import { idealState, setIdealState } from './router.js';
import { h, plural, fmtInt } from './ui.js';

const swatch = (list, second = false) => h('span', { class: `kite-ideal-swatch is-${list.shape}${second ? ' is-second' : ''}`, style: `--c:${list.color}`, 'aria-hidden': 'true' });

/**
 * host: { head (snowkite.json `ideal`), monthOrder, stateName(code), zoneById, zoneHref(zone), layerHref(), crumbs(items),
 * current(), announce(text), onChange() (address bar and picture), showView(view) (render a view again once its zone
 * is in), shown() (the Snowkite layer is on and visible), map() (the MapLibre map once the layer is on it, or null) }.
 */
export function createIdealGroup(host) {
  const { head } = host;
  const css = new URL('../css/kiteideal.css', import.meta.url).href;
  if (!document.querySelector(`link[href="${css}"]`)) document.head.append(h('link', { rel: 'stylesheet', href: css }));
  const tierIds = head.tiers.map((t) => t.id);
  const lists = new Set();
  let wide = false;          // false: the first tier only; true: every tier
  let ideal = null;          // kiteideal.js createIdeal(), once loaded
  let mod = null;            // the kiteideal.js module
  let loading = null;
  let failed = null;         // 'missing' | 'failed' after a load that went wrong
  let attachedTo = null;
  let before;
  const tiers = () => (wide ? tierIds : tierIds.slice(0, 1));
  const listById = new Map(head.lists.map((l) => [l.id, l]));

  // ── The group in the box ──
  const status = h('p', { class: 'kite-ideal-status', role: 'status' });
  const listSlot = h('div', { class: 'kite-ideal-list' });
  const countOf = (l) => tiers().reduce((n, t) => n + (l.counts[t] || 0), 0);
  const boxes = head.lists.map((l) => {
    const id = `kite-ideal-${l.id}`;
    const input = h('input', { type: 'checkbox', id, dataset: { idealList: l.id } });
    input.addEventListener('change', () => { if (input.checked) lists.add(l.id); else lists.delete(l.id); apply({ say: true }); });
    const n = h('span', { class: 'kite-n' });
    return { l, input, n, el: h('label', { class: 'lp-opt lp-checkbox kite-opt', for: id }, input, swatch(l), h('span', { class: 'lp-text' }, l.label), n) };
  });
  const tierName = 'kite-ideal-tier';
  const tierLabel = (i) => (i === 0 ? head.tiers[0].label : head.tiers.slice(0, i + 1).map((t, k) => (k ? t.label.toLowerCase() : t.label)).join(' and '));
  const radios = head.tiers.slice(0, 2).map((t, i) => {
    const id = `kite-ideal-tier-${t.id}`;
    const input = h('input', { type: 'radio', name: tierName, id, value: t.id, checked: i === 0 });
    input.addEventListener('change', () => { if (input.checked) { wide = i > 0; apply({ say: true }); } });
    return { input, el: h('label', { class: 'lp-opt lp-radio kite-opt', for: id }, input, h('span', { class: 'lp-text' }, tierLabel(i))) };
  });
  const el = h('fieldset', { class: 'lp-group kite-ideal-group' },
    h('legend', { class: 'lp-legend' }, 'Ideal zones (computed)'),
    boxes.map((b) => b.el),
    radios.length > 1 ? h('fieldset', { class: 'lp-group kite-ideal-tiers' }, h('legend', { class: 'lp-legend' }, 'Tier'), radios.map((r) => r.el)) : null,
    h('p', { class: 'kite-ideal-note' }, 'Computed estimates from wind, snow, terrain and access data.'),
    status, listSlot);

  function syncInputs() {
    for (const b of boxes) { b.input.checked = lists.has(b.l.id); b.n.textContent = fmtInt(countOf(b.l)); }
    radios.forEach((r, i) => { r.input.checked = (i > 0) === wide; });
  }
  function statusText() {
    if (!lists.size) return '';
    if (failed) return failed === 'missing' ? 'The ideal zones arrive with the next data build.' : 'The ideal zones could not load. Try again.';
    if (!ideal || loading) return 'Loading the ideal zones.';
    const n = ideal.shown.length;
    return `${plural(n, 'ideal zone', 'ideal zones')} on the map. ${wide ? 'Outstanding and good tiers.' : 'Outstanding tier.'}`;
  }
  function renderBox() {
    syncInputs();
    status.textContent = statusText();
    listSlot.replaceChildren(...(ideal && !loading && lists.size ? [ideal.listBox()].filter(Boolean) : []));
  }

  // ── Loading and state ──
  function ensure() {
    if (ideal) return Promise.resolve(ideal);
    return (loading ||= import('./kiteideal.js').then((m) => {
      mod = m;
      ideal = m.createIdeal({ head, monthOrder: host.monthOrder, stateName: host.stateName, zoneById: host.zoneById, zoneHref: host.zoneHref,
        layerHref: host.layerHref, crumbs: host.crumbs, current: host.current });
      loading = null;
      attach();
      return ideal;
    }).catch((err) => { loading = null; console.warn('[map] ideal zones', err.message); failed = 'failed'; renderBox(); return null; }));
  }
  /** Load what the lists and tier on need, then draw. */
  async function apply({ say = false } = {}) {
    setIdealState([...lists], wide ? tierIds[1] : '');
    host.onChange();
    renderBox();
    if (!lists.size) {
      if (ideal) { ideal.setShown([], tiers()); refreshMap(); renderBox(); }
      if (say) host.announce('Ideal zones off.');
      return;
    }
    const api = await ensure();
    if (!api) return;
    const err = await api.load(tiers());
    failed = err;
    api.setShown([...lists], tiers());
    refreshMap();
    renderBox();
    host.onChange();
    if (say) host.announce(statusText());
  }

  // ── The WebGL map ──
  function attach() {
    const map = host.map();
    if (!ideal || !map || attachedTo === map) return;
    attachedTo = map;
    ideal.attach(map, before);
  }
  function refreshMap() {
    attach();
    if (ideal && attachedTo) ideal.refreshMap(host.shown());
  }

  // ── A link to one zone (?izone=) ──
  let finding = null;
  const missing = new Set();  // ids looked up in every file and absent: asked once, so a redraw never asks again
  function open(view) {
    if (finding === view.idealId || missing.has(view.idealId)) return;
    finding = view.idealId;
    ensure().then((api) => (api ? api.find(view.idealId) : null)).then((z) => {
      finding = null;
      if (!z && ideal && ideal.loadedFiles.length >= tierIds.length) missing.add(view.idealId);
      if (z && ideal) {
        // Turn on the list and tier that show it, so its mark stands on the map.
        const best = mod.bestEntry(z, tierIds);
        if (best && !ideal.shown.some((s) => s.zone.id === z.id)) {
          lists.add(best.list);
          if (best.t > 0) wide = true;
        }
      }
      return apply();
    }).then(() => { const cur = host.current(); if (cur && cur.idealId === view.idealId) host.showView(cur); });
  }

  // Start from the address bar.
  {
    const st = idealState();
    for (const id of st.lists) if (listById.has(id)) lists.add(id);
    wide = Boolean(st.tier) && tierIds.indexOf(st.tier) > 0;
    syncInputs();
    if (lists.size) apply();
  }

  return {
    el,
    /** kite.js setupMap: the layer id the ideal layers go under. */
    attachMap(beforeId) { before = beforeId; attach(); refreshMap(); },
    refreshMap,
    pick(boxPx) { const t = ideal && attachedTo ? ideal.pick(boxPx) : null; return t ? { ...t, kind: 'izone' } : null; },
    pickOutline(lng, lat) { const t = ideal && attachedTo ? ideal.pickOutline(lng, lat) : null; return t ? { ...t, kind: 'izone' } : null; },
    drawPreview(cam, px, over, under, curId) { if (ideal && host.shown()) ideal.drawPreview(cam, px, over, under, curId); },
    select(view) {
      const id = view && view.level === 'kite' ? view.idealId : null;
      if (ideal) ideal.select(id && ideal.has(id) ? id : null);
      for (const a of listSlot.querySelectorAll('[aria-current]')) a.removeAttribute('aria-current');
      const a = id ? listSlot.querySelector(`li[data-izone="${CSS.escape(id)}"] a`) : null;
      if (a) a.setAttribute('aria-current', 'page');
      if (id && !(ideal && ideal.has(id))) open(view);
    },
    zone(id) { return ideal ? ideal.get(id) : null; },
    renderPanel(view, kit) {
      const z = ideal ? ideal.get(view.idealId) : null;
      if (z && ideal.meta) return ideal.panel(z, kit);
      const lost = missing.has(view.idealId) || (!finding && !loading && ideal && ideal.loadedFiles.length >= tierIds.length);
      return [
        host.crumbs([{ label: 'United States', href: host.layerHref() }, { label: 'Snowkite zones', href: host.layerHref() }]),
        h('span', { class: 'eyebrow' }, 'Ideal snowkite zone, computed'),
        h('h2', { id: 'panel-heading', tabindex: '-1' }, lost ? 'Ideal zone missing' : 'Loading the ideal zone'),
        lost ? h('p', { class: 'notice', role: 'note' }, 'That ideal zone is missing from this build. The Snowkite layer is on.') : h('p', { class: 'loading' }, 'Loading the ideal zone'),
      ];
    },
    frame(view) { const z = ideal && view.idealId ? ideal.get(view.idealId) : null; return z ? ideal.frame(z) : null; },
    point(view) { const z = ideal && view.idealId ? ideal.get(view.idealId) : null; return z ? { lat: z.lat, lon: z.lon, precision: 'spot' } : null; },
    /** Legend items for the lists on the map. */
    legendItems() {
      if (!ideal || !lists.size || !ideal.shown.length) return [];
      return head.lists.filter((l) => lists.has(l.id)).map((l) => h('li', { class: 'ml-kite-ideal' }, swatch(l), `${l.label}, computed`));
    },
    get lists() { return [...lists]; },
    get wide() { return wide; },
    get api() { return ideal; },
  };
}
