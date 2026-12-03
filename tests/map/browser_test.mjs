// Browser test for the Career Map. Rerun with:
//
//   node tests/map/browser_test.mjs [screenshot_dir]
//
// 1. Serves the repository root with `python -m http.server` and drives
//    /map/?data=/tests/map/fixtures/ (synthetic fixtures) through state,
//    cluster, resort and comparison views at 1280x800 and 390x844.
// 2. Builds a throwaway site root in a temp dir (symlinks to /map/js, /map/css,
//    /map/vendor, /assets, ...; fixtures copied to its data/build), runs
//    pipeline/routes.py against it, and loads real deep link stubs.
//    Nothing is written to the repository's data/build.
// 3. Loads /map/ with the real data/build output, when present.
//
// Fails (exit 1) on any console error, page error, failed request (except the
// site wide Rooftop font that /assets/global.css references), or assertion.
import { spawn, execFileSync } from 'node:child_process';
import zlib from 'node:zlib';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
function loadPlaywright() {
  for (const p of ['playwright', '/opt/node-tools/node_modules/playwright']) {
    try { return require(p); } catch { /* next */ }
  }
  throw new Error('playwright not found; set NODE_PATH or install it');
}
const { chromium } = loadPlaywright();

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const SHOTS = path.resolve(process.argv[2] || path.join(os.tmpdir(), 'career-map-screens'));
fs.mkdirSync(SHOTS, { recursive: true });
const FIX = '/tests/map/fixtures/';
const Q = `?data=${FIX}`;

const failures = [];
const log = (...a) => console.log(...a);
function check(cond, msg) {
  if (cond) log(`  ok   ${msg}`);
  else { failures.push(msg); log(`  FAIL ${msg}`); }
}

function findChromium() {
  const base = process.env.PLAYWRIGHT_BROWSERS_PATH || '/opt/pw-browsers';
  const candidates = [path.join(base, 'chromium')];
  try {
    for (const d of fs.readdirSync(base)) {
      if (d.startsWith('chromium-')) candidates.push(path.join(base, d, 'chrome-linux', 'chrome'));
    }
  } catch { /* none */ }
  return candidates.find((p) => { try { return fs.statSync(p).isFile(); } catch { return false; } });
}

async function serve(root, port) {
  // http.server logs each request to stderr. An unread pipe fills at 64 KB and the server then blocks mid request,
  // so discard the log; the fetch loop below reports a server that fails to start.
  const proc = spawn('python3', ['-m', 'http.server', String(port), '--bind', '127.0.0.1', '--directory', root],
    { stdio: 'ignore' });
  for (let i = 0; i < 50; i++) {
    try { const r = await fetch(`http://127.0.0.1:${port}/`); if (r.ok || r.status) return proc; } catch { /* wait */ }
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error(`server on ${port} did not start`);
}

function makeStubSite() {
  const t = fs.mkdtempSync(path.join(os.tmpdir(), 'career-map-site-'));
  for (const d of ['assets', 'partials', 'images', 'tests']) fs.symlinkSync(path.join(REPO, d), path.join(t, d));
  fs.mkdirSync(path.join(t, 'map'));
  for (const d of ['js', 'css', 'vendor']) fs.symlinkSync(path.join(REPO, 'map', d), path.join(t, 'map', d));
  fs.copyFileSync(path.join(REPO, 'map', 'index.html'), path.join(t, 'map', 'index.html'));
  fs.mkdirSync(path.join(t, 'data'));
  fs.cpSync(path.join(REPO, 'tests', 'map', 'fixtures'), path.join(t, 'data', 'build'), { recursive: true });
  // A copy of the fixtures without the slim index, for the fallback path.
  fs.cpSync(path.join(REPO, 'tests', 'map', 'fixtures'), path.join(t, 'legacy-build'), { recursive: true });
  fs.rmSync(path.join(t, 'legacy-build', 'map-index.json'));
  // ... and without the precomputed heat rasters, for the snowfall fallback to the resort only surface.
  fs.rmSync(path.join(t, 'legacy-build', 'heat'), { recursive: true, force: true });
  fs.rmSync(path.join(t, 'data', 'build', 'map-index.json'), { force: true });
  const out = execFileSync('python3', [path.join(REPO, 'pipeline', 'routes.py'), '--root', t], { encoding: 'utf8' });
  log(`  ${out.trim()}`);
  // A stub left behind for a cluster that no longer exists.
  fs.mkdirSync(path.join(t, 'map', 'co', 'retired-cluster'), { recursive: true });
  fs.copyFileSync(path.join(t, 'map', 'index.html'), path.join(t, 'map', 'co', 'retired-cluster', 'index.html'));
  return t;
}

function watch(page, label, { allowFail = null } = {}) {
  const problems = [];
  const requests = [];
  page.on('console', (m) => {
    if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) problems.push(`console: ${m.text()}`);
    if (m.type() === 'warning' && /\[map\]/.test(m.text())) {
      log(`    warn ${m.text()}`);
      // MapLibre style and expression errors are bugs, not data gaps.
      if (/layers\.|does not exist|expression|Expected|Unimplemented/.test(m.text())) problems.push(`style: ${m.text()}`);
    }
  });
  page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
  page.on('request', (r) => requests.push(r.url()));
  page.on('response', (r) => {
    // Allowed: the site wide Rooftop font (missing repo wide) and definitions.json, which is optional.
    if (r.status() === 404 && /\/definitions\.json$/.test(r.url())) { log(`    note definitions.json absent at ${r.url()}`); return; }
    // The fallback test build has no slim index on purpose.
    if (r.status() === 404 && /\/legacy-build\/(map-index|heat\/snowfall|heat\/season)\.json$/.test(r.url())) return;
    // The report form test answers one send with 500 on purpose to exercise the retry.
    if (r.status() === 500 && r.url() === 'https://reports.example.test/submit') return;
    // Official map fallback tests answer some files with 404 on purpose.
    if (r.status() === 404 && allowFail && allowFail.test(r.url())) return;
    if (r.status() >= 400 && !/\/fonts\/Rooftop/.test(r.url())) problems.push(`HTTP ${r.status()} ${r.url()}`);
  });
  page.on('requestfailed', (r) => {
    if (/\/fonts\/Rooftop/.test(r.url())) return;
    // MapLibre cancels imagery tiles it no longer needs while the camera moves.
    if (/basemap\.nationalmap\.gov\//.test(r.url()) && r.failure() && r.failure().errorText === 'net::ERR_ABORTED') return;
    // The Inter web font loads after the first paint, so a test that moves on quickly can cancel its download.
    if (/^https:\/\/fonts\.gstatic\.com\//.test(r.url()) && r.failure() && r.failure().errorText === 'net::ERR_ABORTED') return;
    // So can the underlay images, which load after the first paint at idle.
    if (/\/images\/basemap\/underlay-[a-z0-9-]+\.webp$/.test(r.url()) && r.failure() && r.failure().errorText === 'net::ERR_ABORTED') return;
    // ... and reload while the PDF viewer still reads a file.
    if (allowFail && allowFail.test(r.url()) && r.failure() && r.failure().errorText === 'net::ERR_ABORTED') return;
    problems.push(`request failed ${r.url()} ${r.failure() && r.failure().errorText}`);
  });
  return {
    requests,
    assertClean() {
      check(problems.length === 0, `${label}: no console errors or failed requests${problems.length ? `\n      ${problems.join('\n      ')}` : ''}`);
      problems.length = 0;
    },
  };
}

async function ready(page, { start = true } = {}) {
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.ready, null, { timeout: 20000 });
  // The header chrome (controls.js: region menu, Link, layers sheet, tone buttons) comes alive after the first paint.
  await page.waitForFunction(() => window.__careerMap.chromeReady || window.__careerMap.error, null, { timeout: 20000 });
  // The WebGL map starts on the first click or tap (owner decision 9); most checks need it running.
  if (start && await page.evaluate(() => Boolean(window.__careerMap.startMap) && !window.__careerMap.mapStarted)) {
    await page.locator('#map-start').click();
    await page.waitForFunction(() => window.__careerMap.mapCtl || document.querySelector('.map-fallback'), null, { timeout: 20000 });
  }
}

// Counts this page's requests in flight; quiet() resolves after 500 ms with none, so leaving the page aborts nothing.
// waitForLoadState('networkidle') returns at once when the page went idle before a later click started new loads.
function trackInflight(page) {
  let n = 0;
  page.on('request', () => { n += 1; });
  for (const ev of ['requestfinished', 'requestfailed']) page.on(ev, () => { n -= 1; });
  return async () => { for (let quiet = 0; quiet < 5;) { await page.waitForTimeout(100); quiet = n <= 0 ? quiet + 1 : 0; } };
}

async function mapIdle(page) {
  // State outlines load after the map is interactive (Phase 8 performance); wait for them too.
  await page.waitForFunction(() => !window.__careerMap || !window.__careerMap.mapCtl || window.__careerMap.statesReady, null, { timeout: 15000 });
  await page.waitForFunction(() => {
    const m = window.__careerMap && window.__careerMap.mapCtl && window.__careerMap.mapCtl.map;
    return !m || (m.loaded() && !m.isMoving());
  }, null, { timeout: 15000 });
  await page.waitForTimeout(250);
}

// The panel heading shows in uppercase (CSS text-transform), so checks read its text content.
const heading = async (page) => (await page.locator('#panel-heading').textContent()).trim();
const shot = (page, name) => page.screenshot({ path: path.join(SHOTS, name) });

async function clickMapAt(page, lngLat) {
  const pt = await page.evaluate((ll) => {
    const m = window.__careerMap.mapCtl.map;
    const p = m.project(ll);
    const r = m.getContainer().getBoundingClientRect();
    return { x: r.left + p.x, y: r.top + p.y };
  }, lngLat);
  await page.mouse.click(pt.x, pt.y);
}

// Official trail map files for the dialog tests (map/js/officialmap.js). Made here at run time, so no image is
// committed and nothing loads from the network: a 1600 x 1000 synthetic PNG and a one page PDF.
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; }
  return t;
})();
function crc32(buf) { let c = 0xffffffff; for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; }
function fixturePng(w = 1600, hgt = 1000) {
  const row = w * 3 + 1;
  const raw = Buffer.alloc(row * hgt);
  for (let y = 0; y < hgt; y++) {
    for (let x = 0; x < w; x++) {
      const o = y * row + 1 + x * 3;
      const grid = x % 100 < 3 || y % 100 < 3;
      raw[o] = grid ? 40 : 200 + ((x * 55) / w) | 0; raw[o + 1] = grid ? 60 : 210 + ((y * 45) / hgt) | 0; raw[o + 2] = grid ? 90 : 235;
    }
  }
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const td = Buffer.concat([Buffer.from(type, 'ascii'), data]);
    const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(td));
    return Buffer.concat([len, td, crc]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(hgt, 4); ihdr[8] = 8; ihdr[9] = 2; // 8 bit RGB
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk('IHDR', ihdr),
    chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
}
function fixturePdf() {
  const objs = ['<</Type/Catalog/Pages 2 0 R>>', '<</Type/Pages/Kids[3 0 R]/Count 1>>',
    '<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 396]/Contents 4 0 R>>'];
  const stream = 'BT /F1 24 Tf 72 300 Td (Synthetic test map) Tj ET';
  let out = '%PDF-1.4\n';
  const offs = [];
  objs.forEach((o, i) => { offs.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  offs.push(out.length); out += `4 0 obj\n<</Length ${stream.length}>>\nstream\n${stream}\nendstream\nendobj\n`;
  const xref = out.length;
  out += `xref\n0 5\n0000000000 65535 f \n${offs.map((o) => `${String(o).padStart(10, '0')} 00000 n \n`).join('')}`;
  out += `trailer\n<</Size 5/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, 'latin1');
}
const FIXTURE_FILES = { png: null, pdf: null };
const servedMaps = new WeakMap(); // page -> { referers: [], missing: Set }
/** Answer every official map file request (an image or PDF off this host) locally; urls in missing get a 404. */
async function serveOfficialMaps(page) {
  if (servedMaps.has(page)) return servedMaps.get(page);
  const st = { referers: [], requested: [], missing: new Set() };
  servedMaps.set(page, st);
  await page.route((u) => u.hostname !== '127.0.0.1' && /\.(pdf|png|jpe?g|webp)$/i.test(u.pathname), (route) => {
    const req = route.request();
    st.requested.push(req.url());
    st.referers.push(req.headers().referer || null);
    if (st.missing.has(req.url())) return route.fulfill({ status: 404, contentType: 'text/plain', body: 'not found' });
    const pdf = /\.pdf$/i.test(new URL(req.url()).pathname);
    if (pdf) FIXTURE_FILES.pdf ||= fixturePdf(); else FIXTURE_FILES.png ||= fixturePng();
    return route.fulfill({ status: 200, contentType: pdf ? 'application/pdf' : 'image/png', body: pdf ? FIXTURE_FILES.pdf : FIXTURE_FILES.png });
  });
  return st;
}
const AXE_SRC = (() => {
  try { return fs.readFileSync(require.resolve('axe-core/axe.min.js', { paths: [path.join(REPO, 'tests', 'map')] }), 'utf8'); } catch { return null; }
})();
async function axeCheck(page, label) {
  if (!AXE_SRC) { log(`  skip axe ${label}: run (cd tests/map && npm install) for axe-core`); return; }
  if (!(await page.evaluate(() => Boolean(window.axe)))) await page.addScriptTag({ content: AXE_SRC });
  const res = await page.evaluate(async () => (await window.axe.run(document, { resultTypes: ['violations'], runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'best-practice'] } }))
    .violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`));
  check(res.length === 0, `axe ${label}: ${res.length} violations${res.length ? `\n      ${res.join('\n      ')}` : ''}`);
}

// Official map tab (Alpha Peak's image): opens first, zoom and pan by buttons, wheel, drag, pinch and keys, the
// credit and links, the tabs from the keyboard, axe, and nothing loaded before the dialog opens.
async function officialImageChecks(page, label, { phone = false, shotName = null } = {}) {
  const st = await serveOfficialMaps(page);
  const imageUrl = 'https://example.com/fixture/alpha-peak-trail-map-2025-26.png';
  check(!st.requested.includes(imageUrl) && await page.locator('dialog.trailmap-dialog img, .tmo-viewer').count() === 0,
    `${label}: nothing of the official map loads before the dialog opens`);
  const opener = page.locator('#panel-content button', { hasText: 'Open the trail map' });
  await opener.click();
  const dlg = page.locator('dialog.trailmap-dialog');
  await page.waitForFunction(() => { const t = window.__careerMap.trail; return t && t.viewer && t.viewer.state().ready; }, null, { timeout: 10000 });
  const tabs = await dlg.locator('[role="tab"]').evaluateAll((els) => els.map((e) => [e.textContent, e.getAttribute('aria-selected'), e.hidden]));
  check(JSON.stringify(tabs) === JSON.stringify([['Official map', 'true', false], ['Interactive', 'false', false]]),
    `${label}: the dialog opens on the Official map tab with Interactive beside it (${JSON.stringify(tabs)})`);
  check(await page.evaluate(() => !window.__careerMap.trail.map), `${label}: the interactive map waits for its tab`);
  const img = dlg.locator('.tmo-img');
  const attrs = await img.evaluate((el) => ({ src: el.getAttribute('src'), loading: el.getAttribute('loading'), ref: el.getAttribute('referrerpolicy'), alt: el.alt }));
  check(attrs.src === imageUrl && attrs.loading === 'lazy' && attrs.ref === 'no-referrer' && attrs.alt === 'Official trail map of Alpha Peak',
    `${label}: the image loads from the resort's server, lazy, with no referrer (${JSON.stringify(attrs)})`);
  check(st.referers.length >= 1 && st.referers.every((r) => r === null), `${label}: the map request sends no Referer`);
  const credit = await dlg.locator('.tmo-credit').innerText();
  check(credit.startsWith('Trail map © Alpha Peak') && await dlg.locator('.tmo-credit a', { hasText: 'Trail map page on Alpha Peak' }).getAttribute('href') === 'https://example.com/fixture/alpha-peak/trail-map'
    && await dlg.locator('a.tmo-full').innerText() === 'View full size on Alpha Peak' && await dlg.locator('a.tmo-full').getAttribute('href') === imageUrl
    && await dlg.locator('a.tmo-full').getAttribute('target') === '_blank', `${label}: credit line, resort page link and View full size on Alpha Peak (${credit})`);
  const state = () => page.evaluate(() => window.__careerMap.trail.viewer.state());
  const s0 = await state();
  check(s0.scale === s0.fit && s0.fit > 0, `${label}: the map starts fitted to the frame (scale ${s0.fit.toFixed(3)})`);
  check(await dlg.locator('.tmo-btn[aria-label="Zoom out"]').isDisabled(), `${label}: Zoom out is off at the fitted view`);
  await dlg.locator('.tmo-btn[aria-label="Zoom in"]').click();
  const s1 = await state();
  check(Math.abs(s1.scale / s0.fit - 1.5) < 1e-6, `${label}: the plus button zooms in`);
  await dlg.locator('.tmo-btn[aria-label="Zoom out"]').click();
  check(Math.abs((await state()).scale - s0.fit) < 1e-6, `${label}: the minus button zooms out`);
  const vp = await dlg.locator('.tmo-viewport').boundingBox();
  const cx = vp.x + vp.width / 2; const cy = vp.y + vp.height / 2;
  if (!phone) {
    await page.mouse.move(cx, cy);
    await page.mouse.wheel(0, -400);
    await page.waitForTimeout(100);
    const sw = await state();
    check(sw.scale > s0.fit * 1.3, `${label}: the mouse wheel zooms in (${(sw.scale / s0.fit).toFixed(2)}x)`);
    await page.mouse.down();
    await page.mouse.move(cx + 80, cy + 40, { steps: 4 });
    await page.mouse.up();
    const sd = await state();
    check(Math.abs(sd.x - sw.x - 80) < 1.5 && Math.abs(sd.y - sw.y - 40) < 1.5, `${label}: dragging pans the map`);
  }
  // Pinch: two pointers move apart.
  await dlg.locator('.tmo-btn[aria-label="Reset the view"]').click();
  const sp0 = await state();
  await page.evaluate(({ cx: x, cy: y }) => {
    const el = document.querySelector('.tmo-viewport');
    const ev = (type, id, px) => el.dispatchEvent(new PointerEvent(type, { pointerId: id, pointerType: 'touch', isPrimary: id === 1, clientX: px, clientY: y, bubbles: true }));
    ev('pointerdown', 1, x - 50); ev('pointerdown', 2, x + 50);
    ev('pointermove', 2, x + 100); ev('pointermove', 1, x - 100);
    ev('pointerup', 1, x - 100); ev('pointerup', 2, x + 100);
  }, { cx, cy });
  const sp1 = await state();
  check(sp1.scale / sp0.scale > 1.9 && sp1.scale / sp0.scale < 2.1, `${label}: pinching zooms (${(sp1.scale / sp0.scale).toFixed(2)}x)`);
  // Keyboard on the map: + zooms, arrows pan, 0 resets.
  await dlg.locator('.tmo-viewport').focus();
  await page.keyboard.press('0');
  await page.keyboard.press('+');
  const sk0 = await state();
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowDown');
  const sk1 = await state();
  // On a phone the zoomed map can still be shorter than the frame; it then stays centered vertically.
  check(sk0.scale > s0.fit && sk1.x < sk0.x && (phone ? sk1.y <= sk0.y : sk1.y < sk0.y), `${label}: the plus and arrow keys zoom and pan`);
  await page.keyboard.press('-');
  await page.keyboard.press('0');
  check(Math.abs((await state()).scale - s0.fit) < 1e-6, `${label}: 0 resets the view`);
  if (shotName) await page.screenshot({ path: path.join(SHOTS, shotName) });
  await axeCheck(page, `${label} dialog on the Official map tab`);
  // Tabs from the keyboard: Right goes to Interactive (its map then loads), Left comes back.
  await dlg.locator('#trailmap-tab-official').focus();
  await page.keyboard.press('ArrowRight');
  const onInt = await page.evaluate(() => ({ sel: document.querySelector('#trailmap-tab-interactive').getAttribute('aria-selected'), focus: document.activeElement.id,
    off: document.querySelector('#trailmap-panel-official').hidden, int: document.querySelector('#trailmap-panel-interactive').hidden }));
  check(onInt.sel === 'true' && onInt.focus === 'trailmap-tab-interactive' && onInt.off && !onInt.int, `${label}: Right arrow selects the Interactive tab`);
  await page.waitForFunction(() => { const t = window.__careerMap.trail; return t && t.map && t.map.loaded() && t.map.getLayer('tm-run'); }, null, { timeout: 20000 });
  check(true, `${label}: the Interactive tab loads the OpenSkiMap map`);
  await axeCheck(page, `${label} dialog on the Interactive tab`);
  await page.keyboard.press('ArrowLeft');
  check(await page.evaluate(() => document.querySelector('#trailmap-tab-official').getAttribute('aria-selected') === 'true' && !document.querySelector('#trailmap-panel-official').hidden),
    `${label}: Left arrow returns to the Official map`);
  await page.keyboard.press('End');
  await page.keyboard.press('Home');
  check(await page.evaluate(() => document.activeElement.id === 'trailmap-tab-official'), `${label}: Home and End move between the tabs`);
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  check(!(await dlg.evaluate((d) => d.open)) && await opener.evaluate((el) => el === document.activeElement), `${label}: Escape closes it and focus returns`);
}

// Failures: an image that does not load and a PDF fall back with a short note; PDFs show in an <object>.
async function officialFallbackChecks(browser, stubBase) {
  log('\nOfficial trail map fallbacks (stub site, files served by the test)');
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const w = watch(page, 'official map fallbacks', { allowFail: /\/fixture\/(alpha-peak-trail-map-2025-26\.png|kilo-notch-trail-map\.pdf)$/ });
  const st = await serveOfficialMaps(page);
  st.missing.add('https://example.com/fixture/alpha-peak-trail-map-2025-26.png');
  await page.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  await ready(page);
  await page.locator('#panel-content button', { hasText: 'Open the trail map' }).click();
  const dlg = page.locator('dialog.trailmap-dialog');
  await page.waitForFunction(() => { const t = window.__careerMap.trail; return t && t.tab === 'interactive' && t.map && t.map.loaded(); }, null, { timeout: 20000 });
  const note = await dlg.locator('.trailmap-note').innerText();
  check(note.startsWith('The official trail map could not load from Alpha Peak. Showing the interactive map.')
    && await dlg.locator('.trailmap-note a').getAttribute('href') === 'https://example.com/fixture/alpha-peak-trail-map-2025-26.png',
  `image that fails: the dialog falls back to Interactive with a note and a link (${note})`);
  await page.screenshot({ path: path.join(SHOTS, 'desktop-14c-trail-map-fallback.png') });
  await axeCheck(page, 'trail map dialog after the image failed');
  await page.keyboard.press('Escape');
  // Kilo Notch: a PDF and no OpenSkiMap drawing, so only the official map.
  await page.goto(`${stubBase}/map/vt/fixture-green-ridge/kilo-notch/`);
  await ready(page);
  check((await page.locator('#panel-content .trailmap-drawn button').textContent()).trim() === 'Open the trail map'
    && (await page.locator('#panel-content .trailmap-drawn .fact-meta').innerText()).trim() === 'Official map from Kilo Notch', 'PDF only resort: the button names the official map');
  check(await page.locator('.trailmap-ctrl').count() === 1, 'PDF only resort: the map control opens the trail map too');
  await page.locator('#panel-content button', { hasText: 'Open the trail map' }).click();
  await page.waitForSelector('dialog.trailmap-dialog object.tmo-pdf');
  const pdf = await page.evaluate(() => {
    const o = document.querySelector('dialog.trailmap-dialog object.tmo-pdf');
    return { data: o.getAttribute('data'), type: o.type, tablist: document.querySelector('.trailmap-tabs').hidden, fallback: o.querySelector('a') && o.querySelector('a').href };
  });
  check(pdf.data === 'https://example.com/fixture/kilo-notch-trail-map.pdf' && pdf.type === 'application/pdf' && pdf.tablist && pdf.fallback === pdf.data,
    `PDF: embedded in an <object> with a fallback link and no tabs (${JSON.stringify(pdf)})`);
  const loaded = await page.waitForFunction(() => document.querySelector('.tmo-status').hidden, null, { timeout: 8000 }).then(() => true).catch(() => false);
  check(loaded, 'PDF: the object reports it loaded');
  check(!(await page.locator('dialog.trailmap-dialog .tmo-foot').innerText()).includes('null')
    && await page.locator('dialog.trailmap-dialog .tmo-credit').innerText() === 'Trail map © Kilo Notch · View full size on Kilo Notch',
  'PDF: the credit names the resort and links the file once (the url is the file)');
  await page.screenshot({ path: path.join(SHOTS, 'desktop-14d-trail-map-pdf.png') });
  await axeCheck(page, 'trail map dialog with a PDF');
  await page.keyboard.press('Escape');
  // The same PDF answering 404 (a file the resort removed).
  st.missing.add('https://example.com/fixture/kilo-notch-trail-map.pdf');
  await page.reload();
  await ready(page);
  await page.locator('#panel-content button', { hasText: 'Open the trail map' }).click();
  const gone = await page.waitForFunction(() => { const s = document.querySelector('.tmo-status'); return s && !s.hidden && /could not load/.test(s.textContent) && s.textContent; }, null, { timeout: 20000 })
    .then((hd) => hd.jsonValue()).catch(() => '');
  check(gone === 'The official trail map could not load from Kilo Notch. Open it on Kilo Notch.' && await page.locator('dialog.trailmap-dialog object').count() === 0,
    `PDF that fails: a short note and a link (${gone})`);
  w.assertClean();
  await page.close();
  // A browser without a PDF viewer (most phones): no object, a note and the link instead.
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
  await ctx.addInitScript(() => Object.defineProperty(Navigator.prototype, 'pdfViewerEnabled', { get: () => false }));
  const p2 = await ctx.newPage();
  const w2 = watch(p2, 'phone without a PDF viewer');
  await serveOfficialMaps(p2);
  await p2.goto(`${stubBase}/map/vt/fixture-green-ridge/kilo-notch/`);
  await ready(p2);
  await p2.locator('#panel-content button', { hasText: 'Open the trail map' }).click();
  await p2.waitForSelector('dialog.trailmap-dialog .tmo-status a');
  const msg = await p2.locator('dialog.trailmap-dialog .tmo-status').innerText();
  check(msg === 'This browser opens PDF trail maps in a new tab. Open it on Kilo Notch.' && await p2.locator('dialog.trailmap-dialog object').count() === 0,
    `no PDF viewer: a note and the link instead of an object (${msg})`);
  w2.assertClean();
  await ctx.close();
}

// Trail map dialog (map/js/trailmap.js): open, legend, a run hover, focus trap, Escape, reopen with its last view.
async function trailMapChecks(page, label, file, { shotName, via = 'panel', phone = false, fresh = true, base: home = null } = {}) {
  const tm = JSON.parse(fs.readFileSync(file, 'utf8'));
  const opener = via === 'control' ? page.locator('.trailmap-ctrl') : page.locator('#panel-content button', { hasText: 'Open the trail map' });
  await serveOfficialMaps(page);
  await opener.waitFor({ timeout: 10000 });
  check(await opener.count() === 1, `${label}: trail map ${via === 'control' ? 'map control' : 'button'} present`);
  await opener.click();
  const dlg = page.locator('dialog.trailmap-dialog');
  // Resorts with an official map file open on it; the OpenSkiMap drawing is the Interactive tab. The dialog opens
  // after its module loads, so wait for it before choosing the tab.
  await page.waitForFunction(() => { const d = document.querySelector('dialog.trailmap-dialog'); return d && d.open && window.__careerMap.trail && window.__careerMap.trail.tab; }, null, { timeout: 20000 });
  const intTab = dlg.locator('#trailmap-tab-interactive');
  if (await intTab.isVisible() && await intTab.getAttribute('aria-selected') !== 'true') await intTab.click();
  await page.waitForFunction(() => { const t = window.__careerMap.trail; return t && t.map && t.map.loaded() && t.map.getLayer('tm-run'); }, null, { timeout: 20000 });
  await page.waitForTimeout(300);
  check(await dlg.evaluate((d) => d.open && d.matches(':modal')), `${label}: trail map opens as a modal dialog`);
  check(await page.evaluate(() => document.querySelector('dialog.trailmap-dialog').contains(document.activeElement)), `${label}: focus moves into the dialog`);
  const legend = await dlg.locator('.trailmap-legend li').allInnerTexts();
  const signs = ['Green circle', 'Blue square', 'Black diamond', 'Double black diamond', 'Terrain park'];
  check(signs.every((s2) => legend.some((t) => t.startsWith(s2))) && legend.some((t) => t.startsWith('Lift')) && legend.some((t) => t.startsWith('Base area')),
    `${label}: legend lists the trail signs, lifts and the base area`);
  const attrib = await dlg.locator('.maplibregl-ctrl-attrib-inner').innerHTML();
  check(/OpenSkiMap/.test(attrib) && /OpenStreetMap contributors/.test(attrib) && /ODbL/.test(attrib), `${label}: attribution to OpenSkiMap and OpenStreetMap contributors (ODbL)`);
  const fit = await page.evaluate((b) => { const m = window.__careerMap.trail.map; const v = m.getBounds(); return v.getWest() <= b[0] + 1e-4 && v.getEast() >= b[2] - 1e-4 && v.getSouth() <= b[1] + 1e-4 && v.getNorth() >= b[3] - 1e-4; }, tm.bounds);
  if (fresh) check(fit, `${label}: trail map fits the resort bounds`);
  // Hover (or tap) the middle of a named line run.
  // The named, rated run whose middle lies farthest from the base area marker.
  const mid = (f) => f.geometry.coordinates[Math.floor(f.geometry.coordinates.length / 2)];
  const away = (f) => (home ? Math.hypot(mid(f)[0] - home[0], mid(f)[1] - home[1]) : 0);
  const cands = tm.runs.features.filter((f) => f.geometry.type === 'LineString' && f.properties.name && f.properties.difficulty_us && f.geometry.coordinates.length >= 3);
  const run = cands.sort((a, b2) => away(b2) - away(a))[0];
  const pick = mid(run);
  const pt = await page.evaluate((ll) => { const m = window.__careerMap.trail.map; const p2 = m.project(ll); const r = m.getContainer().getBoundingClientRect(); return { x: r.left + p2.x, y: r.top + p2.y }; }, pick);
  if (phone) await page.mouse.click(pt.x, pt.y); else await page.mouse.move(pt.x, pt.y);
  await page.waitForTimeout(250);
  const tip = await dlg.locator('.trailmap-label').innerText().catch(() => '');
  check(/\. (Green circle|Blue square|Black diamond|Double black diamond|Terrain park|No rating in OpenStreetMap)$/.test(tip), `${label}: ${phone ? 'tapping' : 'hovering'} a run names it and its sign (${tip})`);
  if (shotName) await page.screenshot({ path: path.join(SHOTS, shotName) });
  // Tab stays inside the dialog.
  let inside = true;
  for (let i = 0; i < 25; i++) {
    await page.keyboard.press('Tab');
    inside = inside && await page.evaluate(() => document.querySelector('dialog.trailmap-dialog').contains(document.activeElement));
  }
  check(inside, `${label}: Tab stays inside the dialog`);
  // Change the view, close with Escape, reopen: same view, focus returns to the opener.
  const z0 = await page.evaluate(() => { const m = window.__careerMap.trail.map; m.jumpTo({ zoom: m.getZoom() + 1 }); return m.getZoom(); });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  check(!(await dlg.evaluate((d) => d.open)), `${label}: Escape closes the trail map`);
  check(await opener.evaluate((el) => el === document.activeElement), `${label}: focus returns to the ${via === 'control' ? 'map control' : 'button'}`);
  await opener.click();
  await page.waitForTimeout(250);
  const z1 = await page.evaluate(() => window.__careerMap.trail.map.getZoom());
  check(await dlg.evaluate((d) => d.open) && Math.abs(z1 - z0) < 1e-6, `${label}: reopening keeps the last view`);
  if (phone) {
    const box = await dlg.boundingBox();
    const vp = page.viewportSize();
    check(Math.abs(box.width - vp.width) <= 1 && Math.abs(box.height - vp.height) <= 1, `${label}: full screen sheet on the phone`);
  }
  await dlg.locator('.trailmap-close').click();
  await page.waitForTimeout(150);
  check(!(await dlg.evaluate((d) => d.open)) && await opener.evaluate((el) => el === document.activeElement), `${label}: the close button closes it and focus returns`);
}

// Imagery never gates readiness: tiles that hang or fail still give a working map on the dark base.
async function imageryOutage(browser, base) {
  log('\nImagery outage (tiles hang, then fail)');
  for (const mode of ['hang', 'fail']) {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    await ctx.route(/basemap\.nationalmap\.gov\//, (route) => (mode === 'fail' ? route.abort('failed') : undefined));
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.goto(`${base}/map/${Q}`);
    await ready(page);
    const t0 = Date.now();
    await page.waitForFunction(() => window.__careerMap.mapCtl && window.__careerMap.mapCtl.ready && !document.getElementById('map-start'), null, { timeout: 15000 })
      .catch(() => {});
    const st = await page.evaluate(() => {
      const c = window.__careerMap.mapCtl;
      return { ready: c.ready, button: Boolean(document.getElementById('map-start')), preview: document.querySelectorAll('.map-preview').length,
        resorts: c.map.queryRenderedFeatures({ layers: ['resorts'] }).length, mlLoaded: c.map.loaded() };
    });
    check(st.ready && !st.button && st.preview === 0 && st.resorts > 0,
      `imagery ${mode}: the map is ready in ${Date.now() - t0} ms after the click and the data layers draw (${st.resorts} resorts)`);
    if (mode === 'hang') check(!st.mlLoaded, 'imagery hang: readiness does not wait for MapLibre load (tiles still pending)');
    check(errors.length === 0, `imagery ${mode}: no page errors${errors.length ? ` (${errors.join('; ')})` : ''}`);
    if (mode === 'hang') await page.screenshot({ path: path.join(SHOTS, 'desktop-00b-imagery-hang.png') });
    await ctx.close();
  }
}

// Share of the open map area's pixels near the plain base color of the viewer's basemap tone (an empty base is
// near 1), from a screenshot: a 360 x 160 box (smaller on narrow screens) in the middle of the area left of the side
// panel and right of the layers panel, inside the lower 48 at the national view.
async function darkShare(page) {
  const { box, base } = await page.evaluate(async () => {
    const { config } = await import('/map/js/config.js');
    const m = document.getElementById('map').getBoundingClientRect();
    const p = document.getElementById('panel').getBoundingClientRect();
    const lp = document.getElementById('layers-panel');
    const l = lp && lp.offsetParent ? lp.getBoundingClientRect().right + 10 : m.left + 20;
    const right = Math.min(m.right, p.left) - 20;
    const w = Math.min(360, right - l); const hgt = Math.min(160, m.height - 200);
    const x = l + (right - l - w) / 2; const y = m.top + (m.height - hgt) / 2;
    const hex = config.basemap.tone[document.body.dataset.tone || config.basemap.defaultTone].background;
    return { box: { x, y, width: w, height: hgt }, base: [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) };
  });
  const png = await page.screenshot({ clip: box });
  return page.evaluate(async ([b64, rgb]) => {
    const img = new Image(); img.src = `data:image/png;base64,${b64}`; await img.decode();
    const c = document.createElement('canvas'); c.width = img.naturalWidth; c.height = img.naturalHeight;
    const ctx = c.getContext('2d', { willReadFrequently: true }); ctx.drawImage(img, 0, 0);
    const d = ctx.getImageData(0, 0, c.width, c.height).data;
    let dark = 0;
    for (let i = 0; i < d.length; i += 4) if (Math.abs(d[i] - rgb[0]) + Math.abs(d[i + 1] - rgb[1]) + Math.abs(d[i + 2] - rgb[2]) < 18) dark += 1;
    return dark / (d.length / 4);
  }, [png.toString('base64'), base]);
}

// The satellite style underlay is served with the site and shows with no outside host: in the 2D picture before
// the click (an feImage, never the LCP element) and in the WebGL map at national and state zooms, with every USGS
// tile failing. The USGS imagery joins only from its minzoom.
async function underlayChecks(browser, base, stubBase) {
  log('\nUnderlay (local Natural Earth images, USGS tiles failing)');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const usgs = [];
  await ctx.route(/basemap\.nationalmap\.gov\//, (route) => { usgs.push(route.request().url()); return route.abort('failed'); });
  const page = await ctx.newPage();
  // The USGS tiles fail on purpose here; anything else that fails or errors is a bug.
  const problems = [];
  page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) problems.push(`console: ${m.text()}`); });
  page.on('requestfailed', (r) => { if (!/basemap\.nationalmap\.gov\/|\/fonts\/Rooftop|fonts\.gstatic\.com/.test(r.url())) problems.push(`request failed ${r.url()}`); });
  page.on('response', (r) => { if (r.status() >= 400 && !/\/fonts\/Rooftop|\/definitions\.json$/.test(r.url())) problems.push(`HTTP ${r.status()} ${r.url()}`); });
  const images = [];
  page.on('response', (r) => { if (/\/images\/basemap\//.test(r.url())) images.push({ url: r.url(), status: r.status(), type: r.headers()['content-type'] }); });
  await page.addInitScript(() => {
    window.__lcp = [];
    new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__lcp.push({ tag: e.element ? e.element.tagName.toLowerCase() : null, url: e.url }); })
      .observe({ type: 'largest-contentful-paint', buffered: true });
  });
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await page.waitForFunction(() => document.querySelector('.map-preview .map-preview-underlay feImage'), null, { timeout: 15000 });
  await page.waitForTimeout(700);
  const pv = await page.evaluate(() => ({
    hrefs: [...document.querySelectorAll('.map-preview .map-preview-underlay feImage')].map((f) => { const u = new URL(f.getAttribute('href'), location.href); return { origin: u.origin === location.origin, path: u.pathname }; }),
    first: document.querySelector('.map-preview').children[1].getAttribute('class'),
    lcp: window.__lcp, started: window.__careerMap.mapStarted,
  }));
  check(!pv.started && pv.hrefs.length === 2 && pv.hrefs.every((h) => h.origin && /^\/images\/basemap\/underlay-(lower48|alaska)-small\.webp$/.test(h.path)) && pv.first === 'map-preview-underlay',
    `before the click the picture draws the lower 48 and Alaska (its edge, at its true place) underlay from local paths, the quarter size copies at the national view (${pv.hrefs.map((h) => h.path).join(', ')})`);
  check(pv.lcp.length > 0 && pv.lcp.every((e) => e.tag !== 'image' && !/\/images\/basemap\//.test(e.url || '')), `the underlay is never the LCP element (${pv.lcp.map((e) => e.tag).join(', ')})`);
  check(images.length >= 3 && images.every((i) => i.status === 200) && images.some((i) => /underlay\.json$/.test(i.url)) && images.filter((i) => /\.webp$/.test(i.url)).every((i) => i.type === 'image/webp'),
    `underlay.json and the WebP images load from the site (${images.map((i) => `${i.status} ${i.url.replace(/^.*\/images\//, '')}`).join(', ')})`);
  const pvDark = await darkShare(page);
  check(pvDark < 0.2, `the picture shows the underlay (${Math.round(pvDark * 100)}% of the sampled area is the plain dark base)`);
  await shot(page, 'underlay-01-picture-before-click.png');

  await page.click('#map-start');
  await page.waitForFunction(() => window.__careerMap.mapCtl && window.__careerMap.mapCtl.ready && !document.getElementById('map-start'), null, { timeout: 20000 });
  await mapIdle(page);
  const st = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const style = m.getStyle(); const ids = style.layers.map((l) => l.id);
    const src = ['underlay-lower48-small', 'underlay-alaska-small'].map((id) => {
      const s = style.sources[id]; const u = s && new URL(s.url, location.href);
      return { id, type: s && s.type, local: Boolean(u && u.origin === location.origin && /^\/images\/basemap\/underlay-(lower48|alaska)-small\.webp$/.test(u.pathname)), loaded: m.isSourceLoaded(id) };
    });
    const vis = (id) => m.getLayoutProperty(id, 'visibility') !== 'none';
    const img = style.layers.find((l) => l.id === 'imagery');
    const ak = style.sources['underlay-alaska-small'];
    return { src, ids, zoom: m.getZoom(), imgMin: img && img.minzoom, akVis: vis('underlay-alaska-small'), full: Boolean(m.getSource('underlay-lower48')),
      akAbove: ids.indexOf('underlay-alaska-small') > ids.indexOf('underlay-lower48-small'), akWest: ak && ak.coordinates[0][0],
      inset: ids.filter((id) => /inset/.test(id)).concat(Object.keys(style.sources).filter((id) => /inset/.test(id))) };
  });
  check(st.src.every((s) => s.type === 'image' && s.local && s.loaded), `the WebGL map has the underlay image sources from local paths, loaded (${st.src.map((s) => `${s.id} ${s.loaded ? 'loaded' : 'pending'}`).join(', ')})`);
  check(!st.full, 'national view: the full images wait for state zooms');
  check(st.akVis && st.akAbove && st.akWest === -180 && st.inset.length === 0,
    `national view: Alaska's underlay draws at its true place, above the lower 48's, and no inset copy exists (${st.inset.join(', ') || 'none'})`);
  check(st.imgMin === 6.5 && st.zoom < 6.5 && usgs.length === 0, `national view (zoom ${st.zoom.toFixed(2)}) requests no USGS tile; the imagery joins from zoom ${st.imgMin}`);
  const natDark = await darkShare(page);
  check(natDark < 0.2, `the WebGL map shows the underlay at the national view (${Math.round(natDark * 100)}% plain dark base)`);
  await shot(page, 'underlay-02-national-after-click.png');

  // State zoom with every USGS tile failing: the underlay still shows.
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-106.0, 39.2], zoom: 7.2 }));
  await page.waitForFunction(() => { const m = window.__careerMap.mapCtl.map; return m.getSource('underlay-lower48') && m.isSourceLoaded('underlay-lower48'); }, null, { timeout: 15000 }).catch(() => {});
  await mapIdle(page);
  const fullSrc = await page.evaluate(() => { const m = window.__careerMap.mapCtl.map; const s = m.getSource('underlay-lower48'); const ids = m.getStyle().layers.map((l) => l.id);
    return { path: s && new URL(s.url).pathname, loaded: m.isSourceLoaded('underlay-lower48'), above: ids.indexOf('underlay-lower48') > ids.indexOf('underlay-lower48-small') && ids.indexOf('underlay-lower48') < ids.indexOf('imagery') }; });
  check(fullSrc.path === '/images/basemap/underlay-lower48.webp' && fullSrc.loaded && fullSrc.above, 'from zoom 4.5 the full lower 48 image joins above its quarter size copy, under the imagery');
  const zoomDark = await darkShare(page);
  const at = await page.evaluate(() => ({ attrib: document.querySelector('.maplibregl-ctrl-attrib-inner').textContent }));
  check(usgs.length > 0 && zoomDark < 0.2, `zoom 7.2 with ${usgs.length} USGS tiles failing: the underlay still shows (${Math.round(zoomDark * 100)}% plain dark base)`);
  check(at.attrib.includes('Imagery: USGS The National Map') && at.attrib.includes('Natural Earth'), 'from its minzoom the USGS imagery is credited too');
  await shot(page, 'underlay-03-zoom-usgs-failing.png');

  // A resort picture is too close in for the underlay: it skips the picture and its download.
  const seen = [];
  page.on('request', (r) => { if (/\/images\/basemap\//.test(r.url())) seen.push(r.url()); });
  await page.goto(`${stubBase}/map/ut/fixture-wasatch-like/november-ramps/`);
  await ready(page, { start: false });
  await page.waitForFunction(() => performance.getEntriesByType('resource').some((e) => /maplibre-gl\.js$/.test(e.name) && e.responseEnd > 0), null, { timeout: 20000 });
  await page.waitForTimeout(1500);
  const rp = await page.evaluate(() => ({ pic: document.querySelectorAll('.map-preview').length, ul: document.querySelectorAll('.map-preview-underlay').length }));
  check(rp.pic === 1 && rp.ul === 0 && seen.length === 0, `a resort picture draws no underlay and downloads none (${seen.length} requests)`);
  check(problems.length === 0, `underlay: no errors or failed requests besides the USGS tiles${problems.length ? `\n      ${problems.join('\n      ')}` : ''}`);
  await ctx.close();
}

// Sample one pixel of the heat images at lon, lat (rows evenly spaced in Web Mercator), as [r, g, b, a].
function sampleHeat(page, lngLats) {
  return page.evaluate(async (pts) => {
    const m = window.__careerMap.mapCtl.map;
    const imgs = m.getStyle().layers.filter((l) => l.type === 'raster' && l.id.startsWith('heat-'))
      .map((l) => m.getSource(l.id)).filter(Boolean).map((src) => ({ url: src.url, coordinates: src.coordinates }));
    const my = (la) => Math.log(Math.tan(Math.PI / 4 + (la * Math.PI) / 360));
    const decoded = [];
    for (const im of imgs) {
      const img = new Image(); img.src = im.url; await img.decode();
      const c = document.createElement('canvas'); c.width = img.naturalWidth; c.height = img.naturalHeight;
      const ctx = c.getContext('2d', { willReadFrequently: true }); ctx.drawImage(img, 0, 0);
      decoded.push({ ...im, ctx, width: c.width, height: c.height });
    }
    return pts.map(([lon, lat]) => {
      for (const im of decoded) {
        const [[w, n], , [e, s]] = im.coordinates;
        if (lon < w || lon > e || lat < s || lat > n) continue;
        const x = Math.floor(((lon - w) / (e - w)) * im.width);
        const y = Math.floor(((my(n) - my(lat)) / (my(n) - my(s))) * im.height);
        return [...im.ctx.getImageData(x, y, 1, 1).data];
      }
      return [0, 0, 0, 0];
    });
  }, lngLats);
}

async function desktop(browser, base) {
  log('\nDesktop 1280x800, fixtures via ?data=');
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const w = watch(page, 'desktop');
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await page.waitForTimeout(300);
  const before = await page.evaluate(() => ({
    started: window.__careerMap.mapStarted, maplibre: typeof window.maplibregl, preview: document.querySelectorAll('.map-preview').length,
    label: document.getElementById('map-start') && document.getElementById('map-start').textContent,
  }));
  check(!before.started && before.maplibre === 'undefined' && before.preview === 1, 'the WebGL map waits for a click; a 2D picture shows the view');
  check(before.label === 'Click to explore the map', `start button reads "${before.label}"`);
  await shot(page, 'desktop-00-start-map.png');
  await page.locator('#map-start').focus();
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => window.__careerMap.mapCtl, null, { timeout: 20000 });
  await page.waitForFunction(() => !document.getElementById('map-start'), null, { timeout: 20000 });
  check(await page.evaluate(() => document.activeElement === window.__careerMap.mapCtl.map.getCanvas()), 'Enter on the start button starts the map and focus moves to it');
  // A click before the picture loaded the underlay adds it once the data layers are drawn.
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getSource('underlay-lower48-small'), null, { timeout: 15000 }).catch(() => {});
  const imagery = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const ids = m.getStyle().layers.map((l) => l.id);
    const src = m.getStyle().sources.imagery;
    const data = ['states-fill', 'clusters-fill', 'resorts'].map((id) => ids.indexOf(id));
    const under = ['underlay-lower48-small', 'underlay-alaska-small'].map((id) => ids.indexOf(id));
    return { src: src && src.type, tiles: src && src.tiles[0], idx: ids.indexOf('imagery'), under, data, attrib: document.querySelector('.maplibregl-ctrl-attrib-inner').textContent };
  });
  check(imagery.src === 'raster' && /basemap\.nationalmap\.gov/.test(imagery.tiles) && imagery.under.join() === '1,2' && imagery.idx === 3 && imagery.data.every((i) => i > imagery.idx),
    'the underlay, then the USGS imagery raster, sit under every data layer');
  check(imagery.attrib.includes('Relief: Natural Earth'), 'underlay attribution shows (Natural Earth)');
  await ready(page);
  await mapIdle(page);
  check(await heading(page) === 'United States', 'national heading');
  check(await page.title() === 'Instructor Grindset • Snowsports Career Map', 'national title');
  check(await page.locator('.nav-list a', { hasText: 'Colorado' }).count() === 1, 'national lists states as links');
  check(await page.evaluate(() => typeof window.Chart === 'undefined'), 'Chart.js not loaded on national view');
  check(await page.locator('#dev-badge').isVisible(), 'fixture badge visible');
  const fac = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    return { layer: !!m.getLayer('resorts-facility'), n: m.queryRenderedFeatures({ layers: ['resorts-facility'] }).length,
      images: ['fac-indoor-A', 'fac-training_center-A'].every((id) => m.hasImage(id)) };
  });
  check(fac.layer && fac.images && fac.n === 2, `indoor and training markers render as symbols (${fac.n})`);
  check(await page.locator('.legend', { hasText: 'Year round training center' }).count() === 1, 'legend lists facility markers');
  await page.getByRole('radio', { name: 'Indoor and training' }).check();
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getLayoutProperty('resorts', 'visibility')) === 'none', 'filter hides ski area markers');
  await page.waitForTimeout(300);
  await shot(page, 'desktop-01b-national-facility-filter.png');
  await page.getByRole('radio', { name: 'All', exact: true }).check();
  await shot(page, 'desktop-01-national.png');

  // Color modes: value heat maps (map/js/heat.js) with the resorts on top.
  const modes = page.locator('.recolor-modes .filter-btn');
  await page.waitForFunction(() => document.querySelectorAll('.recolor-modes .filter-btn').length === 4, null, { timeout: 10000 });
  check(JSON.stringify(await modes.allTextContents()) === JSON.stringify(['Default', 'Estimated net income', 'Season length', 'Snowfall']), 'recolor control lists four modes (no Professionalism)');
  check(await page.locator('.recolor-modes [aria-disabled="true"]').count() === 0, 'every mode enabled with fixture data');
  const leg = page.locator('#recolor-legend');
  const heatState = () => page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const layers = m.getStyle().layers;
    const heat = layers.filter((l) => l.type === 'raster' && l.id.startsWith('heat-'));
    const at = (id) => layers.findIndex((l) => l.id === id);
    return {
      ids: heat.map((l) => l.id),
      belowResorts: heat.every((l) => at(l.id) < at('resorts') && at(l.id) < at('states-line')),
      color: JSON.stringify(m.getPaintProperty('resorts', 'circle-color')),
      stroke: JSON.stringify(m.getPaintProperty('resorts', 'circle-stroke-color')),
      resortsVisible: m.getLayoutProperty('resorts', 'visibility') !== 'none',
    };
  });
  // Points far from every fixture resort, between distant clusters, all inside the fixture states.
  const BETWEEN = [[-115.5, 40.0], [-108.5, 42.8], [-117.0, 37.5], [-112.5, 37.6], [-72.0, 43.6]];
  // Season length covers the states with season data (NV, CA, UT here); deep inside one without (WY) it stays clear.
  const SEASON_BETWEEN = [[-115.5, 40.0], [-117.0, 37.5], [-112.5, 37.6]];
  const heatModes = [
    { mode: 'lucrativeness', prop: 'lucrativeness_mid', unit: 'USD per season', range: 'Resort values: $8,900 to $10,600', n: 2, first: '$8.5K', last: '$11K', raster: true, between: BETWEEN },
    { mode: 'season', prop: 'season_length_days', unit: 'Days', range: 'Resort values: 112 to 168', n: 11, first: '90', last: '180', raster: true, classed: true, between: SEASON_BETWEEN, clear: [[-107.5, 43.6]] },
    { mode: 'snowfall', prop: 'snowfall_annual_in', unit: 'Inches per season', range: null, n: 9, first: '0', last: '800', raster: true, classed: true, between: BETWEEN },
  ];
  const firstRaster = w.requests.length;
  for (const hm of heatModes) {
    const before = w.requests.length;
    await page.locator(`.recolor-modes .filter-btn[data-mode="${hm.mode}"]`).click();
    await page.waitForFunction((k) => window.__careerMap.mapCtl.map.getStyle().layers.some((l) => l.id.startsWith(`heat-${k}-`)), hm.mode, { timeout: 10000 });
    await page.waitForFunction(() => window.__careerMap.mapCtl.map.loaded(), null, { timeout: 10000 });
    await page.waitForTimeout(300);
    const st = await heatState();
    // The notes sit in the folded "About these colors", so read the legend's text content.
    const text = await leg.textContent();
    const ticks = await leg.locator('.heat-tick').allInnerTexts();
    check(st.ids.length >= 1 && st.ids.every((id) => id.startsWith(`heat-${hm.mode}-`)), `${hm.mode}: drawn as a heat surface (${st.ids.join(', ')})`);
    check(st.belowResorts && st.resortsVisible, `${hm.mode}: heat sits under the state lines and the resort points`);
    check(st.color.includes(hm.prop) && st.stroke.includes('#ffaa00'), `${hm.mode}: points stay on top, Tier A outlined, no data points grey`);
    if (hm.ticks) {
      check(JSON.stringify(ticks) === JSON.stringify(hm.ticks) && !/Min|Max|100|Resort values/.test(text), `${hm.mode}: legend shows only ${hm.ticks.join(', ')}`);
    } else {
      check(await leg.isVisible() && text.includes(hm.unit) && (hm.range ? text.includes(hm.range) : !/Resort values/.test(text))
        && ticks.length >= 3 && ticks[0] === hm.first && ticks[ticks.length - 1] === hm.last,
        `${hm.mode}: legend with numeric ticks (${ticks.join(', ')}), units and ${hm.range ? 'the sourced resort range' : 'its fixed scale'}`);
    }
    check(text.includes(`${hm.n} resort`) && await leg.locator('.heat-bar').count() === 1, `${hm.mode}: legend counts ${hm.n} resorts with data and shows the ramp`);
    if (hm.classed) {
      const bar = await leg.locator('.heat-bar').evaluate((el) => getComputedStyle(el).backgroundImage);
      check(await leg.locator('.heat-bar-classed').count() === 1 && (bar.match(/rgb\(/g) || []).length >= 16,
        `${hm.mode}: legend draws hard edged class boxes`);
    }
    check(/smoothed estimates/.test(text) && /only sourced values/.test(text), `${hm.mode}: legend says the colors between resorts are smoothed estimates`);
    // A real heat map: every point between distant resorts is colored (no gaps), at the floor opacity or more.
    const between = await sampleHeat(page, hm.between);
    check(between.every((px) => px[3] >= 0.33 * 255), `${hm.mode}: continuous coverage between distant resorts (alpha ${between.map((px) => px[3]).join(', ')})`);
    if (hm.clear) {
      const clear = await sampleHeat(page, hm.clear);
      check(clear.every((px) => px[3] === 0), `${hm.mode}: a state with no data stays clear far from its border (alpha ${clear.map((px) => px[3]).join(', ')})`);
    }
    const iso = await page.evaluate(() => ['heat-iso-minor', 'heat-iso-major', 'heat-iso-label'].filter((id) => window.__careerMap.mapCtl.map.getLayer(id)));
    if (hm.raster) {
      const src = await page.evaluate((k) => {
        const m = window.__careerMap.mapCtl.map;
        const ids = m.getStyle().layers.filter((l) => l.type === 'raster' && l.id.startsWith(`heat-${k}-`)).map((l) => l.id);
        return { urls: ids.map((id) => m.getSource(id).url), credit: Boolean(m.getSource('heat-credit')),
          attrib: (document.querySelector('.maplibregl-ctrl-attrib-inner') || {}).textContent || '' };
      }, hm.mode);
      const re = new RegExp(`/tests/map/fixtures/heat/${hm.mode}-lower48\\.png$`);
      check(src.urls.length >= 1 && src.urls.every((u) => re.test(u)), `${hm.mode}: the precomputed raster source loads (${src.urls.join(', ')})`);
      const mine = w.requests.slice(before);
      check(mine.some((u) => u.endsWith(`/heat/${hm.mode}.json`)) && mine.some((u) => u.endsWith(`/heat/${hm.mode}-lower48.png`))
        && !w.requests.slice(0, before).some((u) => u.includes(`/heat/${hm.mode}`)), `${hm.mode}: the sidecar and the PNG are fetched once the mode is selected`);
      if (hm.mode === 'snowfall') {
        check(src.credit && src.attrib.includes('Snowfall: NOAA NCEI 1991 to 2020 normals and NRCS SNOTEL'), `snowfall: attribution names the NOAA normals and NRCS SNOTEL (${src.attrib.slice(0, 160)})`);
        check(/NOAA station normals, 1991 to 2020, and NRCS SNOTEL mountain stations/.test(text), 'snowfall: legend names the NOAA and SNOTEL background');
        check(/Grey: under 24 in, little or no snow/.test(text) && /Lines every 50 in from 200, bolder every 100/.test(text),
          'snowfall: legend explains the grey class and the isolines');
        await page.waitForFunction(() => Boolean(window.__careerMap.mapCtl.map.getLayer('heat-iso-label')), null, { timeout: 10000 }).catch(() => {});
        const isoState = await page.evaluate(() => {
          const m = window.__careerMap.mapCtl.map;
          const layers = m.getStyle().layers.map((l) => l.id);
          const src = m.getSource('heat-iso');
          return { layers: ['heat-iso-minor', 'heat-iso-major', 'heat-iso-label'].map((id) => layers.indexOf(id)), states: layers.indexOf('states-line'),
            resorts: layers.indexOf('resorts'), features: src ? (src._data && src._data.features ? src._data.features.length : -1) : 0,
            labelMin: m.getLayer('heat-iso-label') ? m.getLayer('heat-iso-label').minzoom : null, image: m.hasImage('iso-300') };
        });
        check(isoState.layers.every((i) => i >= 0 && i < isoState.resorts) && isoState.layers[1] < isoState.states && isoState.features !== 0,
          `snowfall: isolines draw over the heat surface and under the resorts (${JSON.stringify(isoState)})`);
        check(isoState.labelMin >= 6 && isoState.image, 'snowfall: isoline labels are images (no glyph server) shown from mountain range zoom');
        check(mine.some((u) => u.endsWith('/heat/snowfall-isolines-lower48.geojson')), 'snowfall: the isolines load with the mode');
      } else if (hm.mode === 'season') {
        check(!src.credit && /States with no resort data stay clear/.test(text) && iso.length === 0,
          'season: resort values only (no NOAA credit), no isolines, and the legend says states without data stay clear');
      } else {
        check(!src.credit && !/States with no resort data stay clear/.test(text) && iso.length === 0,
          'lucrativeness: the precomputed resort surface, no NOAA credit, no isolines');
      }
    } else {
      check(iso.length === 0, `${hm.mode}: no isolines`);
    }
    await shot(page, `desktop-01c-heat-${hm.mode}.png`);
  }
  check(!w.requests.slice(0, firstRaster).some((u) => /\/heat\//.test(u)), 'heat rasters load only once a raster mode is selected');
  // Zoomed into the Front Range: the surface stays smooth around each resort.
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-106.1, 39.6], zoom: 7 }));
  await page.waitForTimeout(600);
  await shot(page, 'desktop-01d-heat-snowfall-zoomed.png');
  await page.evaluate(() => window.__careerMap.mapCtl.refit());
  await page.locator('.recolor-modes .filter-btn[data-mode="default"]').click();
  await page.waitForTimeout(200);
  check(await leg.isHidden() && (await heatState()).ids.length === 0, 'Default removes the heat surface and hides its legend');
  check(await page.evaluate(() => !window.__careerMap.mapCtl.map.getSource('heat-credit') && !window.__careerMap.mapCtl.map.getSource('heat-iso')
    && !window.__careerMap.mapCtl.map.getLayer('heat-iso-major')), 'Default removes the NOAA credit and the isolines');
  check((await heatState()).color.includes('#ffaa00') && !(await heatState()).color.includes('season_length_days'), 'Default restores tier colors');

  // The surface shows value, not density: a cluster of low resorts counts as one voice, opacity never grows with
  // density, a lone resort shows its own value, and far areas keep the floor opacity (never empty).
  const physics = await page.evaluate(async (fix) => {
    const { buildHeat, makeRamp } = await import('/map/js/heat.js');
    const defs = (await (await fetch(`${fix}definitions.json`)).json()).heat;
    const ramp = makeRamp(defs.ramp.colors);
    const sample = async (images, lon, lat) => {
      for (const im of images) {
        const [[w, n], , [e, s]] = im.coordinates;
        if (lon < w || lon > e || lat < s || lat > n) continue;
        const img = new Image(); img.src = im.url; await img.decode();
        const c = document.createElement('canvas'); c.width = im.width; c.height = im.height;
        const ctx = c.getContext('2d'); ctx.drawImage(img, 0, 0);
        const my = (la) => Math.log(Math.tan(Math.PI / 4 + (la * Math.PI) / 360));
        const x = Math.floor(((lon - w) / (e - w)) * im.width);
        const y = Math.floor(((my(n) - my(lat)) / (my(n) - my(s))) * im.height);
        return [...ctx.getImageData(x, y, 1, 1).data];
      }
      return [0, 0, 0, 0];
    };
    const dense = Array.from({ length: 12 }, (_, i) => ({ lon: -106 + (i % 4) * 0.05, lat: 39.5 + Math.floor(i / 4) * 0.05, value: 10 }));
    const lone = { lon: -100, lat: 39.5, value: 10 };
    const high = { lon: -94, lat: 39.5, value: 90 };
    const opts = { scale: 'linear', domain: { min: 10, max: 90 }, ramp, field: defs.field, regions: defs.regions };
    const imgs = buildHeat([...dense, lone, high], null, opts);
    // Cluster against a lone high resort, equally far from both: one voice each gives the middle of the ramp.
    const duel = buildHeat([...dense, { lon: -103, lat: 39.5, value: 90 }], null, opts);
    return {
      denseAt: await sample(imgs, -105.92, 39.55), loneAt: await sample(imgs, lone.lon, lone.lat), highAt: await sample(imgs, high.lon, high.lat),
      far: await sample(imgs, -70, 30), mid: await sample(duel, -104.46, 39.55), floor: defs.field.floor_alpha,
      low: ramp.rgb(0), top: ramp.rgb(1), middle: ramp.rgb(0.5),
    };
  }, FIX);
  const near = (a, b, tol = 6) => a.slice(0, 3).every((v, i) => Math.abs(v - b[i]) <= tol);
  check(near(physics.denseAt, physics.low) && near(physics.loneAt, physics.low), `twelve low resorts read as low as one low resort (${physics.denseAt} vs ${physics.loneAt})`);
  check(Math.abs(physics.denseAt[3] - physics.loneAt[3]) <= 3, `density does not raise opacity (${physics.denseAt[3]} vs ${physics.loneAt[3]})`);
  check(near(physics.highAt, physics.top), `a lone high resort shows the top of the ramp (${physics.highAt})`);
  check(near(physics.mid, physics.middle, 14), `a cluster of twelve counts as one voice against a lone resort (${physics.mid} vs ${physics.middle})`);
  check(physics.far[3] >= Math.floor(physics.floor * 255) - 1 && physics.far[3] <= Math.ceil(physics.floor * 255) + 1,
    `far from every resort the surface keeps the floor opacity (${physics.far[3]})`);

  // Click a state on the map.
  await clickMapAt(page, [-105.0, 38.4]);
  await page.waitForURL(/\/map\/co\/\?data=/);
  await mapIdle(page);
  check(await heading(page) === 'Colorado', 'map click on state opens Colorado');
  check(await page.evaluate(() => document.activeElement && document.activeElement.id === 'panel-heading'), 'focus moves to panel heading');
  check((await page.locator('#panel-status').innerText()).includes('Colorado'), 'aria-live status announces state');
  check(await page.locator('.nav-list a', { hasText: 'Fixture Front Range' }).count() === 1, 'state lists clusters');
  check((await page.locator('.intro').innerText()).includes('5 ski areas and 1 indoor facility'), 'state intro counts ski areas and facilities');
  await shot(page, 'desktop-02-state.png');

  // Click a cluster on the map, away from its resort.
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-107.81, 37.47], zoom: 9 }));
  await mapIdle(page);
  await clickMapAt(page, [-107.81, 37.55]);
  await page.waitForURL(/\/map\/co\/fixture-high-desert\//);
  check(await heading(page) === 'Fixture High Desert', 'map click on cluster opens cluster');

  // Panel navigation to another cluster.
  await page.locator('.crumbs a', { hasText: 'Colorado' }).click();
  await page.locator('.nav-list a', { hasText: 'Fixture Front Range' }).click();
  await page.waitForURL(/\/map\/co\/fixture-front-range\//);
  await mapIdle(page);
  check(await heading(page) === 'Fixture Front Range', 'cluster heading');
  const stats = await page.locator('.stats').first().innerText();
  const note = await page.locator('.stats-note').innerText();
  check(/Colorado/.test(stats) && /Resorts\s*5/i.test(stats) && /Tier A\s*3/i.test(stats) && note === 'Includes 4 ski areas and 1 indoor facility.',
    `cluster summary shows states, resort count with facilities, Tier A count (${stats.replace(/\s+/g, ' ')} | ${note})`);
  check(await page.locator('.resort-list .tier-facility', { hasText: 'Indoor ski facility' }).count() === 1, 'cluster list tags the indoor facility');
  check((await page.locator('.editorial', { hasText: 'About this cluster' }).innerText()).includes('Synthetic cluster take.'), 'cluster overview and take render');
  check(await page.locator('.panel-footer .related a').count() === 5, 'panel footer links related tools and reading');
  check(await page.locator('.resort-list .tier-draft').count() === 1, 'Draft profile tag on draft Tier A resort');
  await shot(page, 'desktop-03-cluster.png');

  // Resort with climate.
  await page.locator('.resort-list a', { hasText: 'Alpha Peak' }).click();
  await page.waitForURL(/\/map\/co\/fixture-front-range\/alpha-peak\//);
  await page.waitForFunction(() => document.querySelectorAll('.climate canvas').length >= 5, null, { timeout: 10000 });
  await mapIdle(page);
  await page.waitForTimeout(500);
  check(await heading(page) === 'Alpha Peak', 'resort heading');
  check((await page.title()).startsWith('Instructor pay, housing, and snow at Alpha Peak'), 'resort title');
  check(await page.locator('link[rel=canonical]').getAttribute('href') === 'https://instructorgrindset.com/map/co/fixture-front-range/alpha-peak/', 'resort canonical');
  check(await page.locator('.badge-published').count() > 5, 'published badges render');
  check(await page.locator('.badge-estimated').count() >= 1, 'estimated badge renders');
  check(await page.locator('.fact-meta', { hasText: 'Last verified Oct 1, 2026' }).count() > 3, 'last verified dates render');
  check(await page.locator('a.src-link', { hasText: 'Synthetic fixture: resort facts' }).count() > 0, 'source links resolve via sources.json');
  check(await page.locator('.tier-row .tier-approved', { hasText: 'Approved' }).count() === 1, 'approved Tier A shows Approved');
  check(await page.locator('.tier-row .tier-draft').count() === 0, 'approved Tier A has no Draft profile tag');
  check(await page.locator('.tier-row .tier-facility', { hasText: 'Ski area' }).count() === 1, 'resort shows facility type');
  check(await page.locator('.criteria .criterion', { hasText: 'Operator compensation' }).count() === 1, 'criterion label Operator compensation');
  check(await page.locator('.criteria .criterion-why', { hasText: 'Synthetic rationale for operator compensation.' }).count() === 1, 'criterion rationale renders');
  check(await page.locator('.criteria a.src-link').count() === 2, 'each criterion links its source');
  check(await page.locator('.panel-section .fact-meta', { hasText: 'Approved by Fixture Reviewer on Oct 5, 2026.' }).count() === 1, 'approval by and date render');
  check(await page.locator('.fact', { hasText: 'Summit elevation' }).locator('.badge-published').count() === 1, 'summit elevation renders with badge');
  check(await page.locator('.src-note', { hasText: 'synthetic source note' }).count() >= 1, 'source note renders');
  check(await page.locator('.src-tag', { hasText: 'SNOTEL' }).count() === 1, 'density chart labelled SNOTEL');
  check(await page.locator('.chart-caption', { hasText: 'A powder day brings 6 in or more' }).count() === 1, 'powder threshold read from definitions.json');
  // Chart.js draws the charts when their section nears the screen (charts.js nearView).
  check(await page.evaluate(() => typeof window.Chart === 'undefined'), 'Chart.js waits while the charts are out of view');
  await page.locator('.climate').scrollIntoViewIfNeeded();
  await page.waitForFunction(() => window.Chart && Object.keys(window.Chart.instances).length >= 5, null, { timeout: 10000 });
  check(await page.evaluate(() => {
    const c = window.Chart && Object.values(window.Chart.instances).find((x) => x.data.datasets.length === 3);
    return c ? c.data.datasets[0].label : '';
  }) === 'Dry, under 7%', 'density legend uses definitions.json cutoffs');
  check(await page.locator('.climate canvas').count() === 5, 'five climate charts');
  await page.locator('#panel-scroll').evaluate((el) => { el.scrollTop = 0; });
  check(w.requests.some((u) => u.includes('/climate/alpha-peak.json')), 'climate lazy loaded for resort');
  check(await page.locator('.panel-footer a[href="/contact"]').count() === 1, 'Discovery call link in footer');
  await shot(page, 'desktop-04-resort.png');

  // Career section.
  const payRows = page.locator('.pay-table tbody tr');
  check(await payRows.count() === 6, 'pay table has a row per cert level');
  check(JSON.stringify(await page.locator('.pay-table tbody th').allInnerTexts()) ===
    JSON.stringify(['No certification', 'Level 1', 'Level 2', 'Level 3', 'Trainer', 'Examiner']), 'pay table cert labels in order');
  const l1 = page.locator('.pay-table tr[data-level="level_1"]');
  check(await l1.locator('.tier-stale', { hasText: 'Needs update' }).count() === 1, 'stale pay row shows Needs update');
  check(/2024\/25 season/.test(await l1.innerText()) && await l1.locator('.badge-published').count() === 1, 'pay row shows season and badge');
  check(await page.locator('.pay-table tr[data-level="level_2"] .tier-stale').count() === 0, 'fresh pay row has no Needs update tag');
  check(await page.locator('.pay-table tr[data-level="none"] a.src-link').count() === 1, 'pay row links its source');
  const rate = page.locator('.career-facts .fact', { hasText: 'Private lesson rate' });
  check((await rate.innerText()).includes('$150 to $220 per hour') && await rate.locator('.badge-published').count() === 1, 'private lesson rate with badge');
  const split = page.locator('.career-facts .fact', { hasText: 'Instructor split' });
  check((await split.innerText()).includes('45% to the instructor') && await split.locator('.badge-reported').count() === 1
    && await split.locator('.tier-stale').count() === 1, 'instructor split with badge and Needs update');
  // Owner decision 2026-10-13: no professionalism rating anywhere on the page.
  check(!/professionalism/i.test(await page.locator('body').innerText()) && await page.locator('.breakdown, .score-trigger, .professionalism').count() === 0,
    'the resort panel shows no professionalism rating');
  // Owner decisions 2026-10-14: only "Estimated net income" (the middle of the wage range) and its range, with the
  // pay and season length sources; no formula, no assumptions list and no rent in the career block.
  const luc = page.locator('.score-block', { hasText: 'Estimated net income' });
  const lucText = await luc.innerText();
  check((await luc.locator('.sub').first().innerText()) === 'Estimated net income' && (await luc.locator('.fact-value').first().innerText()) === '$8,900'
    && await luc.locator('.badge-estimated').count() === 1 && (await luc.locator('.lucr-range').innerText()) === 'Range: $3,200 to $14,600',
  `net income block shows the middle of the wage range and the bottom to top range (${lucText.replace(/\n/g, ' | ')})`);
  check(await luc.locator('.lucr-sources a.src-link').count() >= 1, 'net income block links its pay and season sources');
  check(await luc.locator('.lucr-basis, .assumptions, .rent-line, .rent-used').count() === 0
    && !/saving|mid case|rent|hours a week|minus|tips/i.test(lucText), `net income block shows no formula, assumptions or rent (${lucText.replace(/\n/g, ' | ')})`);
  // Owner decision 2026-10-14: the median of the sourced median rents shows in the Housing section, with the place,
  // the publishers and every source.
  const housingRent = page.locator('.housing .housing-rent .rent-line');
  check((await housingRent.locator('.rent-text').innerText()) === 'Median rent $1,150 a month for one bedroom in Fixture Town, CO (median of 2 sources: Fixture Rentals, Fixture Daily), 2026'
    && await housingRent.locator('a.src-link').count() === 2 && await housingRent.locator('.badge-estimated').count() === 1,
  'median rent line in Housing names the place and the publishers and links every source');
  await shot(page, 'desktop-04b-career.png');
  check((await page.locator('.pay-table tr[data-level="level_3"]').innerText()).includes('Range from 4 reports')
    && await page.locator('.pay-table tr[data-level="level_3"] .badge-reported').count() === 1, 'reported pay row shows its aggregate count');
  check(await page.locator('.tag', { hasText: 'Destination families' }).count() === 1, 'client profile chips use readable labels');
  check(await page.locator('.sub', { hasText: 'Best suited for skiers and riders' }).count() === 1, 'best suited tags render');

  // Phase 5: resort detail map and Housing and commute.
  await page.waitForSelector('.site-select', { timeout: 10000 });
  // Owner decision 6: access rating with its one sentence summary and source.
  const acc = page.locator('.panel-section', { hasText: 'Housing and commute' }).locator('.access');
  check(await acc.count() === 1 && (await acc.locator('.access-rating').innerText()) === 'Transit friendly'
    && (await acc.innerText()).includes('A free bus links the staff village') && await acc.locator('a.src-link').count() === 1,
    'access rating, summary and source show in Housing and commute');
  await mapIdle(page);
  const counts = () => page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const n = (id) => (m.getLayer(id) && m.getLayoutProperty(id, 'visibility') !== 'none' ? m.queryRenderedFeatures({ layers: [id] }).length : 0);
    return { lifts: n('detail-lifts'), point: n('detail-housing-point'), area: n('detail-housing-area'), iso: n('detail-iso-fill'),
      transit: n('detail-transit-line'), stops: n('detail-transit-stop'), base: n('detail-base'),
      bus: n('detail-commute-bus'), drive: n('detail-commute-drive') };
  });
  let c = await counts();
  check(c.lifts > 0 && c.base === 1 && c.point === 1 && c.area === 3 && c.iso > 0 && c.transit > 0 && c.stops === 2,
    `detail map draws lifts, base, housing by precision, isochrones, transit (${JSON.stringify(c)})`);
  check(c.bus === 0 && c.drive === 0, 'commute lines hidden until a site is selected');
  check(await page.locator('body.detail-mode').count() === 1 && await page.locator('#recolor').isHidden(), 'detail mode replaces the recolor control');
  check(JSON.stringify(await page.locator('.detail-toggles label').allTextContents()) === JSON.stringify(['Lifts', 'Housing', 'Commute', 'Transit', 'Drive time']), 'a toggle per layer with data');
  check((await page.locator('#detail-layers').innerText()).includes('45 min'), 'isochrone legend shows 15, 30, 45 minutes');
  check(await page.locator('.site-select').count() === 4, 'housing lists every site');
  check(JSON.stringify(await page.locator('.site-select .nav-name').allInnerTexts()) === JSON.stringify(['Fixture Staff Village', 'Fixture Town Lease', 'Fixture Listed Lodge', 'Fixture West Rentals']), 'employee housing listed first');
  const lease = page.locator('.site', { hasText: 'Fixture Town Lease' });
  check((await lease.innerText()).includes('$800 to $950 per month') && await lease.locator('.fact', { hasText: 'Rent' }).locator('.badge-reported').count() === 1, 'site rent range with badge');
  check(/Master lease\s+Fixture Town · Neighborhood area, shown as a circle/.test(await lease.innerText()), 'site type badge, town and precision note');
  check((await lease.locator('.commute-table').innerText()).includes('Bus\t28 min\t7.4 mi\tBlue'), 'commute row shows mode, minutes, distance and route name');
  check(await lease.locator('.not-verified', { hasText: 'Being calculated' }).count() === 1, 'missing commute minutes marked');
  check(await page.locator('.site', { hasText: 'Fixture West Rentals' }).locator('.not-verified', { hasText: 'Commute times are being calculated.' }).count() === 1, 'site without commutes shows empty state');
  check((await page.locator('.site', { hasText: 'Fixture Staff Village' }).innerText()).includes('Synthetic note: full time staff only.'), 'eligibility note renders');
  check(await page.locator('.housing .facts .fact', { hasText: 'HUD FMR' }).count() === 3 && await page.locator('.housing .fact', { hasText: 'ACS median gross rent' }).locator('.badge-estimated').count() === 1, 'rent baseline with badges');
  check(await page.locator('.rent-line').count() === 1 && (await page.locator('.housing-rent').innerText()).startsWith('Rent near the resort')
    && await page.locator('.rent-used').count() === 0, 'the median rent line stays in Rent near the resort once the housing data loads');
  check(await page.locator('.assumptions').count() === 0, 'no assumptions list on the page');
  check((await page.locator('.site', { hasText: 'Fixture Staff Village' }).locator('.fact', { hasText: 'Address' }).innerText()).includes('1 Fixture Way, Fixture Town'), 'building site shows its sourced address');
  await page.locator('.site-select', { hasText: 'Fixture Town Lease' }).click();
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['detail-commute-bus'] }).length > 0, null, { timeout: 5000 }).catch(() => {});
  c = await counts();
  check(await page.locator('.site-select[aria-pressed="true"]').innerText().then((t) => t.includes('Fixture Town Lease')) && c.bus > 0, 'selecting a site draws its commute line');
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getFeatureState({ source: 'detail-housing', id: 'alpha-town-lease' }).selected === true), 'selected site pin is highlighted');
  await page.locator('#panel-scroll').evaluate((el) => { el.scrollTop = el.querySelector('.housing').offsetTop - 80; });
  await shot(page, 'desktop-10-detail-map.png');
  // Click the building pin on the map.
  const fx = JSON.parse(fs.readFileSync(path.join(REPO, 'tests', 'map', 'fixtures', 'detail', 'alpha-peak.json'), 'utf8'));
  const sv = fx.housing.find((x) => x.id === 'alpha-staff-village');
  await clickMapAt(page, [sv.lon, sv.lat]);
  await page.waitForTimeout(300);
  check((await page.locator('.site-select[aria-pressed="true"]').innerText()).includes('Fixture Staff Village'), 'clicking a housing pin selects it in the panel');
  check(new URL(page.url()).pathname.endsWith('/alpha-peak/'), 'housing pin click keeps the resort view');
  // Lift hover name.
  const lift = fx.lifts.features[1].geometry.coordinates;
  const mid = [(lift[0][0] + lift[1][0]) / 2, (lift[0][1] + lift[1][1]) / 2];
  const lp = await page.evaluate((ll) => { const m = window.__careerMap.mapCtl.map; const p = m.project(ll); const r = m.getContainer().getBoundingClientRect(); return { x: r.left + p.x, y: r.top + p.y }; }, mid);
  await page.mouse.move(lp.x, lp.y);
  await page.waitForTimeout(200);
  check((await page.locator('.map-tip').innerText()).startsWith('Lift: Fixture'), 'lift hover shows its name');
  // Transit legend: each feed's agency (linked when agency.txt gives a web link), schedule dates and note.
  const feedRows = page.locator('#detail-layers .legend-feed');
  const feedText = await feedRows.allInnerTexts();
  check(feedText.length === 2 && feedText[0].includes('Fixture Transit') && feedText[0].includes('Schedule for May 21 to Dec 6, 2026')
    && feedText[0].includes('Offseason schedule. Winter ski service can differ; check the agency.')
    && feedText[1].includes('Fixture Shuttle') && feedText[1].includes('Schedule for Nov 19, 2025 to Apr 12, 2026')
    && feedText[1].includes("Last season's schedule. This winter's service can differ; check the agency."),
  `transit legend shows each feed's agency, dates and schedule note (${feedText.map((t) => t.replace(/\n/g, ' / ')).join(' | ')})`);
  check(await feedRows.nth(0).locator('a[href="https://transit.example.com/"][target="_blank"][rel="noopener"]').count() === 1
    && await feedRows.nth(1).locator('a').count() === 0, 'agency name links to its site; a link that is not http or https is dropped');
  // Route hover: route, agency and schedule (housing hidden so its soft circles do not catch the pointer).
  await page.locator('#layer-housing').uncheck();
  const blue = fx.transit.routes[0].geometry.coordinates[0];
  const rp = await page.evaluate((ll) => { const m = window.__careerMap.mapCtl.map; const p = m.project(ll); const r = m.getContainer().getBoundingClientRect(); return { x: r.left + p.x, y: r.top + p.y }; },
    [blue[0][0] * 0.6 + blue[1][0] * 0.4, blue[0][1] * 0.6 + blue[1][1] * 0.4]);
  await page.mouse.move(rp.x, rp.y);
  await page.waitForTimeout(200);
  const routeTip = await page.locator('.map-tip').innerText();
  check(routeTip === 'Route: Blue, Fixture Transit. Schedule for May 21 to Dec 6, 2026', `route hover shows the route, agency and schedule (${routeTip})`);
  await page.locator('#layer-housing').check();
  await page.locator('#layer-isochrones').uncheck();
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getLayoutProperty('detail-iso-fill', 'visibility')) === 'none', 'drive time toggle hides isochrones');
  await page.locator('#layer-isochrones').check();
  await shot(page, 'desktop-11-detail-pin-selected.png');
  // Official trail map: the panel links the resort's page (new tab); the dialog shows the resort's own map file.
  const off = page.locator('#panel-content .official-trailmap');
  check(await off.count() === 1 && (await off.locator('a').innerText()) === 'Official trail map from Alpha Peak'
    && (await off.locator('a').getAttribute('target')) === '_blank' && /noopener/.test(await off.locator('a').getAttribute('rel'))
    && (await off.innerText()).includes('Web page · 2025/26 season · opens in a new tab'), 'panel links the official trail map with format and season');
  check((await page.locator('#panel-content .trailmap-drawn button').textContent()).trim() === 'Open the trail map'
    && (await page.locator('#panel-content .trailmap-drawn .fact-meta').innerText()).trim() === 'Official map from Alpha Peak · Interactive map from OpenSkiMap',
  'the panel button reads Open the trail map and names the official and interactive maps');
  await officialImageChecks(page, 'official trail map', { shotName: 'desktop-14b-official-trail-map.png' });
  const tmFixture = path.join(REPO, 'tests', 'map', 'fixtures', 'trailmap', 'alpha-peak.json');
  await trailMapChecks(page, 'trail map', tmFixture, { shotName: 'desktop-14-trail-map.png', base: [-106.37, 39.64] });
  await trailMapChecks(page, 'trail map from the map control', tmFixture, { via: 'control', fresh: false, base: [-106.37, 39.64] });
  check(await page.locator('.trailmap-runs .run-group').count() >= 5, 'trail map lists runs by trail sign');
  check(await page.locator('dialog.trailmap-dialog .trailmap-kind').innerText() === 'Interactive map from OpenSkiMap'
    && await page.locator('dialog.trailmap-dialog .official-trailmap a', { hasText: 'Official trail map from Alpha Peak' }).count() === 1,
  'the dialog names the drawn map and links the official one');

  // Phase 6: reviewed editorial with sources.
  const ed = page.locator('.editorial', { hasText: 'About Alpha Peak' });
  check(await ed.count() === 1, 'reviewed resort editorial renders');
  check(JSON.stringify(await ed.locator('.sub').allInnerTexts()) === JSON.stringify(['Overview', 'Culture', "Alexandre's take"]), 'editorial shows overview, culture and Alexandre\'s take');
  check(await ed.locator('strong', { hasText: 'bold' }).count() === 1 && await ed.locator('a[href="https://example.com/fixture/editorial"]').count() === 1, 'editorial Markdown renders bold and links');
  check(await ed.locator('.editorial-text p').count() === 4, 'editorial paragraphs split');
  check((await ed.innerText()).includes('Sources: Synthetic fixture: resort facts') && (await ed.innerText()).includes('Reviewed Oct 10, 2026.'), 'editorial cites sources and review date');
  const rrFact = page.locator('.housing .fact', { hasText: 'Reported rent near the resort' });
  check((await rrFact.innerText()).includes('$700 to $1,000 per month') && (await rrFact.innerText()).includes('Range from 4 reports')
    && await rrFact.locator('.badge-reported').count() === 1, 'reported area rent shows a Reported badge and its report count');

  // Phase 7: report form (endpoint intercepted; nothing leaves the test).
  const posted = [];
  let failNext = false;
  const accepts = [];
  await page.route('https://reports.example.test/submit', async (route) => {
    accepts.push(route.request().headers().accept);
    if (failNext) { failNext = false; await route.fulfill({ status: 500, contentType: 'application/json', body: '{"ok":false}' }); return; }
    posted.push(JSON.parse(route.request().postData()));
    await route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' });
  });
  const form = page.locator('.report-form');
  check(await form.count() === 1, 'report form shows when an endpoint is configured');
  check(JSON.stringify(await form.locator('select[name=kind] option').allInnerTexts()) === JSON.stringify(['Hourly pay', 'Rent I paid near the resort', 'Rent at a listed housing site']), 'report kinds include listed housing once detail loads');
  await form.locator('input[name=amount]').fill('2');
  await form.locator('input[name=proof_url]').fill('ftp://nope');
  await form.locator('button[type=submit]').click();
  check(await form.locator('.form-error', { hasText: 'Choose your certification level.' }).count() === 1, 'pay report needs a cert level');
  check(await form.locator('.form-error', { hasText: 'between $5 and $300' }).count() === 1, 'hourly value range validated');
  check(await form.locator('.form-error', { hasText: 'starts with https://' }).count() === 1, 'proof link validated');
  check(await form.locator('[aria-invalid="true"]').count() === 3 && posted.length === 0, 'invalid fields flagged and nothing sent');
  await shot(page, 'desktop-12-report-form-errors.png');
  await form.locator('select[name=cert_level]').selectOption('level_2');
  await form.locator('input[name=amount]').fill('24.5');
  await form.locator('input[name=proof_url]').fill('https://example.com/stub.pdf');
  // A failed send shows an error with a retry that resends the same report.
  failNext = true;
  await form.locator('button[type=submit]').click();
  await page.waitForFunction(() => /could not be sent/.test(document.querySelector('.form-status').textContent), null, { timeout: 5000 });
  check(await form.locator('.report-retry').isVisible() && posted.length === 0, 'a failed send shows an error and a retry button');
  await form.locator('.report-retry').click();
  await page.waitForFunction(() => document.querySelector('.form-status').textContent === 'Thanks. Your report goes to review before anything appears on the map.', null, { timeout: 5000 });
  check(await form.locator('.report-retry').isHidden(), `retry sends it and shows the review message (${await form.locator('.form-status').innerText()})`);
  check(posted.length === 1 && posted[0].resort_id === 'alpha-peak' && posted[0].kind === 'pay' && posted[0].cert_level === 'level_2'
    && posted[0].hourly_usd === 24.5 && /^\d{4}-\d{2}$/.test(posted[0].season) && posted[0].proof_url === 'https://example.com/stub.pdf'
    && posted[0]._subject === 'Career Map report: Alpha Peak',
    `pay report posts the import columns and a subject (${JSON.stringify(posted[0])})`);
  check(accepts.every((a) => a === 'application/json'), 'the form asks for a JSON answer (Accept: application/json)');
  await form.locator('select[name=kind]').selectOption('housing');
  check(await form.locator('[data-field=cert_level]').isHidden() && await form.locator('[data-field=housing_site_id]').isVisible()
    && (await form.locator('[data-field=amount] label').textContent()) === 'Monthly rent in USD', 'housing report asks for a site and a monthly rent');
  await form.locator('select[name=housing_site_id]').selectOption('alpha-town-lease');
  await form.locator('input[name=amount]').fill('875');
  await form.locator('button[type=submit]').click();
  await page.waitForFunction((n) => document.querySelector('.form-status').textContent.includes('goes to review') && document.querySelector('.form-status').dataset.n !== n, '', { timeout: 5000 });
  await page.waitForTimeout(200);
  check(posted.length === 2 && posted[1].housing_site_id === 'alpha-town-lease' && posted[1].monthly_usd === 875 && !('cert_level' in posted[1]), 'housing report posts site and monthly value');
  check(await page.locator('#panel-content').evaluate((el) => !el.innerText.includes('875')), 'submitted values are never displayed');
  await page.locator('#panel-scroll').evaluate((el) => { el.scrollTop = 900; });
  await page.waitForTimeout(200);
  await shot(page, 'desktop-05-resort-charts.png');

  // Draft Tier A, estimated density.
  await page.goBack();
  await page.waitForURL(/fixture-front-range\/(\?|$)/);
  check(await heading(page) === 'Fixture Front Range', 'back button returns to cluster');
  await page.goForward();
  await page.waitForURL(/alpha-peak/);
  check(await heading(page) === 'Alpha Peak', 'forward button returns to resort');
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await page.locator('.resort-list a', { hasText: 'Bravo Bowl' }).click();
  await page.waitForFunction(() => document.querySelectorAll('.climate canvas').length >= 5);
  check(await page.locator('.tier-row .tier-draft', { hasText: 'Draft profile' }).count() === 1, 'resort shows Draft profile tag');
  check(await page.locator('.badge-reported').count() >= 1, 'reported badge renders');
  check(await page.locator('.score-block .not-verified', { hasText: 'Scoring model is being finalized' }).count() === 1, 'assumptions_unset renders being finalized');
  check(!/professionalism|not yet rated/i.test(await page.locator('#panel-content').innerText()), 'no professionalism line on a resort without career data');
  check(await page.locator('.assumptions').count() === 0, 'assumptions_unset shows no assumptions list');
  check(await page.locator('.src-tag', { hasText: 'Estimated' }).count() === 1, 'density chart labelled Estimated');
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await page.locator('.resort-list a', { hasText: 'Charlie Hill' }).click();
  await page.waitForURL(/charlie-hill/);
  check(await page.locator('.score-block .not-verified', { hasText: 'Not enough verified data yet' }).count() === 1, 'insufficient_data renders not enough data');

  // Lifts only detail (the shape of real Tier A data today), then leave detail mode.
  await page.evaluate(() => window.__careerMap.router.go({ level: 'resort', stateCode: 'UT', clusterId: 'fixture-wasatch-like', resortId: 'foxtrot-basin' }));
  await page.waitForFunction(() => document.querySelectorAll('.detail-toggles label').length > 0, null, { timeout: 10000 });
  check(JSON.stringify(await page.locator('.detail-toggles label').allTextContents()) === JSON.stringify(['Lifts']), 'layers without data are hidden');
  check(await page.locator('.housing .not-verified', { hasText: 'No employee housing listed publicly yet.' }).count() === 1, 'empty housing state');
  const zori = page.locator('.housing .housing-rent .rent-line');
  check((await zori.locator('.rent-text').innerText()) === 'Zillow typical rent (ZORI) $1,150 a month (Fixture County, UT, Nov 2024)'
    && await zori.locator('.tier-stale').count() === 1 && await zori.locator('.badge-published').count() === 1,
  'fallback rent: Zillow typical rent with its place and month, flagged Needs update when older than 18 months');
  // Leave to a resort without detail.
  await page.evaluate(() => window.__careerMap.router.go({ level: 'resort', stateCode: 'CO', clusterId: 'fixture-front-range', resortId: 'charlie-hill' }));
  await page.waitForURL(/charlie-hill/);
  await mapIdle(page);
  check(await page.locator('#detail-layers').isHidden() && await page.locator('body.detail-mode').count() === 0, 'leaving the resort leaves detail mode');
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['detail-lifts'] }).length) === 0, 'detail layers cleared after leaving');

  // Indoor facility record.
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await page.locator('.resort-list a', { hasText: 'Mike Snow Dome' }).click();
  await page.waitForURL(/mike-dome/);
  check(await page.locator('.tier-row .tier-facility', { hasText: 'Indoor ski facility' }).count() === 1, 'indoor facility label');
  check(await page.locator('.criteria .criterion', { hasText: 'Year round training' }).count() === 1, 'criterion label Year round training');
  await shot(page, 'desktop-06b-indoor.png');

  // Sparse resort: nulls and no climate.
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await page.locator('.resort-list a', { hasText: 'Delta Ridge' }).click();
  await page.waitForURL(/delta-ridge/);
  check(await page.locator('.not-verified', { hasText: 'Not yet verified' }).count() >= 8, 'null values render Not yet verified');
  check(await page.locator('.climate', { hasText: 'Climate data is being compiled' }).count() === 1, 'missing climate message');
  check(await page.locator('.panel-section', { hasText: 'Career data is being collected.' }).count() === 1, 'career null renders being collected');
  check(await page.locator('.editorial').count() === 0, 'no editorial section when the build has none');
  check(await page.locator('.housing .not-verified', { hasText: 'No employee housing listed publicly yet.' }).count() === 1, 'resort without detail shows housing empty state');
  check(!w.requests.some((u) => u.includes('/detail/delta-ridge.json')), 'no detail fetch when detail_available is false');
  check(!w.requests.some((u) => u.includes('/climate/delta-ridge.json')), 'no climate fetch when climate_available is false');
  await shot(page, 'desktop-06-resort-sparse.png');

  // Comparison.
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await page.getByRole('button', { name: 'Compare resorts' }).click();
  const submit = page.getByRole('button', { name: 'Compare selected' });
  check(await submit.isDisabled(), 'compare disabled with fewer than 2 picks');
  for (const id of ['alpha-peak', 'bravo-bowl', 'charlie-hill', 'delta-ridge']) await page.locator(`#cmp-${id}`).check();
  check(await submit.isEnabled(), 'compare enabled with 2 to 4 picks');
  await submit.click();
  await page.waitForURL(/compare=alpha-peak,bravo-bowl,charlie-hill,delta-ridge/);
  await page.waitForFunction(() => document.querySelectorAll('.climate canvas').length === 2, null, { timeout: 10000 });
  await mapIdle(page);
  await page.waitForTimeout(400);
  check(await heading(page) === 'Compare resorts in Fixture Front Range', 'comparison heading');
  check(await page.locator('.compare-table tbody tr').count() === 7, 'comparison table rows');
  check(await page.locator('.compare-table thead th').count() === 4, 'comparison table has 4 resorts');
  check(await page.locator('.not-verified', { hasText: 'Climate data is being compiled for Delta Ridge' }).count() === 1, 'comparison notes missing climate');
  await shot(page, 'desktop-07-compare.png');

  // Map click on a resort.
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await mapIdle(page);
  await clickMapAt(page, [-105.90, 39.68]);
  await page.waitForURL(/charlie-hill/);
  check(await heading(page) === 'Charlie Hill', 'map click on resort opens resort');

  // Keyboard: Tab from heading reaches a panel link and Enter follows it.
  await page.locator('.crumbs a', { hasText: 'Colorado' }).click();
  await page.locator('#panel-heading').focus();
  await page.keyboard.press('Tab');
  const focused = await page.evaluate(() => document.activeElement && document.activeElement.textContent);
  check(/Fixture/.test(focused || ''), 'Tab moves from heading to the first cluster link');
  await page.keyboard.press('Enter');
  await page.waitForURL(/\/map\/co\/fixture-/);
  check((await heading(page)).startsWith('Fixture'), 'Enter on a cluster link navigates');

  // List view.
  await page.getByRole('button', { name: 'List view' }).click();
  check(await page.locator('#list-view').isVisible(), 'list view visible');
  check(await page.locator('#map').isHidden(), 'map hidden in list view');
  check(await page.locator('#list-view a.tree-resort').count() === 14, 'list view lists every resort and facility');
  await page.getByRole('radio', { name: 'Indoor and training' }).check();
  check(await page.locator('#list-view a.tree-resort').count() === 2, 'facility filter applies to the list view');
  check(await page.locator('#list-view .tree-state').count() === 2, 'filter drops states with no match');
  await shot(page, 'desktop-08b-list-filtered.png');
  await page.getByRole('radio', { name: 'Ski areas' }).check();
  check(await page.locator('#list-view a.tree-resort').count() === 12, 'ski area filter');
  await page.getByRole('radio', { name: 'All', exact: true }).check();
  await shot(page, 'desktop-08-list-view.png');
  await page.locator('#list-view a.tree-resort', { hasText: 'Kilo Notch' }).click();
  await page.waitForURL(/\/map\/vt\/fixture-green-ridge\/kilo-notch\//);
  check(await heading(page) === 'Kilo Notch', 'list view link navigates');
  check(await page.locator('#list-view a[aria-current="page"]', { hasText: 'Kilo Notch' }).count() === 1, 'list view marks current resort');
  await page.getByRole('button', { name: 'Map view' }).click();
  check(await page.locator('#map').isVisible(), 'map returns');

  // Router fallbacks (in page, against the loaded index).
  const res = await page.evaluate(async () => {
    const { resolve } = await import('/map/js/router.js');
    const ix = window.__careerMap.index;
    const r = (p, q = '') => { const v = resolve(ix, p, q); return [v.level, v.stateCode, v.clusterId, v.resortId, v.fellBack].join('|'); };
    return {
      badState: r(['zz', 'fixture-front-range']),
      badCluster: r(['co', 'nope']),
      badResort: r(['co', 'fixture-front-range', 'nope']),
      wrongState: r(['ut', 'fixture-front-range', 'alpha-peak']),
      otherCluster: r(['co', 'fixture-high-desert', 'alpha-peak']),
      multi: r(['nv', 'fixture-lake-crest', 'hotel-lake']),
      cmpOne: r(['co', 'fixture-front-range'], '?compare=alpha-peak'),
      cmpBad: r(['co', 'fixture-front-range'], '?compare=alpha-peak,kilo-notch'),
    };
  });
  check(res.badState === 'national||||true', 'unknown state falls back to national');
  check(res.badCluster === 'state|CO|||true', 'unknown cluster falls back to state');
  check(res.badResort === 'cluster|CO|fixture-front-range||true', 'unknown resort falls back to cluster');
  check(res.wrongState === 'resort|CO|fixture-front-range|alpha-peak|true', 'wrong state segment is corrected');
  check(res.otherCluster === 'cluster|CO|fixture-high-desert||true', 'resort outside cluster falls back to cluster');
  check(res.multi === 'resort|NV|fixture-lake-crest|hotel-lake|false', 'multi state cluster keeps URL state');
  check(res.cmpOne.startsWith('cluster|') && res.cmpBad.startsWith('cluster|'), 'invalid comparisons fall back to cluster');

  w.assertClean();
  await page.close();
}

async function phone(browser, base) {
  log('\nPhone 390x844, deep link stubs generated by pipeline/routes.py from fixtures');
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true });
  const page = await ctx.newPage();
  const w = watch(page, 'phone');

  await page.goto(`${base}/map/`);
  await ready(page, { start: false });
  check(await page.locator('#map-start').textContent() === 'Tap to explore the map', 'phone: start button reads "Tap to explore the map"');
  await shot(page, 'phone-00-start-map.png');
  // A tap anywhere on the picture starts the map.
  await page.mouse.click(195, 160);
  await page.waitForFunction(() => window.__careerMap.mapCtl, null, { timeout: 20000 });
  check(true, 'phone: a tap on the picture starts the map');
  await ready(page);
  await mapIdle(page);
  check(await page.locator('#panel').getAttribute('data-sheet') === 'half', 'sheet starts half open');
  await shot(page, 'phone-01-national.png');

  await page.goto(`${base}/map/co/fixture-front-range/alpha-peak/`);
  await ready(page);
  await page.waitForFunction(() => document.querySelectorAll('.climate canvas').length >= 5, null, { timeout: 10000 });
  await mapIdle(page);
  check(await heading(page) === 'Alpha Peak', 'deep link stub loads the resort');
  check((await page.title()).startsWith('Instructor pay, housing, and snow at Alpha Peak'), 'stub title matches');
  await shot(page, 'phone-02-resort-half.png');

  const handle = page.locator('#sheet-handle');
  await handle.click();
  await page.waitForTimeout(400);
  check(await page.locator('#panel').getAttribute('data-sheet') === 'full', 'tap on handle expands to full');
  await page.locator('#panel-scroll').evaluate((el) => { el.scrollTop = 1100; });
  await page.waitForTimeout(300);
  await shot(page, 'phone-03-resort-full-charts.png');

  // Drag the handle down to peek.
  const box = await handle.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, box.y + 300, { steps: 6 });
  await page.mouse.move(box.x + box.width / 2, 790, { steps: 6 });
  await page.mouse.up();
  await page.waitForTimeout(400);
  check(await page.locator('#panel').getAttribute('data-sheet') === 'peek', 'drag down snaps to peek');
  await shot(page, 'phone-04-peek.png');

  await page.keyboard.press('Tab'); // keyboard resize support
  await handle.focus();
  await page.keyboard.press('ArrowUp');
  await page.waitForTimeout(300);
  check(await page.locator('#panel').getAttribute('data-sheet') === 'half', 'ArrowUp on handle opens to half');

  await page.locator('.crumbs a', { hasText: 'Fixture Lake Crest' }).count().then(async (n) => {
    check(n === 0, 'breadcrumb shows the current cluster only');
  });
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await page.waitForURL(/\/map\/co\/fixture-front-range\/$/);
  await mapIdle(page);
  await shot(page, 'phone-05-cluster.png');
  await page.getByRole('button', { name: 'Compare resorts' }).click();
  await page.locator('#cmp-alpha-peak').check();
  await page.locator('#cmp-bravo-bowl').check();
  await page.getByRole('button', { name: 'Compare selected' }).click();
  await page.waitForURL(/compare=/);
  await page.waitForFunction(() => document.querySelectorAll('.climate canvas').length === 2, null, { timeout: 10000 });
  await handle.click();
  await page.waitForTimeout(400);
  await shot(page, 'phone-06-compare.png');

  // Detail map on phone.
  await page.goto(`${base}/map/co/fixture-front-range/alpha-peak/`);
  await ready(page);
  await page.waitForSelector('.site-select', { timeout: 10000 });
  await mapIdle(page);
  // Phones keep the layers panel, with the resort detail layers, in a sheet behind the LAYERS button.
  check(await page.locator('#detail-layers').isHidden() && await page.locator('#layers-toggle').getAttribute('aria-expanded') === 'false',
    'phone: the detail layers wait in the closed layers sheet');
  await page.locator('#layers-toggle').click();
  check(await page.locator('#detail-layers').isVisible() && await page.locator('#layer-lifts').isVisible(), 'phone: LAYERS opens the sheet with the detail layers');
  await page.locator('#detail-layers summary').click();
  check(await page.locator('#layer-lifts').isHidden(), 'phone: the detail layers fold on tap');
  await page.locator('#detail-layers summary').click();
  await page.locator('#layers-close').click();
  check(await page.locator('#layers-panel').isHidden() && await page.evaluate(() => document.activeElement.id === 'layers-toggle'), 'phone: Close shuts the sheet and focus returns to LAYERS');
  await page.locator('.site-select', { hasText: 'Fixture Town Lease' }).click();
  await page.waitForTimeout(400);
  await shot(page, 'phone-09-detail-map.png');
  await handle.click();
  await page.waitForTimeout(300);
  await page.locator('#panel-scroll').evaluate((el) => { el.scrollTop = el.querySelector('.housing').offsetTop - 40; });
  await page.waitForTimeout(200);
  await shot(page, 'phone-10-housing.png');
  await officialImageChecks(page, 'phone official trail map', { phone: true, shotName: 'phone-11a-official-trail-map.png' });
  await trailMapChecks(page, 'phone trail map', path.join(REPO, 'tests', 'map', 'fixtures', 'trailmap', 'alpha-peak.json'),
    { shotName: 'phone-11-trail-map.png', phone: true, base: [-106.37, 39.64] });

  // Multi state cluster stub under the second state.
  await page.goto(`${base}/map/nv/fixture-lake-crest/`);
  await ready(page);
  check(await heading(page) === 'Fixture Lake Crest', 'second state cluster stub loads');
  check(await page.locator('link[rel=canonical]').getAttribute('href') === 'https://instructorgrindset.com/map/ca/fixture-lake-crest/', 'multi state cluster canonical uses first state');

  // Stale stub falls back to the nearest valid level.
  await page.goto(`${base}/map/co/retired-cluster/`);
  await ready(page);
  check(await heading(page) === 'Colorado', 'stale cluster link falls back to the state');
  check(new URL(page.url()).pathname === '/map/co/', 'URL rewritten to the fallback view');
  check(await page.locator('.notice').count() === 1, 'fallback notice shown');
  await shot(page, 'phone-07-fallback.png');

  await page.getByRole('button', { name: 'List view' }).click();
  await page.waitForTimeout(300);
  await shot(page, 'phone-08-list-view.png');

  w.assertClean();
  await ctx.close();
}

async function desktopStub(browser, base) {
  log('\nDesktop deep link stub');
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const w = watch(page, 'desktop stub');
  const quiet = trackInflight(page);
  await page.goto(`${base}/map/ca/fixture-lake-crest/hotel-lake/`);
  await ready(page);
  await page.waitForFunction(() => document.querySelectorAll('.climate canvas').length >= 5, null, { timeout: 10000 });
  await mapIdle(page);
  check(await heading(page) === 'Hotel Lake', 'desktop deep link loads the resort');
  check(await page.evaluate(() => document.querySelector('meta[name=description]').content.includes('Hotel Lake')), 'stub description per page');
  // Phase 8 load order: the stub embeds its record, the slim index feeds the first paint, and the
  // 2D first frame gives way to the WebGL map.
  const order = await page.evaluate(() => {
    const t = (n) => { const e = performance.getEntriesByName(n)[0]; return e ? e.startTime : null; };
    const res = (f) => performance.getEntriesByType('resource').filter((e) => e.name.includes(`/data/build/${f}`));
    return {
      record: JSON.parse(document.getElementById('resort-record').textContent).resort.id,
      index: res('map-index.json').length, geo: res('resorts.geojson').length,
      preview: t('careermap:preview'), load: t('careermap:map'), previewLeft: document.querySelectorAll('.map-preview').length,
      pending: document.querySelectorAll('.src-pending').length, links: document.querySelectorAll('#panel-content .src-link').length,
    };
  });
  check(order.record === 'hotel-lake', 'resort stub embeds its own record');
  check(order.index === 1 && order.geo === 0, 'first paint reads map-index.json and never resorts.geojson');
  check(order.preview != null && order.preview < order.load && order.previewLeft === 0, 'first map frame drawn before WebGL loads, then removed');
  check(order.pending === 0 && order.links > 0, `every source placeholder is filled (${order.links} source links)`);
  await shot(page, 'desktop-09-deep-link.png');

  // Older builds without map-index.json still work (resorts.json validated up front).
  await page.goto(`${base}/map/co/fixture-front-range/alpha-peak/?data=/legacy-build/`);
  await ready(page);
  await mapIdle(page);
  await page.waitForFunction(() => document.querySelectorAll('#panel-content .facts').length >= 3, null, { timeout: 10000 });
  check(await heading(page) === 'Alpha Peak' && await page.evaluate(() => window.__careerMap.index.resorts.size) === 14,
    'a build without map-index.json falls back to resorts.json');
  // Without heat/snowfall.json the snowfall mode falls back to the resort only surface.
  await page.goto(`${base}/map/?data=/legacy-build/`);
  await ready(page);
  await page.waitForFunction(() => document.querySelectorAll('.recolor-modes .filter-btn').length === 4, null, { timeout: 10000 });
  await page.locator('.recolor-modes .filter-btn[data-mode="snowfall"]').click();
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getStyle().layers.some((l) => l.id.startsWith('heat-snowfall-')), null, { timeout: 10000 });
  const fallback = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const ids = m.getStyle().layers.filter((l) => l.type === 'raster' && l.id.startsWith('heat-snowfall-')).map((l) => l.id);
    return { urls: ids.map((id) => m.getSource(id).url), credit: Boolean(m.getSource('heat-credit')), legend: document.getElementById('recolor-legend').textContent };
  });
  check(fallback.urls.length >= 1 && fallback.urls.every((u) => u.startsWith('data:image/png')) && !fallback.credit
    && !/NOAA/.test(fallback.legend) && /smoothed estimates/.test(fallback.legend),
    `without the snowfall rasters the map draws the resort only surface (${fallback.urls.length} images)`);
  // Without heat/season.json the season mode draws in the browser, with the same classes and the same fade.
  const t0 = Date.now();
  await page.locator('.recolor-modes .filter-btn[data-mode="season"]').click();
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getStyle().layers.some((l) => l.id.startsWith('heat-season-')), null, { timeout: 15000 });
  const seasonFallback = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const ids = m.getStyle().layers.filter((l) => l.type === 'raster' && l.id.startsWith('heat-season-')).map((l) => l.id);
    return { urls: ids.map((id) => m.getSource(id).url), legend: document.getElementById('recolor-legend').textContent };
  });
  const seasonClear = await sampleHeat(page, [[-107.5, 43.6]]);
  const seasonIn = await sampleHeat(page, [[-112.5, 37.6]]);
  check(seasonFallback.urls.length >= 1 && seasonFallback.urls.every((u) => u.startsWith('data:image/png')) && /stay clear/.test(seasonFallback.legend)
    && seasonClear[0][3] === 0 && seasonIn[0][3] >= 0.33 * 255,
    `without the season rasters the browser draws them (${Date.now() - t0} ms; WY clear ${seasonClear[0][3]}, UT ${seasonIn[0][3]})`);
  await page.goto(`${base}/map/`);
  await ready(page);
  // The start click begins a second wave of loads (full data, sources, the recolor control, state outlines) and
  // postings.json loads at idle for the Hiring now count. Wait for each to report done, then for the network to go
  // quiet, so the next page load aborts nothing.
  await mapIdle(page);
  await page.waitForFunction(() => {
    const c = window.__careerMap;
    return c.index.detailsReady && c.index.sourcesReady && document.getElementById('recolor-legend');
  }, null, { timeout: 15000 });
  await quiet();
  await page.goto(`${base}/map/co/fixture-front-range/?compare=alpha-peak,charlie-hill`);
  await ready(page);
  await page.waitForFunction(() => document.querySelectorAll('.climate canvas').length === 2, null, { timeout: 10000 });
  check(await heading(page) === 'Compare resorts in Fixture Front Range', 'comparison deep link loads from a stub');

  // Without JavaScript the stub still carries the resort summary (Phase 8 prerender).
  const nojs = await browser.newContext({ javaScriptEnabled: false, viewport: { width: 1280, height: 800 } });
  const np = await nojs.newPage();
  await np.goto(`${base}/map/co/fixture-front-range/alpha-peak/`);
  const text = await np.locator('#panel-content').innerText();
  check((await np.locator('#panel-heading').textContent()) === 'Alpha Peak' && text.includes('Operator compensation') && text.includes('5,300')
    && text.includes('Level 1'), 'no JS visitors see the prerendered resort summary');
  check(await np.locator('#panel-content a[href="/contact"]').count() === 1 && await np.locator('#panel-content .related a').count() === 5, 'prerendered page links the consultation and related tools');
  const ld = JSON.parse(await np.locator('script[type="application/ld+json"]').textContent());
  check(ld['@graph'][0]['@type'] === 'SkiResort' && ld['@graph'][0].geo.latitude === 39.64, 'JSON-LD SkiResort with geo');
  check((await np.locator('meta[property="og:title"]').getAttribute('content')) === 'Instructor pay, housing, and snow at Alpha Peak', 'Open Graph title');
  await np.screenshot({ path: path.join(SHOTS, 'desktop-13-no-js.png') });
  await nojs.close();
  w.assertClean();
  await page.close();
}

// The open map area: the map container minus the padding of the last fit (map.js openPadding: the side panel or the
// sheet, the layers panel on wide screens, the zoom column and the legend strip), in page pixels. The pan limit
// centers on it.
function openArea(page) {
  return page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const c = m.getContainer().getBoundingClientRect();
    const pad = window.__careerMap.mapCtl.openPadding;
    const box = { left: c.left + pad.left, top: c.top + pad.top, right: c.right - pad.right, bottom: c.bottom - pad.bottom };
    return { ...box, cx: (box.left + box.right) / 2, cy: (box.top + box.bottom) / 2, cont: { left: c.left, top: c.top, width: c.width, height: c.height } };
  });
}

// lng, lat in page pixels.
function pagePoint(page, ll) {
  return page.evaluate((x) => {
    const m = window.__careerMap.mapCtl.map;
    const c = m.getContainer().getBoundingClientRect();
    const p = m.project(x);
    return { x: c.left + p.x, y: c.top + p.y };
  }, ll);
}

// Drag the map with the mouse (press, move, pause so no inertia, release) until `ll` sits at `to`, in strokes that
// start and end inside the open area, clear of the zoom buttons and the chip rows along its top. Returns the strokes.
async function dragTo(page, ll, to, area) {
  const w = area.right - area.left; const hgt = area.bottom - area.top;
  let strokes = 0;
  for (; strokes < 6; strokes++) {
    const at = await pagePoint(page, ll);
    let dx = to.x - at.x; let dy = to.y - at.y;
    if (Math.hypot(dx, dy) < 1.5) break;
    const sx = dx >= 0 ? area.left + 0.15 * w : area.right - 0.15 * w;
    const sy = dy >= 0 ? area.top + 0.25 * hgt : area.bottom - 0.15 * hgt;
    dx = Math.max(area.left + 10 - sx, Math.min(area.right - 10 - sx, dx));
    dy = Math.max(area.top + 0.25 * hgt - sy, Math.min(area.bottom - 10 - sy, dy));
    await page.mouse.move(sx, sy);
    await page.mouse.down();
    await page.mouse.move(sx + dx, sy + dy, { steps: 25 });
    await page.waitForTimeout(250);
    await page.mouse.up();
    await page.waitForFunction(() => !window.__careerMap.mapCtl.map.isMoving(), null, { timeout: 5000 }).catch(() => {});
  }
  return strokes;
}

const ANCHORAGE = [-149.9, 61.22];

async function alaskaChecks(page, vp, akResorts, base) {
  const tag = `real data ${vp.name}`;
  // National start view: the lower 48 in the middle, Alaska at its true place up and to the left.
  const nat = await page.evaluate(([a, ak]) => {
    const m = window.__careerMap.mapCtl.map;
    const style = m.getStyle();
    const pts = ak.map((r) => m.project([r.lon, r.lat]));
    const lower = m.project([-98.6, 39.8]);
    const anch = m.project(a);
    return {
      inset: style.layers.filter((l) => /inset/.test(l.id)).length + Object.keys(style.sources).filter((id) => /inset/.test(id)).length,
      zoom: m.getZoom(), minZoom: m.getMinZoom(), maxBounds: m.getMaxBounds(), worldCopies: m.getRenderWorldCopies(),
      upLeft: pts.every((p) => p.x < lower.x && p.y < lower.y) && anch.x < lower.x && anch.y < lower.y,
      states: [...new Set(m.queryRenderedFeatures({ layers: ['states-fill'] }).map((f) => f.properties.code))],
    };
  }, [ANCHORAGE, akResorts]);
  check(nat.inset === 0 && !fs.existsSync(path.join(REPO, 'map', 'js', 'inset.js')), `${tag}: no Alaska inset (no inset layers or sources, map/js/inset.js is gone)`);
  check(nat.upLeft, `${tag}: the national view keeps the lower 48 in the middle with Alaska at its true place up and to the left`);
  check(!nat.states.some((c) => ['PR', 'VI', 'GU', 'MP', 'AS', 'HI'].includes(c)), `${tag}: territories never draw`);
  check(nat.maxBounds === null && nat.worldCopies, `${tag}: no maxBounds; the pan limit (config.pan) and world copies take its place`);
  await shot(page, `alaska-01-${vp.name}-national-start.png`);

  // Click, hold and drag Alaska to the middle of the open map area at the national zoom.
  const area = await openArea(page);
  const strokes = await dragTo(page, ANCHORAGE, { x: area.cx, y: area.cy }, area);
  const anchAt = await pagePoint(page, ANCHORAGE);
  const zoomAfter = await page.evaluate(() => window.__careerMap.mapCtl.map.getZoom());
  check(Math.hypot(anchAt.x - area.cx, anchAt.y - area.cy) < 3 && Math.abs(zoomAfter - nat.zoom) < 1e-6,
    `${tag}: a mouse drag (${strokes} stroke${strokes === 1 ? '' : 's'}) brings Anchorage to the middle of the open map area at the national zoom ${nat.zoom.toFixed(2)} (off by ${Math.hypot(anchAt.x - area.cx, anchAt.y - area.cy).toFixed(1)} px)`);
  // Park the cursor on the panel, so no hover tooltip shows in the screenshots.
  const panelBox = await page.locator('#panel').boundingBox();
  await page.mouse.move(panelBox.x + panelBox.width / 2, panelBox.y + Math.min(panelBox.height / 2, 200));
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.loaded(), null, { timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(300);
  const real = await page.evaluate((ak) => {
    const m = window.__careerMap.mapCtl.map;
    const got = new Map();
    for (const f of m.queryRenderedFeatures({ layers: ['resorts', 'resorts-facility'].filter((id) => m.getLayer(id)) })) {
      if (f.properties.state === 'AK') got.set(f.properties.id, f.geometry.coordinates);
    }
    const off = ak.map((r) => { const c = got.get(r.id); return c ? Math.max(Math.abs(c[0] - r.lon), Math.abs(c[1] - r.lat)) : Infinity; });
    return { n: got.size, worst: Math.max(...off), akState: m.queryRenderedFeatures({ layers: ['states-fill'] }).some((f) => f.properties.code === 'AK') };
  }, akResorts);
  check(real.n === akResorts.length && real.worst < 0.05 && real.akState,
    `${tag}: all ${akResorts.length} Alaska resorts and Alaska's outline draw at their real coordinates (${real.n} found, worst ${real.worst.toFixed(4)} degrees off)`);
  await shot(page, `alaska-02-${vp.name}-dragged-to-middle.png`);

  // Further: the pan limit lets Anchorage, the far Aleutians (west of 180 degrees) and the Arctic coast reach the
  // middle at lower zooms too, and stops a drag far past Alaska.
  const further = await page.evaluate(({ area: a, pts }) => {
    const m = window.__careerMap.mapCtl.map;
    const c = m.getContainer().getBoundingClientRect();
    const mid = [a.cx - c.left, a.cy - c.top];
    const put = (ll, z) => {
      m.jumpTo({ center: ll, zoom: z });
      const p = m.project(ll);
      m.jumpTo({ center: m.unproject([p.x - (mid[0] - c.width / 2), p.y - (mid[1] - c.height / 2)]) });
      const q = m.project(ll);
      return Math.hypot(q.x - mid[0], q.y - mid[1]);
    };
    const z0 = m.getZoom();
    const out = { at: pts.map(([ll, dz]) => put(ll, Math.max(m.getMinZoom(), z0 - dz))) };
    // Far past Alaska (central Asia, then Japan): the middle of the open area stops at the pan box's west edge.
    const stop = (lng) => { m.jumpTo({ center: [lng, 50], zoom: z0 }); const x = m.unproject(mid); return [x.lng > 0 ? x.lng - 360 : x.lng, x.lat]; };
    [out.stopLng, out.stopLat] = stop(100);
    out.stopAgain = stop(140)[0];
    return out;
  }, { area, pts: [[ANCHORAGE, 0.8], [[172.9, 52.9], 0], [[-156.79, 71.29], 0]] });
  check(further.at.every((d) => d < 1), `${tag}: Anchorage at a lower zoom, the far Aleutians and the Arctic coast each reach the middle (off by ${further.at.map((d) => d.toFixed(2)).join(', ')} px)`);
  check(Math.abs(further.stopLng - -190) < 1.5 && Math.abs(further.stopAgain - further.stopLng) < 1e-6 && further.stopLat > 18 && further.stopLat < 72,
    `${tag}: a pan far past Alaska stops at the pan box, 190 W (the middle stays at ${further.stopLng.toFixed(2)}, ${further.stopLat.toFixed(2)})`);

  // Zoom out over Alaska and the lower 48 together.
  const both = await page.evaluate(({ area: a, ak }) => {
    const m = window.__careerMap.mapCtl.map;
    const c = m.getContainer().getBoundingClientRect();
    const padding = { top: a.top - c.top + 12, left: a.left - c.left + 12, right: c.right - a.right + 12, bottom: c.bottom - a.bottom + 12 };
    const cam = m.cameraForBounds([[-168.0, 24.5], [-66.9, 71.4]], { padding });
    const reachable = cam.zoom >= m.getMinZoom() - 1e-9;
    m.jumpTo({ center: cam.center, zoom: Math.max(cam.zoom, m.getMinZoom()) });
    const ins = (ll) => { const p = m.project(ll); return p.x >= a.left - c.left && p.x <= a.right - c.left && p.y >= a.top - c.top && p.y <= a.bottom - c.top; };
    const shown = { alaska: ak.every((r) => ins([r.lon, r.lat])), maine: ins([-68.9, 44.9]), california: ins([-120.0, 39.2]), florida: ins([-81.8, 24.6]) };
    const zoom = m.getZoom();
    m.zoomTo(0, { duration: 0 });
    const floor = m.getZoom();
    const spanDeg = (c.width * 360) / (512 * 2 ** floor);
    return { reachable, zoom, shown, floor, minZoom: m.getMinZoom(), spanDeg, cam: { center: cam.center, zoom: Math.max(cam.zoom, m.getMinZoom()) } };
  }, { area, ak: akResorts });
  check(both.reachable && Object.values(both.shown).every(Boolean),
    `${tag}: zooming out to ${both.zoom.toFixed(2)} shows every Alaska resort and the lower 48 (Maine, California, the Keys) together in the open map area`);
  check(Math.abs(both.floor - both.minZoom) < 1e-6 && both.spanDeg < 239,
    `${tag}: zoom out stops at ${both.floor.toFixed(2)}, where the screen spans ${Math.round(both.spanDeg)} degrees, so the map never sits beside its own world copy`);
  await page.evaluate((cam) => window.__careerMap.mapCtl.map.jumpTo(cam), both.cam);
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.loaded(), null, { timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(300);
  await shot(page, `alaska-03-${vp.name}-zoomed-out-both.png`);

  if (vp.name !== 'desktop') {
    await page.evaluate(() => window.__careerMap.mapCtl.refit());
    await mapIdle(page);
    return;
  }
  // From the national view, clicking Alaska in the state list flies to it; clicking a resort at its true place
  // opens it there.
  await page.evaluate(() => window.__careerMap.mapCtl.refit());
  await mapIdle(page);
  await page.locator('.nav-list a', { hasText: /^Alaska/ }).first().click();
  await page.waitForURL(/\/map\/ak\/$/, { timeout: 10000 });
  await mapIdle(page);
  const st = await page.evaluate((ak) => {
    const m = window.__careerMap.mapCtl.map;
    const c = m.getContainer().getBoundingClientRect();
    const p = document.getElementById('panel').getBoundingClientRect();
    return { zoom: m.getZoom(), inView: ak.every((r) => { const q = m.project([r.lon, r.lat]); return q.x > 0 && q.y > 0 && q.x < Math.min(c.width, p.left - c.left) && q.y < c.height; }) };
  }, akResorts);
  check(st.zoom > nat.zoom && st.inView, `${tag}: clicking Alaska in the state list flies to it at its true place (zoom ${st.zoom.toFixed(2)}, every resort in view)`);
  // The resort farthest from any other is the clearest click target.
  const far = akResorts.filter((r) => r.facility === 'ski_area' || !r.facility).map((r) => ({ r, d: Math.min(...akResorts.filter((o) => o !== r).map((o) => Math.hypot(o.lon - r.lon, o.lat - r.lat))) }))
    .sort((a, b) => b.d - a.d)[0].r;
  await clickMapAt(page, [far.lon, far.lat]);
  await page.waitForURL(new RegExp(`/map/ak/.+/${far.id}/$`), { timeout: 10000 });
  await mapIdle(page);
  const after = await page.evaluate((r) => { const c = window.__careerMap.mapCtl.map.getCenter(); return Math.abs(c.lng - r.lon) < 1 && Math.abs(c.lat - r.lat) < 1; }, far);
  check(after, `${tag}: clicking ${far.id} at its true place opens it there`);
  await page.goto(`${base}/map/`);
  await ready(page);
  await mapIdle(page);
}

async function realData(browser, base) {
  log('\nReal data/build output');
  const has = fs.existsSync(path.join(REPO, 'data', 'build', 'resorts.json'));
  if (!has) { log('  skip data/build/resorts.json not present'); return; }
  const n = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'resorts.json'), 'utf8')).resorts.length;
  for (const vp of [{ width: 1280, height: 800, name: 'desktop' }, { width: 390, height: 844, name: 'phone' }]) {
    const page = await browser.newPage({ viewport: { width: vp.width, height: vp.height } });
    const w = watch(page, `real data ${vp.name}`);
    const t0 = Date.now();
    await page.goto(`${base}/map/`);
    await ready(page);
    const tReady = Date.now() - t0;
    await mapIdle(page);
    const tIdle = Date.now() - t0;
    check(await heading(page) === 'United States', `real data ${vp.name}: national view renders (${n} resorts); ready ${tReady} ms, map idle ${tIdle} ms`);
    check(await page.locator('#dev-badge').isHidden(), `real data ${vp.name}: no fixture badge`);
    if (vp.name === 'desktop') {
      const geo = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'resorts.geojson'), 'utf8')).features;
      const props = { lucrativeness: 'lucrativeness_mid', season: 'season_length_days', snowfall: 'snowfall_annual_in' };
      check(!/professionalism/i.test(await page.locator('body').innerText()), 'real data: no professionalism text on the national view');
      for (const [mode, prop] of Object.entries(props)) {
        const has = geo.some((f) => f.properties[prop] != null);
        const btn = page.locator(`.recolor-modes .filter-btn[data-mode="${mode}"]`);
        const disabled = (await btn.getAttribute('aria-disabled')) === 'true';
        check(disabled === !has, `real data: ${mode} recolor ${has ? 'enabled' : 'disabled'} (${geo.filter((f) => f.properties[prop] != null).length} resorts with data)`);
        if (!has) {
          check(/^No resort has .+ data yet\.$/.test(await btn.getAttribute('title')), `real data: disabled ${mode} explains why in a tooltip`);
          await btn.click({ force: true }); // aria-disabled stays focusable and clickable; the click only announces why
          check((await btn.getAttribute('aria-pressed')) === 'false', `real data: disabled ${mode} cannot be selected`);
        }
      }
      await page.locator('.recolor-modes .filter-btn[data-mode="lucrativeness"]').hover();
      await shot(page, 'real-desktop-recolor-disabled.png');
      // Hiring now with the real build: with an empty feed the count is the windows whose months cover this month.
      const idx = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'map-index.json'), 'utf8'));
      const feed = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'jobs', 'postings.json'), 'utf8'));
      const now = new Date();
      const month = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
      const hw = idx.fields.indexOf('hiring_window');
      const windows = idx.resorts.filter((r) => r[hw] && r[hw][0] <= month && month <= r[hw][1]).length;
      await page.waitForFunction(() => performance.getEntriesByType('resource').some((e) => e.name.includes('/jobs/postings.json')), null, { timeout: 15000 }).catch(() => {});
      await page.waitForTimeout(300);
      const chipText = (await page.locator('#facility-filter label[for="filter-hiring"] .lp-text').textContent()).trim();
      check(feed.postings.length ? /^Hiring now \(\d+\)$/.test(chipText) : chipText === `Hiring now (${windows})`,
        `real data: ${chipText} (${idx.resorts.filter((r) => r[hw]).length} parsed hiring windows, ${feed.postings.length} postings)`);
      // Pass chips with the real build: the list view keeps exactly the index rows on each pass.
      const pf = idx.fields.indexOf('passes');
      const onPass = (p) => idx.resorts.filter((r) => Array.isArray(r[pf]) && r[pf].includes(p)).length;
      await page.getByRole('button', { name: 'List view' }).click();
      for (const p of ['epic', 'ikon']) {
        await page.locator(`#facility-filter input[data-filter="${p}"]`).check();
        const shown = new Set(await page.locator('#list-view a.tree-resort').evaluateAll((els) => els.map((a) => a.getAttribute('href').split('/').filter(Boolean).pop()))).size;
        check(onPass(p) > 0 && shown === onPass(p), `real data: the ${p} filter lists ${shown} resorts (${onPass(p)} in the index)`);
        await page.locator(`#facility-filter input[data-filter="${p}"]`).uncheck();
      }
      await page.getByRole('button', { name: 'Map view' }).click();
      await mapIdle(page);
      // Each heat mode with the real build: continuous coverage across the lower 48 and Alaska.
      const REAL_BETWEEN = [[-116.5, 39.5], [-98.5, 38.5], [-99.0, 31.5], [-84.0, 32.5], [-108.0, 47.5], [-150.0, 64.5]];
      for (const [mode, prop] of Object.entries(props)) {
        if (!geo.some((f) => f.properties[prop] != null)) continue;
        await page.locator(`.recolor-modes .filter-btn[data-mode="${mode}"]`).click();
        await page.waitForFunction((k) => window.__careerMap.mapCtl.map.getStyle().layers.some((l) => l.id.startsWith(`heat-${k}-`)), mode, { timeout: 15000 });
        await page.waitForFunction(() => window.__careerMap.mapCtl.map.loaded(), null, { timeout: 15000 }).catch(() => {});
        await page.waitForTimeout(400);
        // Season length covers the states with season data; Kansas, Texas and Georgia have none and stay clear.
        const covered = mode === 'season' ? [REAL_BETWEEN[0], REAL_BETWEEN[4], REAL_BETWEEN[5]] : REAL_BETWEEN;
        const px = await sampleHeat(page, covered);
        check(px.every((c) => c[3] >= 0.33 * 255), `real data: ${mode} heat covers the map between distant resorts, Alaska included (alpha ${px.map((c) => c[3]).join(', ')})`);
        if (mode === 'season') {
          // Kansas, Texas and eastern Georgia: more than no_data_reach_km past any state with season data.
          const clear = await sampleHeat(page, [REAL_BETWEEN[1], REAL_BETWEEN[2], [-82.6, 32.2]]);
          check(clear.every((c) => c[3] === 0), `real data: season stays clear in Kansas, Texas and Georgia (alpha ${clear.map((c) => c[3]).join(', ')})`);
        }
        const heatAK = await page.evaluate(() => {
          const m = window.__careerMap.mapCtl.map;
          const ids = m.getStyle().layers.filter((l) => l.type === 'raster' && l.id.startsWith('heat-')).map((l) => l.id);
          return { ids, west: ids.map((id) => m.getSource(id).coordinates[0][0]) };
        });
        check(heatAK.west.includes(-180) && heatAK.ids.every((id) => !/inset/.test(id)), `real data: ${mode} heat draws Alaska at its true place, with no inset copy`);
        if (mode === 'season' && fs.existsSync(path.join(REPO, 'data', 'build', 'heat', 'season.json'))) {
          const urls = await page.evaluate(() => {
            const m = window.__careerMap.mapCtl.map;
            return m.getStyle().layers.filter((l) => l.type === 'raster' && /^heat-season-\d+$/.test(l.id)).map((l) => m.getSource(l.id).url);
          });
          check(urls.length === 2 && urls.some((u) => u.endsWith('/data/build/heat/season-lower48.png')) && urls.some((u) => u.endsWith('/data/build/heat/season-alaska.png')),
            `real data: season draws the precomputed rasters (${urls.map((u) => u.split('/').pop()).join(', ')})`);
        }
        if (mode === 'snowfall' && fs.existsSync(path.join(REPO, 'data', 'build', 'heat', 'snowfall.json'))) {
          const urls = await page.evaluate(() => {
            const m = window.__careerMap.mapCtl.map;
            return m.getStyle().layers.filter((l) => l.type === 'raster' && /^heat-snowfall-\d+$/.test(l.id)).map((l) => m.getSource(l.id).url);
          });
          check(urls.length === 2 && urls.some((u) => u.endsWith('/data/build/heat/snowfall-lower48.png')) && urls.some((u) => u.endsWith('/data/build/heat/snowfall-alaska.png')),
            `real data: snowfall draws the NOAA rasters (${urls.map((u) => u.split('/').pop()).join(', ')})`);
        }
        await shot(page, `real-desktop-heat-${mode}.png`);
        if (mode === 'snowfall') {
          for (const [name, center, zoom] of [['wasatch', [-111.65, 40.6], 8], ['tahoe', [-120.1, 39.1], 7.5], ['cascades', [-121.6, 48.0], 7], ['colorado', [-106.3, 39.4], 7]]) {
            await page.evaluate(([c, z]) => window.__careerMap.mapCtl.map.jumpTo({ center: c, zoom: z }), [center, zoom]);
            await page.waitForFunction(() => window.__careerMap.mapCtl.map.loaded(), null, { timeout: 15000 }).catch(() => {});
            await page.waitForTimeout(400);
            await shot(page, `real-desktop-heat-snowfall-${name}.png`);
          }
          await page.evaluate(() => window.__careerMap.mapCtl.refit());
          await page.waitForTimeout(300);
        }
      }
      await page.locator('.recolor-modes .filter-btn[data-mode="default"]').click();
      await page.waitForTimeout(200);
    }
    await shot(page, `real-${vp.name}-national.png`);
    if (vp.name === 'phone') {
      await page.waitForFunction(() => document.querySelectorAll('.recolor-modes .filter-btn').length === 4, null, { timeout: 10000 });
      await page.locator('#layers-toggle').click();
      await page.locator('.recolor-modes .filter-btn[data-mode="snowfall"]').click();
      await page.locator('#layers-close').click();
      await page.waitForFunction(() => window.__careerMap.mapCtl.map.getStyle().layers.some((l) => l.id.startsWith('heat-snowfall-')), null, { timeout: 15000 });
      await page.waitForTimeout(600);
      const legendBox = await page.locator('#recolor-legend').boundingBox();
      check(legendBox && legendBox.x >= 0 && legendBox.x + legendBox.width <= vp.width && (await page.locator('.heat-about').getAttribute('open')) === null,
        'real data phone: the heat legend fits the screen with its notes folded');
      await shot(page, 'real-phone-heat-snowfall.png');
      await page.locator('#layers-toggle').click();
      await page.locator('.recolor-modes .filter-btn[data-mode="default"]').click();
      await page.locator('#layers-close').click();
    }
    // Alaska at its true place (owner feedback 2026-10-14): no inset. The national view stays on the lower 48 with
    // Alaska up and to the left; a drag brings Alaska to the middle of the open map area; zooming out shows both.
    const geoAll = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'map-index.json'), 'utf8'));
    const fi = (k) => geoAll.fields.indexOf(k);
    const akResorts = geoAll.resorts.filter((r) => r[fi('state')] === 'AK').map((r) => ({ id: r[fi('id')], lon: r[fi('lon')], lat: r[fi('lat')], facility: r[fi('facility_type')] }));
    if (akResorts.length) {
      await alaskaChecks(page, vp, akResorts, base);
    }
    if (vp.name === 'desktop' && n) {
      // Drill down through the first state, cluster and resort in the real data.
      await page.locator('.nav-list a').first().click();
      await mapIdle(page);
      check(await page.locator('#panel-heading').count() === 1, `real data: state view renders (${await heading(page)})`);
      await page.locator('.nav-list a').first().click();
      await mapIdle(page);
      check(await page.locator('.resort-list a').count() > 0, `real data: cluster view lists resorts (${await heading(page)})`);
      await shot(page, 'real-desktop-cluster.png');
      check(await page.evaluate(() => window.__careerMap.mapCtl.map.getZoom()) <= 9.01, 'real data: cluster zoom capped at 9');
      await page.locator('.resort-list a').first().click();
      await mapIdle(page);
      check(await page.locator('.facts').count() >= 3, `real data: resort view renders (${await heading(page)})`);
      await shot(page, 'real-desktop-resort.png');
      const summary = await page.evaluate(() => {
        const ix = window.__careerMap.index;
        return { resorts: ix.resorts.size, clusters: ix.clusters.size, states: ix.states.size };
      });
      log(`  real data index: ${JSON.stringify(summary)}`);
    }
    if (vp.name === 'desktop' && n) {
      // Deep links served by the stubs routes.py generated from the real build.
      const manifestPath = path.join(REPO, 'map', '.routes-manifest.json');
      const pages = fs.existsSync(manifestPath) ? JSON.parse(fs.readFileSync(manifestPath, 'utf8')).pages : [];
      const pick = (depth) => pages.find((p) => p.split('/').filter(Boolean).length === depth && p.startsWith('co/'))
        || pages.find((p) => p.split('/').filter(Boolean).length === depth);
      for (const rel of [pick(1), pick(2), pick(3)].filter(Boolean)) {
        const t0 = Date.now();
        await page.goto(`${base}/map/${rel}`);
        await ready(page);
        const tReady = Date.now() - t0;
        await mapIdle(page);
        const tIdle = Date.now() - t0;
        const p = new URL(page.url()).pathname;
        check(p === `/map/${rel}`, `real deep link /map/${rel} resolves to its own view (${await heading(page)}); ready ${tReady} ms, map idle ${tIdle} ms`);
      }
      if (pages.length) await shot(page, 'real-desktop-deep-link.png');
      // An approved Tier A record, when the build has one.
      const all = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'resorts.json'), 'utf8')).resorts;
      const appr = all.find((r) => r.tier_a_status === 'approved' && pages.includes(`${r.state.toLowerCase()}/${r.cluster_id}/${r.id}/`));
      if (appr) {
        await page.goto(`${base}/map/${appr.state.toLowerCase()}/${appr.cluster_id}/${appr.id}/`);
        await ready(page);
        await mapIdle(page);
        check(await page.locator('.tier-row .tier-approved').count() === 1, `real data: approved Tier A shows Approved (${appr.name})`);
        check(await page.locator('.criteria .criterion').count() === appr.tier_a_criteria.length, 'real data: every criterion renders with a label');
        await shot(page, 'real-desktop-approved.png');
      } else log('  skip no approved Tier A stub in the real build yet');
      const inPages = (r) => r.tier === 'A' && r.detail_available && pages.includes(`${r.state.toLowerCase()}/${r.cluster_id}/${r.id}/`);
      const withDetail = all.find((r) => r.id === 'vail' && inPages(r)) || all.find((r) => r.id === 'arapahoe-basin' && inPages(r)) || all.find(inPages);
      if (withDetail) {
        await page.goto(`${base}/map/${withDetail.state.toLowerCase()}/${withDetail.cluster_id}/${withDetail.id}/`);
        await ready(page);
        await page.waitForFunction(() => document.querySelector('.housing') && !document.querySelector('.housing .loading'), null, { timeout: 15000 });
        await mapIdle(page);
        const n = await page.evaluate(() => window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['detail-lifts'] }).length);
        const file = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'detail', `${withDetail.id}.json`), 'utf8'));
        const timing = await page.evaluate((id) => {
          const e = performance.getEntriesByType('resource').find((x) => x.name.endsWith(`/detail/${id}.json`));
          return e ? { ms: Math.round(e.duration), bytes: e.transferSize || e.encodedBodySize } : null;
        }, withDetail.id);
        check(n > 0, `real data: lifts render for ${withDetail.name} (${n} rendered of ${file.lifts.features.length} lifts)`);
        log(`  real detail/${withDetail.id}.json: ${fs.statSync(path.join(REPO, 'data', 'build', 'detail', `${withDetail.id}.json`)).size} bytes on disk, fetch ${timing ? `${timing.ms} ms` : 'n/a'}`);
        const hasTransit = Boolean(file.transit && (file.transit.routes.length || file.transit.stops.length));
        const expected = [file.lifts.features.length && 'Lifts', file.housing.length && 'Housing',
          file.housing.some((s) => s.commutes.some((c) => c.geometry)) && 'Commute', hasTransit && 'Transit',
          file.isochrones.length && 'Drive time'].filter(Boolean);
        check(JSON.stringify(await page.locator('.detail-toggles label').allTextContents()) === JSON.stringify(expected), `real data: only layers with data get a toggle (${expected.join(', ')})`);
        if (hasTransit) {
          const t = await page.evaluate(() => ['detail-transit-line', 'detail-transit-stop'].map((id) => window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: [id] }).length));
          check(t[0] > 0 && t[1] > 0, `real data: GTFS transit routes and stops draw for ${withDetail.name} (${t[0]} line pieces, ${t[1]} stops; ${file.transit.source_ids.join(', ')})`);
          const rows = await page.locator('#detail-layers .legend-feed').allInnerTexts();
          check(rows.length === file.transit.feeds.length && rows.every((r) => /Schedule (for|from) [A-Z][a-z]{2} \d/.test(r)),
            `real data: transit legend lists each feed with its schedule dates (${rows.map((r) => r.replace(/\n/g, ' / ')).join(' | ')})`);
        }
        check(file.housing.length ? await page.locator('.site-select').count() === file.housing.length
          : await page.locator('.housing .not-verified', { hasText: 'No employee housing listed publicly yet.' }).count() === 1,
        `real data: ${file.housing.length ? `${file.housing.length} employee housing sites listed` : 'employee housing empty state'}`);
        const endpoint = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'definitions.json'), 'utf8')).submissions.endpoint;
        check(endpoint ? await page.locator('.report-form').count() === 1
          : await page.locator('.panel-section', { hasText: 'Pay and rent reports open soon.' }).count() === 1 && await page.locator('.report-form').count() === 0,
        `real data: report form ${endpoint ? `shows for ${endpoint}` : 'hidden while the endpoint is null'}`);
        const unnamed = file.lifts.features.findIndex((f) => !f.properties.name);
        if (unnamed >= 0) log(`  real data: ${file.lifts.features.filter((f) => !f.properties.name).length} unnamed lifts render as "Unnamed lift"`);
        await shot(page, 'real-desktop-detail-lifts.png');
      } else log('  skip no Tier A resort with detail_available in the real build yet');
      for (const id of ['vail', 'big-sky']) {
        const r = all.find((x) => x.id === id && x.trailmap_available && pages.includes(`${x.state.toLowerCase()}/${x.cluster_id}/${x.id}/`));
        if (!r) { log(`  skip no trail map for ${id} in the real build`); continue; }
        await page.goto(`${base}/map/${r.state.toLowerCase()}/${r.cluster_id}/${r.id}/`);
        await ready(page);
        await mapIdle(page);
        if (r.official_trailmap) {
          const href = await page.locator('#panel-content .official-trailmap a').getAttribute('href');
          check(href === r.official_trailmap.url, `real data ${r.name}: official trail map link (${href})`);
        }
        if (r.webcams && r.webcams.cams_page) {
          const cam = await page.locator('#panel-content a.live-cams-link').getAttribute('href');
          check(cam === r.webcams.cams_page.url, `real data ${r.name}: Open live cams links the resort's cams page`);
        }
        if (r.jobs) {
          check(await page.locator('#panel-content section.jobs a.job-link').count() === r.jobs.links.length,
            `real data ${r.name}: every jobs link renders (${r.jobs.links.length})`);
        }
        await trailMapChecks(page, `real data ${r.name}`, path.join(REPO, 'data', 'build', 'trailmap', `${id}.json`), { shotName: `real-desktop-trail-map-${id}.png`, base: [r.lon, r.lat] });
      }
    }
    w.assertClean();
    await page.close();
  }
}

// Live cams and jobs (map/js/livelinks.js, pipeline/routes.py): links only, each in a new tab with noopener; job
// groups in order; open roles from the fixture jobs/postings.json; the cluster Hiring summary; an empty feed;
// prerendered stubs; keyboard use; axe on the panel.
async function liveLinksChecks(browser, stubBase) {
  log('\nLive cams and jobs');
  const axeSrc = (() => {
    try { return fs.readFileSync(require.resolve('axe-core/axe.min.js', { paths: [path.join(REPO, 'tests', 'map')] }), 'utf8'); } catch { return null; }
  })();
  const newCtx = async () => {
    const c = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    // Links point at example.com; answer the new tabs locally (the sandbox has no outside network).
    await c.route(/^https:\/\/example\.com\//, (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><title>Example</title>' }));
    return c;
  };
  async function axePanel(page, label) {
    if (!axeSrc) { log(`  skip axe ${label}: run (cd tests/map && npm install) for axe-core`); return; }
    await page.addScriptTag({ content: axeSrc });
    const res = await page.evaluate(async () => {
      const r = await window.axe.run(document, { resultTypes: ['violations'], runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'best-practice'] } });
      return r.violations.map((v) => `${v.id} (${v.impact}): ${v.help} ${JSON.stringify(v.nodes.slice(0, 3).map((n) => n.target.join(' ')))}`);
    });
    check(res.length === 0, `axe ${label}: ${res.length} violations${res.length ? `\n      ${res.join('\n      ')}` : ''}`);
  }

  const ctx = await newCtx();
  const page = await ctx.newPage();
  const w = watch(page, 'live cams and jobs');
  await page.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  await ready(page, { start: false });
  await page.waitForSelector('#panel-content .jobs-live:not([hidden])', { timeout: 15000 });
  const panel = page.locator('#panel-content');
  const cams = panel.locator('.live-cams');
  const open = cams.locator('a.live-cams-link');
  check(await cams.locator('.live-cams-title').innerText() === 'Live cams' && await open.innerText() === 'Open live cams'
    && await open.getAttribute('href') === 'https://example.com/fixture/alpha-peak/cams', 'Live cams row: Open live cams links the resort cams page');
  check(JSON.stringify(await cams.locator('.cam-list a').allInnerTexts()) === JSON.stringify(['Summit cam', 'Base area', 'Back bowls', 'Terrain park']),
    'Live cams row lists the named cams');
  const camText = await cams.innerText();
  check(camText.includes('Live stream') && camText.includes('Still image') && camText.includes('example.com · opens in a new tab'),
    'named cams say what they are; the cams page names its site');
  check(await cams.locator('.badge-estimated').count() === 5, 'every cam link shows its confidence badge');
  check(await panel.locator('iframe, video, embed, object, img').count() === 0, 'cams are linked, never embedded');
  const jobs = panel.locator('section.jobs');
  const win = jobs.locator('.jobs-window');
  check(await win.count() === 1 && (await win.innerText()).startsWith('Hiring window: Applications open August 15; staff training starts in mid November.')
    && await win.locator('.badge-estimated').count() === 1 && (await win.innerText()).includes('Last verified Oct 1, 2026'),
  'hiring window line tops the Jobs section in the source\'s words, with its badge and date');
  check(JSON.stringify(await jobs.locator('.job-group h4').allInnerTexts())
    === JSON.stringify(['Ski school', 'Coaching and clubs', 'Management', 'Parent company', 'Job boards']), 'job groups in order');
  check(JSON.stringify(await jobs.locator('.job-group[data-group="coaching"] .tag').allInnerTexts()) === JSON.stringify(['Race', 'Freeride']),
    'coaching and club links show disciplines as tags');
  check(await jobs.locator('.job-links li').count() === 5 && await jobs.locator('.job-links .badge-estimated').count() === 5,
    'every jobs link shows its confidence badge');
  const ski = await jobs.locator('.job-group[data-group="ski_school"] li').innerText();
  check(ski.includes('Last verified Oct 1, 2026') && !ski.includes('Synthetic fixture: careers page'), 'a link whose source is the same page shows only its date');
  check((await jobs.locator('.job-group[data-group="management"] li').innerText()).includes('Synthetic fixture: resort facts'),
    'a link cites its source when the source is another page');
  const live = jobs.locator('.jobs-live');
  const liveText = await live.innerText();
  check((await live.locator('.jobs-open').innerText()).startsWith('7 open roles') && await live.locator('.jobs-open .badge-published').count() === 1,
    'open roles: count with a Published badge');
  check(JSON.stringify(await live.locator('.posting-list a').allInnerTexts())
    === JSON.stringify(['Adaptive Instructor', 'Kids Ski Instructor', 'Ski Instructor', 'Snowboard Instructor', 'Freeride Coach']),
  'open roles: up to 5 titles, ski school first');
  check(liveText.includes('2 more roles on the job boards below.') && liveText.includes('Plus 2 roles at Fixture Parent with no single resort named.'),
    'open roles: the rest and the employer wide roles are counted');
  check(liveText.includes('Updated Oct 12, 2026 from Fixture Parent job board.') && !liveText.includes('Bravo Bowl'),
    "open roles: Updated date and board; another resort's roles stay off");
  const rels = await page.$$eval('#panel-content .live-cams a, #panel-content section.jobs a', (as) => as.map((a) => [a.target, a.rel]));
  check(rels.length >= 5 + 5 + 5 && rels.every(([t, rel]) => t === '_blank' && /\bnoopener\b/.test(rel)),
    `every cam, jobs and posting link opens in a new tab with rel noopener (${rels.length} links)`);
  // Keyboard: Tab from the heading reaches Open live cams, and Enter opens it in a new tab.
  await page.locator('#panel-heading').focus();
  let reached = false;
  for (let i = 0; i < 40 && !reached; i++) {
    await page.keyboard.press('Tab');
    reached = await page.evaluate(() => document.activeElement && document.activeElement.classList.contains('live-cams-link'));
  }
  check(reached, 'Tab reaches Open live cams');
  const [popup] = await Promise.all([ctx.waitForEvent('page'), page.keyboard.press('Enter')]);
  await popup.waitForLoadState();
  check(popup.url() === 'https://example.com/fixture/alpha-peak/cams' && new URL(page.url()).pathname.endsWith('/alpha-peak/'),
    'Enter opens the cams page in a new tab and the map stays put');
  await popup.close();
  await shot(page, 'desktop-20-live-cams-jobs.png');
  await axePanel(page, 'resort page with live cams, jobs and open roles');

  // Cluster: compact Hiring summary, and Live cams in the resort list.
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await page.waitForSelector('#panel-content .hiring:not([hidden])', { timeout: 15000 });
  const hiring = (await panel.locator('.hiring').textContent()).replace(/\s+/g, ' ');
  check(hiring.startsWith('Hiring') && hiring.includes('Fixture Parent') && hiring.includes('8 open roles') && hiring.includes('Updated Oct 12, 2026.'),
    `cluster Hiring summary lists employers with open roles (${hiring.replace(/\s+/g, ' ')})`);
  check((await panel.locator('.resort-list a', { hasText: 'Alpha Peak' }).innerText()).includes('Live cams'), 'cluster list marks resorts with live cams');
  await axePanel(page, 'cluster page with the Hiring summary');
  w.assertClean();
  await ctx.close();

  // A Tier A resort without jobs links never loads postings; a Tier B resort without them shows no Jobs section.
  const ctx2 = await newCtx();
  const p2 = await ctx2.newPage();
  const w2 = watch(p2, 'resorts without jobs');
  await p2.goto(`${stubBase}/map/vt/fixture-green-ridge/kilo-notch/`);
  await ready(p2, { start: false });
  await p2.waitForSelector('#panel-content section.jobs', { timeout: 15000 });
  check((await p2.locator('#panel-content section.jobs .jobs-window').innerText()).startsWith('Hiring window: Instructor posting opened September 1, 2026'),
    'a hiring window shows even before any jobs links');
  check((await p2.locator('#panel-content section.jobs').innerText()).includes('Jobs links are being collected.')
    && await p2.locator('#panel-content .live-cams').count() === 0, 'Tier A without links: Jobs says links are being collected; no Live cams row');
  // postings.json loads only for the Hiring now count here, once and after the first paint; the panel shows no roles.
  await p2.waitForFunction(() => performance.getEntriesByType('resource').some((e) => e.name.includes('/jobs/postings.json')), null, { timeout: 15000 });
  const fetchAt = await p2.evaluate(() => ({
    n: performance.getEntriesByType('resource').filter((e) => e.name.includes('/jobs/postings.json')).length,
    start: performance.getEntriesByType('resource').find((e) => e.name.includes('/jobs/postings.json')).startTime,
    fcp: (performance.getEntriesByName('first-contentful-paint')[0] || { startTime: Infinity }).startTime,
  }));
  check(fetchAt.n === 1 && fetchAt.start >= fetchAt.fcp && await p2.locator('#panel-content .jobs-live').count() === 0,
    `a resort without a feed shows no open roles; postings.json loads once after the first paint for the count (${Math.round(fetchAt.start)} ms, paint ${Math.round(fetchAt.fcp)} ms)`);
  await p2.waitForLoadState('networkidle');   // the web font loads after `load`; let it finish first
  await p2.goto(`${stubBase}/map/co/fixture-front-range/charlie-hill/`);
  await ready(p2, { start: false });
  await p2.waitForFunction(() => document.querySelectorAll('#panel-content .facts').length >= 3, null, { timeout: 15000 });
  check(await p2.locator('#panel-content section.jobs').count() === 0, 'Tier B without links has no Jobs section');
  // An empty feed: the panel shows the links only.
  await ctx2.route(/\/data\/build\/jobs\/postings\.json$/, (route) => route.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ version: 1, generated_at: '2026-10-13T00:00:00Z', fetched_at: null, keywords: [], boards: [], sources: [], postings: [] }) }));
  await p2.waitForLoadState('networkidle');   // the web font loads after `load`; let it finish first
  await p2.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  await ready(p2, { start: false });
  await p2.waitForSelector('#panel-content section.jobs .job-link', { timeout: 15000 });
  await p2.waitForFunction(() => performance.getEntriesByType('resource').some((e) => e.name.includes('/jobs/postings.json')), null, { timeout: 15000 });
  await p2.waitForTimeout(300);
  check(await p2.locator('#panel-content .jobs-live').isHidden() && await p2.locator('#panel-content .job-link').count() === 5,
    'with an empty feed the Jobs section shows the links only');
  w2.assertClean();
  await ctx2.close();

  // Without JavaScript the stub carries the cams and jobs links (never the postings, which change daily).
  const nojs = await browser.newContext({ javaScriptEnabled: false, viewport: { width: 1280, height: 800 } });
  const np = await nojs.newPage();
  await np.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  check(await np.locator('#panel-content a.live-cams-link').count() === 1 && await np.locator('#panel-content .cam-list a').count() === 4
    && await np.locator('#panel-content .job-link').count() === 5 && await np.locator('#panel-content .jobs-live, #panel-content .posting-list').count() === 0,
  'prerendered stub links the cams and jobs');
  check(JSON.stringify(await np.locator('#panel-content .job-group h4').allInnerTexts())
    === JSON.stringify(['Ski school', 'Coaching and clubs', 'Management', 'Parent company', 'Job boards']), 'prerendered job groups in order');
  await nojs.close();
}

// Housing (ROADMAP item 8c): Furnished rentals, Employee housing with "Show on the detail map", and the housing search
// tools ranked by independent sources, inside Housing and commute; the stub prerenders the links; keyboard; axe.
async function housingChecks(browser, stubBase) {
  log('\nHousing links and employee housing');
  const axeSrc = (() => {
    try { return fs.readFileSync(require.resolve('axe-core/axe.min.js', { paths: [path.join(REPO, 'tests', 'map')] }), 'utf8'); } catch { return null; }
  })();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await ctx.route(/^https:\/\/example\.(com|org|net)\//, (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><title>Example</title>' }));
  const page = await ctx.newPage();
  const w = watch(page, 'housing');
  await page.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  await ready(page, { start: false });
  await page.waitForSelector('#panel-content .housing .tool-link', { timeout: 15000 });
  await page.waitForSelector('#panel-content .housing .site-select', { timeout: 15000 });
  const sec = page.locator('#panel-content .panel-section', { has: page.locator('h3', { hasText: 'Housing and commute' }) });
  check(JSON.stringify(await sec.locator('h4').allInnerTexts())
    === JSON.stringify(['Furnished rentals', 'Employee housing', 'Where people find housing here', 'Rent near the resort']),
  'Housing and commute: Furnished rentals, Employee housing, Where people find housing here, Rent near the resort');
  check(await sec.locator('.access').count() === 1 && await page.evaluate(() => {
      const s = [...document.querySelectorAll('#panel-content .panel-section')].find((x) => x.querySelector('h3').textContent === 'Housing and commute');
      return s.querySelector('.access').compareDocumentPosition(s.querySelector('.ff-link')) === Node.DOCUMENT_POSITION_FOLLOWING;
    }), 'Getting to the mountain stays first');
  const ff = sec.locator('a.ff-link');
  check(await ff.innerText() === 'Furnished Finder listings near Fixture Town' && await ff.getAttribute('href') === 'https://example.com/fixture/furnished/fixture-town'
    && await sec.locator('.ff .badge-estimated').count() === 1 && (await sec.locator('.ff').innerText()).includes('opens in a new tab · Last verified Oct 1, 2026'),
  'Furnished rentals: one sourced link to the listings near the town, with its badge and date');
  check(await sec.locator('iframe, embed, object, img').count() === 0, 'listings are linked, never embedded');
  // Employee housing: type badge, town, precision note; rent only where sourced.
  check(JSON.stringify(await sec.locator('.site-type').allInnerTexts()) === JSON.stringify(['Resort owned', 'Master lease', 'Listed by the resort', 'Market']),
    'every site shows its type badge (Resort owned, Master lease, Listed by the resort, Market)');
  const listed = sec.locator('.site', { hasText: 'Fixture Listed Lodge' });
  const listedSrc = listed.locator('.site-sources');
  check((await listedSrc.textContent()).replace(/\s+/g, ' ').trim()
    === 'Estimated Source: Synthetic fixture: careers page · Location: Synthetic fixture: base area location · Last verified Oct 1, 2026'
    && await listedSrc.locator('a').first().getAttribute('href') === 'https://example.com/fixture/careers'
    && await listed.locator('.fact', { hasText: 'Rent' }).count() === 0,
  'the listing page is the site\'s main source, beside its location source; no rent without a sourced one');
  check((await sec.locator('.site', { hasText: 'Fixture Town Lease' }).locator('.site-sources').textContent()).startsWith('Reported Location: Synthetic fixture: base area location'),
    'a site without a listing page cites its location source');
  const village = await sec.locator('.site', { hasText: 'Fixture Staff Village' }).locator('.nav-meta').innerText();
  const west = await sec.locator('.site', { hasText: 'Fixture West Rentals' }).locator('.nav-meta').innerText();
  check(/Fixture Town · Listed address, shown as a pin/.test(village) && /^Market\s+Neighborhood area, shown as a circle$/.test(west.trim()),
    `site town and precision note; no town when none is sourced (${village.replace(/\n/g, ' ')} | ${west.replace(/\n/g, ' ')})`);
  // Tools: ranked, kind tags, the sources' reason, Named by N sources with the source links.
  const tools = sec.locator('ol.housing-tools > li');
  check(JSON.stringify(await tools.locator('.tool-link').allInnerTexts())
    === JSON.stringify(['Fixture Staff Housing Portal', 'Fixture Front Range Rooms', 'Fixture Valley Listings']),
  'tools keep the build ranking: resort scoped first, then the cluster by independent sources');
  check(JSON.stringify(await tools.locator('.tool-kind').allInnerTexts()) === JSON.stringify(['Employer portal', 'Facebook group', 'Listing site']),
    'each tool shows its kind');
  check(await tools.locator('.badge-estimated').count() === 3, 'each tool shows its confidence badge');
  const srcLines = await tools.locator('.tool-sources').allInnerTexts();
  check(srcLines[0].startsWith('Named by 3 sources: Synthetic fixture: housing news, Synthetic fixture: housing guide, Synthetic fixture: forum thread one')
    && srcLines[1].startsWith('Named by 2 sources across 3 pages: ') && srcLines[2].startsWith('Named by 1 source: Synthetic fixture: housing guide')
    && srcLines.every((t) => t.includes('Last verified Oct 1, 2026')), `Named by N sources with the source links (${srcLines.join(' | ')})`);
  check((await tools.nth(1).locator('.tool-why').innerText()) === 'Synthetic reason: both sources say rooms post here first each fall.',
    'each tool shows the sources\' reason');
  check(JSON.stringify(await tools.nth(0).locator('.tool-sources a').evaluateAll((as) => as.map((a) => a.href)))
    === JSON.stringify(['https://example.org/fixture/housing-news', 'https://example.net/fixture/housing-guide', 'https://example.com/fixture/forum/1']),
  'source links point at each source');
  const rels = await sec.locator('.housing a').evaluateAll((as) => as.map((a) => [a.target, a.rel]));
  check(rels.length >= 1 + 3 + 7 && rels.every(([t, rel]) => t === '_blank' && /\bnoopener\b/.test(rel)),
    `every housing link opens in a new tab with rel noopener (${rels.length} links)`);
  // Keyboard: Tab reaches the Furnished Finder link and Enter opens it in a new tab.
  await page.locator('#panel-heading').focus();
  let reached = false;
  for (let i = 0; i < 80 && !reached; i++) {
    await page.keyboard.press('Tab');
    reached = await page.evaluate(() => document.activeElement && document.activeElement.classList.contains('ff-link'));
  }
  check(reached, 'Tab reaches the Furnished Finder link');
  const [popup] = await Promise.all([ctx.waitForEvent('page'), page.keyboard.press('Enter')]);
  await popup.waitForLoadState();
  check(popup.url() === 'https://example.com/fixture/furnished/fixture-town' && new URL(page.url()).pathname.endsWith('/alpha-peak/'),
    'Enter opens the listings in a new tab and the map stays put');
  await popup.close();
  // Show on the detail map: starts the WebGL map, switches housing on and fits the map to the pins.
  const show = sec.locator('button.housing-show-btn');
  check((await show.textContent()).trim() === 'Show on the detail map' && !(await page.evaluate(() => window.__careerMap.mapStarted)), 'Show on the detail map waits for a click');
  await show.focus();
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => window.__careerMap.mapCtl && window.__careerMap.mapCtl.ready, null, { timeout: 30000 });
  await page.waitForFunction(() => /housing sites on the detail map/.test(document.getElementById('panel-status').textContent), null, { timeout: 15000 });
  await mapIdle(page);
  const fx = JSON.parse(fs.readFileSync(path.join(REPO, 'tests', 'map', 'fixtures', 'detail', 'alpha-peak.json'), 'utf8'));
  const fit = await page.evaluate((sites) => {
    const m = window.__careerMap.mapCtl.map;
    const b = m.getBounds();
    const n = (id) => (m.getLayoutProperty(id, 'visibility') !== 'none' ? m.queryRenderedFeatures({ layers: [id] }).length : 0);
    return { inside: sites.every((s) => b.contains([s.lon, s.lat])), zoom: m.getZoom(), point: n('detail-housing-point'), area: n('detail-housing-area'),
      blur: [m.getPaintProperty('detail-housing-point', 'circle-blur') || 0, m.getPaintProperty('detail-housing-area', 'circle-blur')],
      status: document.getElementById('panel-status').textContent, focus: document.activeElement && document.activeElement.className };
  }, fx.housing);
  check(fit.inside && fit.zoom > 10 && fit.point === 1 && fit.area === 3,
    `the detail map centers on the housing pins: 1 building pin and 3 neighborhood circles (${JSON.stringify(fit)})`);
  check(fit.blur[0] === 0 && fit.blur[1] > 0, 'building pins and neighborhood circles draw in distinct styles');
  check(fit.status === 'Showing 4 housing sites on the detail map. Pins mark listed addresses and circles mark neighborhood areas.'
    && /housing-show-btn/.test(fit.focus), 'the move is announced and focus stays on the button');
  // With the housing layer switched off, the button switches it back on.
  await page.locator('#layer-housing').uncheck();
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-100, 40], zoom: 4 }));
  await show.click();
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getZoom() > 10, null, { timeout: 10000 });
  check(await page.locator('#layer-housing').isChecked()
    && await page.evaluate(() => window.__careerMap.mapCtl.map.getLayoutProperty('detail-housing-point', 'visibility') !== 'none'),
  'Show on the detail map turns the housing layer back on');
  await page.locator('#panel-scroll').evaluate((el) => { el.scrollTop = el.querySelector('.housing').offsetTop - 60; });
  await shot(page, 'desktop-22-housing.png');
  if (axeSrc) {
    await page.addScriptTag({ content: axeSrc });
    const res = await page.evaluate(async () => (await window.axe.run(document, { resultTypes: ['violations'], runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'best-practice'] } }))
      .violations.map((v) => `${v.id} (${v.impact}): ${v.help} ${JSON.stringify(v.nodes.slice(0, 3).map((n) => n.target.join(' ')))}`));
    check(res.length === 0, `axe resort panel with housing: ${res.length} violations${res.length ? `\n      ${res.join('\n      ')}` : ''}`);
  } else log('  skip axe housing: run (cd tests/map && npm install) for axe-core');

  // A Tier B resort gets its cluster's tools and no listed sites; a Tier A resort without links says so.
  await page.locator('.crumbs a', { hasText: 'Fixture Front Range' }).click();
  await page.locator('.resort-list a', { hasText: 'Charlie Hill' }).click();
  await page.waitForSelector('#panel-content .housing .tool-link', { timeout: 15000 });
  const b = page.locator('#panel-content .housing');
  check(JSON.stringify(await b.locator('.tool-link').allInnerTexts()) === JSON.stringify(['Fixture Front Range Rooms', 'Fixture Valley Listings'])
    && await b.locator('.ff-link').count() === 0 && (await b.innerText()).includes('No employee housing listed publicly yet.')
    && await b.locator('.housing-show-btn').count() === 0,
  'Tier B resort: cluster tools, no Furnished Finder link without a sourced url, no listed sites');
  w.assertClean();
  const p2 = await ctx.newPage();
  const w2 = watch(p2, 'housing, Tier A without links');
  await p2.goto(`${stubBase}/map/vt/fixture-green-ridge/kilo-notch/`);
  await ready(p2, { start: false });
  await p2.waitForSelector('#panel-content .housing .tools', { timeout: 15000 });
  const k = await p2.locator('#panel-content .housing').innerText();
  check(k.includes('Housing search tools are being collected.') && k.includes('No employee housing listed publicly yet.') && !k.includes('Furnished rentals'),
    'Tier A without links: tools are being collected, no employee housing listed, no Furnished rentals');
  w2.assertClean();
  await ctx.close();

  // Phone: the button drops the sheet to its peek so the map shows the pins.
  const pctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true });
  const pp = await pctx.newPage();
  const wp = watch(pp, 'housing phone');
  await pp.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  await ready(pp, { start: false });
  await pp.waitForSelector('#panel-content .housing-show-btn', { timeout: 15000 });
  await pp.locator('#panel-content .housing-show-btn').scrollIntoViewIfNeeded();
  await pp.locator('#panel-content .housing-show-btn').tap();
  await pp.waitForFunction(() => /housing sites on the detail map/.test(document.getElementById('panel-status').textContent), null, { timeout: 30000 });
  await pp.waitForTimeout(1200);
  const ph = await pp.evaluate((sites) => {
    const m = window.__careerMap.mapCtl.map;
    const b = m.getBounds();
    return { sheet: document.getElementById('panel').dataset.sheet, inside: sites.every((s) => b.contains([s.lon, s.lat])) };
  }, fx.housing);
  check(ph.sheet === 'peek' && ph.inside, `phone: the sheet drops to its peek and the map shows every pin (${JSON.stringify(ph)})`);
  await shot(pp, 'phone-12-housing-map.png');
  wp.assertClean();
  await pctx.close();

  // Without JavaScript the stub carries the Furnished Finder link and the tool names as plain links.
  const nojs = await browser.newContext({ javaScriptEnabled: false, viewport: { width: 1280, height: 800 } });
  const np = await nojs.newPage();
  await np.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  const pre = np.locator('#panel-content .housing-search');
  check(await pre.locator('h3').textContent() === 'Housing' && await pre.locator('a.ff-link').innerText() === 'Furnished Finder listings near Fixture Town'
    && JSON.stringify(await pre.locator('a.tool-link').allInnerTexts())
      === JSON.stringify(['Fixture Staff Housing Portal', 'Fixture Front Range Rooms', 'Fixture Valley Listings'])
    && (await pre.locator('a').evaluateAll((as) => as.every((a) => a.target === '_blank' && /\bnoopener\b/.test(a.rel)))),
  'prerendered stub links Furnished Finder and the tools, in rank order, in a new tab');
  await nojs.close();
}

// Hiring now (ROADMAP item 13): the chip counts resorts with an open role in jobs/postings.json (at a linked employer,
// naming the resort or no single resort) or a hiring window whose months cover today. It filters the map and the list
// view, works with an empty feed and stays visible, disabled, at 0. The clock is fixed so the fixture windows hold.
async function hiringChecks(browser, base) {
  log('\nHiring now filter');
  const open = async (iso, { empty = false, width = 1280, height = 800 } = {}) => {
    const ctx = await browser.newContext({ viewport: { width, height } });
    await ctx.clock.setFixedTime(new Date(iso));
    if (empty) {
      await ctx.route(/\/tests\/map\/fixtures\/jobs\/postings\.json$/, (route) => route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ version: 1, generated_at: '2026-10-13T00:00:00Z', fetched_at: null, keywords: [], boards: [], sources: [], postings: [] }) }));
    }
    const page = await ctx.newPage();
    const w = watch(page, `hiring now ${iso.slice(0, 10)}${empty ? ' empty feed' : ''}`);
    // The fixed clock also empties the performance timeline, so wait on the response itself (the paint wait then
    // falls back to its timer).
    const postings = page.waitForResponse((r) => r.url().includes('/jobs/postings.json'), { timeout: 20000 });
    await page.goto(`${base}/map/${Q}`);
    await ready(page, { start: false });
    await postings;
    await page.waitForTimeout(300);
    return { ctx, page, w, chip: page.locator('#facility-filter input[data-filter="hiring"]') };
  };
  // The option's label text ("Hiring now (3)"); it shows in uppercase, so read its text content.
  const chipLabel = async (page) => (await page.locator('#facility-filter label[for="filter-hiring"] .lp-text').textContent()).trim();
  const listNames = async (page) => (await page.locator('#list-view a.tree-resort').allInnerTexts()).sort();

  // Open roles at Alpha Peak and Bravo Bowl (Fixture Parent board) plus Kilo Notch's window (2026-09 to 2026-12).
  // Alpha Peak's window names no end, so the text alone would not count.
  let { ctx, page, w, chip } = await open('2026-10-13T12:00:00');
  check(await chipLabel(page) === 'Hiring now (3)' && await chip.getAttribute('aria-disabled') === null,
    `Hiring now counts open roles and current hiring windows (${await chipLabel(page)})`);
  check(JSON.stringify(await page.locator('#facility-filter .lp-text').allTextContents()) === JSON.stringify(['All', 'Ski areas', 'Indoor and training', 'Hiring now (3)', 'Epic', 'Ikon']),
    'Hiring now leads the Show only options, after All, Ski areas and Indoor and training and before the passes');
  const pill = page.locator('#hiring-pill');
  check(await pill.isVisible() && (await pill.textContent()).replace(/\s+/g, ' ').trim() === 'Hiring now 3' && await pill.getAttribute('aria-pressed') === 'false',
    `the header pill shows the Hiring now count (${(await pill.textContent()).replace(/\s+/g, ' ').trim()})`);
  const live = page.locator('#feed-live');
  check(await live.isVisible() && await live.locator('time').textContent() === '12 Oct 12:41 UTC' && await live.locator('time').getAttribute('datetime') === '2026-10-12T12:41:00.000Z'
    && (await live.getAttribute('title')) === 'Jobs feed last updated Oct 12, 2026 at 12:41 UTC',
    `LIVE shows when the jobs feed last updated (${await live.textContent()})`);
  check(await page.locator('#today-date').textContent() === 'Tue, 13 Oct 2026' && await page.locator('#today-date').getAttribute('datetime') === '2026-10-13',
    `the sub bar shows today's date (${await page.locator('#today-date').textContent()})`);
  await page.getByRole('button', { name: 'List view' }).click();
  await chip.check();
  check(await chip.isChecked() && JSON.stringify(await listNames(page)) === JSON.stringify(['Alpha Peak', 'Bravo Bowl', 'Kilo Notch']),
    'list view: Hiring now lists the hiring resorts only');
  check(await pill.getAttribute('aria-pressed') === 'true', 'the header pill shows the filter is on');
  check(await page.waitForFunction(() => document.getElementById('panel-status').textContent.includes('Showing 3 resorts hiring now.'), null, { timeout: 3000 })
    .then(() => true, () => false), 'the filter change is announced');
  await shot(page, 'hiring-01-list.png');
  await page.getByRole('button', { name: 'Map view' }).click();
  await ready(page);
  await mapIdle(page);
  const shown = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    return [...new Set(m.queryRenderedFeatures({ layers: ['resorts', 'resorts-facility'] }).map((f) => f.properties.id))].sort();
  });
  check(JSON.stringify(shown) === JSON.stringify(['alpha-peak', 'bravo-bowl', 'kilo-notch']), `map: Hiring now keeps only the hiring resorts (${shown.join(', ')})`);
  await shot(page, 'hiring-02-map.png');
  // The rings: a static green ring on each hiring resort, and a pulse over each one the filters keep.
  const rings = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const ids = (l) => [...new Set(m.queryRenderedFeatures({ layers: [l] }).map((f) => f.properties.id))].sort();
    const pulse = document.querySelector('.hiring-pulse-ring');
    return { ring: ids('resorts-hiring'), pulses: document.querySelectorAll('.hiring-pulse').length,
      anim: pulse ? getComputedStyle(pulse).animationName : null, hidden: [...document.querySelectorAll('.hiring-pulse')].every((e) => e.getAttribute('aria-hidden') === 'true' && e.getAttribute('role') === 'presentation'),
      pointer: pulse ? getComputedStyle(pulse.parentElement).pointerEvents : null };
  });
  check(JSON.stringify(rings.ring) === JSON.stringify(['alpha-peak', 'bravo-bowl', 'kilo-notch']) && rings.pulses === 3 && rings.anim === 'hiring-pulse' && rings.hidden && rings.pointer === 'none',
    `map: a green ring and a pulse on each hiring resort, hidden from assistive technology and the pointer (${JSON.stringify(rings)})`);
  await page.locator('#hiring-pill').click();
  await page.waitForTimeout(300);
  const all = await page.evaluate(() => new Set(window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['resorts', 'resorts-facility'] }).map((f) => f.properties.id)).size);
  check(all > 3 && !(await chip.isChecked()) && await page.locator('#hiring-pill').getAttribute('aria-pressed') === 'false', `the pill turns Hiring now off and every resort comes back (${all} on screen)`);
  // The rule itself (map/js/hiring.js hiringNowIds) on synthetic rows: which postings and windows count.
  const unit = await page.evaluate(async () => {
    const { hiringNowIds } = await import('/map/js/hiring.js');
    const R = (id, hiring_window, job_employers) => ({ id, hiring_window, job_employers });
    const rows = [R('named', null, ['emp']), R('wide', null, ['wide-co']), R('other', null, ['emp']), R('no-board', null, ['ghost']),
      R('http', null, ['plain']), R('win', ['2026-09', '2026-10'], null), R('next', ['2026-11', '2027-02'], null), R('none', null, null)];
    const P = (employer_id, resort_ids, url = 'https://jobs.example.test/1') => ({ employer_id, resort_ids, url });
    const feed = { boards: [{ employer_id: 'emp' }, { employer_id: 'wide-co' }, { employer_id: 'plain' }],
      postings: [P('emp', ['named']), P('wide-co', []), P('ghost', ['no-board']), P('plain', ['http'], 'http://jobs.example.test/2'), P('emp', ['elsewhere'])] };
    const at = (d) => [...hiringNowIds(rows, feed, new Date(d))].sort();
    return { oct: at('2026-10-31T12:00:00'), nov: at('2026-11-01T12:00:00'), noFeed: [...hiringNowIds(rows, null, new Date('2026-12-15T12:00:00'))] };
  });
  check(JSON.stringify(unit.oct) === JSON.stringify(['named', 'wide', 'win']) && JSON.stringify(unit.nov) === JSON.stringify(['named', 'next', 'wide'])
    && JSON.stringify(unit.noFeed) === JSON.stringify(['next']),
  `rule: a role naming the resort or no resort counts; another resort's role, an employer without a board and an http link do not; window months are inclusive (${JSON.stringify(unit)})`);
  w.assertClean();
  await ctx.close();

  // A click before postings.json is in (held back here): the chip counts the windows at once, and the open roles
  // join the selected filter when the file lands.
  {
    const c = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    await c.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
    let release;
    const held = new Promise((r) => { release = r; });
    await c.route(/\/tests\/map\/fixtures\/jobs\/postings\.json$/, async (route) => { await held; await route.continue(); });
    const p = await c.newPage();
    const wp = watch(p, 'hiring now early click');
    await p.goto(`${base}/map/${Q}`);
    await ready(p, { start: false });
    const early = p.locator('#facility-filter input[data-filter="hiring"]');
    check(/^Hiring now( \(1\))?$/.test(await chipLabel(p)), `until hiring.js loads the option reads Hiring now (${await chipLabel(p)})`);
    await p.getByRole('button', { name: 'List view' }).click();
    await early.check();
    await p.waitForFunction(() => document.querySelectorAll('#list-view a.tree-resort').length === 1, null, { timeout: 5000 });
    const first = await listNames(p);
    release();
    await p.waitForFunction(() => document.querySelectorAll('#list-view a.tree-resort').length === 3, null, { timeout: 20000 });
    check(JSON.stringify(first) === JSON.stringify(['Kilo Notch']) && JSON.stringify(await listNames(p)) === JSON.stringify(['Alpha Peak', 'Bravo Bowl', 'Kilo Notch'])
      && await chipLabel(p) === 'Hiring now (3)' && await early.isChecked(), `an early click filters by the windows, then the open roles join (${first.join(', ')})`);
    wp.assertClean();
    await c.close();
  }

  // An empty feed (today's real postings.json): the hiring windows alone.
  ({ ctx, page, w, chip } = await open('2026-10-13T12:00:00', { empty: true }));
  check(await chipLabel(page) === 'Hiring now (1)', `empty feed: Hiring now counts the hiring windows (${await chipLabel(page)})`);
  check(await page.locator('#feed-live').isHidden(), 'empty feed with no fetch time: no LIVE indicator');
  await page.getByRole('button', { name: 'List view' }).click();
  await chip.check();
  check(JSON.stringify(await listNames(page)) === JSON.stringify(['Kilo Notch']), 'empty feed: the list shows the resort whose window covers today');
  w.assertClean();
  await ctx.close();

  // After every window and with no postings: 0, visible and disabled with a short title; a click changes nothing.
  ({ ctx, page, w, chip } = await open('2027-01-15T12:00:00', { empty: true, width: 390, height: 844 }));
  await page.locator('#layers-toggle').click();
  check(await chip.isVisible() && await chipLabel(page) === 'Hiring now (0)' && await chip.getAttribute('aria-disabled') === 'true'
    && await chip.getAttribute('title') === 'No resort lists an open role or a hiring window for this month.', 'at 0 Hiring now stays visible, disabled, with a title');
  await chip.click({ force: true });
  check(!(await chip.isChecked()) && await page.getByRole('radio', { name: 'All', exact: true }).isChecked()
    && await page.waitForFunction(() => document.getElementById('panel-status').textContent.startsWith('No resort lists an open role'), null, { timeout: 3000 }).then(() => true, () => false),
    'a disabled Hiring now cannot be selected; the click says why');
  const fit = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, vw: innerWidth }));
  check(fit.sw <= fit.vw, 'phone: the layers sheet never widens the page');
  await shot(page, 'hiring-03-phone-zero.png');
  w.assertClean();
  await ctx.close();
}

// Epic and Ikon pass chips (ROADMAP item 12): each keeps the resorts on its pass; together they keep either pass;
// they combine with the facility chips and Hiring now (AND) in the list view and on the map; All clears them. The
// resort panel and its prerendered stub show a "Passes" line with badge, season, blackout rule and source.
async function passChecks(browser, base, stubBase) {
  log('\nEpic and Ikon pass chips');
  const axeSrc = (() => {
    try { return fs.readFileSync(require.resolve('axe-core/axe.min.js', { paths: [path.join(REPO, 'tests', 'map')] }), 'utf8'); } catch { return null; }
  })();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await ctx.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
  const page = await ctx.newPage();
  const w = watch(page, 'pass chips');
  const postings = page.waitForResponse((r) => r.url().includes('/jobs/postings.json'), { timeout: 20000 });
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await postings;
  await page.waitForTimeout(300);
  const chip = (k) => page.locator(`#facility-filter input[data-filter="${k}"]`);
  const chipText = async (k) => (await page.locator(`#facility-filter label[for="filter-${k}"] .lp-text`).textContent()).trim();
  // The checked options: the Type radio (always one) and the Show only checkboxes.
  const pressed = async () => (await page.locator('#facility-filter input:checked').evaluateAll((els) => els.map((e) => e.dataset.filter)));
  const reset = page.getByRole('button', { name: 'Show every resort' });
  const names = async () => (await page.locator('#list-view a.tree-resort').allInnerTexts()).sort();
  const said = (text) => page.waitForFunction((t) => document.getElementById('panel-status').textContent === t, text, { timeout: 3000 }).then(() => true, () => false);
  check(await chipText('epic') === 'Epic' && await chipText('ikon') === 'Ikon' && await chip('epic').getAttribute('type') === 'checkbox'
    && await chip('epic').getAttribute('title') === 'Resorts on the Epic Pass' && await chip('epic').getAttribute('aria-disabled') === null,
  'Epic and Ikon checkboxes follow Hiring now, with a title naming the pass');
  // Before the WebGL map starts, the 2D picture keeps only the resorts the chips keep.
  const dots = () => page.locator('#map .map-preview circle').count();
  const allDots = await dots();
  await chip('epic').check();
  const epicDots = await dots();
  await chip('epic').uncheck();
  check(allDots === 14 && epicDots === 3 && await dots() === 14, `2D picture: Epic keeps 3 of ${allDots} dots, and turning it off brings them back`);
  await page.getByRole('button', { name: 'List view' }).click();
  await chip('epic').check();
  check(JSON.stringify(await names()) === JSON.stringify(['Alpha Peak', 'Bravo Bowl', 'Mike Snow Dome']) && await said('Showing 3 resorts on the Epic Pass.'),
    'list view: Epic keeps the Epic Pass resorts, facilities included, and is announced');
  await chip('ikon').check();
  check((await names()).length === 6 && JSON.stringify(await pressed()) === JSON.stringify(['all', 'epic', 'ikon'])
    && await said('Showing 6 resorts on the Epic Pass or Ikon Pass.'), 'Epic and Ikon together keep the resorts on either pass');
  await chip('epic').uncheck();
  check(JSON.stringify(await names()) === JSON.stringify(['Charlie Hill', 'Foxtrot Basin', 'Kilo Notch']), 'unchecking Epic turns it off');
  await chip('hiring').check();
  check(JSON.stringify(await names()) === JSON.stringify(['Kilo Notch']) && JSON.stringify(await pressed()) === JSON.stringify(['all', 'hiring', 'ikon'])
    && await said('Showing 1 resort hiring now on the Ikon Pass.'), 'Ikon AND Hiring now keeps the hiring Ikon resorts');
  check(await reset.isVisible(), 'Show every resort appears while a filter is on');
  await reset.click();
  check((await names()).length === 14 && JSON.stringify(await pressed()) === JSON.stringify(['all']) && await said('Showing every resort.') && await reset.isHidden(),
    'Show every resort clears every filter');
  await chip('epic').check();
  await page.getByRole('radio', { name: 'Ski areas' }).check();
  check(JSON.stringify(await names()) === JSON.stringify(['Alpha Peak', 'Bravo Bowl']) && await said('Showing 2 ski areas on the Epic Pass.'),
    'Epic AND Ski areas drops the indoor facility');
  await page.getByRole('radio', { name: 'Indoor and training' }).check();
  check(JSON.stringify(await names()) === JSON.stringify(['Mike Snow Dome']) && JSON.stringify(await pressed()) === JSON.stringify(['facility', 'epic']),
    'Epic AND Indoor and training keeps the indoor facility only; Type is single select');
  await shot(page, 'passes-01-list.png');
  // The map: the same rule on the resort and facility layers.
  await page.getByRole('button', { name: 'Map view' }).click();
  await ready(page);
  await mapIdle(page);
  const onMap = () => page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    return [...new Set(m.queryRenderedFeatures({ layers: ['resorts', 'resorts-facility'] }).map((f) => f.properties.id))].sort();
  });
  check(JSON.stringify(await onMap()) === JSON.stringify(['mike-dome']), 'map: Epic AND Indoor and training (set before the map started) applies once it runs');
  await page.getByRole('radio', { name: 'All', exact: true }).check();
  await chip('ikon').check();
  await page.waitForTimeout(300);
  check(JSON.stringify(await onMap()) === JSON.stringify(['alpha-peak', 'bravo-bowl', 'charlie-hill', 'foxtrot-basin', 'kilo-notch', 'mike-dome']),
    `map: Epic or Ikon keeps the six pass resorts (${(await onMap()).join(', ')})`);
  await chip('hiring').check();
  await page.waitForTimeout(300);
  check(JSON.stringify(await onMap()) === JSON.stringify(['alpha-peak', 'bravo-bowl', 'kilo-notch']), 'map: the passes AND Hiring now');
  await shot(page, 'passes-02-map.png');
  await reset.click();
  await page.waitForTimeout(300);
  check((await onMap()).length > 6, 'map: Show every resort brings every resort back');
  // A build without pass data (older index): the chips stay visible and disabled with a title.
  const unit = await page.evaluate(async () => {
    const { matchesFilter, isFiltered, NO_FILTER } = await import('/map/js/data.js');
    const { passLine } = await import('/map/js/labels.js');
    const r = (facility_type, passes, hiring_now = false) => ({ facility_type, passes, hiring_now });
    const f = (o) => ({ ...NO_FILTER, ...o });
    return {
      none: matchesFilter(r('ski_area', []), NO_FILTER) && !isFiltered(NO_FILTER),
      either: [r('ski_area', ['epic']), r('ski_area', ['ikon']), r('ski_area', ['mountain_collective'])].map((x) => matchesFilter(x, f({ passes: ['epic', 'ikon'] }))),
      and: [r('indoor', ['epic']), r('ski_area', ['epic'], true), r('ski_area', ['epic'])].map((x) => matchesFilter(x, f({ facility: 'ski_area', hiring: true, passes: ['epic'] }))),
      lines: [passLine({ pass: 'epic', access: 'unlimited' }), passLine({ pass: 'ikon', access: 'limited', days: 7 }),
        passLine({ pass: 'mountain_collective', access: 'limited', days: null }), passLine({ pass: 'ikon', access: 'unspecified' }),
        passLine({ pass: 'epic', access: 'unlimited', season: '2025/26', season_fallback: true })],
    };
  });
  check(unit.none && JSON.stringify(unit.either) === '[true,true,false]' && JSON.stringify(unit.and) === '[false,true,false]',
    `rule: passes match any chosen pass, and every active part must match (${JSON.stringify(unit)})`);
  check(JSON.stringify(unit.lines) === JSON.stringify(['Epic Pass: unlimited', 'Ikon Pass: 7 days', 'Mountain Collective: limited days',
    'Ikon Pass: days not stated', 'Epic Pass: unlimited (2025/26 list)']), 'pass lines read "Epic Pass: unlimited", "Ikon Pass: 7 days", "Epic Pass: unlimited (2025/26 list)"');
  w.assertClean();
  await ctx.close();

  // Resort panel: the Passes line under Owner, with badge, season, blackout rule, date and source.
  const rp = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const wr = watch(rp, 'passes panel');
  await rp.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  await ready(rp, { start: false });
  await rp.waitForSelector('#panel-content .fact.passes .src-link', { timeout: 15000 });
  const items = await rp.locator('#panel-content .fact.passes li').allInnerTexts();
  check(items.length === 2 && items[0].includes('Epic Pass: unlimited') && /estimated/i.test(items[0])
    && items[0].includes('2026/27 season · No blackout dates · Last verified Oct 1, 2026') && items[0].includes('Synthetic fixture: pass company page')
    && items[1].includes('Mountain Collective: 2 days'), `panel: Passes line per pass with badge, season, blackout and source (${items.map((x) => x.replace(/\s+/g, ' ')).join(' | ')})`);
  check(await rp.locator('#panel-content .facts .fact').nth(1).locator('dt').innerText() === 'Passes', 'panel: Passes sits right under Owner');
  if (axeSrc) {
    await rp.addScriptTag({ content: axeSrc });
    const res = await rp.evaluate(async () => (await window.axe.run(document, { resultTypes: ['violations'], runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'best-practice'] } }))
      .violations.map((v) => `${v.id} (${v.impact}): ${v.help} ${JSON.stringify(v.nodes.slice(0, 3).map((n) => n.target.join(' ')))}`));
    check(res.length === 0, `axe resort panel with Passes: ${res.length} violations${res.length ? `\n      ${res.join('\n      ')}` : ''}`);
  } else log('  skip axe passes: run (cd tests/map && npm install) for axe-core');
  await shot(rp, 'passes-03-panel.png');
  await rp.goto(`${stubBase}/map/vt/fixture-green-ridge/lima-hollow/`);
  await ready(rp, { start: false });
  await rp.waitForSelector('#panel-content .facts', { timeout: 15000 });
  check(await rp.locator('#panel-content .fact.passes').count() === 0, 'panel: a resort with no membership shows no Passes line');
  wr.assertClean();
  await rp.close();

  // Prerendered stub: the same line before any JavaScript runs.
  const html = await (await fetch(`${stubBase}/map/co/fixture-front-range/bravo-bowl/`)).text();
  const pre = html.slice(html.indexOf('<!-- prerender:start -->'), html.indexOf('<!-- prerender:end -->'));
  check(pre.includes('<dt>Passes</dt>') && pre.includes('Epic Pass: 7 days (2025/26 list)') && pre.includes('2025/26 season · Blackout dates apply')
    && pre.includes('badge-estimated') && pre.includes('href="https://example.com/fixture/pass-site"'), 'stub: prerendered Passes line with badge and source; a previous season fallback names its list');

  // Phone: the filters sit in the layers sheet behind LAYERS.
  const pp = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const wpp = watch(pp, 'pass chips phone');
  await pp.goto(`${base}/map/${Q}`);
  await ready(pp, { start: false });
  await pp.locator('#layers-toggle').click();
  await pp.locator('#facility-filter input[data-filter="ikon"]').scrollIntoViewIfNeeded();
  await pp.locator('#facility-filter input[data-filter="ikon"]').check();
  const fit = await pp.evaluate(() => ({ sw: document.documentElement.scrollWidth, vw: innerWidth,
    pressed: document.querySelector('#facility-filter [data-filter="ikon"]').checked }));
  check(fit.sw <= fit.vw && fit.pressed, 'phone: the Ikon checkbox is reachable in the layers sheet and never widens the page');
  await shot(pp, 'passes-04-phone.png');
  wpp.assertClean();
  await pp.close();
}

// World Monitor style chrome (ROADMAP item 21): the header bar and sub bar, the layers panel with its radio and
// checkbox semantics, the MAP / SATELLITE toggle and its memory, the Link button, the region menu, the legend strip,
// the zoom column with home, the hiring pulse and reduced motion, the phone header and layers sheet, and the site font.
async function consoleChecks(browser, base, stubBase) {
  log('\nConsole look: header, layers panel, basemap toggle, legend, controls');
  const fonts = [];
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await ctx.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: base });
  const page = await ctx.newPage();
  const w = watch(page, 'console look');
  page.on('request', (r) => { if (/fonts\.(googleapis|gstatic)\.com/.test(r.url())) fonts.push(r.url()); });
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await page.waitForTimeout(300);

  // Header bar: wordmark, region menu, search, Link, List view; sub bar: view title, date, MAP / SATELLITE.
  const hdr = await page.evaluate(() => {
    const vis = (id) => { const e = document.getElementById(id); return Boolean(e && e.offsetParent && !e.hidden); };
    const h1 = document.querySelector('.mh-title');
    return { title: h1.textContent, upper: getComputedStyle(h1).textTransform, site: /^\s*Inter\b/i.test(getComputedStyle(document.body).fontFamily) && !/mono/i.test(getComputedStyle(document.body).fontFamily),
      shown: ['map-region', 'map-search', 'map-link', 'list-toggle'].map(vis), layers: vis('layers-toggle'),
      view: document.getElementById('view-title').textContent, tone: [...document.querySelectorAll('#tone-toggle button')].map((b) => [b.textContent, b.getAttribute('aria-pressed')]) };
  });
  check(hdr.title === 'Snowsports Career Map' && hdr.upper === 'uppercase' && hdr.site, `header: uppercase wordmark in the site font, Inter (${hdr.title})`);
  check(hdr.shown.every(Boolean) && !hdr.layers, `header: region menu, search, Link and List view show; the LAYERS button is for phones (${hdr.shown})`);
  check(hdr.view === 'National viewUnited States' && JSON.stringify(hdr.tone) === JSON.stringify([['Map', 'true'], ['Satellite', 'false']]),
    `sub bar: the view title and MAP pressed by default (${hdr.view}, ${JSON.stringify(hdr.tone)})`);

  // One layers panel at the top left: LAYERS (collapsible) with a Type radio group and Show only checkboxes.
  const lp = await page.evaluate(() => {
    const p = document.getElementById('layers-panel').getBoundingClientRect();
    const m = document.getElementById('map').getBoundingClientRect();
    const radios = [...document.querySelectorAll('#facility-filter input[type="radio"]')];
    const boxes = [...document.querySelectorAll('#facility-filter input[type="checkbox"]')];
    const legend = (el) => el.closest('fieldset').querySelector('legend').textContent;
    return { left: p.left - m.left, top: p.top - m.top, width: p.width, radios: radios.map((r) => r.dataset.filter), radioName: new Set(radios.map((r) => r.name)).size,
      radioLegend: legend(radios[0]), boxes: boxes.map((b) => b.dataset.filter), boxLegend: legend(boxes[0]), checked: radios.filter((r) => r.checked).map((r) => r.dataset.filter),
      round: getComputedStyle(radios[0]).borderRadius, square: getComputedStyle(boxes[0]).borderRadius };
  });
  check(lp.left === 10 && lp.top === 10 && lp.width === 232, `layers panel floats at the top left of the map (${lp.left}, ${lp.top}, ${lp.width} px wide)`);
  check(JSON.stringify(lp.radios) === JSON.stringify(['all', 'ski_area', 'facility']) && lp.radioName === 1 && lp.radioLegend === 'Type' && JSON.stringify(lp.checked) === JSON.stringify(['all']),
    'Type is one radio group (All, Ski areas, Indoor and training) with All checked');
  check(JSON.stringify(lp.boxes) === JSON.stringify(['hiring', 'epic', 'ikon']) && lp.boxLegend === 'Show only', 'Show only holds the Hiring now, Epic and Ikon checkboxes');
  check(lp.round === '50%' && lp.square === '2px', `radios look round and checkboxes square (${lp.round}, ${lp.square})`);
  // Arrow keys move through the radio group and apply the type, as a radio group does.
  await page.getByRole('radio', { name: 'All', exact: true }).focus();
  await page.keyboard.press('ArrowDown');
  const afterKey = await page.evaluate(() => ({ checked: document.querySelector('#facility-filter input[type="radio"]:checked').dataset.filter, focus: document.activeElement.dataset.filter }));
  check(afterKey.checked === 'ski_area' && afterKey.focus === 'ski_area'
    && await page.waitForFunction(() => document.getElementById('panel-status').textContent === 'Showing 12 ski areas.', null, { timeout: 3000 }).then(() => true, () => false),
    'ArrowDown in Type selects Ski areas and announces it');
  await page.keyboard.press('ArrowUp');
  check(await page.getByRole('radio', { name: 'All', exact: true }).isChecked(), 'ArrowUp goes back to All');
  await page.locator('#layers-box > summary').click();
  check(await page.locator('#facility-filter').isHidden() && (await page.locator('#layers-box').getAttribute('open')) === null, 'the LAYERS section folds');
  await page.locator('#layers-box > summary').click();
  check(await page.locator('#facility-filter').isVisible(), 'and opens again');

  // Legend strip: centered along the bottom of the open map area, with the marker categories and Hiring now.
  const strip = await page.evaluate(() => {
    const el = document.getElementById('map-legend');
    const items = [...el.querySelectorAll('.ml-items li')].map((li) => li.textContent);
    const b = el.querySelector('.ml-items').getBoundingClientRect(); const t = el.querySelector('.ml-title').getBoundingClientRect();
    const m = document.getElementById('map').getBoundingClientRect();
    const lpR = document.getElementById('layers-panel').getBoundingClientRect().right;
    const pl = document.getElementById('panel').getBoundingClientRect().left;
    return { items, title: el.querySelector('.ml-title').textContent, mid: (t.left + b.right) / 2, area: (lpR + pl) / 2, bottom: m.bottom - b.bottom };
  });
  check(JSON.stringify(strip.items) === JSON.stringify(['Tier A', 'Tier B', 'Indoor', 'Training center', 'Cluster', 'Hiring now']) && strip.title === 'Legend',
    `legend strip lists the marker categories and Hiring now (${strip.items.join(', ')})`);
  check(Math.abs(strip.mid - strip.area) < 3 && strip.bottom > 0 && strip.bottom < 20, `legend strip is centered along the bottom of the open map area (off by ${(strip.mid - strip.area).toFixed(1)} px, ${strip.bottom.toFixed(0)} px up)`);

  // MAP / SATELLITE before the map starts: the picture's underlay carries the MAP color matrix.
  await page.waitForFunction(() => document.querySelector('.map-preview .map-preview-underlay feImage'), null, { timeout: 15000 });
  const pvMap = await page.evaluate(() => ({ matrix: document.querySelectorAll('.map-preview .map-preview-underlay feColorMatrix').length, glow: Boolean(document.querySelector('.map-preview filter feGaussianBlur')) }));
  check(pvMap.matrix > 0 && pvMap.glow, 'MAP darkens the 2D picture underlay with a color matrix; the dots get a blurred halo');
  const unit = await page.evaluate(async () => {
    const { toneMatrix } = await import('/map/js/preview.js');
    const { config } = await import('/map/js/config.js');
    // The shader: rgb + (mean - rgb) s, then (x - 0.5) c + 0.5, then lo + (hi - lo) x.
    const shade = (p, rgb) => {
      const sat = p['raster-saturation']; const con = p['raster-contrast'];
      const s = sat > 0 ? 1 - 1 / (1.001 - sat) : -sat; const c = con > 0 ? 1 / (1 - con) : 1 + con;
      const mean = (rgb[0] + rgb[1] + rgb[2]) / 3;
      return rgb.map((v) => { const a = v + (mean - v) * s; const b = (a - 0.5) * c + 0.5; return p['raster-brightness-min'] + (p['raster-brightness-max'] - p['raster-brightness-min']) * b; });
    };
    const p = config.basemap.tone.map.underlay;
    const m = toneMatrix(p);
    const apply = (rgb) => [0, 1, 2].map((r) => m[r * 5] * rgb[0] + m[r * 5 + 1] * rgb[1] + m[r * 5 + 2] * rgb[2] + m[r * 5 + 4]);
    const samples = [[0.17, 0.24, 0.29], [0.37, 0.37, 0.31], [0.6, 0.55, 0.5]];
    return { worst: Math.max(...samples.map((x) => Math.max(...apply(x).map((v, i) => Math.abs(v - shade(p, x)[i]))))),
      neutral: toneMatrix(config.basemap.tone.satellite.underlay) };
  });
  check(unit.worst < 1e-3 && unit.neutral === null, `the picture's color matrix matches MapLibre's raster math (worst ${unit.worst.toExponential(1)}); SATELLITE is neutral`);
  await page.locator('#tone-toggle button[data-tone="satellite"]').click();
  const pvSat = await page.evaluate(() => ({ pressed: document.querySelector('#tone-toggle [data-tone="satellite"]').getAttribute('aria-pressed'),
    saved: localStorage.getItem('careermap:basemap'), matrix: document.querySelectorAll('.map-preview .map-preview-underlay feColorMatrix').length,
    under: document.querySelectorAll('.map-preview .map-preview-underlay feImage').length, tone: document.body.dataset.tone }));
  check(pvSat.pressed === 'true' && pvSat.saved === 'satellite' && pvSat.matrix === 0 && pvSat.under > 0 && pvSat.tone === 'satellite',
    `SATELLITE redraws the picture in full color and is remembered (${JSON.stringify(pvSat)})`);
  check(await page.waitForFunction(() => document.getElementById('panel-status').textContent === 'Basemap set to Satellite, in full color.', null, { timeout: 3000 }).then(() => true, () => false),
    'the basemap change is announced');
  // The choice holds across a reload, and the WebGL map starts in it.
  await page.reload();
  await ready(page);
  await mapIdle(page);
  const glSat = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    return { pressed: document.querySelector('#tone-toggle [data-tone="satellite"]').getAttribute('aria-pressed'), bg: m.getPaintProperty('background', 'background-color'),
      sat: m.getPaintProperty('underlay-lower48-small', 'raster-saturation'), img: m.getPaintProperty('imagery', 'raster-saturation') };
  });
  check(glSat.pressed === 'true' && glSat.bg === '#0a0e14' && glSat.sat === 0 && glSat.img === -0.35, `after a reload the map starts in SATELLITE, full color (${JSON.stringify(glSat)})`);
  await page.locator('#tone-toggle button[data-tone="map"]').click();
  const glMap = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    return { bg: m.getPaintProperty('background', 'background-color'), sat: m.getPaintProperty('underlay-lower48-small', 'raster-saturation'),
      con: m.getPaintProperty('underlay-lower48-small', 'raster-contrast'), max: m.getPaintProperty('underlay-lower48-small', 'raster-brightness-max'),
      img: m.getPaintProperty('imagery', 'raster-saturation'), saved: localStorage.getItem('careermap:basemap') };
  });
  check(glMap.bg === '#000000' && glMap.sat === -1 && glMap.con === 0.5 && glMap.max === 0.75 && glMap.img === -1 && glMap.saved === 'map',
    `MAP repaints the underlay and the imagery into a dark monochrome (${JSON.stringify(glMap)})`);
  await shot(page, 'console-01-national-map.png');

  // Markers: a soft halo under each dot (hidden under the heat maps), the dots on top, hit targets unchanged.
  const glow = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const ids = m.getStyle().layers.map((l) => l.id);
    return { below: ids.indexOf('resorts-glow') >= 0 && ids.indexOf('resorts-glow') < ids.indexOf('resorts'), blur: m.getPaintProperty('resorts-glow', 'circle-blur'),
      ring: ids.indexOf('resorts-hiring') > ids.indexOf('resorts-facility') };
  });
  check(glow.below && glow.blur === 1 && glow.ring, 'each dot draws a blurred halo under its crisp core; the hiring ring sits on top');

  // Zoom column on the right edge of the open map area: zoom in, zoom out, home, then the attribution.
  const ctl = await page.evaluate(() => {
    const right = document.querySelector('.maplibregl-ctrl-top-right');
    const btns = [...right.querySelectorAll('button')].map((b) => ({ label: b.getAttribute('aria-label') || b.title, w: b.offsetWidth, h: b.offsetHeight }));
    const r = right.getBoundingClientRect(); const pl = document.getElementById('panel').getBoundingClientRect().left;
    return { btns, edge: pl - r.right, left: document.querySelectorAll('.maplibregl-ctrl-top-left .maplibregl-ctrl').length };
  });
  const labels = ctl.btns.map((b) => b.label);
  check(labels[0] === 'Zoom in' && labels[1] === 'Zoom out' && labels[2] === 'Back to the national view' && ctl.btns.slice(0, 3).every((b) => b.w === 32 && b.h === 32)
    && Math.abs(ctl.edge) < 1 && ctl.left === 0, `square zoom, zoom out and home buttons on the right edge of the map (${labels.join(', ')})`);
  // Home returns to the national view from anywhere.
  await page.locator('.nav-list a', { hasText: 'Colorado' }).click();
  await page.waitForURL(/\/map\/co\/\?data=/);
  await mapIdle(page);
  check((await page.locator('#view-title').textContent()) === 'StateColorado' && (await page.locator('#map-region-btn .map-region-label').textContent()) === 'Colorado',
    'sub bar and region menu follow the view (Colorado)');
  await page.getByRole('button', { name: 'Back to the national view' }).click();
  await page.waitForURL(/\/map\/\?data=/);
  await mapIdle(page);
  check(await heading(page) === 'United States', 'home returns to the national view');
  // At the national view, home brings a panned map back.
  const c0 = await page.evaluate(() => window.__careerMap.mapCtl.map.getCenter().toArray());
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-80, 35], zoom: 5 }));
  await page.getByRole('button', { name: 'Back to the national view' }).click();
  await page.waitForTimeout(1200);
  await mapIdle(page);
  const c1 = await page.evaluate(() => ({ c: window.__careerMap.mapCtl.map.getCenter().toArray(), z: window.__careerMap.mapCtl.map.getZoom() }));
  check(Math.hypot(c1.c[0] - c0[0], c1.c[1] - c0[1]) < 0.5 && c1.z < 4.5, 'at the national view home brings a panned map back to the national frame');

  // Region menu: National and every state with resorts, as links; Escape closes it; a state opens its route.
  const region = page.locator('#map-region-btn');
  await region.click();
  const menu = await page.evaluate(() => [...document.querySelectorAll('#map-region-list a')].map((a) => [a.textContent, a.getAttribute('href'), a.getAttribute('aria-current')]));
  const states = JSON.parse(fs.readFileSync(path.join(REPO, 'tests', 'map', 'fixtures', 'states.json'), 'utf8')).states.filter((x) => x.resort_count > 0).sort((a, b) => a.name.localeCompare(b.name));
  check(await region.getAttribute('aria-expanded') === 'true' && menu[0][0] === 'National' && menu[0][2] === 'true'
    && JSON.stringify(menu.slice(1).map((m) => m[0])) === JSON.stringify(states.map((x) => x.name)) && menu.slice(1).every((m, i) => m[1] === `/map/${states[i].code.toLowerCase()}/?data=${FIX}`),
    `region menu lists National and the ${states.length} states with resorts, as links to their routes`);
  await page.keyboard.press('Escape');
  check(await page.locator('#map-region-list').isHidden() && await region.getAttribute('aria-expanded') === 'false' && await page.evaluate(() => document.activeElement.id === 'map-region-btn'),
    'Escape closes the region menu and focus returns to its button');
  await region.focus();
  await page.keyboard.press('ArrowDown');
  check(await page.evaluate(() => document.activeElement.closest('#map-region-list') && document.activeElement.dataset.region === 'national'), 'ArrowDown opens the menu on the current region');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await page.waitForURL(new RegExp(`/map/${states[0].code.toLowerCase()}/\\?data=`));
  check(await heading(page) === states[0].name && await page.locator('#map-region-list').isHidden() && (await page.locator('#map-region-btn .map-region-label').textContent()) === states[0].name,
    `a region opens its state route (${states[0].name})`);

  // Link copies the current deep link and confirms it in the polite status region.
  await page.getByRole('button', { name: 'Copy a link to this view' }).click();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  check(copied === page.url() && await page.locator('.mh-copied').isVisible()
    && await page.waitForFunction(() => document.getElementById('panel-status').textContent === 'Link to this view copied.', null, { timeout: 3000 }).then(() => true, () => false),
    `Link copies the deep link (${copied.replace(base, '')}) and says so`);
  await axeCheck(page, 'console look, desktop with the map running');
  check(fonts.some((u) => /fonts\.googleapis\.com\/css2\?family=Inter/.test(u)), `map pages load the site font, Inter, after the first paint (${fonts.length} font requests)`);
  w.assertClean();
  await ctx.close();

  // Reduced motion: the green rings stay, the pulse never runs.
  const rm = await browser.newContext({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  await rm.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
  const rp = await rm.newPage();
  const wr = watch(rp, 'reduced motion');
  const postings = rp.waitForResponse((r) => r.url().includes('/jobs/postings.json'), { timeout: 20000 });
  await rp.goto(`${base}/map/${Q}`);
  await ready(rp);
  await postings;
  await mapIdle(rp);
  await rp.waitForFunction(() => document.querySelector('#hiring-pill') && !document.querySelector('#hiring-pill').hidden, null, { timeout: 10000 });
  await rp.waitForTimeout(400);
  const still = await rp.evaluate(() => ({ pulses: document.querySelectorAll('.hiring-pulse').length,
    rings: new Set(window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['resorts-hiring'] }).map((f) => f.properties.id)).size }));
  check(still.pulses === 0 && still.rings === 3, `reduced motion: no pulse, the three green rings stay (${JSON.stringify(still)})`);
  wr.assertClean();
  await rm.close();

  // Storage blocked (a private window or a preview): the toggle still works and the map defaults to MAP.
  const nb = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await nb.addInitScript(() => {
    const boom = () => { throw new DOMException('blocked', 'SecurityError'); };
    try { Object.defineProperty(window, 'localStorage', { get: boom, configurable: true }); } catch { /* fall back below */ }
    Storage.prototype.getItem = boom;
    Storage.prototype.setItem = boom;
  });
  const bp = await nb.newPage();
  const errs = [];
  bp.on('pageerror', (e) => errs.push(e.message));
  await bp.goto(`${base}/map/${Q}`);
  await ready(bp, { start: false });
  await bp.locator('#tone-toggle button[data-tone="satellite"]').click();
  check(errs.length === 0 && await bp.locator('#tone-toggle [data-tone="satellite"]').getAttribute('aria-pressed') === 'true',
    `storage blocked: MAP is the default and the toggle still switches (${errs.join('; ') || 'no errors'})`);
  await nb.close();

  // Phone: the header keeps the wordmark, search and LAYERS; LAYERS opens the panel as a sheet; nothing overflows.
  for (const vp of [{ width: 390, height: 844 }, { width: 320, height: 640 }]) {
    const pc = await browser.newContext({ viewport: vp, deviceScaleFactor: 2, hasTouch: true, isMobile: true });
    const pp = await pc.newPage();
    const wp = watch(pp, `console phone ${vp.width}`);
    await pp.goto(`${base}/map/${Q}`);
    await ready(pp, { start: false });
    await pp.waitForTimeout(300);
    const lay = await pp.evaluate(() => {
      const bar = document.querySelector('.mh-bar');
      const shown = [...bar.querySelectorAll(':scope > *')].filter((e) => e.offsetParent && getComputedStyle(e).position !== 'absolute').map((e) => e.id || e.className);
      const r = (sel) => document.querySelector(sel).getBoundingClientRect();
      const strip = document.getElementById('map-legend');
      return { shown, sw: document.documentElement.scrollWidth, vw: innerWidth, barH: r('.mh-bar').height, sub: document.getElementById('list-toggle').closest('.mh-sub') !== null,
        stripTop: r('#map-legend').top - r('#map').top, stripScroll: getComputedStyle(strip).overflowX, stripWide: strip.scrollWidth > strip.clientWidth,
        sheet: getComputedStyle(document.getElementById('layers-panel')).display };
    });
    const want = vp.width >= 380 ? ['mh-title', 'map-search', 'layers-toggle'] : ['map-search', 'layers-toggle'];
    check(JSON.stringify(lay.shown) === JSON.stringify(want) && lay.sub, `phone ${vp.width}: the header holds ${want.join(', ')}; List view moves to the sub bar (${lay.shown.join(', ')})`);
    check(lay.sw <= lay.vw, `phone ${vp.width}: nothing overflows the page (${lay.sw} px of ${lay.vw})`);
    check(lay.stripTop >= 0 && lay.stripTop < 16 && lay.stripScroll === 'auto' && lay.stripWide && lay.sheet === 'none',
      `phone ${vp.width}: the legend strip sits at the top of the map and scrolls sideways; the layers sheet starts closed`);
    await pp.locator('#layers-toggle').click();
    const sheet = await pp.evaluate(() => {
      const p = document.getElementById('layers-panel').getBoundingClientRect();
      return { open: document.getElementById('layers-toggle').getAttribute('aria-expanded'), bottom: Math.round(innerHeight - p.bottom), width: Math.round(p.width),
        focus: document.activeElement.classList.contains('lp-sheet-title'), region: Boolean(document.querySelector('#lp-view #map-region')), link: Boolean(document.querySelector('#lp-view #map-link')),
        sw: document.documentElement.scrollWidth, vw: innerWidth };
    });
    check(sheet.open === 'true' && sheet.bottom === 0 && sheet.width === vp.width && sheet.focus && sheet.region && sheet.link && sheet.sw <= sheet.vw,
      `phone ${vp.width}: LAYERS opens the layers sheet along the bottom with the region menu and Link at its top (${JSON.stringify(sheet)})`);
    if (vp.width === 390) {
      await shot(pp, 'console-02-phone-layers-sheet.png');
      await axeCheck(pp, 'phone layers sheet open');
    }
    await pp.keyboard.press('Escape');
    check(await pp.locator('#layers-panel').isHidden() && await pp.evaluate(() => document.activeElement.id === 'layers-toggle'), `phone ${vp.width}: Escape closes the sheet and focus returns to LAYERS`);
    if (vp.width === 320) await shot(pp, 'console-03-phone-320.png');
    wp.assertClean();
    await pc.close();
  }
}

// Resort search (map/js/search.js): loose matching and ranking, keyboard selection before the map starts, the deep
// link a result lands on, the list view, the WebGL map flying to a result, and the phone layout above the sheet.
async function searchChecks(browser, base, stubBase) {
  log('\nResort search');
  // Wait for the background loads (map prefetch after the window load, climate and charts) so leaving the page
  // aborts nothing.
  const inflight = new WeakMap();
  const track = (p) => {
    inflight.set(p, 0);
    p.on('request', () => inflight.set(p, inflight.get(p) + 1));
    for (const ev of ['requestfinished', 'requestfailed']) p.on(ev, () => inflight.set(p, inflight.get(p) - 1));
  };
  const settle = async (p) => {
    await p.waitForFunction(() => performance.getEntriesByType('resource').some((e) => e.name.includes('/map/js/map.js')), null, { timeout: 10000 });
    for (let quiet = 0; quiet < 5;) { await p.waitForTimeout(100); quiet = inflight.get(p) <= 0 ? quiet + 1 : 0; }
  };
  const fix = JSON.parse(fs.readFileSync(path.join(REPO, 'tests', 'map', 'fixtures', 'map-index.json'), 'utf8'));
  const at = (id) => { const row = fix.resorts.find((r) => r[0] === id); return [row[fix.fields.indexOf('lon')], row[fix.fields.indexOf('lat')]]; };
  const inView = (page, lngLat) => page.evaluate((ll) => { const m = window.__careerMap.mapCtl.map; return m.getBounds().contains(ll) && m.getZoom() > 7; }, lngLat);
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const w = watch(page, 'search');
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  const input = page.getByRole('combobox', { name: 'Search resorts, clusters, states and events' });
  const list = page.locator('#map-search-list');
  const opts = list.getByRole('option');
  const loaded = () => page.evaluate(() => performance.getEntriesByType('resource').some((e) => e.name.includes('/map/js/search.js')));
  check(await input.isVisible() && await input.getAttribute('aria-expanded') === 'false' && !(await loaded()), 'search box shows; search.js waits for first use');

  const unit = await page.evaluate(async () => {
    const m = await import('/map/js/search.js');
    const items = m.buildItems(window.__careerMap.index);
    const names = (q) => m.search(items, q).map((x) => x.name);
    return { norm: m.normalize("Smúgglers’ NOTCH, Mt. Hood"), ch: names('ch'), alpha: names('ALPHA'), co: names('co')[0], none: names('zzz').length, one: names('e') };
  });
  check(unit.norm === 'smugglers notch mt hood', `matching ignores accents, case and punctuation ("${unit.norm}")`);
  check(unit.ch[0] === 'Charlie Hill' && unit.ch.indexOf('Echo Mesa') > 0, `prefix matches rank first (ch: ${unit.ch.join(', ')})`);
  check(unit.alpha[0] === 'Alpha Peak' && unit.co === 'Colorado' && unit.none === 0, 'case loose names and state codes match');
  check(unit.one.join() === 'Echo Mesa', `one letter matches word starts only (e: ${unit.one.join(', ')})`);

  await input.focus();
  await page.keyboard.type('bravo');
  await list.waitFor({ state: 'visible' });
  // The events index joins on first use (eventSearchChecks); Bravo Bowl's skimo sprint is listed after the resort.
  await list.getByRole('option', { name: /Bravo Bowl Skimo Sprint/ }).waitFor({ timeout: 5000 });
  const first = (await opts.first().innerText()).replace(/\s+/g, ' ');
  // The freestyle index may join too: its park entry for Bravo Bowl is the only other match allowed.
  const rest = (await opts.allInnerTexts()).slice(1).map((t) => t.replace(/\s+/g, ' '));
  const restOk = rest.some((t) => /Bravo Bowl Skimo Sprint/.test(t)) && rest.every((t) => /Bravo Bowl Skimo Sprint|Bravo Bowl/.test(t)) && rest.length <= 2;
  check(await input.getAttribute('aria-expanded') === 'true' && restOk && first === 'Bravo Bowl Tier A resort in Colorado',
    `typing lists matches with tier and state, the resort before its event ("${first}"; then ${rest.join(' | ')})`);
  await page.keyboard.press('ArrowDown');
  const active = await input.getAttribute('aria-activedescendant');
  const ring = active && await page.locator(`#${active}`).evaluate((el) => `${el.getAttribute('aria-selected')} ${getComputedStyle(el).outlineStyle} ${getComputedStyle(el).outlineWidth}`);
  check(ring === 'true solid 2px', `ArrowDown makes the option active with a visible focus ring (${ring})`);
  check(await input.evaluate((el) => getComputedStyle(el).outlineStyle) === 'solid', 'the search box shows a focus ring');
  await shot(page, 'search-01-results.png');
  await page.keyboard.press('Enter');
  await page.waitForURL(/\/map\/co\/fixture-front-range\/bravo-bowl\/\?data=/);
  check(await heading(page) === 'Bravo Bowl', 'Enter opens the resort through the router');
  check(await list.isHidden() && await input.getAttribute('aria-expanded') === 'false' && await input.inputValue() === '', 'the list closes and the box clears');
  check(await page.evaluate(() => document.activeElement.id === 'panel-heading'), 'focus moves to the panel heading, as after a click');
  check(await page.evaluate(() => !window.__careerMap.mapStarted && !window.__careerMap.mapCtl && document.querySelectorAll('.map-preview').length === 1),
    'a result chosen before the map starts leaves the WebGL map waiting and redraws the picture');

  await input.focus();
  await page.keyboard.type('fixture');
  await list.waitFor({ state: 'visible' });
  const n = await opts.count();
  await page.keyboard.press('ArrowUp');
  check(n === 8 && await input.getAttribute('aria-activedescendant') === `map-search-list-opt-${n - 1}`, `ArrowUp wraps to the last of ${n} results (at most 8)`);
  await page.keyboard.press('Escape');
  check(await list.isHidden() && await input.inputValue() === 'fixture', 'Escape closes the list and keeps the text');
  await page.keyboard.press('Escape');
  check(await input.inputValue() === '', 'a second Escape clears the box');
  await page.keyboard.type('zz top');
  check(await page.locator('.map-search-empty').isVisible() && await list.isHidden(), 'no match says so');
  await input.fill('');

  // List view: the panel follows and the list marks the result.
  await page.getByRole('button', { name: 'List view' }).click();
  await input.focus();
  await page.keyboard.type('kilo');
  await list.waitFor({ state: 'visible' });
  await page.keyboard.press('Enter');
  await page.waitForURL(/\/map\/vt\/fixture-green-ridge\/kilo-notch\//);
  const cur = page.locator('#list-view a[aria-current="page"]');
  const shown = await cur.evaluate((el) => { const r = el.getBoundingClientRect(); const l = el.closest('#list-view').getBoundingClientRect(); return r.top >= l.top && r.bottom <= l.bottom; });
  check(await heading(page) === 'Kilo Notch' && await page.locator('#list-view').isVisible() && await cur.innerText() === 'Kilo Notch' && shown,
    'list view: a result opens the resort and the list marks it');
  await shot(page, 'search-02-list-view.png');
  await page.getByRole('button', { name: 'Map view' }).click();

  // The map starts on the chosen view, then flies to the next result (picked with the mouse).
  await page.locator('#map-start').click();
  await page.waitForFunction(() => window.__careerMap.mapCtl, null, { timeout: 20000 });
  await mapIdle(page);
  check(await inView(page, at('kilo-notch')), 'the WebGL map starts on the result chosen before it ran');
  check(await page.locator('.maplibregl-ctrl-attrib-inner a[href="/map/credits/"]').count() === 1
    && await page.locator('#panel-content .panel-footer a[href="/map/credits/"]').count() === 1, 'the map attribution and the panel footer link Sources and credits');
  await input.click();
  await page.keyboard.type('hotel');
  await list.waitFor({ state: 'visible' });
  await opts.first().click();
  await page.waitForURL(/\/map\/ca\/fixture-lake-crest\/hotel-lake\//);
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.isMoving(), null, { timeout: 3000 }).catch(() => {});
  await mapIdle(page);
  check(await heading(page) === 'Hotel Lake' && await inView(page, at('hotel-lake')), 'with the map running, a clicked result flies the map there');
  w.assertClean();
  await page.close();

  // Deep link stubs: a result lands on a real page URL, and a cluster keeps the state the visitor is in.
  const sp = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const ws = watch(sp, 'search on stubs');
  track(sp);
  await sp.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
  await ready(sp, { start: false });
  const sInput = sp.getByRole('combobox', { name: 'Search resorts, clusters, states and events' });
  await sInput.focus();
  await sp.keyboard.type('Hotel');
  await sp.locator('#map-search-list').waitFor({ state: 'visible' });
  await sp.keyboard.press('Enter');
  await sp.waitForURL(/\/map\/ca\/fixture-lake-crest\/hotel-lake\/$/);
  await settle(sp); // let the background loads (map prefetch, climate, charts) finish before leaving the page
  await sp.reload();
  await ready(sp, { start: false });
  check(await heading(sp) === 'Hotel Lake' && (await sp.title()).startsWith('Instructor pay, housing, and snow at Hotel Lake'),
    'the URL a result lands on is a working deep link');
  await settle(sp);
  await sp.goto(`${stubBase}/map/nv/`);
  await ready(sp, { start: false });
  await sInput.focus();
  await sp.keyboard.type('lake crest');
  await sp.locator('#map-search-list').waitFor({ state: 'visible' });
  await sp.keyboard.press('Enter');
  await sp.waitForURL(/\/map\/nv\/fixture-lake-crest\/$/);
  check(await heading(sp) === 'Fixture Lake Crest', 'a cluster result keeps the current state (/map/nv/fixture-lake-crest/)');
  await settle(sp);
  ws.assertClean();
  await sp.close();

  // Phone: the box fits the top bar and the results stop above the bottom sheet.
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true });
  const pp = await ctx.newPage();
  const wp = watch(pp, 'search phone');
  await pp.goto(`${base}/map/${Q}`);
  await ready(pp, { start: false });
  const box = (sel) => pp.locator(sel).boundingBox();
  const [hdr, sbox, tog] = [await box('.mh-bar'), await box('#map-search'), await box('#layers-toggle')];
  check(sbox.y >= hdr.y && sbox.y + sbox.height <= hdr.y + hdr.height && sbox.x + sbox.width <= tog.x, 'phone: the search box fits the top bar beside LAYERS');
  await pp.locator('#sheet-handle').click();
  await pp.waitForTimeout(400);
  const pInput = pp.getByRole('combobox', { name: 'Search resorts, clusters, states and events' });
  await pInput.tap();
  await pp.keyboard.type('ra');
  await pp.locator('#map-search-list').waitFor({ state: 'visible' });
  // Wait for the sheet to finish sliding to half.
  await pp.waitForFunction(() => { const t = document.getElementById('panel').getBoundingClientRect().top; const same = window.__sheetTop === t; window.__sheetTop = t; return same; },
    null, { polling: 150, timeout: 5000 });
  const fit = await pp.evaluate(() => ({ list: document.getElementById('map-search-list').getBoundingClientRect().bottom,
    sheet: document.getElementById('panel').getBoundingClientRect().top, state: document.getElementById('panel').dataset.sheet,
    rows: document.querySelectorAll('#map-search-list [role="option"]').length }));
  check(fit.state === 'half' && fit.list <= fit.sheet && fit.rows > 1, `phone: results stop above the sheet (list ${Math.round(fit.list)} px, sheet ${Math.round(fit.sheet)} px; a full sheet drops to half)`);
  await shot(pp, 'search-03-phone.png');
  await pp.locator('#map-search-list [role="option"]', { hasText: 'November Ramps' }).tap();
  await pp.waitForURL(/\/map\/ut\/fixture-wasatch-like\/november-ramps\//);
  check(await heading(pp) === 'November Ramps', 'phone: a tapped result opens the resort');
  wp.assertClean();
  await ctx.close();
}

// Event search (map/js/search.js with data/build/events-search.json): an event name, or part of it, lists the event
// with its group and venue; choosing it opens EVENTS mode on the event in map view, list view, with the WebGL map
// running, on a generated stub and on a phone. The index loads on the first use of the box; events.json waits for
// the choice. Season words: "Bumpathon 25" (tests/map/events_fixture.yaml) has usual_timing Spring and no date;
// "Summit Skin Up" has neither date nor timing.
async function eventSearchChecks(browser, base, stubBase) {
  log('\nEvent search');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await ctx.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
  const page = await ctx.newPage();
  const w = watch(page, 'event search');
  const quiet = trackInflight(page);
  const req = (re) => w.requests.filter((u) => re.test(u)).length;
  const INDEX = /\/events-search\.json(\?|$)/;
  const EVENTS = /\/events\.json(\?|$)/;
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await page.waitForTimeout(400);
  const input = page.getByRole('combobox', { name: 'Search resorts, clusters, states and events' });
  const list = page.locator('#map-search-list');
  const opts = list.getByRole('option');
  const status = page.locator('#map-search [role="status"]');
  check(req(INDEX) === 0 && req(EVENTS) === 0, `lazy: no events index and no events.json before the search box is used (${req(INDEX)}, ${req(EVENTS)})`);
  check(await input.getAttribute('placeholder') === 'Resorts and events', 'the desktop placeholder names events');
  const indexLoad = page.waitForResponse((r) => INDEX.test(r.url()), { timeout: 10000 });
  await input.focus();
  const size = (await (await indexLoad).body()).length;
  log(`    note events-search.json fixture: ${size} bytes`);
  await page.keyboard.type('bumpa');
  await list.getByRole('option', { name: /Bumpathon 25/ }).waitFor({ timeout: 5000 });
  const row = (await opts.first().innerText()).replace(/\s+/g, ' ');
  check(await opts.count() === 1 && row === 'Bumpathon 25 Community event at Bravo Bowl, Colorado' && await input.getAttribute('aria-expanded') === 'true',
    `part of an event name lists the event with its group and venue ("${row}")`);
  check(req(INDEX) === 1 && req(EVENTS) === 0, 'lazy: the box loads only the events index, once; events.json waits for a choice');
  check(await page.waitForFunction(() => document.querySelector('#map-search [role="status"]').textContent === '1 result. Use the up and down arrow keys to choose one.',
    null, { timeout: 3000 }).then(() => true, () => false), `the result count is announced (${await status.textContent()})`);

  const unit = await page.evaluate(async (fix) => {
    const m = await import('/map/js/search.js');
    const file = await (await fetch(`${fix}events-search.json`)).json();
    const ev = m.eventItems(file);
    const items = [...m.buildItems(window.__careerMap.index), ...ev];
    const names = (q, o) => m.search(items, q, 8, o).map((x) => `${x.kind}:${x.name}`);
    return { n: ev.length, total: file.events.length, skin: names('skin'), lop: names('LOP'), hotel: names('hotel'), hotelEv: names('hotel', { eventsFirst: true }),
      abroad: ev.find((x) => x.id === 'fixture-interski').meta, one: names('b').filter((x) => x.startsWith('event:')),
      bad: m.eventItems({ groups: [['a', 'Alpha'], 7], states: { CO: 'Colorado', AK: 'Alaska' }, venues: [['v-1', 'Vee', 'CO'], ['Bad Id', 'X', 'CO'], ['haines', 'Haines, Alaska', 'AK']],
        events: [['ok', 'Ok', 0, 0], ['Bad Id', 'X', 0, 0], ['no-venue', 'X', 9, 0], ['bad-venue', 'X', 1, 0], ['no-group', 'X', 0, 1], ['no-name', '', 0, 0], ['ak', 'Ak', 2, 0], 'x'] })
        .map((x) => `${x.id}|${x.meta}`),
      none: [m.eventItems(null), m.eventItems({}), m.eventItems({ groups: [], venues: [], events: {} })].map((x) => x.length).join(),
      view: m.viewFor(window.__careerMap.index, ev.find((x) => x.id === 'bravo-bowl-skin-up'), { level: 'state', stateCode: 'CO' }) };
  }, FIX);
  check(unit.n === unit.total && unit.n === 14, `every event of the index is searchable (${unit.n} of ${unit.total})`);
  check(JSON.stringify(unit.skin) === JSON.stringify(['event:Summit Skin Up']), `an event with no date and no timing is found (skin: ${unit.skin})`);
  check(JSON.stringify(unit.lop) === JSON.stringify(['event:Fixture Lake Loppet']), `matching ignores case for event names (LOP: ${unit.lop})`);
  check(JSON.stringify(unit.hotel) === JSON.stringify(['resort:Hotel Lake', 'event:Hotel Lake Spring Clinic'])
    && JSON.stringify(unit.hotelEv) === JSON.stringify(['event:Hotel Lake Spring Clinic', 'resort:Hotel Lake']),
  `ties rank the resort first, the event first in EVENTS mode (${unit.hotel}; ${unit.hotelEv})`);
  check(unit.abroad === 'Instructor event at Fixture Congress Hall, Norway', `a venue abroad names its country (${unit.abroad})`);
  check(unit.one.length > 0 && unit.one.every((x) => /(^event:b|\sb)/i.test(x)), `one letter matches event names at word starts only (${unit.one.slice(0, 3)})`);
  check(JSON.stringify(unit.bad) === JSON.stringify(['ok|Alpha event at Vee, Colorado', 'ak|Alpha event at Haines, Alaska']) && unit.none === '0,0,0',
    `the index is checked by hand: bad rows are skipped, a venue named with its state does not repeat it (${unit.bad})`);
  check(JSON.stringify(unit.view) === JSON.stringify({ level: 'events', venueId: 'bravo-bowl', eventId: 'bravo-bowl-skin-up' }), 'an event result opens its venue with the event');

  await page.keyboard.press('ArrowDown');
  check(await input.getAttribute('aria-activedescendant') === 'map-search-list-opt-0'
    && await page.locator('#map-search-list-opt-0').getAttribute('aria-selected') === 'true', 'ArrowDown makes the event result active');
  await shot(page, 'evsearch-01-desktop-results.png');
  await axeCheck(page, 'event search results open');
  await page.keyboard.press('Enter');
  await page.waitForURL(/\/map\/events\/\?data=.*venue=bravo-bowl&event=bravo-bowl-bumpathon$/);
  await page.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('#ev-bravo-bowl-bumpathon.is-selected')
    && document.activeElement && document.activeElement.id === 'ev-h-bravo-bowl-bumpathon', null, { timeout: 15000 }).catch(() => {});
  const sel = await page.evaluate(() => {
    const card = document.querySelector('#ev-bravo-bowl-bumpathon');
    const facts = card ? Object.fromEntries([...card.querySelectorAll('.fact')].map((f) => [f.querySelector('dt').textContent, f.querySelector('dd').innerText.replace(/\s+/g, ' ').trim()])) : {};
    const m = window.__careerMap.events.model;
    return { mode: document.body.classList.contains('events-mode'), heading: document.getElementById('panel-heading').textContent,
      selected: Boolean(card && card.classList.contains('is-selected')), focus: document.activeElement && document.activeElement.id, facts,
      months: m.eventById.get('bravo-bowl-bumpathon').months, none: m.eventById.get('bravo-bowl-skin-up').months,
      expanded: document.getElementById('map-search-input').getAttribute('aria-expanded'), value: document.getElementById('map-search-input').value,
      sub: document.getElementById('view-title').textContent };
  });
  check(sel.mode && sel.heading === 'Bravo Bowl' && sel.selected && sel.focus === 'ev-h-bravo-bowl-bumpathon' && sel.sub === 'EventsBravo Bowl',
    `Enter opens EVENTS mode on the event: its venue panel, the card selected and focused (${sel.heading}, ${sel.focus})`);
  check(sel.expanded === 'false' && sel.value === '' && req(EVENTS) === 1, 'the list closes, the box clears and events.json loads once, with the choice');
  check(JSON.stringify(sel.months) === JSON.stringify([3, 4, 5]) && JSON.stringify(sel.none) === '[]',
    `season words: "Spring" falls in March, April and May; no timing falls in no month (${JSON.stringify(sel.months)}, ${JSON.stringify(sel.none)})`);
  check(sel.facts.Dates && sel.facts.Dates.startsWith('Last held in the 2025/26 season. 2026/27 date not yet published.') && !/\b(Mar|Apr|May) \d/.test(sel.facts.Dates)
    && sel.facts['Usual timing'] && sel.facts['Usual timing'].startsWith('Spring'),
  `the card keeps the sourced wording and shows no made up date (${sel.facts.Dates}; ${sel.facts['Usual timing']})`);
  check(await page.evaluate(() => !window.__careerMap.mapStarted && document.querySelectorAll('.map-preview').length === 1),
    'an event chosen before the map starts leaves the WebGL map waiting and redraws the picture');
  await shot(page, 'evsearch-02-desktop-event.png');
  // The index arriving after the typing: the text is searched again, and a list closed with Escape stays closed.
  const late = await page.evaluate(async (fix) => {
    const m = await import('/map/js/search.js');
    const file = await (await fetch(`${fix}events-search.json`)).json();
    const run = async (q, escape) => {
      const root = document.createElement('div');
      root.innerHTML = '<input role="combobox" aria-expanded="false"><ul role="listbox" id="late-list" hidden></ul><p class="map-search-empty" hidden>None</p><div role="status"></div>';
      document.body.append(root);
      let release;
      const gate = new Promise((r) => { release = r; });
      const s = m.createSearch(root, window.__careerMap.index, { onSelect() {}, events: () => gate });
      s.input.focus();
      s.input.value = q;
      s.update();
      const before = [...root.querySelectorAll('[role="option"]')].length;
      if (escape) s.input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      release(file);
      await s.eventsReady;
      const out = { before, after: [...root.querySelectorAll('[role="option"]')].map((li) => li.querySelector('.map-search-name').textContent),
        open: !root.querySelector('[role="listbox"]').hidden, empty: !root.querySelector('.map-search-empty').hidden };
      root.remove();
      return out;
    };
    return { typed: await run('bumpa', false), closed: await run('bravo', true) };
  }, FIX);
  check(late.typed.before === 0 && JSON.stringify(late.typed.after) === JSON.stringify(['Bumpathon 25']) && late.typed.open && !late.typed.empty,
    `text typed before the events index lands is searched again when it does (${JSON.stringify(late.typed)})`);
  check(late.closed.before === 1 && !late.closed.open, `a list closed with Escape stays closed when the index lands (${JSON.stringify(late.closed)})`);

  // In EVENTS mode events rank first; the list view marks the chosen event in the calendar.
  await input.focus();
  await page.keyboard.type('kilo');
  await list.waitFor({ state: 'visible' });
  const kilo = (await opts.first().innerText()).replace(/\s+/g, ' ');
  check(kilo === 'Kilo Notch Level 2 Exam Instructor event at Kilo Notch, Vermont', `in EVENTS mode an event ranks before the resort of the same name (${kilo})`);
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'List view' }).click();
  await page.waitForSelector('#events-list:not([hidden]) .ev-row');
  await input.focus();
  await page.keyboard.type('summit skin');
  await list.getByRole('option', { name: /Summit Skin Up/ }).waitFor({ timeout: 5000 });
  await page.keyboard.press('Enter');
  await page.waitForURL(/venue=bravo-bowl&event=bravo-bowl-skin-up$/);
  await page.waitForFunction(() => {
    const a = document.querySelector('#events-list [aria-current="page"]');
    const l = document.getElementById('events-list').getBoundingClientRect();
    const r = a && a.getBoundingClientRect();
    return r && r.top >= l.top && r.bottom <= l.bottom;
  }, null, { timeout: 10000 }).catch(() => {});
  const lv = await page.evaluate(() => {
    const a = document.querySelector('#events-list [aria-current="page"]');
    const l = document.getElementById('events-list').getBoundingClientRect();
    const r = a && a.getBoundingClientRect();
    return { name: a && a.querySelector('.ev-row-name').textContent, group: a && a.closest('.ev-month').querySelector('.ev-month-title').firstChild.textContent,
      shown: Boolean(r && r.top >= l.top && r.bottom <= l.bottom), heading: document.getElementById('panel-heading').textContent,
      selected: Boolean(document.querySelector('#ev-bravo-bowl-skin-up.is-selected')) };
  });
  check(lv.name === 'Summit Skin Up' && lv.group === '2026/27 date not yet published' && lv.shown && lv.heading === 'Bravo Bowl' && lv.selected,
    `list view: an event result opens the event and the calendar marks it, under "${lv.group}" (${JSON.stringify(lv)})`);
  await shot(page, 'evsearch-03-desktop-list.png');
  await page.getByRole('button', { name: 'Map view' }).click();
  check(await page.evaluate(() => !document.body.classList.contains('list-mode') && !document.getElementById('map').hidden && document.getElementById('events-list').hidden
    && document.getElementById('list-toggle').textContent === 'List view'), 'in EVENTS mode, Map view leaves the calendar list for the map');

  // With the WebGL map running, an event result flies the map to its venue.
  await page.locator('#map-start').click();
  await page.waitForFunction(() => window.__careerMap.mapCtl && window.__careerMap.mapCtl.map.getLayer('event-venues'), null, { timeout: 20000 });
  await mapIdle(page);
  await input.click();
  await page.keyboard.type('loppet');
  await list.getByRole('option', { name: /Fixture Lake Loppet/ }).click();
  await page.waitForURL(/venue=fixture-lake-trail&event=fixture-lake-loppet$/);
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.isMoving(), null, { timeout: 3000 }).catch(() => {});
  await mapIdle(page);
  const flew = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    return { inView: m.getBounds().contains([-91.40, 47.25]), halo: JSON.stringify(m.getFilter('event-venues-halo')), heading: document.getElementById('panel-heading').textContent,
      selected: Boolean(document.querySelector('#ev-fixture-lake-loppet.is-selected')) };
  });
  check(flew.inView && flew.halo.includes('fixture-lake-trail') && flew.heading === 'Fixture Lake Trail' && flew.selected,
    'with the map running, a clicked event result flies to its venue and rings it');
  await quiet();
  w.assertClean();
  await ctx.close();

  // A generated resort stub: the event result lands on a working /map/events/ deep link.
  {
    const c = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    await c.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
    const p = await c.newPage();
    const ws = watch(p, 'event search on stubs');
    const q = trackInflight(p);
    await p.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
    await ready(p, { start: false });
    const sInput = p.getByRole('combobox', { name: 'Search resorts, clusters, states and events' });
    await sInput.focus();
    await p.keyboard.type('bumpathon');
    await p.locator('#map-search-list').getByRole('option', { name: /Bumpathon 25/ }).waitFor({ timeout: 5000 });
    await p.keyboard.press('Enter');
    await p.waitForURL(/\/map\/events\/\?venue=bravo-bowl&event=bravo-bowl-bumpathon$/);
    await q();
    await p.reload();
    await ready(p, { start: false });
    await p.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('#ev-bravo-bowl-bumpathon.is-selected'), null, { timeout: 15000 }).catch(() => {});
    check(await heading(p) === 'Bravo Bowl' && await p.locator('#ev-bravo-bowl-bumpathon.is-selected').count() === 1, 'on a stub, the URL an event result lands on is a working deep link');
    await q();
    ws.assertClean();
    await c.close();
  }

  // Phone: the results fit above the sheet; a tapped event opens in the bottom sheet.
  const pc = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true });
  await pc.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
  const pp = await pc.newPage();
  const wp = watch(pp, 'event search phone');
  const pq = trackInflight(pp);
  await pp.goto(`${base}/map/${Q}`);
  await ready(pp, { start: false });
  const pInput = pp.getByRole('combobox', { name: 'Search resorts, clusters, states and events' });
  await pInput.tap();
  await pp.keyboard.type('bump');
  await pp.locator('#map-search-list').getByRole('option', { name: /Bumpathon 25/ }).waitFor({ timeout: 5000 });
  await pp.waitForTimeout(400);
  const fit = await pp.evaluate(() => ({ list: document.getElementById('map-search-list').getBoundingClientRect(),
    sheet: document.getElementById('panel').getBoundingClientRect().top, sw: document.documentElement.scrollWidth, vw: innerWidth,
    meta: document.querySelector('#map-search-list .map-search-meta').getBoundingClientRect(), text: document.querySelector('#map-search-list [role="option"]').innerText.replace(/\s+/g, ' ') }));
  check(fit.list.bottom <= fit.sheet && fit.list.left >= 0 && fit.list.right <= fit.vw && fit.meta.right <= fit.list.right && fit.sw <= fit.vw,
    `phone: event results fit the screen above the sheet, no sideways scroll ("${fit.text}")`);
  await shot(pp, 'evsearch-04-phone-results.png');
  await axeCheck(pp, 'event search results open, phone');
  await pp.locator('#map-search-list [role="option"]', { hasText: 'Bumpathon 25' }).tap();
  await pp.waitForURL(/\/map\/events\/\?data=.*venue=bravo-bowl&event=bravo-bowl-bumpathon$/);
  await pp.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('#ev-bravo-bowl-bumpathon.is-selected'), null, { timeout: 15000 }).catch(() => {});
  await pp.waitForTimeout(500);
  const ph = await pp.evaluate(() => {
    const card = document.getElementById('ev-bravo-bowl-bumpathon');
    const sheet = document.getElementById('panel');
    const r = card && card.getBoundingClientRect();
    return { heading: document.getElementById('panel-heading').textContent, state: sheet.dataset.sheet, sw: document.documentElement.scrollWidth, vw: innerWidth,
      selected: Boolean(card && card.classList.contains('is-selected')), visible: Boolean(r && r.top < innerHeight && r.bottom > sheet.getBoundingClientRect().top) };
  });
  check(ph.heading === 'Bravo Bowl' && ph.selected && ph.visible && ph.state && ph.state !== 'peek' && ph.sw <= ph.vw,
    `phone: a tapped event result opens its card in the bottom sheet (${ph.state})`);
  await shot(pp, 'evsearch-05-phone-event.png');
  await pq();
  wp.assertClean();
  await pc.close();
}

// EVENTS mode (ROADMAP item 22): the RESORTS / EVENTS switch, the EVENTS pill, the event filters (group, month,
// level, sign up open), venue clicks and the event panel with its SIGN UP block, the calendar list and calendars, deep
// links, "Events here" on resort panels, the phone sheet, and lazy loading (no events.json before the mode). Fixtures:
// tests/map/events_fixture.yaml compiled by pipeline/events.py (synthetic), at a fixed clock of 2026-10-13.
async function eventsChecks(browser, base, stubBase) {
  log('\nEvents mode');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await ctx.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
  const page = await ctx.newPage();
  const w = watch(page, 'events mode');
  const quiet = trackInflight(page);
  const go = async (url) => { await quiet(); await page.goto(url); };
  const eventsReq = () => w.requests.filter((u) => /\/events\.json(\?|$)/.test(u)).length;
  const moduleReq = () => w.requests.filter((u) => /\/map\/js\/events(map)?\.js/.test(u)).length;
  const summary = page.waitForResponse((r) => r.url().includes('/events-summary.json'), { timeout: 20000 });
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await summary;
  await page.waitForTimeout(400);
  check(eventsReq() === 0 && moduleReq() === 0, `lazy: no events.json and no events module before EVENTS mode (${eventsReq()}, ${moduleReq()})`);
  const pill = page.locator('#events-pill');
  check(await pill.isVisible() && (await pill.textContent()).replace(/\s+/g, ' ').trim() === 'Events 10' && await pill.getAttribute('aria-pressed') === 'false',
    `the header EVENTS pill counts the events still ahead (${(await pill.textContent()).replace(/\s+/g, ' ').trim()})`);
  const resortsRadio = page.getByRole('radio', { name: 'Resorts', exact: true });
  const eventsRadio = page.getByRole('radio', { name: 'Events', exact: true });
  check(await resortsRadio.isChecked() && !(await eventsRadio.isChecked()), 'the Layers panel opens on RESORTS, a radio pair');
  await eventsRadio.check();
  await page.waitForURL(/\/map\/events\/\?data=/);
  await page.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded, null, { timeout: 15000 });
  await page.waitForFunction(() => document.querySelector('#panel-heading').textContent === 'Events and competitions'
    && document.querySelectorAll('.ev-next-list li').length > 0, null, { timeout: 10000 });
  check(eventsReq() === 1 && await page.evaluate(() => document.body.classList.contains('events-mode')) && await pill.getAttribute('aria-pressed') === 'true',
    'EVENTS mode: events.json loads once, the body and the pill say so');
  const nat = await page.evaluate(() => ({
    stats: [...document.querySelectorAll('.panel .stat')].map((s) => `${s.querySelector('dt').textContent}=${s.querySelector('dd').textContent}`),
    next: [...document.querySelectorAll('.ev-next-list .nav-name')].map((e) => e.textContent),
    facility: Boolean(document.getElementById('facility-filter').offsetParent), recolor: Boolean(document.getElementById('recolor').offsetParent),
    filter: Boolean(document.getElementById('events-filter') && document.getElementById('events-filter').offsetParent),
    groups: [...document.querySelectorAll('#events-filter input[data-dim="groups"]')].map((i) => `${i.dataset.key}:${i.checked}`),
    legend: [...document.querySelectorAll('.ml-events li')].filter((li) => li.offsetParent).map((li) => li.textContent),
    resortLegend: [...document.querySelectorAll('.map-legend .ml-items:not(.ml-events) li')].some((li) => li.offsetParent),
    sub: document.getElementById('view-title').textContent,
  }));
  check(JSON.stringify(nat.stats) === JSON.stringify(['Events=14', 'Venues=9', '2026/27 dates=10', 'Sign up open=2']), `events panel stats (${nat.stats})`);
  check(nat.next[0] === 'Alpha Peak Speed Cup' && nat.next[1] === 'Kilo Notch Level 2 Exam' && nat.next.length === 8, `Coming up lists the next dated events in date order (${nat.next.slice(0, 3)})`);
  check(!nat.facility && nat.filter && nat.groups.length === 8 && nat.groups.every((g) => g.endsWith(':true')),
    `the Layers panel swaps the resort filters for the event filters, every group on (${nat.groups.length} groups)`);
  check(nat.legend[0] === 'Alpine' && nat.legend.includes('Community') && nat.legend.at(-1) === 'Size: number of events' && !nat.resortLegend,
    `the legend strip shows the event groups (${nat.legend.join(', ')})`);
  check(nat.sub === 'EventsUnited States', `sub bar: Events · United States (${nat.sub})`);
  await shot(page, 'events-00-picture.png');
  await axeCheck(page, 'events mode, before the map starts');

  await ready(page);
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getLayer('event-venues'), null, { timeout: 15000 });
  await mapIdle(page);
  const venueIds = () => page.evaluate(() => [...new Set(window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['event-venues'] }).map((f) => f.properties.id))].sort());
  const all = await venueIds();
  const hidden = await page.evaluate(() => ['resorts', 'resorts-glow', 'resorts-facility', 'clusters-fill', 'clusters-line'].map((l) => window.__careerMap.mapCtl.map.getLayoutProperty(l, 'visibility')));
  check(all.length === 9 && !all.includes('fixture-abroad-hall') && hidden.every((v) => v === 'none'),
    `map: 9 venue dots replace the resorts and clusters; the venue abroad is list only (${all.join(', ')}; ${hidden})`);
  const dot = await page.evaluate(() => {
    const f = window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['event-venues'] }).find((x) => x.properties.id === 'alpha-peak');
    return f && { count: f.properties.count, color: f.properties.color, tip: f.properties.tip };
  });
  check(dot && dot.count === 3 && dot.color === '#5aa9ff' && dot.tip === 'Alpha Peak: 3 events, mostly Alpine', `a dot is sized and colored by its events (${JSON.stringify(dot)})`);
  await shot(page, 'events-01-national.png');
  await axeCheck(page, 'events mode, national');

  // Filters: discipline group, month, level, sign up open; reset.
  const flt = (dim, key) => page.locator(`#events-filter input[data-dim="${dim}"][data-key="${key}"]`);
  await flt('groups', 'instructor').uncheck();
  await page.waitForTimeout(300);
  let ids = await venueIds();
  check(!ids.includes('kilo-notch') && !ids.includes('hotel-lake') && ids.length === 7, `group filter: Instructor off drops its venues (${ids.join(', ')})`);
  await flt('groups', 'instructor').check();
  await flt('months', '2').check();
  await page.waitForTimeout(300);
  ids = await venueIds();
  check(JSON.stringify(ids) === JSON.stringify(['alpha-peak', 'fixture-lake-trail']), `month chip FEB keeps the loppet and the January to March league (${ids.join(', ')})`);
  await flt('months', '2').uncheck();
  await flt('months', 'season').check();
  await page.waitForTimeout(300);
  check(JSON.stringify(await venueIds()) === JSON.stringify(['alpha-peak']), 'the Season long chip keeps the season long program');
  await flt('months', 'season').uncheck();
  await flt('months', 'other').check();
  await page.waitForTimeout(300);
  check(JSON.stringify(await venueIds()) === JSON.stringify(['bravo-bowl', 'hotel-lake']), 'Other months keeps the May clinic and the spring bump marathon (May)');
  await flt('months', 'other').uncheck();
  // A timing given only as a season word ("Spring") counts in March, April and May (config events.season_words).
  await flt('months', '4').check();
  await page.waitForTimeout(300);
  ids = await venueIds();
  check(JSON.stringify(ids) === JSON.stringify(['bravo-bowl', 'foxtrot-basin', 'golf-canyon']), `month chip APR keeps the spring bump marathon with the April races (${ids.join(', ')})`);
  await flt('months', '4').uncheck();
  await flt('quick', 'anyone').check();
  await page.waitForTimeout(300);
  const lv = await page.evaluate(() => [...document.querySelectorAll('#events-filter input[data-dim="levels"]')].filter((i) => i.checked).map((i) => i.dataset.key));
  ids = await venueIds();
  check(JSON.stringify(lv) === JSON.stringify(['open_amateur']) && !ids.includes('golf-canyon') && !ids.includes('kilo-notch') && ids.includes('fixture-pass-town'),
    `Open to anyone sets the level filter to open_amateur; an event with no published levels drops out (${ids.join(', ')})`);
  await flt('quick', 'anyone').uncheck();
  await flt('quick', 'signup').check();
  await page.waitForTimeout(300);
  ids = await venueIds();
  const label = (await page.locator('label[for="evf-quick-signup"]').textContent()).replace(/\s+/g, ' ').trim();
  check(JSON.stringify(ids) === JSON.stringify(['alpha-peak', 'fixture-lake-trail']) && /Sign up open\s*2/i.test(label),
    `Sign up open keeps the rail jam and the loppet at 2026-10-13 (${ids.join(', ')}; ${label})`);
  check(await page.waitForFunction(() => document.getElementById('panel-status').textContent.startsWith('Showing 2 events of 14'), null, { timeout: 3000 }).then(() => true, () => false),
    'a filter change is announced');
  check(await page.locator('.ev-next-list li').count() === 2, 'Coming up follows the filters');
  await page.locator('#events-filter .lp-reset').click();
  await page.waitForTimeout(300);
  check((await venueIds()).length === 9 && !(await flt('quick', 'signup').isChecked()), 'Show every event clears the event filters');
  const rule = await page.evaluate(async () => {
    const m = await import('/map/js/events.js');
    const e = (o) => ({ months: [], levels: ['open_amateur'], group: 'alpine', ...o });
    const open = e({ edition_2026_27: { start: '2026-12-01' }, signup: { opens: { value: '2026-10-01' } } });
    const deadline = e({ edition_2026_27: { start: '2026-12-01' }, signup: { opens: { value: '2026-10-01' }, deadline: { value: '2026-10-12' } } });
    const later = e({ edition_2026_27: { start: '2026-12-01' }, signup: { opens: { value: '2026-10-14' } } });
    const past = e({ last_edition: { start: '2026-03-01' }, signup: { opens: { value: '2026-01-01' } } });
    return { open: m.signupOpen(open, '2026-10-13'), deadline: m.signupOpen(deadline, '2026-10-13'), later: m.signupOpen(later, '2026-10-13'),
      past: m.signupOpen(past, '2026-10-13'), today: m.signupOpen(later, '2026-10-14'),
      keys: [...m.monthKeys(e({ months: [11, 5], program: true }), [11, 12, 1, 2, 3, 4])],
      none: m.matchesEvent(e({ levels: [] }), { groups: new Set(['alpine']), levels: new Set(['open_amateur', 'elite']), months: new Set() }, '2026-10-13', [1], 2),
      noneFiltered: m.matchesEvent(e({ levels: [] }), { groups: new Set(['alpine']), levels: new Set(['elite']), months: new Set() }, '2026-10-13', [1], 2),
      when: [m.whenText({ program: true }, '2026/27'), m.whenText({ last_edition: { season: '2025/26' } }, '2026/27'), m.whenText({ edition_2026_27: { start: '2027-04-03' } }, '2026/27')] };
  });
  check(rule.open && !rule.deadline && !rule.later && !rule.past && rule.today && JSON.stringify(rule.keys) === JSON.stringify(['11', 'other', 'season'])
    && rule.none && !rule.noneFiltered && JSON.stringify(rule.when) === JSON.stringify(['Runs all season', 'Last held in the 2025/26 season. 2026/27 date not yet published.', 'Starts Apr 3, 2027']),
  `rules: sign up open by opens, deadline or start; month chip keys; no levels match only an unfiltered level; date lines (${JSON.stringify(rule)})`);

  // A venue click opens the panel with its events and the SIGN UP block.
  await clickMapAt(page, [-91.40, 47.25]);
  await page.waitForURL(/\/map\/events\/\?data=.*venue=fixture-lake-trail/);
  await page.waitForFunction(() => document.querySelector('.ev-card .src-link'), null, { timeout: 10000 });
  await page.waitForFunction(() => !document.querySelector('.ev-card .src-pending'), null, { timeout: 10000 }).catch(() => {});
  const card = await page.evaluate(() => {
    const c = document.querySelector('#ev-fixture-lake-loppet');
    const facts = Object.fromEntries([...c.querySelectorAll('.fact')].map((f) => [f.querySelector('dt').textContent, f.querySelector('dd').innerText.replace(/\s+/g, ' ').trim().toLowerCase()]));
    const btn = c.querySelector('.ev-signup-btn');
    return { heading: document.getElementById('panel-heading').textContent, eyebrow: document.querySelector('.panel .eyebrow').textContent,
      title: c.querySelector('.ev-title').textContent, tags: [...c.querySelectorAll('.ev-tags .tier')].map((x) => x.textContent), facts,
      method: c.querySelector('.ev-method') && c.querySelector('.ev-method').textContent,
      btn: btn && { href: btn.getAttribute('href'), target: btn.target, rel: btn.rel, text: btn.textContent },
      badges: c.querySelectorAll('.badge').length, factCount: c.querySelectorAll('.fact').length,
      focus: document.activeElement && document.activeElement.id, sub: document.getElementById('view-title').textContent };
  });
  check(card.heading === 'Fixture Lake Trail' && card.eyebrow === 'Trail in Fixture Lake Town, MN' && card.title === 'Fixture Lake Loppet' && card.focus === 'panel-heading',
    `a venue click opens its panel (${card.heading}, ${card.eyebrow})`);
  check(JSON.stringify(card.tags) === JSON.stringify(['Ski marathon', 'Cross country', 'Open to anyone', 'Elite', 'Sign up open']), `discipline and level badges (${card.tags})`);
  check(card.facts.Dates.startsWith('feb 20 to 21, 2027 published last verified oct 1, 2026 · synthetic fixture: loppet page')
    && card.facts.Venue.includes('mapped at the town center of fixture lake town. town center from the synthetic town page') && card.facts.Organizer.startsWith('fixture lake ski foundation published'),
  `dates, venue with its precision and organizer, each with badge and source (${card.facts.Dates})`);
  check(card.method === 'Register online' && card.btn && card.btn.href === 'https://example.com/fixture/events/loppet/register' && card.btn.target === '_blank'
    && /noopener/.test(card.btn.rel) && card.btn.text === 'Sign up for Fixture Lake Loppet, opens in a new tab',
  `SIGN UP: the method in words and a sign up button in a new tab (${JSON.stringify(card.btn)})`);
  check(card.facts.Platform.startsWith('fixture reg') && card.facts.Opens.startsWith('sep 1, 2026') && card.facts.Deadline.startsWith('feb 10, 2027')
    && card.facts['Entry fee'].startsWith('$95 published 42 km skate, early rate') && card.facts.Requirements.startsWith('racers 18 or older'),
  `SIGN UP: platform, opens, deadline, fee with its note, requirements (${card.facts['Entry fee']})`);
  check(card.facts.Website.startsWith('example.com') && card.facts.Results && card.facts.Calendar && card.badges === card.factCount + 1,
    `website, results and calendar links; every value carries its badge (${card.badges} badges, ${card.factCount} facts)`);
  check(card.sub === 'EventsFixture Lake Trail', 'sub bar names the venue');
  const halo = await page.evaluate(() => JSON.stringify(window.__careerMap.mapCtl.map.getFilter('event-venues-halo')));
  check(halo.includes('fixture-lake-trail'), 'the selected venue gets a ring on the map');
  await shot(page, 'events-02-venue.png');
  await axeCheck(page, 'events mode, open event panel');

  // Other venues: a resort with three events, a last edition, a program, no website, no levels.
  await go(`${base}/map/events/${Q}&venue=alpha-peak`);
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('.ev-card'), null, { timeout: 20000 });
  const ap = await page.evaluate(() => ({
    eyebrow: document.querySelector('.panel .eyebrow').textContent, cards: [...document.querySelectorAll('.ev-card .ev-title')].map((x) => x.textContent),
    league: document.querySelector('#ev-alpha-peak-league .fact dd').textContent, series: document.querySelector('#ev-alpha-peak-cup .ev-series').textContent,
    profile: document.querySelector('.ev-resort-link a').getAttribute('href') }));
  check(ap.eyebrow === 'Ski area in Colorado' && JSON.stringify(ap.cards) === JSON.stringify(['Alpha Peak Speed Cup', 'Alpha Peak Night Rail Jam', 'Alpha Peak Thursday Race League'])
    && ap.league.startsWith('Runs Thursday nights, January to March') && ap.series === 'Part of Fixture Speed Cup',
  `a resort venue lists its events in date order, the program last (${ap.cards})`);
  await page.locator('.ev-resort-link a').click();
  await page.waitForURL(/\/map\/co\/fixture-front-range\/alpha-peak\//);
  check(!(await page.evaluate(() => document.body.classList.contains('events-mode'))) && await resortsRadio.isChecked(), 'the resort profile link goes back to RESORTS mode');
  await page.goBack();
  await page.waitForURL(/venue=alpha-peak/);
  check(await page.evaluate(() => document.body.classList.contains('events-mode')) && await heading(page) === 'Alpha Peak', 'Back returns to the venue in EVENTS mode');
  await go(`${base}/map/events/${Q}&venue=bravo-bowl`);
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('.ev-card'), null, { timeout: 20000 });
  const bb = await page.locator('#ev-bravo-bowl-skimo .fact dd').first().textContent();
  check(/^Last held Mar 7, 2026\. 2026\/27 date not yet published\.\s*Estimated/.test(bb.replace(/\s+/g, ' ').trim()), `last edition fallback, labelled (${bb.replace(/\s+/g, ' ').trim().slice(0, 70)})`);
  await go(`${base}/map/events/${Q}&venue=fixture-pass-town`);
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('.ev-card'), null, { timeout: 20000 });
  const fp = await page.evaluate(() => ({ none: document.querySelector('.ev-signup-none').textContent, origin: document.querySelector('.ev-origin') && document.querySelector('.ev-origin').textContent,
    when: document.querySelector('.ev-card .fact dd').textContent, venue: [...document.querySelectorAll('.ev-card .fact')].find((f) => f.querySelector('dt').textContent === 'Venue').textContent }));
  check(fp.none === 'Sign up details not published yet.' && /^Where this comes from: (Loading source|Synthetic fixture: sled dog race listing)/.test(fp.origin)
    && fp.when.startsWith('Starts Mar 6, 2027') && fp.venue.includes('Mapped to the region') && fp.venue.includes('Fixture Pass, MT'),
  `no sign up details or website: the note and Where this comes from (${fp.origin})`);
  await go(`${base}/map/events/${Q}&venue=golf-canyon`);
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('.ev-card'), null, { timeout: 20000 });
  check(await page.locator('.ev-level-none').textContent() === 'Who can enter: not published', 'an event with no published levels says so');

  // Deep links: the event, a missing venue, and the URL kept.
  await go(`${base}/map/events/${Q}&venue=fixture-jump-hill&event=fixture-hill-jump`);
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('.ev-card.is-selected'), null, { timeout: 20000 });
  check(/venue=fixture-jump-hill&event=fixture-hill-jump/.test(page.url()) && await page.locator('#ev-fixture-hill-jump').getAttribute('class') === 'ev-card is-selected',
    'a shared event link opens the venue with that event selected');
  await go(`${base}/map/events/${Q}&event=fixture-interski`);
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('.ev-card.is-selected'), null, { timeout: 20000 });
  const ab = await page.evaluate(() => ({ h: document.getElementById('panel-heading').textContent, tag: document.querySelector('.ev-abroad').textContent,
    note: document.querySelector('.ev-abroad-note').textContent, eyebrow: document.querySelector('.panel .eyebrow').textContent }));
  check(ab.h === 'Fixture Congress Hall' && ab.tag === 'Listed only' && ab.note.startsWith('In Norway, outside the United States') && ab.eyebrow === 'Venue in Fixture Fjord, Norway',
    `an event link alone finds its venue; a venue abroad is listed only, its country named (${ab.eyebrow})`);
  await go(`${base}/map/events/${Q}&venue=no-such-venue`);
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('.notice'), null, { timeout: 20000 });
  check((await page.locator('.notice').textContent()).startsWith('That link points to a venue we could not find'), 'a link to a missing venue falls back to every event, with a note');

  // List view: the calendar by month, Season long, the undated, then the calendars.
  await go(`${base}/map/events/${Q}`);
  await page.waitForFunction(() => window.__careerMap && window.__careerMap.events && window.__careerMap.events.loaded, null, { timeout: 20000 });
  await page.getByRole('button', { name: 'List view' }).click();
  await page.waitForSelector('#events-list:not([hidden]) .ev-row');
  const lst = await page.evaluate(() => ({
    months: [...document.querySelectorAll('#events-list .ev-list-body .ev-month-title')].map((x) => x.firstChild.textContent),
    rows: document.querySelectorAll('#events-list .ev-row').length, resortList: !document.getElementById('list-view').hidden,
    cals: [...document.querySelectorAll('#events-list .ev-cals .ev-month-title')].map((x) => x.textContent),
    calLink: document.querySelector('.ev-cal-link') && [document.querySelector('.ev-cal-link').target, document.querySelector('.ev-cal-link').textContent],
    controls: document.getElementById('list-toggle').getAttribute('aria-controls'), count: document.querySelector('#events-list > .ev-list-count').textContent }));
  check(JSON.stringify(lst.months) === JSON.stringify(['December 2026', 'January 2027', 'February 2027', 'March 2027', 'April 2027', 'May 2027', 'Season long', '2026/27 date not yet published'])
    && lst.rows === 14 && !lst.resortList && lst.controls === 'events-list', `list view: the calendar grouped by month (${lst.months.join(', ')}; ${lst.rows} rows)`);
  check(JSON.stringify(lst.cals) === JSON.stringify(['Alpine', 'Nordic']) && lst.calLink && lst.calLink[0] === '_blank', `CALENDARS by discipline, opening in a new tab (${lst.cals})`);
  await shot(page, 'events-03-list.png');
  await axeCheck(page, 'events list view');
  await flt('quick', 'signup').check();
  await page.waitForTimeout(200);
  check(await page.locator('#events-list .ev-row').count() === 2 && (await page.locator('#events-list > .ev-list-count').textContent()).startsWith('2 events match the filters'), 'the list follows the event filters');
  await flt('quick', 'signup').uncheck();
  await page.locator('#events-list .ev-row', { hasText: 'Kilo Notch Level 2 Exam' }).focus();
  await page.keyboard.press('Enter');
  await page.waitForURL(/venue=kilo-notch&event=kilo-notch-exam/);
  check(await page.evaluate(() => document.activeElement && document.activeElement.id === 'ev-h-kilo-notch-exam'), 'keyboard: Enter on a list row opens the event and focuses its card');
  await page.getByRole('button', { name: 'Map view' }).click();

  // The pill switches back and forth; the HIRING NOW pill from EVENTS goes to the resorts hiring now.
  await pill.click();
  await page.waitForURL((u) => !u.pathname.includes('/events/'));
  check(!(await page.evaluate(() => document.body.classList.contains('events-mode'))) && await pill.getAttribute('aria-pressed') === 'false', 'the EVENTS pill switches back to RESORTS');
  await pill.click();
  await page.waitForURL(/\/map\/events\//);
  await page.locator('#hiring-pill').click();
  await page.waitForFunction(() => !document.body.classList.contains('events-mode') && document.querySelector('#hiring-pill').getAttribute('aria-pressed') === 'true', null, { timeout: 5000 }).catch(() => {});
  check(await page.locator('#hiring-pill').getAttribute('aria-pressed') === 'true' && !(await page.evaluate(() => document.body.classList.contains('events-mode'))),
    'from EVENTS, HIRING NOW goes to the resorts hiring now');
  w.assertClean();
  await ctx.close();

  // "Events here" on a resort page (the stub embeds the record); events.json waits for the link.
  {
    const c = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    await c.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
    const p = await c.newPage();
    const wp = watch(p, 'events here');
    await p.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/`);
    await ready(p, { start: false });
    await p.waitForSelector('.events-here .ev-here li');
    const eh = await p.evaluate(() => ({ items: [...document.querySelectorAll('.events-here .ev-here li')].map((li) => li.textContent.replace(/\s+/g, ' ').trim()),
      all: document.querySelector('.ev-here-all a').textContent, href: document.querySelector('.ev-here-all a').getAttribute('href') }));
    check(eh.items.length === 3 && eh.items[0].startsWith('Alpha Peak Speed Cup Alpine racing Dec 5 to 6, 2026 Published') && eh.items[2].includes('Runs Thursday nights, January to March')
      && eh.all === 'See all 3 events at Alpha Peak on the events map' && eh.href === '/map/events/?venue=alpha-peak',
    `resort panel: Events here with the next events and a link to the venue (${eh.items[0].slice(0, 60)})`);
    check(!wp.requests.some((u) => /\/events\.json/.test(u)), 'lazy: a resort page with events loads no events.json');
    await shot(p, 'events-06-resort-events-here.png');
    await p.locator('.ev-here-all a').click();
    await p.waitForURL(/\/map\/events\/\?venue=alpha-peak/);
    await p.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded && document.querySelectorAll('.ev-card').length === 3, null, { timeout: 15000 });
    check(await heading(p) === 'Alpha Peak' && wp.requests.some((u) => /\/events\.json/.test(u)), 'the Events here link opens EVENTS mode on the venue');
    // The prerendered /map/events/ stub lists every event without JavaScript.
    const js = await browser.newContext({ viewport: { width: 1280, height: 800 }, javaScriptEnabled: false });
    const q = await js.newPage();
    await q.goto(`${stubBase}/map/events/`);
    const pre = await q.evaluate(() => ({ items: document.querySelectorAll('.ev-list li').length, h: document.getElementById('panel-heading').textContent,
      months: [...document.querySelectorAll('.ev-month')].map((x) => x.textContent), signup: document.querySelectorAll('.ev-signup-link').length,
      ld: [...document.querySelectorAll('script[type="application/ld+json"]')].map((s) => JSON.parse(s.textContent)['@graph'][0]['@type']) }));
    check(pre.h === 'Events and competitions' && pre.items === 16 && pre.months[0] === 'December 2026' && pre.months.includes('Season long') && pre.signup >= 5 && pre.ld[0] === 'CollectionPage',
      `the /map/events/ stub lists the events and calendars for visitors without JavaScript (${pre.items} items, ${pre.months.length} groups)`);
    await js.close();
    wp.assertClean();
    await c.close();
  }

  // Phone: the venue in the bottom sheet, the switch in the layers sheet, nothing wider than the screen.
  {
    const c = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
    await c.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
    const p = await c.newPage();
    const wp = watch(p, 'events phone');
    await p.goto(`${base}/map/events/${Q}&venue=alpha-peak`);
    await ready(p, { start: false });
    await p.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('.ev-card'), null, { timeout: 20000 });
    await p.locator('#map-start').tap();
    await p.waitForFunction(() => window.__careerMap.mapCtl && window.__careerMap.mapCtl.ready, null, { timeout: 20000 });
    await p.waitForTimeout(1200);
    const ph = await p.evaluate(() => ({ sheet: document.getElementById('panel').dataset.sheet, sw: document.documentElement.scrollWidth, vw: innerWidth,
      heading: document.getElementById('panel-heading').textContent }));
    check(ph.heading === 'Alpha Peak' && ph.sheet && ph.sw <= ph.vw, `phone: the venue opens in the bottom sheet (${ph.sheet}), no sideways scroll`);
    await shot(p, 'events-04-phone.png');
    await p.locator('#sheet-handle').tap();
    await p.waitForTimeout(500);
    await shot(p, 'events-04b-phone-sheet-full.png');
    await p.locator('#layers-toggle').tap();
    await p.waitForTimeout(300);
    const lsheet = await p.evaluate(() => ({ mode: [...document.querySelectorAll('#lp-mode input')].map((i) => `${i.value}:${i.checked}`),
      filter: Boolean(document.getElementById('events-filter').offsetParent), sw: document.documentElement.scrollWidth, vw: innerWidth }));
    check(JSON.stringify(lsheet.mode) === JSON.stringify(['resorts:false', 'events:true']) && lsheet.filter && lsheet.sw <= lsheet.vw, 'phone: the layers sheet holds the switch and the event filters');
    await shot(p, 'events-05-phone-layers.png');
    await axeCheck(p, 'events mode, phone layers sheet');
    await p.locator('#layers-close').tap();
    wp.assertClean();
    await c.close();
  }
}

// EVENTS mode on the real data/build output, when it has events: the counts, a dot per mapped venue that fits the
// national view, resort events on the resort's own point, the calendar list and the calendars on a phone.
async function realEventsChecks(browser, base) {
  let file = null;
  try { file = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'events.json'), 'utf8')); } catch { file = null; }
  if (!file || !file.events || !file.events.length) { log('\nReal events: none in data/build yet, skipped'); return; }
  log('\nReal events (data/build)');
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const w = watch(page, 'real events');
  await page.goto(`${base}/map/events/`);
  await ready(page, { start: false });
  await page.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded, null, { timeout: 30000 });
  const real = await page.evaluate(() => {
    const m = window.__careerMap.events.model;
    const idx = window.__careerMap.index;
    const off = [...m.venues.values()].filter((v) => v.resort_id).filter((v) => {
      const r = idx.resorts.get(v.resort_id);
      return !r || Math.abs(r.lat - v.location.lat) > 1e-6 || Math.abs(r.lon - v.location.lon) > 1e-6;
    }).map((v) => v.id);
    return { events: m.events.length, venues: m.venues.size, stat: document.querySelector('.panel .stat dd').textContent, off,
      resortVenues: [...m.venues.values()].filter((v) => v.resort_id).length };
  });
  check(real.events === file.events.length && real.stat === String(file.counts.events.toLocaleString('en-US')),
    `real: every event loads (${real.events} events at ${real.venues} venues, ${real.resortVenues} of them resorts)`);
  check(real.off.length === 0, `real: events at resorts sit on the resort's own point (${real.off.slice(0, 5).join(', ') || 'all'})`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getLayer('event-venues'), null, { timeout: 20000 });
  await mapIdle(page);
  const drawn = await page.evaluate(() => new Set(window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['event-venues'] }).map((f) => f.properties.id)).size);
  const lower48 = file.venues.filter((v) => v.mapped && v.location.lat < 50 && v.location.lon > -125).length;
  check(drawn >= lower48 * 0.9, `real: the national view draws the venue dots (${drawn} drawn, ${lower48} venues in the lower 48)`);
  await page.getByRole('button', { name: 'List view' }).click();
  await page.waitForSelector('#events-list:not([hidden]) .ev-row');
  const rows = await page.locator('#events-list .ev-row').count();
  check(rows === file.events.length && await page.locator('#events-list .ev-cal').count() === file.calendars.length,
    `real: the calendar list holds every event and calendar (${rows} rows)`);
  w.assertClean();
  await page.close();
  const ph = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
  const wp = watch(ph, 'real events phone');
  await ph.goto(`${base}/map/events/`);
  await ready(ph, { start: false });
  await ph.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded, null, { timeout: 30000 });
  await ph.locator('#list-toggle').tap();
  await ph.waitForSelector('#events-list:not([hidden]) .ev-row');
  const fit = await ph.evaluate(() => ({ sw: document.documentElement.scrollWidth, vw: innerWidth, list: document.getElementById('events-list').scrollWidth,
    lw: document.getElementById('events-list').clientWidth }));
  check(fit.sw <= fit.vw && fit.list <= fit.lw, `real: the phone calendar list never scrolls sideways (${JSON.stringify(fit)})`);
  await shot(ph, 'events-real-phone-list.png');
  wp.assertClean();
  await ph.close();
  await realEventSearch(browser, base, file);
}

// The owner's report (2026-10-21): "Gunbarrel 25" at Heavenly was in the data but the search box found only resorts,
// and its timing ("Spring") put it in no month. On the real build: event names and parts of them find events from
// /map/ before EVENTS mode, the choice opens the event, and season words give it months.
async function realEventSearch(browser, base, file) {
  let idx = null;
  try { idx = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'events-search.json'), 'utf8')); } catch { idx = null; }
  check(idx && idx.events.length === file.events.length && idx.events.every((r) => idx.venues[r[2]] && idx.groups[r[3]]),
    `real: events-search.json lists every event with its venue and group (${idx ? idx.events.length : 0} of ${file.events.length})`);
  const gb = file.events.find((e) => e.id === 'gunbarrel-25');
  if (gb) {
    check(JSON.stringify(gb.months) === JSON.stringify([3, 4, 5]) && gb.usual_timing && gb.usual_timing.value === 'Spring' && !gb.edition_2026_27,
      `real: Gunbarrel 25 ("Spring", no date) falls in March, April and May (${JSON.stringify(gb.months)})`);
  }
  for (const vp of [{ width: 1280, height: 800, name: 'desktop' }, { width: 390, height: 844, name: 'phone' }]) {
    const phone = vp.name === 'phone';
    const ctx = await browser.newContext(phone ? { viewport: vp, isMobile: true, hasTouch: true, deviceScaleFactor: 2 } : { viewport: vp });
    const page = await ctx.newPage();
    const w = watch(page, `real event search ${vp.name}`);
    const quiet = trackInflight(page);
    await page.goto(`${base}/map/`);
    await ready(page, { start: false });
    const input = page.getByRole('combobox', { name: 'Search resorts, clusters, states and events' });
    const list = page.locator('#map-search-list');
    if (phone) await input.tap(); else await input.focus();
    const names = async (q) => {
      await input.fill('');
      await page.keyboard.type(q);
      await list.locator('.kind-event').first().waitFor({ timeout: 8000 }).catch(() => {});
      return list.locator('[role="option"]').evaluateAll((els) => els.map((el) => `${el.querySelector('.map-search-name').textContent} | ${el.querySelector('.map-search-meta').textContent}`));
    };
    if (!phone) {
      const birkie = await names('birkie');
      const skijor = await names('skijor');
      check(birkie.length > 0 && birkie.every((x) => /birkie/i.test(x.split(' | ')[0]) && / event at /.test(x)), `real: "birkie" lists Birkie events with venue and group (${birkie.slice(0, 3).join('; ')})`);
      check(skijor.length === 8 && skijor.every((x) => /skijor/i.test(x) && x.includes('Skijoring event at ')), `real: "skijor" lists skijoring events (${skijor.slice(0, 2).join('; ')})`);
    }
    if (gb) {
      const found = await names('gunbarrel');
      check(found[0] === 'Gunbarrel 25 | Community event at Heavenly, California', `real ${vp.name}: "gunbarrel" finds Gunbarrel 25 at Heavenly (${found[0]})`);
      await page.waitForTimeout(300);
      await shot(page, `evsearch-real-${vp.name}-gunbarrel.png`);
      check(!w.requests.some((u) => /\/events\.json(\?|$)/.test(u)), `real ${vp.name}: the search finds events with the small index only, no events.json`);
      const opt = list.locator('[role="option"]').first();
      if (phone) await opt.tap(); else { await page.keyboard.press('ArrowDown'); await page.keyboard.press('Enter'); }
      await page.waitForURL(/\/map\/events\/\?venue=heavenly&event=gunbarrel-25$/);
      await page.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded && document.querySelector('#ev-gunbarrel-25.is-selected'), null, { timeout: 30000 }).catch(() => {});
      await page.waitForTimeout(600);
      const got = await page.evaluate(() => ({ heading: document.getElementById('panel-heading').textContent, selected: Boolean(document.querySelector('#ev-gunbarrel-25.is-selected')),
        timing: [...document.querySelectorAll('#ev-gunbarrel-25 .fact')].filter((f) => f.querySelector('dt').textContent === 'Usual timing').map((f) => f.querySelector('dd').innerText.split('\n')[0])[0] }));
      check(got.heading === 'Heavenly' && got.selected && /^Spring/.test(got.timing || ''), `real ${vp.name}: choosing it opens EVENTS mode on Gunbarrel 25 (${JSON.stringify(got)})`);
      await shot(page, `evsearch-real-${vp.name}-gunbarrel-open.png`);
    }
    await quiet();
    w.assertClean();
    await ctx.close();
  }
}

// Jet stream overlay (docs/map/JETSTREAM.md): nothing loads before the Jet stream box opens; each path draws and goes
// on its own; the active layer's card lists the fixture's states and ski areas west to east and follows the filters;
// the List for choice switches the active layer; turning the active one off falls back; two paths are compared; the
// address bar keeps the paths across views, a link opens with them on (the 2D picture too, the box closed on narrow
// screens), old ids map or are announced; the state, cluster and resort panels get a line; layer ids and branch
// counts come from the file; a missing file and a failed load (with Try again); the phone sheet.
// Fixture: tests/map/fixtures/jetstream.json (make_fixtures.py, straight synthetic paths with tapered ends).
const nbsp = (s) => String(s == null ? '' : s).replace(/ /g, ' ');
async function jetStreamChecks(browser, base, stubBase) {
  log('\nJet stream');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const w = watch(page, 'jet stream');
  const quiet = trackInflight(page);
  const jetReq = () => w.requests.filter((u) => /\/jetstream\.(json|js|css)(\?|$)/.test(u));
  const jetFile = () => w.requests.filter((u) => /\/jetstream\.json(\?|$)/.test(u)).length;
  const status = (prefix, p = page) => p.waitForFunction((x) => document.getElementById('panel-status').textContent.startsWith(x), prefix, { timeout: 5000 }).then(() => true, () => false);
  const search = (p = page) => new URL(p.url()).searchParams.get('jet');
  const mapState = (p = page) => p.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const feats = window.__careerMap.jet.features ? window.__careerMap.jet.features.features : [];
    const rendered = (layer, key = 'layer') => [...new Set(m.queryRenderedFeatures({ layers: [layer] }).map((f) => f.properties[key]))].sort();
    return {
      vis: ['jet-band', 'jet-axis', 'jet-label', 'jet-states'].map((l) => m.getLayoutProperty(l, 'visibility')),
      axis: feats.filter((f) => f.properties.kind === 'axis').map((f) => `${f.properties.layer}:${f.properties.branch}:${f.geometry.coordinates[0][0]}..${f.geometry.coordinates.at(-1)[0]}`),
      bands: feats.filter((f) => f.properties.kind === 'band').length,
      active: [...new Set(feats.filter((f) => f.properties.active).map((f) => f.properties.layer))],
      drawnAxis: rendered('jet-axis'), drawnBand: rendered('jet-band'),
      labels: m.queryRenderedFeatures({ layers: ['jet-label'] }).map((f) => `${f.properties.layer}:${f.properties.branch}:${f.properties.image.endsWith('-s') ? 'short' : 'long'}`).sort(),
      ring: JSON.stringify(m.getFilter('resorts-jet-ring')), gap: JSON.stringify(m.getFilter('resorts-jet-gap')),
      ringColor: m.getPaintProperty('resorts-jet-ring', 'circle-stroke-color'),
      states: JSON.stringify(m.getFilter('jet-states')), outline: m.getPaintProperty('jet-states', 'line-color'), statesType: m.getLayer('jet-states').type,
      bandOpacity: JSON.stringify(m.getPaintProperty('jet-band', 'fill-opacity')), edgeDash: m.getPaintProperty('jet-edge', 'line-dasharray') || null,
      order: m.getStyle().layers.map((l) => l.id),
    };
  });
  const card = (p = page) => p.evaluate(() => {
    const c = document.getElementById('jet-card');
    if (!c || c.hidden) return null;
    const radios = [...c.querySelectorAll('input[name="jet-active"]')];
    return {
      title: c.querySelector('.jet-card-title').textContent,
      radios: radios.length ? { checked: (radios.find((r) => r.checked) || {}).value, options: radios.map((r) => r.labels[0].textContent), legend: c.querySelector('.jet-pick legend').textContent } : null,
      one: c.querySelector('.jet-one') ? c.querySelector('.jet-one').textContent : null,
      diff: [...c.querySelectorAll('.jet-diff')].map((p) => p.textContent),
      sum: c.querySelector('.jet-sum').textContent,
      states: [...c.querySelectorAll('.jet-state')].map((li) => ({
        name: li.querySelector('.jet-state-label').textContent,
        branch: li.closest('.jet-branch-group') ? li.closest('.jet-branch-group').querySelector('.jet-branch-head').textContent : null,
        n: li.querySelector('.jet-n').textContent,
        resorts: [...li.querySelectorAll('.jet-resorts a')].map((a) => a.textContent),
        open: li.querySelector('details') ? li.querySelector('details').open : null,
      })),
      also: c.querySelector('.jet-also') ? c.querySelector('.jet-also').textContent : null,
      meta: [...c.querySelectorAll('.jet-list .jet-meta')].map((p) => p.textContent.replace(/\s+/g, ' ').trim()),
    };
  }).then((x) => (x ? JSON.parse(nbsp(JSON.stringify(x))) : x));
  const legend = (p = page) => p.evaluate(() => {
    const row = document.querySelector('.map-legend .ml-jet-row');
    return row && !row.hidden ? [...row.querySelectorAll('li')].filter((li) => li.offsetParent).map((li) => li.textContent) : [];
  }).then((a) => a.map(nbsp));
  const panelNote = (p = page) => p.evaluate(() => [...document.querySelectorAll('#panel-content .jet-panel-note p')].map((x) => x.textContent)).then((a) => a.map(nbsp));

  // 1. Nothing of the jet stream loads with the page, the map or the other layers.
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await page.waitForTimeout(1200);
  check(jetReq().length === 0, `lazy: nothing of the jet stream loads with the page (${jetReq().length} requests)`);
  const box = page.locator('#jet-box');
  check(await box.isVisible() && (await box.locator('summary').textContent()).trim() === 'Jet stream' && !(await box.evaluate((d) => d.open))
    && await page.locator('#jet-box input').count() === 0,
  'the Layers panel holds a closed Jet stream box, with no checkbox before its data loads');
  await ready(page);
  await mapIdle(page);
  await page.waitForFunction(() => document.querySelectorAll('.recolor-modes .filter-btn').length === 4, null, { timeout: 15000 });
  await quiet();
  check(jetReq().length === 0, `lazy: no jetstream.json, module or stylesheet before the box opens (${jetReq().length} requests)`);
  check(!(await page.evaluate(() => Boolean(window.__careerMap.mapCtl.map.getSource('jet')))), 'no jet stream source on the map before the box opens');

  // 2. Opening the box loads the file once and lists every layer in file order, all off.
  await box.locator('summary').click();
  await page.waitForSelector('#jet-box input[data-jet]', { timeout: 15000 });
  const opts = await page.evaluate(() => [...document.querySelectorAll('#jet-box input[data-jet]')].map((i) => ({
    id: i.dataset.jet, checked: i.checked, name: i.getAttribute('aria-label'),
    text: [...i.labels[0].querySelectorAll('.lp-text, .jet-count')].map((e) => e.textContent).join('|'),
    swatch: getComputedStyle(i.labels[0].querySelector('.jet-swatch')).getPropertyValue('--c').trim(),
  })));
  check(jetFile() === 1, `opening the box loads jetstream.json once (${jetFile()})`);
  check(JSON.stringify(opts.map((o) => o.id)) === JSON.stringify(['last10', 'el_nino', 'la_nina', 'neutral']) && opts.every((o) => !o.checked),
    `one checkbox per layer in file order, all off (${opts.map((o) => o.id)})`);
  check(nbsp(opts[1].text) === 'El Niño|3 winters' && opts[0].text === 'Last 10 winters|2016/17 to 2025/26' && opts[1].swatch === '#ff4d5e'
    && opts[1].text.includes('El Niño'),
  `each checkbox shows its label (El Niño kept on one line) over its winters, the baseline its span, with a swatch in the layer color (${nbsp(opts[1].text)}; ${opts[0].text})`);
  check(await page.getByRole('checkbox', { name: 'La Niña, 4 winters' }).count() === 1 && opts[0].name === 'Last 10 winters, 2016/17 to 2025/26',
    'the checkbox names read as one phrase ("La Niña, 4 winters")');
  const note = await page.evaluate(() => ({
    note: document.querySelector('#jet-box .jet-layers + .jet-note').textContent,
    now: document.querySelector('#jet-box .jet-now .jet-note').textContent,
    nowMeta: document.querySelector('#jet-box .jet-now .jet-meta').textContent.replace(/\s+/g, ' ').trim(),
    nowBtn: document.querySelector('#jet-box .jet-now-btn').textContent,
    src: [...document.querySelectorAll('#jet-box .jet-src a')].map((a) => `${a.textContent}|${a.getAttribute('href')}|${a.target}`),
  }));
  check(note.note === 'Average jet stream about 10 km up (250 hPa), November to April.', `the one line note in plain words (${note.note})`);
  check(nbsp(note.now) === "NOAA's latest reading, July to September 2026: +1.21, moderate El Niño (preliminary)." && note.nowMeta === 'Published Read on Oct 1, 2026 · Source'
    && nbsp(note.nowBtn) === 'Show the El Niño path', `the latest reading with its source and a button to its path (${nbsp(note.now)}; ${nbsp(note.nowBtn)})`);
  check(JSON.stringify(note.src) === JSON.stringify(['Synthetic fixture: 250 hPa winds|https://example.com/fixture/jet-winds|_blank',
    'Synthetic fixture: ENSO index|https://example.com/fixture/jet-enso|_blank']), `links to both sources from sources.json (${note.src})`);
  check(!(await page.evaluate(() => window.__careerMap.mapCtl.map.getSource('jet') && window.__careerMap.mapCtl.map.getLayoutProperty('jet-band', 'visibility') === 'visible')),
    'with every path off, the jet layers stay hidden');

  // 3. One path on (from the latest reading's button): band, solid edges and line under the dots, the states
  // outlined, its ski areas ringed, one label above the dots, the card and the legend.
  await page.locator('#jet-box .jet-now-btn').click();
  check(await status('El Niño path on. Its band covers 4 states and 3 ski areas.'), 'the latest reading turns its path on, announced with what its band covers');
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['jet-axis'] }).length > 0, null, { timeout: 10000 });
  await mapIdle(page);
  let ms = await mapState();
  check(ms.vis.every((v) => v === 'visible') && JSON.stringify(ms.axis) === JSON.stringify(['el_nino:main:-170..-60']) && ms.bands === 1
    && JSON.stringify(ms.drawnAxis) === JSON.stringify(['el_nino']) && JSON.stringify(ms.drawnBand) === JSON.stringify(['el_nino']),
  `El Niño draws its band and axis (${ms.axis}; ${ms.bands} band)`);
  check(await page.locator('#jet-box .jet-now-btn').isHidden() && await page.locator('#jet-layer-el_nino').isChecked(), 'with its path active the reading\'s button goes');
  const idx = (id) => ms.order.indexOf(id);
  check(idx('jet-band') < idx('jet-axis') && idx('jet-axis') < idx('resorts-glow') && idx('jet-axis') < idx('resorts')
    && idx('jet-label') > idx('resorts') && idx('jet-label') > idx('resorts-hiring')
    && ms.statesType === 'line' && idx('jet-states') < idx('states-line-selected') && idx('states-line') < idx('jet-states'),
  'the band and line draw under the resort dots, the labels above them; the states get an outline under the selected state');
  check(ms.states === JSON.stringify(['in', ['get', 'code'], ['literal', ['CA', 'NV', 'UT', 'CO']]]) && ms.outline === '#ff4d5e',
    `the states under the band get a thin outline in the layer color (${ms.states})`);
  check(ms.bandOpacity.startsWith('["interpolate",["linear"],["zoom"],5,') && ms.bandOpacity.endsWith(',7,0]') && ms.edgeDash === null,
    `the band fill fades out by zoom 7; the edges are solid (${ms.bandOpacity})`);
  const ringIds = await page.evaluate(() => ['resorts-jet-ring', 'resorts-jet-gap'].map((l) => [...new Set(window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: [l] }).map((f) => f.properties.id))].sort().join()));
  check(ringIds[0] === 'echo-mesa,hotel-lake,india-crest' && ringIds[1] === ringIds[0] && ms.ringColor === '#ff4d5e',
    `the ski areas under the band get a dark gap and a ring (${ringIds[0]})`);
  check(JSON.stringify(ms.labels) === JSON.stringify(['el_nino:main:short']), `one label per branch, the branch name only with one path on (${ms.labels})`);
  const lab = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const f = m.queryRenderedFeatures({ layers: ['jet-label'] })[0];
    const q = m.project(f.geometry.coordinates);
    const pad = window.__careerMap.mapCtl.openPadding;
    return { x: q.x, y: q.y, x0: pad.left, x1: m.getCanvas().clientWidth - pad.right };
  });
  check(lab.x > lab.x0 + 40 && lab.x < lab.x1 - 40, `the label sits inside the open map area (${Math.round(lab.x)} in ${lab.x0}..${lab.x1})`);
  let c = await card();
  check(c && c.title === 'Under the El Niño band' && c.radios === null && c.one === '3 winters' && c.sum === '4 states and 3 ski areas, west to east.' && !c.diff.length,
    `the card names the band and counts it (${c && c.title}; ${c && c.sum})`);
  check(c && JSON.stringify(c.states.map((x) => `${x.name}:${x.resorts.join('+')}:${x.n}`))
    === JSON.stringify(['California:Hotel Lake+India Crest:2 ski areas', 'Colorado:Echo Mesa:1 ski area']) && c.also === 'Also under the band: Nevada, Utah.',
  `states with ski areas first, west to east; the rest in one line (${c && c.states.map((x) => x.name)}; ${c && c.also})`);
  check(c && c.states.every((x) => x.branch === null && x.open), 'one branch: no branch names; a short list opens every state');
  check(c && c.meta[0] === 'Estimated Computed from data read on Oct 1, 2026 · Synthetic fixture: 250 hPa winds'
    && c.meta[1] === 'Published El Niño and La Niña years read on Oct 1, 2026 · Synthetic fixture: ENSO index', `the card carries the confidence, date and source in plain words (${c && c.meta.join(' / ')})`);
  check(JSON.stringify(await legend()) === JSON.stringify(['Jet stream', 'El Niño', 'Ringed: under the band']), `the legend strip names the line and the ring (${await legend()})`);
  const strip = await page.evaluate(() => {
    const lg = document.getElementById('map-legend').getBoundingClientRect();
    const row = document.querySelector('.ml-jet').getBoundingClientRect();
    const title = document.querySelector('.ml-title').getBoundingClientRect();
    const items = document.querySelector('.map-legend > .ml-items').getBoundingClientRect();
    return { rowAbove: row.bottom <= title.top + 1, together: Math.abs(title.top - items.top) < 2, inside: row.left >= lg.left - 1 && row.right <= lg.right + 1 };
  });
  check(strip.rowAbove && strip.together && strip.inside, `the jet row sits above the legend, inside the strip; LEGEND stays with its items (${JSON.stringify(strip)})`);
  check(search() === 'el_nino' && (await box.locator('.jet-on').textContent()) === '1 on', `the address bar keeps the path (?jet=${search()}); the box title counts it`);
  await shot(page, 'jet-01-el-nino.png');

  // 4. The panels say what the path means for the view: a state crossed, a state passed by, a resort under the band.
  await page.evaluate(() => window.__careerMap.router.go({ level: 'state', stateCode: 'CO' }));
  await page.waitForFunction(() => document.querySelector('#panel-content .jet-panel-note'), null, { timeout: 10000 });
  check(JSON.stringify(await panelNote()) === JSON.stringify(['The El Niño band crosses Colorado: 1 ski area.']), `state panel: a state the band crosses (${await panelNote()})`);
  await page.evaluate(() => window.__careerMap.router.go({ level: 'state', stateCode: 'VT' }));
  await page.waitForFunction(() => document.getElementById('panel-heading').textContent === 'Vermont', null, { timeout: 10000 });
  check(JSON.stringify(await panelNote()) === JSON.stringify(['The El Niño band passes south of Vermont.']), `state panel: a band south of the state (${await panelNote()})`);
  await page.evaluate(() => window.__careerMap.router.go({ level: 'resort', stateCode: 'CA', clusterId: 'fixture-lake-crest', resortId: 'hotel-lake' }));
  await page.waitForFunction(() => document.getElementById('panel-heading').textContent === 'Hotel Lake' && document.querySelector('#panel-content .tier-row'), null, { timeout: 10000 });
  await page.waitForTimeout(300);
  check(JSON.stringify(await panelNote()) === JSON.stringify(['Hotel Lake sits under the El Niño band.']), `resort panel: a resort under the band (${await panelNote()})`);
  await page.evaluate(() => window.__careerMap.router.go({ level: 'cluster', stateCode: 'CO', clusterId: 'fixture-front-range' }));
  await page.waitForFunction(() => document.getElementById('panel-heading').textContent === 'Fixture Front Range', null, { timeout: 10000 });
  check(JSON.stringify(await panelNote()) === JSON.stringify(['The El Niño band passes south of the Fixture Front Range cluster.']), `cluster panel (${await panelNote()})`);
  await page.evaluate(() => window.__careerMap.router.go({ level: 'national' }));
  await page.waitForFunction(() => document.getElementById('panel-heading').textContent === 'United States', null, { timeout: 10000 });
  await mapIdle(page);
  check((await panelNote()).length === 0, 'the national panel keeps its own text');

  // 5. A second path: it becomes active; La Niña has two branches, the southern one over part of the range; the card
  // compares the two.
  await page.getByRole('checkbox', { name: 'La Niña, 4 winters' }).check();
  await page.waitForFunction(() => window.__careerMap.jet.active === 'la_nina', null, { timeout: 5000 });
  await mapIdle(page);
  ms = await mapState();
  check(JSON.stringify(ms.axis) === JSON.stringify(['el_nino:main:-170..-60', 'la_nina:north:-170..-55', 'la_nina:south:-125..-95'])
    && JSON.stringify(ms.active) === JSON.stringify(['la_nina']) && JSON.stringify(ms.drawnAxis) === JSON.stringify(['el_nino', 'la_nina']),
  `both paths draw, La Niña with its two branches, and the last one on is active (${ms.axis})`);
  check(JSON.stringify(ms.labels) === JSON.stringify(['el_nino:main:long', 'la_nina:north:long', 'la_nina:south:long']), `with two paths on each label names its layer (${ms.labels})`);
  c = await card();
  check(c && c.title === 'Under the La Niña band' && c.radios && c.radios.checked === 'la_nina' && c.radios.legend === 'List for'
    && JSON.stringify(c.radios.options) === JSON.stringify(['El Niño', 'La Niña']),
  `with two paths on, List for offers both in file order, without a winter count (${c && c.radios && c.radios.options})`);
  check(c && JSON.stringify(c.states.map((x) => `${x.name}/${x.branch}`)) === JSON.stringify(['Colorado/Southern branch', 'Vermont/Northern branch'])
    && c.also === 'Also under the band: California, Nevada, Idaho, Utah, Wyoming, New Hampshire.',
  `the list mixes branches, so its states group under a heading per branch (${c && c.states.map((x) => `${x.name}/${x.branch}`)})`);
  check(c && JSON.stringify(c.diff) === JSON.stringify(['Under La Niña only: Idaho, Wyoming, Vermont, New Hampshire (2 ski areas).', 'Every state under the El Niño band also sits under the La Niña band.']),
    `the card compares the two paths (${c && c.diff.join(' / ')})`);
  check(ms.states.includes('"VT"') && ms.ringColor === '#6f7bff', 'the outline and rings follow the active layer');
  check(search() === 'el_nino,la_nina', `?jet= lists the paths in the order they came on (${search()})`);
  check(JSON.stringify(await legend()) === JSON.stringify(['Jet stream', 'El Niño', 'La Niña', 'Ringed: under the band'])
    && await page.evaluate(() => document.querySelector('.ml-jet li.is-active').textContent.includes('La')), `the legend strip names both lines and marks the active one (${await legend()})`);
  await page.evaluate(() => window.__careerMap.router.go({ level: 'resort', stateCode: 'VT', clusterId: 'fixture-green-ridge', resortId: 'kilo-notch' }));
  await page.waitForFunction(() => document.getElementById('panel-heading').textContent === 'Kilo Notch' && document.querySelector('#panel-content .tier-row'), null, { timeout: 10000 });
  await page.waitForTimeout(300);
  check(JSON.stringify(await panelNote()) === JSON.stringify(['Kilo Notch sits under the La Niña band, northern branch.', 'The El Niño band passes south of Kilo Notch.']),
    `resort panel: one line per path, the active one first, the branch named (${await panelNote()})`);
  await page.evaluate(() => window.__careerMap.router.go({ level: 'national' }));
  await page.waitForFunction(() => document.getElementById('panel-heading').textContent === 'United States', null, { timeout: 10000 });
  await mapIdle(page);
  await shot(page, 'jet-02-two-paths.png');
  await axeCheck(page, 'jet stream card open, desktop');

  // 6. List for switches the active layer, and the keyboard reaches it.
  await page.locator('#jet-active-el_nino').check();
  await page.waitForFunction(() => window.__careerMap.jet.active === 'el_nino', null, { timeout: 5000 });
  check(await status('The list shows El Niño: 4 states and 3 ski areas.'), 'switching the list is announced');
  c = await card();
  ms = await mapState();
  check(c && c.radios.checked === 'el_nino' && c.states.length === 2 && ms.ringColor === '#ff4d5e' && JSON.stringify(ms.active) === JSON.stringify(['el_nino'])
    && search() === 'la_nina,el_nino' && await page.evaluate(() => document.activeElement.id) === 'jet-active-el_nino',
  `List for makes El Niño active: list, rings, outline and address bar follow; focus stays on it (${search()})`);
  const tabOrder = await page.evaluate(() => {
    const all = [...document.querySelectorAll('a[href], button, input, select, summary, [tabindex]:not([tabindex="-1"])')].filter((e) => e.offsetParent && !e.disabled);
    return { box: all.indexOf(document.querySelector('#jet-layer-neutral')), pick: all.indexOf(document.querySelector('#jet-active-el_nino')),
      link: all.indexOf(document.querySelector('#jet-card .jet-resorts a')) };
  });
  check(tabOrder.box >= 0 && tabOrder.pick > tabOrder.box && tabOrder.link > tabOrder.pick, `the card follows the checkboxes in keyboard order (${JSON.stringify(tabOrder)})`);

  // 7. The card follows the Type and Show only filters, as the rings do.
  await page.locator('#filter-facility').check();
  await page.waitForTimeout(300);
  c = await card();
  check(c && c.sum === '4 states and 3 ski areas, west to east. 0 of 3 shown by your filters.' && c.states.length === 0 && c.also === 'Under the band: California, Nevada, Utah, Colorado.',
    `the Indoor and training filter hides the ski areas from the card and says so (${c && c.sum})`);
  await page.locator('#facility-filter .lp-reset').click();
  await page.waitForTimeout(300);
  check((await card()).sum === '4 states and 3 ski areas, west to east.', 'Show every resort brings them back');

  // 8. Turning the active one off falls back to the other; the last one off hides the card.
  await page.getByRole('checkbox', { name: 'El Niño, 3 winters' }).uncheck();
  check(await status('El Niño path off. The list shows La Niña.'), 'turning the active path off says which list shows');
  await mapIdle(page);
  c = await card();
  ms = await mapState();
  check(c && c.radios === null && c.one === '4 winters' && c.title === 'Under the La Niña band' && JSON.stringify(ms.drawnAxis) === JSON.stringify(['la_nina']) && search() === 'la_nina',
    `the active path off: La Niña takes over and El Niño leaves the map (${ms.drawnAxis})`);
  await page.getByRole('checkbox', { name: 'La Niña, 4 winters' }).uncheck();
  await mapIdle(page);
  ms = await mapState();
  check(await card() === null && (await legend()).length === 0 && ms.vis.every((v) => v === 'none') && ms.ring.includes('[]') && ms.gap.includes('[]') && search() === null
    && await box.locator('.jet-on').isHidden(), 'every path off: no card, no legend items, the layers and rings go, ?jet= leaves the address bar');
  w.assertClean();

  // 9. MAP and SATELLITE: the band and its casing get stronger over the imagery.
  await page.getByRole('checkbox', { name: 'Last 10 winters, 2016/17 to 2025/26' }).check();
  const paint = () => page.evaluate(() => JSON.stringify(window.__careerMap.mapCtl.map.getPaintProperty('jet-band', 'fill-opacity')) + window.__careerMap.mapCtl.map.getPaintProperty('jet-axis-casing', 'line-opacity'));
  const before = await paint();
  await page.locator('#tone-toggle button[data-tone="satellite"]').click();
  await page.waitForTimeout(300);
  const after = await paint();
  check(before !== after && after.endsWith('0.75'), `SATELLITE strengthens the band and the dark casing (${before} to ${after})`);
  await mapIdle(page);
  await shot(page, 'jet-03-satellite.png');
  await page.locator('#tone-toggle button[data-tone="map"]').click();
  c = await card();
  check(c && c.one === '2016/17 to 2025/26' && c.meta.length === 1, `the baseline shows its span once and no ENSO line (${c && c.one})`);

  // 10. Views keep the paths: a resort link in the card, back, and EVENTS mode (the rings and their legend item go
  // with the dots; the jet row stays).
  await page.locator('#jet-card .jet-resorts a', { hasText: 'Alpha Peak' }).click();
  await page.waitForFunction(() => document.getElementById('panel-heading') && document.getElementById('panel-heading').textContent === 'Alpha Peak', null, { timeout: 10000 });
  check(new URL(page.url()).pathname === '/map/co/fixture-front-range/alpha-peak/' && search() === 'last10' && new URL(page.url()).searchParams.get('data') === FIX,
    `a resort in the card opens its page and the path stays on (${page.url().replace(base, '')})`);
  await page.goBack();
  await page.waitForFunction(() => document.getElementById('panel-heading').textContent === 'United States', null, { timeout: 10000 });
  check(search() === 'last10' && await page.evaluate(() => window.__careerMap.jet.visible.join()) === 'last10', `back keeps the paths on (${search()})`);
  await page.getByRole('radio', { name: 'Events', exact: true }).check();
  await page.waitForFunction(() => window.__careerMap.events && window.__careerMap.events.loaded && window.__careerMap.mapCtl.map.getLayer('event-venues'), null, { timeout: 15000 });
  await mapIdle(page);
  const ev = await page.evaluate(() => ({ url: location.search, ring: ['resorts-jet-ring', 'resorts-jet-gap'].map((l) => window.__careerMap.mapCtl.map.getLayoutProperty(l, 'visibility')).join(),
    band: window.__careerMap.mapCtl.map.getLayoutProperty('jet-band', 'visibility'), box: Boolean(document.getElementById('jet-box').offsetParent) }));
  check(ev.url.includes('jet=last10') && ev.ring === 'none,none' && ev.band === 'visible' && ev.box, `EVENTS mode keeps the paths and hides the rings with the dots (${JSON.stringify(ev)})`);
  check(JSON.stringify(await legend()) === JSON.stringify(['Jet stream', 'Last 10 winters']), `EVENTS mode keeps the jet legend row without the ring item (${await legend()})`);
  await page.getByRole('radio', { name: 'Resorts', exact: true }).check();
  await page.locator('#list-toggle').click();
  check(await box.isHidden(), 'the list view hides the Jet stream box');
  await page.locator('#list-toggle').click();
  await quiet();
  w.assertClean();

  // 11. A link opens with the paths on, the 2D picture included; in EVENTS mode the picture draws no rings.
  await page.goto(`${base}/map/${Q}&jet=neutral,last10`);
  await ready(page, { start: false });
  await page.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded && document.querySelector('.map-preview .map-preview-overlay'), null, { timeout: 15000 });
  const pic = await page.evaluate(() => ({
    open: document.getElementById('jet-box').open,
    checked: [...document.querySelectorAll('#jet-box input[data-jet]')].filter((i) => i.checked).map((i) => i.dataset.jet),
    paths: document.querySelectorAll('.map-preview .map-preview-overlay path').length,
    rings: document.querySelectorAll('.map-preview g.map-preview-overlay circle').length,
    active: window.__careerMap.jet.active, sel: (document.querySelector('#jet-card input[name="jet-active"]:checked') || {}).value,
  }));
  check(pic.open && JSON.stringify(pic.checked) === JSON.stringify(['last10', 'neutral']) && pic.active === 'last10' && pic.sel === 'last10',
    `?jet=neutral,last10 opens the box with both on and the last one active (${JSON.stringify(pic)})`);
  check(pic.paths >= 8 && pic.rings === 18, `the 2D picture draws both paths and a gap and ring on each of the active band's 9 ski areas (${pic.paths} paths, ${pic.rings} circles)`);
  await shot(page, 'jet-04-picture.png');
  await axeCheck(page, 'jet stream link, before the map starts');
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getSource('jet') && window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['jet-axis'] }).length > 0, null, { timeout: 15000 });
  ms = await mapState();
  check(JSON.stringify(ms.drawnAxis) === JSON.stringify(['last10', 'neutral']) && JSON.stringify(ms.active) === JSON.stringify(['last10']),
    `the WebGL map starts with the linked paths (${ms.drawnAxis})`);
  await quiet();
  await page.goto(`${base}/map/events/${Q}&jet=el_nino`);
  await ready(page, { start: false });
  await page.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded && window.__careerMap.events && window.__careerMap.events.loaded
    && document.querySelector('.map-preview .map-preview-overlay'), null, { timeout: 15000 });
  await page.waitForTimeout(300);
  const evPic = await page.evaluate(() => ({ paths: document.querySelectorAll('.map-preview .map-preview-overlay path').length, rings: document.querySelectorAll('.map-preview g.map-preview-overlay circle').length }));
  check(evPic.paths > 0 && evPic.rings === 0, `EVENTS mode: the 2D picture draws the path and no rings (${JSON.stringify(evPic)})`);
  await quiet();

  // 12. Old ids: a strength the file groups maps to its group; an id the file lacks drops out, said once.
  await page.goto(`${base}/map/${Q}&jet=bogus,EL_NINO,el-nino`);
  await ready(page, { start: false });
  await page.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded, null, { timeout: 15000 });
  check(await status('A path in this link is no longer available.') && search() === 'el_nino' && await page.evaluate(() => window.__careerMap.jet.visible.join()) === 'el_nino',
    `an unknown id drops out of the address bar and is announced (${search()})`);
  await quiet();
  w.assertClean();

  // 13. A route stub keeps the paths in its address bar and gets the panel line.
  await page.goto(`${stubBase}/map/co/fixture-front-range/alpha-peak/?jet=la_nina`);
  await ready(page, { start: false });
  await page.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded && document.querySelector('#panel-content .tier-row'), null, { timeout: 15000 });
  await page.waitForTimeout(300);
  check(search() === 'la_nina' && (await card()) && (await card()).one === '4 winters' && (await panelNote())[0] === 'Alpha Peak sits between the La Niña bands.',
    `a resort stub opens with the linked path, its card and the panel line (${await panelNote()})`);
  await quiet();
  w.assertClean();
  await ctx.close();

  // 14. Narrow desktops: a link shows the paths with the box closed; opening the box folds LAYERS and moves the map
  // beside the panel.
  const nctx = await browser.newContext({ viewport: { width: 1024, height: 768 } });
  const npage = await nctx.newPage();
  const nw = watch(npage, 'jet stream, narrow desktop');
  await npage.goto(`${base}/map/${Q}&jet=la_nina`);
  await ready(npage);
  await npage.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded && window.__careerMap.jet.features, null, { timeout: 15000 });
  await mapIdle(npage);
  const nb1 = await npage.evaluate(() => ({ open: document.getElementById('jet-box').open, on: document.querySelector('#jet-box .jet-on').textContent,
    drawn: [...new Set(window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['jet-axis'] }).map((f) => f.properties.layer))].join(),
    left: window.__careerMap.mapCtl.openPadding.left }));
  check(!nb1.open && nb1.on === '1 on' && nb1.drawn === 'la_nina' && (await legend(npage)).includes('La Niña'),
    `1024 px: a link draws its path and legend with the box closed (${JSON.stringify(nb1)})`);
  await npage.locator('#layers-box > summary').click();
  await npage.locator('#jet-box > summary').click();
  await npage.waitForTimeout(400);
  await mapIdle(npage);
  const nb2 = await npage.evaluate(() => ({ layers: document.getElementById('layers-box').open, left: window.__careerMap.mapCtl.openPadding.left }));
  check(!nb2.layers && nb2.left > nb1.left + 150, `opening the box folds LAYERS and keeps the map beside the panel (${JSON.stringify(nb2)}, before ${nb1.left})`);
  await shot(npage, 'jet-07-1024.png');
  nw.assertClean();
  await nctx.close();

  // 15. The transforms (map/js/jetstream.js).
  const tctx = await browser.newContext();
  const tpage = await tctx.newPage();
  await tpage.goto(`${base}/map/${Q}`);
  const rules = await tpage.evaluate(async () => {
    const m = await import('/map/js/jetstream.js');
    const band = [[-120, 30, 40], [-119, 31, 41], [-118, null, 42], [-117, 32, 42], [-116, 33, 43], [-112, 34, 44], [-111, 35, 45]];
    const axis = [[-120, 35, 40], [-119, 36, 41], [-115, 37, 42], [-114, null, 30], [-113, 38, 43]];
    const layer = { id: 'x', label: 'X', branches: [{ id: 'north', label: 'Northern branch' }, { id: 'south', label: 'Southern branch' }],
      overflies: { states: [{ code: 'CA', name: 'California', branches: ['south'] }, { code: 'CO', name: 'Colorado', branches: ['north', 'south'] }],
        resorts: [{ id: 'b', state: 'CO', branch: 'north' }, { id: 'gone', state: 'CO', branch: 'north' }, { id: 'a', state: 'CA', branch: 'south' }, { id: 'c', state: 'ME', branch: 'north' }] } };
    const rec = { a: { id: 'a', name: 'A', state: 'CA' }, b: { id: 'b', name: 'B', state: 'CO', hidden: true }, c: { id: 'c', name: 'C', state: 'ME' } };
    const groups = m.stateGroups(layer, (id) => rec[id] || null, (code) => ({ ME: 'Maine' }[code] || code), (r) => !r.hidden);
    const fc = m.jetFeatures([{ ...layer, color: '#ffffff', branches: [{ id: 'main', label: 'Jet stream', axis, band }] }, { ...layer, id: 'y', color: '#000000', branches: [{ id: 'main', label: 'Jet stream', axis, band }] }], ['y', 'x']);
    const strip = (lo, hi) => Array.from({ length: 11 }, (_, i) => [-110 + i, lo, hi]);
    const two = { label: 'La Niña', branches: [{ id: 'n', label: 'Northern branch', band: strip(44, 48) }, { id: 's', label: 'Southern branch', band: strip(30, 34) }] };
    const files = [{ id: 'el_nino_weak', phase: 'el_nino', strength: 'weak', strengths: [] }, { id: 'el_nino_moderate_strong', phase: 'el_nino', strength: 'moderate_strong', strengths: ['moderate', 'strong'] }];
    return {
      runs: m.runs(axis, (p) => p[1] != null).map((r) => r.map((p) => p[0]).join(',')),
      polys: m.bandPolygons(band),
      edges: m.bandEdges(band).length,
      axis: m.axisLines(axis).map((l) => l.length),
      at: [m.bandAt(band, -119.5), m.bandAt(band, -118), m.bandAt(band, -130)],
      rel: [m.bandRelation(two, -105, 38, 41), m.bandRelation(two, -105, 33, 36), m.bandRelation(two, -105, 49, 50), m.bandRelation(two, -105, 45, 46), m.bandRelation(two, -90, 38, 41)].map((r) => `${r.side}/${r.count}`),
      toggled: [m.toggled(['a', 'b'], 'a', true).join(), m.toggled(['a', 'b'], 'b', false).join(), m.toggled([], 'c', true).join()],
      groups: groups.map((g) => `${g.name}:${g.branches.join('+')}:${g.resorts.map((r) => `${r.name}/${r.branch}`).join('+')}:${g.total}`),
      only: m.onlyUnder(layer, [{ overflies: { states: [{ code: 'CA' }] } }], groups),
      label: [m.lineLabel(layer, layer.branches[0], true), m.lineLabel(layer, layer.branches[0], false), m.lineLabel({ label: 'Y', branches: [{}] }, { label: 'Jet stream' }, true)],
      resolve: [m.resolveIds(['el_nino_strong', 'el_nino_moderate', 'el_nino_weak', 'gone', 'el_nino'], files)].map((r) => `${r.ids.join()}|${r.lost}`)[0],
      nb: m.nb('Weak El Niño and La Niña'),
      fc: { n: fc.features.length, active: [...new Set(fc.features.filter((f) => f.properties.active).map((f) => f.properties.layer))], order: fc.features[0].properties.order },
    };
  });
  check(JSON.stringify(rules.runs) === JSON.stringify(['-120,-119', '-115', '-113']), `runs split at a gap over 1.5 degrees and at a null (${rules.runs})`);
  check(JSON.stringify(rules.polys) === JSON.stringify([[[-120, 30], [-119, 31], [-119, 41], [-120, 40], [-120, 30]], [[-117, 32], [-116, 33], [-116, 43], [-117, 42], [-117, 32]], [[-112, 34], [-111, 35], [-111, 45], [-112, 44], [-112, 34]]])
    && rules.edges === 6, 'band polygons run the south edge west to east and the north edge back, closed; edges stay open');
  check(JSON.stringify(rules.axis) === JSON.stringify([2]), `axis lines keep runs of two points or more (${rules.axis})`);
  check(JSON.stringify(rules.at) === JSON.stringify([[30.5, 40.5], null, null]), `bandAt interpolates inside a run and stops at gaps (${JSON.stringify(rules.at)})`);
  check(JSON.stringify(rules.rel) === JSON.stringify(['between/2', 'over/2', 'south/2', 'over/2', 'null/0']), `bandRelation: between, over, south, outside (${rules.rel})`);
  check(JSON.stringify(rules.toggled) === JSON.stringify(['b,a', 'a', 'c']), `turning a layer on makes it the last (active); off removes it (${rules.toggled})`);
  check(JSON.stringify(rules.groups) === JSON.stringify(['California:Southern branch:A/Southern branch:1', 'Colorado:Northern branch+Southern branch::1', 'Maine:Northern branch:C/Northern branch:1']),
    `the card groups ski areas by state in file order, filters them, skips one off the map, keeps one from an unlisted state (${rules.groups})`);
  check(JSON.stringify(rules.only) === JSON.stringify({ names: ['Colorado', 'Maine'], skiAreas: 1 }), `onlyUnder: the states under one band only (${JSON.stringify(rules.only)})`);
  check(JSON.stringify(rules.label) === JSON.stringify(['X, Northern branch', 'Northern branch', 'Y']) && rules.fc.n === 20 && JSON.stringify(rules.fc.active) === JSON.stringify(['x']) && rules.fc.order === 0,
    `map labels: the layer only with several paths on, the branch only with two or more; the last layer on is active (${rules.label})`);
  check(rules.resolve === 'el_nino_moderate_strong,el_nino_weak|2', `old strength ids map to the group that holds them; others drop (${rules.resolve})`);
  check(rules.nb === 'Weak El Niño and La Niña', 'El Niño and La Niña keep a no break space');
  await tctx.close();

  // 16. Layer ids, their number and the branch count come from the file: a strength group with three branches.
  const variant = JSON.parse(fs.readFileSync(path.join(REPO, 'tests', 'map', 'fixtures', 'jetstream.json'), 'utf8'));
  const laNina = variant.layers.find((l) => l.id === 'la_nina');
  const elNino = variant.layers.find((l) => l.id === 'el_nino');
  variant.layers = [
    { ...elNino, id: 'el_nino_weak', label: 'Weak El Niño', color: '#ff9bb3', phase: 'el_nino', strength: 'weak' },
    { ...laNina, id: 'el_nino_moderate_strong', label: 'Moderate and strong El Niño', color: '#ff4d5e', phase: 'el_nino', strength: 'moderate_strong', strengths: ['moderate', 'strong'],
      branches: [...laNina.branches, { ...laNina.branches[1], id: 'north_2', label: 'Far northern branch', fastest: false }],
      overflies: { states: [{ code: 'TX', name: 'Texas', branches: ['south'] }], resorts: [] } },
    { ...elNino, id: 'bad layer id' },
  ];
  variant.current = null;
  const vctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await vctx.route(/\/tests\/map\/fixtures\/jetstream\.json$/, (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(variant) }));
  const vpage = await vctx.newPage();
  const vw = watch(vpage, 'jet stream, other layer ids');
  await vpage.goto(`${base}/map/${Q}&jet=el_nino_strong`);
  await ready(vpage, { start: false });
  await vpage.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded, null, { timeout: 15000 });
  const v = await vpage.evaluate(() => ({
    ids: [...document.querySelectorAll('#jet-box input[data-jet]')].map((i) => `${i.dataset.jet}:${i.checked}`),
    sum: document.querySelector('#jet-card .jet-sum').textContent,
    also: document.querySelector('#jet-card .jet-also').textContent,
    now: document.querySelectorAll('#jet-box .jet-now').length,
    url: new URL(location.href).searchParams.get('jet'),
  }));
  check(JSON.stringify(v.ids) === JSON.stringify(['el_nino_weak:false', 'el_nino_moderate_strong:true']) && v.url === 'el_nino_moderate_strong',
    `strength groups come from the file; an old strength id maps to its group; a bad layer is skipped (${v.ids}; ?jet=${v.url})`);
  check(v.sum === '1 state, west to east. This band crosses no ski areas.' && v.also === 'Under the band: Texas.' && v.now === 0,
    `a band over no ski area says so; a file without a current reading shows none (${v.sum})`);
  await ready(vpage);
  await vpage.waitForFunction(() => window.__careerMap.mapCtl.map.getSource('jet') && window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['jet-axis'] }).length > 0, null, { timeout: 15000 });
  const vb = await vpage.evaluate(() => [...new Set(window.__careerMap.mapCtl.map.querySourceFeatures('jet').filter((f) => f.properties.kind === 'axis').map((f) => f.properties.branch))].sort());
  check(JSON.stringify(vb) === JSON.stringify(['north', 'north_2', 'south']), `three branches draw (${vb})`);
  vw.assertClean();
  await vctx.close();

  // 17. Without the file the box says the paths are on their way; a failed load keeps ?jet= and tries again.
  const mctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await mctx.route(/\/tests\/map\/fixtures\/jetstream\.json$/, (route) => route.fulfill({ status: 404, contentType: 'text/plain', body: 'Not found' }));
  const mpage = await mctx.newPage();
  await mpage.goto(`${base}/map/${Q}&jet=el_nino`);
  await ready(mpage, { start: false });
  await mpage.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded, null, { timeout: 15000 });
  check((await mpage.locator('#jet-box .jet-note').textContent()) === 'The jet stream paths arrive with the next data build.'
    && new URL(mpage.url()).searchParams.get('jet') === null, 'without jetstream.json the box says so and ?jet= leaves the address bar');
  await mctx.close();
  const fctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  let fail = true;
  await fctx.route(/\/tests\/map\/fixtures\/jetstream\.json$/, (route) => (fail ? route.abort('connectionreset') : route.continue()));
  const fpage = await fctx.newPage();
  await fpage.goto(`${base}/map/${Q}&jet=el_nino`);
  await ready(fpage, { start: false });
  await fpage.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.failed, null, { timeout: 15000 });
  check((await fpage.locator('#jet-box .jet-note').textContent()) === 'The jet stream paths could not load. Try again.' && await fpage.locator('#jet-box .jet-retry').isVisible()
    && new URL(fpage.url()).searchParams.get('jet') === 'el_nino', 'a failed load says so with Try again and keeps ?jet=');
  fail = false;
  await fpage.locator('#jet-box .jet-retry').click();
  await fpage.waitForFunction(() => window.__careerMap.jet && !window.__careerMap.jet.failed && window.__careerMap.jet.visible.join() === 'el_nino', null, { timeout: 15000 });
  check(await fpage.locator('#jet-layer-el_nino').isChecked() && new URL(fpage.url()).searchParams.get('jet') === 'el_nino', 'Try again loads the file and turns the linked path on');
  await fctx.close();

  // 18. Phone: a link keeps the box closed in the sheet; opening it scrolls the sheet to it; the card lives there.
  const pctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
  const ppage = await pctx.newPage();
  const pw = watch(ppage, 'jet stream, phone');
  const pquiet = trackInflight(ppage);
  await ppage.goto(`${stubBase}/map/?jet=last10`);
  await ready(ppage);
  await ppage.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded && window.__careerMap.jet.features, null, { timeout: 15000 });
  await mapIdle(ppage);
  const pfirst = await ppage.evaluate(() => {
    const items = [...document.getElementById('map-legend').children].filter((e) => e.offsetParent !== null || getComputedStyle(e).display === 'contents');
    const jet = document.querySelector('.ml-jet').getBoundingClientRect();
    const title = document.querySelector('.ml-title').getBoundingClientRect();
    return { open: document.getElementById('jet-box').open, jetFirst: jet.left < title.left, n: items.length };
  });
  check(!pfirst.open && pfirst.jetFirst, `phone: a link keeps the box closed; the legend strip shows the jet items first (${JSON.stringify(pfirst)})`);
  await ppage.locator('#layers-toggle').click();
  await ppage.locator('#jet-box > summary').click();
  await ppage.waitForTimeout(400);
  const pbox = await ppage.evaluate(() => {
    const sheet = document.getElementById('layers-panel');
    const head = sheet.querySelector('.lp-sheet-head').getBoundingClientRect();
    return { top: Math.round(document.getElementById('jet-box').getBoundingClientRect().top - head.bottom), scrolled: sheet.scrollTop };
  });
  check(Math.abs(pbox.top) <= 4 && pbox.scrolled > 0, `phone: opening the box scrolls the sheet to it (${JSON.stringify(pbox)})`);
  await ppage.locator('label[for="jet-layer-la_nina"]').click();
  await ppage.waitForFunction(() => window.__careerMap.jet.active === 'la_nina', null, { timeout: 5000 });
  await ppage.waitForTimeout(600);
  const pc = await ppage.evaluate(() => {
    const c = document.getElementById('jet-card');
    const r = c.getBoundingClientRect();
    const sheet = document.getElementById('layers-panel').getBoundingClientRect();
    const radio = document.querySelector('label[for="jet-active-la_nina"]').getBoundingClientRect();
    return { inSheet: Boolean(c.closest('#layers-panel')), top: Math.round(r.top), sheetTop: Math.round(sheet.top), sheetBottom: Math.round(sheet.bottom),
      radioH: Math.round(radio.height), overflow: document.documentElement.scrollWidth > window.innerWidth };
  });
  check(pc.inSheet && pc.top >= pc.sheetTop && pc.top < pc.sheetBottom - 60 && pc.radioH >= 36 && !pc.overflow,
    `phone: turning a path on brings its card into the sheet; List for has large targets (${JSON.stringify(pc)})`);
  await shot(ppage, 'jet-05-phone-sheet.png');
  await axeCheck(ppage, 'jet stream card open, phone');
  await ppage.locator('#layers-close').click();
  await mapIdle(ppage);
  const pm = await ppage.evaluate(() => ({
    drawn: [...new Set(window.__careerMap.mapCtl.map.queryRenderedFeatures({ layers: ['jet-axis'] }).map((f) => f.properties.layer))].sort(),
    url: new URL(location.href).searchParams.get('jet'),
  }));
  check(JSON.stringify(pm.drawn) === JSON.stringify(['la_nina', 'last10']) && (await legend(ppage)).includes('La Niña') && pm.url === 'last10,la_nina',
    `phone: the map draws both paths and the legend strip names them (${JSON.stringify(pm)})`);
  await shot(ppage, 'jet-06-phone-map.png');
  await pquiet();
  pw.assertClean();
  await pctx.close();
}

// The real build's jetstream.json, when present: every layer gets a checkbox, each card matches its overflies lists.
async function realJetStreamChecks(browser, base) {
  const file = path.join(REPO, 'data', 'build', 'jetstream.json');
  if (!fs.existsSync(file)) { log('\nReal jet stream: skipped (no data/build/jetstream.json)'); return; }
  log('\nReal jet stream');
  const data = JSON.parse(fs.readFileSync(file, 'utf8'));
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const w = watch(page, 'real jet stream');
  const quiet = trackInflight(page);
  await page.goto(`${base}/map/?jet=${data.layers[0].id}`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.jet && window.__careerMap.jet.loaded, null, { timeout: 20000 });
  const ids = await page.evaluate(() => [...document.querySelectorAll('#jet-box input[data-jet]')].map((i) => i.dataset.jet));
  check(JSON.stringify(ids) === JSON.stringify(data.layers.map((l) => l.id)), `a checkbox per layer of the real file, in its order (${ids})`);
  const index = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'map-index.json'), 'utf8'));
  const known = new Set((index.resorts || []).map((r) => r[index.fields.indexOf('id')]));
  const names = new Map(JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'states.json'), 'utf8')).states.map((s) => [s.code, s.name]));
  for (const l of data.layers) {
    await page.evaluate((id) => { const j = window.__careerMap.jet; for (const x of j.visible) j.set(x, false); j.set(id, true); }, l.id);
    const got = await page.evaluate(() => ({
      states: [...document.querySelectorAll('#jet-card .jet-state-label')].map((e) => e.textContent),
      also: (document.querySelector('#jet-card .jet-also') || { textContent: '' }).textContent,
      resorts: document.querySelectorAll('#jet-card .jet-resorts a').length,
      sum: document.querySelector('#jet-card .jet-sum').textContent,
      all: document.querySelector('#jet-card .jet-all') ? { text: document.querySelector('#jet-card .jet-all').textContent, pressed: document.querySelector('#jet-card .jet-all').getAttribute('aria-pressed') } : null,
    }));
    const listed = new Set(l.overflies.states.map((s) => s.code));
    const under = l.overflies.resorts.filter((r) => known.has(r.id));
    const extra = [...new Set(under.filter((r) => !listed.has(r.state)).map((r) => r.state))];
    if (extra.length) log(`    note ${l.id}: resorts in ${extra.join(', ')}, a state missing from its states list`);
    const order = [...l.overflies.states.map((s) => s.code), ...extra];
    const nameOf = (code) => (l.overflies.states.find((s) => s.code === code) || {}).name || names.get(code) || code;
    const withSki = order.filter((code) => under.some((r) => r.state === code)).map(nameOf);
    const rest = order.filter((code) => !under.some((r) => r.state === code)).map(nameOf);
    // States with ski areas come west to east, grouped by branch when the list mixes branches: compare as sets.
    check(JSON.stringify([...got.states].sort()) === JSON.stringify([...withSki].sort()) && got.resorts === under.length
      && (rest.length ? nbsp(got.also).endsWith(`${rest.join(', ')}.`) : !got.also) && (!got.all || (got.all.text === 'Open every state' && got.all.pressed === null)),
    `${l.label}: the card lists ${got.states.length} states with ${got.resorts} ski areas, then ${rest.length} more in one line (${got.sum})`);
  }
  await page.evaluate(() => { const j = window.__careerMap.jet; for (const x of j.visible) j.set(x, false); j.set('la_nina', true); });
  await mapIdle(page);
  await shot(page, 'jet-real-01-la-nina.png');
  await axeCheck(page, 'real jet stream card');
  if (data.current && data.current.layer) {
    await page.evaluate(() => { const j = window.__careerMap.jet; for (const x of j.visible) j.set(x, false); });
    await page.locator('#jet-box .jet-now-btn').click();
    check(await page.evaluate(() => window.__careerMap.jet.active) === data.current.layer, `the latest reading's button shows ${data.current.layer}`);
  }
  await quiet();
  w.assertClean();
  await ctx.close();
}


// Snowkite layer (ROADMAP item 24; docs/map/SNOWKITE.md): lazy loading, the box, marks on the map, filters, the zone
// report and event card, deep links, the draft rule, EVENTS mode, phones and axe. Fixtures: tests/map/snowkite_fixture.yaml.
async function kiteChecks(browser, base, stubBase) {
  log('\nSnowkite layer');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const w = watch(page, 'snowkite');
  const quiet = trackInflight(page);
  const kiteReq = (re = /\/(kite\.(js|css)|snowkite\.json)(\?|$)/) => w.requests.filter((u) => re.test(u));
  const status = (text, p = page) => p.waitForFunction((x) => document.getElementById('panel-status').textContent.startsWith(x), text, { timeout: 5000 }).then(() => true, () => false);
  const FLAT = [-93.6, 46.2]; const PLATEAU = [-106.2, 39.9]; const GLACIER = [-149.0, 61.2]; const FIELD = [-99.2, 47.9];
  const list = (p = page) => p.evaluate(() => [...document.querySelectorAll('#kite-body .kite-state')].map((li) => ({
    state: li.querySelector('.kite-state-name span').textContent, zones: [...li.querySelectorAll('.kite-zone-link')].map((a) => a.textContent) })));
  const mapZones = (p = page) => p.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const d = window.__careerMap.kite.drawn;
    return { zones: d.zones, events: d.events,
      vis: ['kite-zones', 'kite-events'].map((l) => m.getLayoutProperty(l, 'visibility')),
      order: m.getStyle().layers.map((l) => l.id) };
  });

  // 1. Nothing loads with the page, the map or the other layers; a closed box with an unchecked box inside.
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await page.waitForTimeout(1200);
  check(kiteReq().length === 0, `lazy: nothing of the snowkite layer loads with the page (${kiteReq().length} requests)`);
  const box = page.locator('#kite-box');
  check(await box.isVisible() && (await box.locator('summary').textContent()).trim() === 'Snowkite' && !(await box.evaluate((d) => d.open))
    && !(await page.locator('#kite-toggle').isChecked()), 'the Layers panel holds a closed Snowkite box with the layer off');
  await ready(page);
  await mapIdle(page);
  await quiet();
  check(kiteReq().length === 0, `lazy: no snowkite.json, module or stylesheet before the layer is turned on (${kiteReq().length})`);
  check(!(await page.evaluate(() => Boolean(window.__careerMap.mapCtl.map.getSource('kite-zones')))), 'no snowkite source on the map while the layer is off');
  check(!new URL(page.url()).searchParams.has('kite'), 'the address bar has no kite parameter while off');

  // 2. Turning it on loads the file once and draws zones and events.
  await box.locator('summary').click();
  await page.locator('label[for="kite-toggle"]').click();
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.on, null, { timeout: 15000 });
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getLayer('kite-events'), null, { timeout: 15000 });
  await mapIdle(page);
  check(kiteReq(/snowkite\.json(\?|$)/).length === 1 && kiteReq(/kite\.js(\?|$)/).length === 1 && kiteReq(/kite\.css(\?|$)/).length === 1,
    `turning it on loads the file, module and stylesheet once (${kiteReq().length} requests)`);
  check(new URL(page.url()).searchParams.get('kite') === '1', 'the address bar carries ?kite=1');
  const ms = await mapZones();
  check(ms.zones.length === 7 && ms.events.length === 3 && ms.vis.join() === 'visible,visible', `7 zones and 3 events on the map (${ms.zones.length}, ${ms.events.length})`);
  check(ms.order.indexOf('kite-zones') > ms.order.indexOf('states-fill') && ms.order.indexOf('kite-events') < ms.order.indexOf('resorts-glow')
    && ms.order.indexOf('kite-zones') < ms.order.indexOf('resorts'), 'marks sit above the basemap and below the resort dots');
  const st = await page.evaluate(() => ({ status: document.querySelector('#kite-body .kite-status').textContent, badge: document.querySelector('#kite-box .kite-on').hidden,
    legend: [...document.querySelectorAll('.map-legend .ml-kite li')].map((li) => li.textContent) }));
  check(st.status === '7 zones in 7 states, 3 events.' && !st.badge, `the box counts what it holds (${st.status})`);
  check(st.legend[0] === 'Snowkite' && st.legend.includes('Frozen lake') && st.legend.includes('Event'), `the legend strip names the surfaces and the event mark (${st.legend.join(', ')})`);
  const lst = await list();
  check(lst.map((x) => x.state).join() === 'Alaska,Colorado,Minnesota,Montana,South Dakota,Utah,Wyoming', `the list groups zones by state (${lst.map((x) => x.state)})`);
  await shot(page, 'kite-desktop-on.png');
  await w.assertClean();

  // 3. Filters and search narrow the map, the list and the count, and are announced.
  await page.locator('#kite-search').fill('lake');
  check(await status('Showing 1 of 7 zones.'), 'search announces the count');
  check(JSON.stringify((await list()).flatMap((x) => x.zones)) === JSON.stringify(['Fixture Flat Lake']), 'search finds a zone by name');
  check(JSON.stringify((await mapZones()).zones) === JSON.stringify(['fixture-flat-lake-mn']), 'the map follows the search');
  await page.locator('#kite-search').fill('utah');
  check(JSON.stringify((await list()).flatMap((x) => x.zones)) === JSON.stringify(['Fixture Alpine Bowl']), 'search finds a zone by its state name');
  await page.locator('#kite-search').fill('');
  await page.locator('label[for="kite-surface-glacier"]').click();
  check(await status('Showing 6 of 7 zones.') && (await mapZones()).zones.length === 6, 'a surface filter drops the zones of that surface');
  await page.locator('.kite-reset').click();
  check((await mapZones()).zones.length === 7 && await page.locator('.kite-reset').isHidden(), 'Show every zone clears the filters');
  await page.locator('.kite-chip[data-month="5"]').click();
  check(JSON.stringify((await list()).flatMap((x) => x.zones)) === JSON.stringify(['Fixture Alpine Bowl'])
    && await page.locator('.kite-chip[data-month="5"]').getAttribute('aria-pressed') === 'true', 'a month chip keeps the zones usable that month (May: one zone)');
  await page.locator('.kite-chip[data-month="5"]').click();
  await page.locator('.kite-chip[data-month="1"]').click();
  check((await mapZones()).zones.length === 6, `January keeps 6 zones with months listed (${(await mapZones()).zones.length})`);
  await page.locator('.kite-reset').click();

  // 4. A click on a zone mark opens its report in the side panel (a video pin stands at the same point, above it, so the
  // click lands on the mark's lower half).
  const clickBelow = async (ll, dy = 12) => {
    const pt = await page.evaluate((x) => { const m = window.__careerMap.mapCtl.map; const p = m.project(x); const r = m.getContainer().getBoundingClientRect(); return { x: r.left + p.x, y: r.top + p.y }; }, ll);
    await page.mouse.click(pt.x, pt.y + dy);
  };
  await clickBelow(FLAT);
  await page.waitForFunction(() => new URL(location.href).searchParams.get('zone') === 'fixture-flat-lake-mn', null, { timeout: 8000 }).catch(() => {});
  check(new URL(page.url()).searchParams.get('zone') === 'fixture-flat-lake-mn' && new URL(page.url()).searchParams.get('kite') === '1', 'clicking a mark opens the zone (?zone=)');
  check(await heading(page) === 'Fixture Flat Lake', 'the panel heading is the zone name');
  const rep = await page.evaluate(() => {
    const root = document.getElementById('panel-content');
    const facts = {};
    for (const f of root.querySelectorAll('.kite-facts .fact')) {
      facts[f.querySelector('dt').textContent] = { v: f.querySelector('.fact-value').textContent, badge: Boolean(f.querySelector('.badge')),
        meta: (f.querySelector('.fact-meta') || {}).textContent || '', link: f.querySelector('.fact-meta a') ? f.querySelector('.fact-meta a').getAttribute('href') : null };
    }
    return { facts, text: root.textContent, tags: [...root.querySelectorAll('.kite-tags .tier')].map((t) => t.textContent),
      events: [...root.querySelectorAll('.kite-event')].map((e) => ({ title: e.querySelector('h4').textContent, dates: e.querySelector('.fact-value').textContent,
        signup: e.querySelector('.kite-signup a') ? e.querySelector('.kite-signup a').getAttribute('href') : null })),
      report: root.querySelector('.kite-summary') ? root.querySelector('.kite-summary').textContent : null,
      crumbs: [...root.querySelectorAll('.crumbs li')].map((l) => l.textContent) };
  });
  check(rep.tags.join() === 'Lake,Frozen lake,Minnesota', `kind, surface and state tags (${rep.tags})`);
  check(rep.facts.Months.v === 'Dec to Mar' && rep.facts.Months.badge && /Last verified Nov 28, 2026/.test(rep.facts.Months.meta) && rep.facts.Months.link === 'https://example.com/fixture/snowkite/club',
    `a fact shows its value, confidence badge, verified date and source link (${JSON.stringify(rep.facts.Months)})`);
  check(['Wind', 'Snow and ice', 'Terrain', 'Elevation', 'Map point', 'Hazard', 'Access: road', 'Access: parking', 'Access: fees', 'Website'].every((k) => rep.facts[k] && rep.facts[k].badge && rep.facts[k].link),
    `months, wind, snow and ice, terrain, hazards, access fields and website each carry a badge and a source link (${Object.keys(rep.facts)})`);
  check(!rep.facts['Access: permit'] && rep.facts['Access: road'].v === 'Public landing off Fixture Highway', 'access shows only the fields the source gives');
  check(rep.report && rep.report.startsWith('Fixture Flat Lake is a wide frozen lake') && /Written from/.test(rep.text), 'a reviewed summary renders with its sources');
  check(rep.events.length === 1 && rep.events[0].title === 'Fixture Snowkite Festival' && rep.events[0].dates === 'Feb 12 to 14, 2027'
    && rep.events[0].signup === 'https://example.com/fixture/snowkite/fest/register', `the zone's event shows its dates and a sign up link (${JSON.stringify(rep.events)})`);
  check(rep.crumbs.join('|') === 'United States|Snowkite zones|Fixture Flat Lake', 'breadcrumbs lead back to the layer');
  check(await page.evaluate(() => document.querySelector('.kite-zone-link[aria-current="page"]').textContent) === 'Fixture Flat Lake', 'the list marks the open zone');
  check((await page.evaluate(() => document.querySelector('.mh-name').textContent)) === 'Fixture Flat Lake', 'the sub bar names the zone');
  check(await page.evaluate(() => document.activeElement && document.activeElement.id) === 'panel-heading', 'focus moves to the panel heading');
  await shot(page, 'kite-desktop-zone.png');
  check(await page.waitForFunction(() => window.__careerMap.mapCtl.map.getZoom() > 7, null, { timeout: 8000 }).then(() => true, () => false), 'the map zooms to the zone');
  await axeCheck(page, 'snowkite zone report');
  await w.assertClean();

  // 4b. The zone outline: drawn under the marks, stronger when selected, named in the report; the camera fits it.
  const outl = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const k = window.__careerMap.kite;
    const order = m.getStyle().layers.map((l) => l.id);
    const root = document.getElementById('panel-content');
    const row = root.querySelector('.kite-outline-fact');
    return { drawn: k.drawn.outlines, order, sel: JSON.stringify(m.getFilter('kite-outlines-sel-line')), rendered: m.queryRenderedFeatures({ layers: ['kite-outlines-line'] }).length,
      row: row ? row.textContent.replace(/\s+/g, ' ').trim() : null, links: row ? [...row.querySelectorAll('a')].map((a) => a.getAttribute('href')) : [],
      badge: row && row.querySelector('.badge') ? row.querySelector('.badge').textContent : null,
      b: m.getBounds().toArray(), zoom: m.getZoom(), center: m.getCenter().toArray() };
  });
  check(outl.drawn.join() === 'fixture-alpine-bowl-ut,fixture-flat-lake-mn,fixture-glacier-field-ak', `3 outlines on the map: lake, open patch and Alaska (${outl.drawn})`);
  check(outl.order.indexOf('kite-outlines-fill') > outl.order.indexOf('states-fill') && outl.order.indexOf('kite-outlines-line') < outl.order.indexOf('kite-zones-soft')
    && outl.order.indexOf('kite-outlines-sel-line') < outl.order.indexOf('kite-zones') && outl.order.indexOf('kite-outlines-sel-line') < outl.order.indexOf('resorts-glow'), 'outlines sit above the basemap and under the zone marks and the resort dots');
  check(outl.sel === JSON.stringify(['==', ['get', 'id'], 'fixture-flat-lake-mn']) && outl.rendered > 0, 'the selected zone gets the stronger outline layers and the lines render');
  check(/^OutlineAbout 42,500 acres/.test(outl.row || '') && /Outline traced from land cover and elevation data\./.test(outl.row) && /The lake at the zone point, islands dropped\./.test(outl.row)
    && /Last verified Nov 28, 2026/.test(outl.row) && outl.badge === 'Estimated' && outl.links.join() === 'https://example.com/fixture/landcover,https://example.com/fixture/elevation',
  `the report names the acres, how the outline was traced, its confidence, date and both sources (${outl.row})`);
  check(outl.b[0][0] <= -93.8 && outl.b[1][0] >= -93.38 && outl.b[0][1] <= 46.08 && outl.b[1][1] >= 46.34 && outl.zoom >= 7 && outl.zoom <= 12 && Math.abs(outl.center[0] + 93.59) < 0.1,
    `opening a zone fits the camera to its outline (zoom ${outl.zoom.toFixed(1)}, bounds ${JSON.stringify(outl.b)})`);
  await shot(page, 'kite-desktop-outline.png');
  // A click inside the outline, away from every mark, opens the zone; from another view first.
  await page.evaluate(() => window.__careerMap.router.go({ level: 'national' }));
  await page.waitForFunction(() => !new URL(location.href).searchParams.has('zone'), null, { timeout: 5000 });
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-93.6, 46.2], zoom: 8 }));
  await mapIdle(page);
  await clickMapAt(page, [-93.7, 46.17]);
  await page.waitForFunction(() => new URL(location.href).searchParams.get('zone') === 'fixture-flat-lake-mn', null, { timeout: 8000 }).catch(() => {});
  check(new URL(page.url()).searchParams.get('zone') === 'fixture-flat-lake-mn', 'a click inside a zone outline opens the zone');

  // 4c. Video pins: pink, a count at a shared place; a card with links to YouTube and nothing loaded from it.
  const pins = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map;
    const k = window.__careerMap.kite;
    return { drawn: k.drawn.pins, vis: m.getLayoutProperty('kite-videos', 'visibility'), order: m.getStyle().layers.map((l) => l.id),
      legend: [...document.querySelectorAll('.map-legend .ml-kite li')].map((li) => li.textContent),
      color: getComputedStyle(document.querySelector('.ml-kite .kite-pin-swatch')).getPropertyValue('--c').trim() };
  });
  check(pins.drawn.join() === '40.6900_-111.1700,46.2000_-93.6000,47.4500_-121.1000' && pins.vis === 'visible', `3 video pins (the sixth video has no point): ${pins.drawn}`);
  check(pins.order.indexOf('kite-videos') > pins.order.indexOf('kite-zones') && pins.order.indexOf('kite-videos') < pins.order.indexOf('resorts-glow'), 'pins draw above the zone marks and under the resort dots');
  check(pins.legend.includes('Video') && pins.color === '#ff1493', `the legend names the pink pin (${pins.legend.join(', ')} ${pins.color})`);
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-121.1, 47.45], zoom: 6 }));
  await mapIdle(page);
  await clickBelow([-121.1, 47.45], -12);
  await page.waitForFunction(() => new URL(location.href).searchParams.get('kpin') === '47.4500_-121.1000', null, { timeout: 8000 }).catch(() => {});
  check(new URL(page.url()).searchParams.get('kpin') === '47.4500_-121.1000' && new URL(page.url()).searchParams.get('kite') === '1', 'clicking a pin opens its card (?kpin=)');
  check(await heading(page) === 'Videos at Fixture Windy Pass', 'the card is headed by the place');
  const card = await page.evaluate(() => ({
    links: [...document.querySelectorAll('#panel-content .kite-video-link')].map((a) => ({ href: a.href, target: a.target, rel: a.rel, label: a.getAttribute('aria-label') })),
    meta: [...document.querySelectorAll('#panel-content .kite-video .fact-meta')].map((p) => p.textContent.replace(/\s+/g, ' ').trim()),
    frames: document.querySelectorAll('iframe, video, embed, object').length, eyebrow: document.querySelector('#panel-content .eyebrow').textContent,
    origin: document.querySelector('.kite-origin').textContent, count: document.querySelectorAll('.kite-video').length }));
  check(card.count === 2 && card.links.every((l) => /^https:\/\/www\.youtube\.com\/watch\?v=FixtureVid[34]$/.test(l.href) && l.target === '_blank' && /noopener/.test(l.rel) && /opens YouTube in a new tab/.test(l.label)),
    `the card lists both videos with links that open YouTube in a new tab (${JSON.stringify(card.links.map((l) => l.href))})`);
  check(card.meta.some((m) => m === '2019 · Fixture Windy Pass') && card.meta.some((m) => /Estimated Found in a YouTube search on Nov 28, 2026/.test(m)), `each video shows its year, place, badge and date (${card.meta})`);
  check(card.frames === 0 && card.eyebrow === '2 snowkite videos' && /from Synthetic fixture: windy pass reference/.test(card.origin), `no player on the page; the pin's source is named (${card.origin})`);
  check(w.requests.filter((u) => /youtube|ytimg|googlevideo/.test(u)).length === 0, 'the map requests nothing from YouTube');
  await shot(page, 'kite-desktop-pin-card.png');
  await axeCheck(page, 'snowkite video pin card');
  // The shared place shows its count; the zone report lists its videos.
  await page.evaluate(() => window.__careerMap.router.go({ level: 'kite', zoneId: 'fixture-flat-lake-mn' }));
  await page.waitForFunction(() => document.querySelector('#panel-content .kite-video-list'), null, { timeout: 8000 });
  const zv = await page.evaluate(() => ({ n: document.querySelectorAll('#panel-content .kite-video').length, titles: [...document.querySelectorAll('#panel-content .kite-video-link')].map((a) => a.textContent),
    h3: [...document.querySelectorAll('#panel-content h3')].map((x) => x.textContent) }));
  check(zv.n === 2 && zv.h3.includes('Videos here') && zv.titles[0].startsWith('Fixture'), `the zone report lists the zone's videos (${zv.titles.length})`);
  await mapIdle(page);
  const cnt = await page.evaluate(() => { const m = window.__careerMap.mapCtl.map; return { has: m.hasImage('kvc-2'), n: m.queryRenderedFeatures({ layers: ['kite-videos-count'] }).map((f) => f.properties.count) }; });
  check(cnt.has && cnt.n.every((x) => x === 2), 'a place with two videos gets a count tag');
  // The Videos checkbox turns the pins off and on.
  await page.locator('label[for="kite-videos-toggle"]').click();
  check((await mapZones()).vis.join() === 'visible,visible' && await page.evaluate(() => window.__careerMap.kite.drawn.pins.length) === 0
    && !(await page.evaluate(() => [...document.querySelectorAll('.map-legend .ml-kite li')].some((li) => li.textContent === 'Video'))), 'the Videos checkbox turns the pins and their legend item off');
  await page.locator('label[for="kite-videos-toggle"]').click();
  check(await page.evaluate(() => window.__careerMap.kite.drawn.pins.length) === 3, 'and on again');
  // From the keyboard: the Video places list reaches a pin card; videos with no point link straight to YouTube.
  await page.locator('.kite-videos-box summary', { hasText: 'Video places' }).click();
  await page.locator('li[data-kpin="46.2000_-93.6000"] a').focus();
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => new URL(location.href).searchParams.get('kpin') === '46.2000_-93.6000', null, { timeout: 8000 });
  check(await heading(page) === 'Videos at Fixture Flat Lake' && await page.evaluate(() => document.activeElement.id) === 'panel-heading', 'a pin opens from the keyboard');
  const loose = await page.evaluate(() => { const d = [...document.querySelectorAll('.kite-videos-box')].find((x) => /without a map point/.test(x.textContent)); const a = d && d.querySelector('a'); return a ? { href: a.href, target: a.target, n: d.querySelectorAll('li').length } : null; });
  check(loose && loose.n === 1 && loose.target === '_blank' && /FixtureVid6$/.test(loose.href), 'a video with no map point is listed with its YouTube link');
  await w.assertClean();

  // 5. A draft summary never renders; missing facts say so; no map point means no marker.
  await page.goto(`${base}/map/${Q}&zone=fixture-high-plateau-co`);
  await ready(page, { start: false });
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.loaded, null, { timeout: 20000 });
  await page.waitForFunction(() => document.querySelector('#panel-content .kite-facts'), null, { timeout: 10000 });
  const draft = await page.evaluate(() => ({ text: document.getElementById('panel-content').textContent, h: document.getElementById('panel-heading').textContent,
    checked: document.getElementById('kite-toggle').checked, report: Boolean(document.querySelector('.kite-summary')), box: document.getElementById('kite-box').open }));
  check(draft.h === 'Fixture High Plateau' && draft.checked, 'a ?zone= link turns the layer on and opens the zone');
  check(!/MUST NEVER RENDER/.test(draft.text) && !draft.report && !/Zone report/.test(draft.text), 'a draft report summary never renders');
  check(/Wind\s*Not yet verified/.test(draft.text) && /Snow and ice\s*Not yet verified/.test(draft.text), 'a fact with no source reads Not yet verified');
  check(/permit/i.test(draft.text) && /Fixture Plateau Clinic/.test(draft.text), 'the plateau shows its permit and its event');
  check(!(await page.evaluate(() => window.__careerMap.mapCtl)), 'a deep link keeps the map picture until the first click');
  await w.assertClean();
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getLayer('kite-zones'), null, { timeout: 15000 });
  await mapIdle(page);
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getFilter('kite-zones-halo')[2]) === 'fixture-high-plateau-co', 'the selected zone is ringed on the map');

  // 5b. The 2D picture before the map starts draws the outline and the pins.
  await page.goto(`${base}/map/${Q}&zone=fixture-flat-lake-mn`);
  await ready(page, { start: false });
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.loaded && document.querySelector('.map-preview [data-outline]'), null, { timeout: 20000 });
  const pic = await page.evaluate(() => { const o = document.querySelector('.map-preview [data-outline="fixture-flat-lake-mn"]'); return { outline: document.querySelectorAll('.map-preview [data-outline="fixture-flat-lake-mn"]').length, pins: document.querySelectorAll('.map-preview [data-pin]').length,
    stroke: o.getAttribute('stroke'), fill: o.getAttribute('fill'), width: o.getAttribute('stroke-width'), pinFill: document.querySelector('.map-preview [data-pin]').getAttribute('fill') }; });
  check(pic.outline === 1 && pic.pins >= 1 && pic.stroke === '#5ee1ff' && pic.width === '2.6' && pic.pinFill === '#ff1493', `the picture before the click draws the selected outline in its surface color and the pink pin (${JSON.stringify(pic)})`);
  await shot(page, 'kite-desktop-picture.png');
  await w.assertClean();

  // 6. An event with no zone opens its own card; Back returns to the layer.
  await page.goto(`${base}/map/${Q}&kite=1`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getLayer('kite-events'), null, { timeout: 15000 });
  await mapIdle(page);
  await clickMapAt(page, FIELD);
  await page.waitForFunction(() => new URL(location.href).searchParams.get('kevent') === 'fixture-snowkite-field-day', null, { timeout: 8000 }).catch(() => {});
  check(await heading(page) === 'Fixture Field Day', 'clicking an event mark opens the event card');
  const evt = await page.evaluate(() => document.getElementById('panel-content').textContent);
  check(/Last held Feb 21 to 22, 2026\. 2026\/27 date not yet published\./.test(evt) && /Sign up details are not published yet/.test(evt),
    'an event with no 2026/27 date says what is known and that sign up is not published');
  await page.locator('.kite-back a').click();
  await page.waitForFunction(() => !new URL(location.href).searchParams.has('kevent'), null, { timeout: 5000 });
  check(new URL(page.url()).searchParams.get('kite') === '1' && await heading(page) === 'United States', 'Back to the snowkite layer returns to the national view with the layer on');

  // 7. EVENTS mode hides the layer with the resorts.
  await page.goto(`${base}/map/events/${Q}&kite=1`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.loaded && window.__careerMap.mapCtl.map.getLayer('kite-zones'), null, { timeout: 20000 });
  await mapIdle(page);
  check((await mapZones()).vis.join() === 'none,none', 'EVENTS mode hides the snowkite marks');
  await page.evaluate(() => window.__careerMap.router.go({ level: 'national' }));
  await page.waitForTimeout(600);
  check((await mapZones()).vis.join() === 'visible,visible', 'returning to the resorts shows them again');

  // 8. Keyboard: a zone link in the list opens the report; Escape clears the search; off removes the marks.
  const link = page.locator('.kite-zone-link', { hasText: 'Fixture Dune Field' });
  await page.locator('#kite-search').fill('dune');
  await page.locator('.kite-zone-link').first().focus();
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => new URL(location.href).searchParams.get('zone') === 'fixture-dune-field-wy', null, { timeout: 8000 });
  check(await heading(page) === 'Fixture Dune Field', 'a zone link opens from the keyboard');
  const hz = await page.evaluate(() => document.getElementById('panel-content').textContent);
  check(/Hazard\s*Hidden rocks/.test(hz) && /Access\s*Not yet verified/.test(hz), 'hazards list and missing access reads Not yet verified');
  await page.locator('label[for="kite-toggle"]').click();
  await page.waitForFunction(() => !new URL(location.href).searchParams.has('kite') && !new URL(location.href).searchParams.has('zone'), null, { timeout: 5000 });
  check((await mapZones()).vis.join() === 'none,none' && await heading(page) === 'United States', 'turning the layer off hides the marks, clears the address and leaves the zone view');
  await w.assertClean();

  // 9. Transforms.
  const tr = await page.evaluate(async () => {
    const m = await import('/map/js/kite.js');
    const order = [11, 12, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10];
    return [m.formatMonths([12, 1, 2, 3], order), m.formatMonths([11, 12, 1, 2, 3, 4], order), m.formatMonths([1, 3], order), m.formatMonths([2], order),
      m.formatMonths([10, 11], order), m.formatMonths([12, 1], order), m.whenText({ program: true }, '2026/27'),
      m.matchesZone({ name: 'A Lake', state: 'MN', surface: [], months: null }, { surfaces: new Set(['none']), months: new Set(), query: 'minn' }, () => 'Minnesota'),
      m.pointInRings(0.5, 0.5, [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]), m.pointInRings(1.5, 0.5, [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]),
      m.pointInRings(5.5, 5.5, [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]], [[5, 5], [6, 5], [6, 6], [5, 6], [5, 5]]]), JSON.stringify(m.ringsBounds([[[0, 1], [4, 2], [3, 9]]])),
      JSON.stringify(m.outlineFrame([[[0, 0], [10, 0], [10, 10], [0, 0]]]).b), m.pinKey({ lat: 46.2, lon: -93.6 }), m.pinPlace({ videos: [{ place: 'A' }, { place: 'B' }, { place: 'A' }] }),
      m.pinPlace({ videos: [{ place: 'A' }, { place: 'B' }, { place: 'C' }] }), JSON.stringify(m.groupPins([{ id: 'a', point: { lat: 1, lon: 2, precision: 'spot' } }, { id: 'b', point: { lat: 1, lon: 2, precision: 'spot' } }, { id: 'c' }]).map((p) => [p.id, p.videos.length]))];
  });
  check(JSON.stringify(tr) === JSON.stringify(['Dec to Mar', 'Nov to Apr', 'Jan, Mar', 'Feb', 'Nov, Oct', 'Dec and Jan', 'Runs all season', true, true, false, true, '[0,1,4,9]', '[[-1.2,-1.2],[11.2,11.2]]', '46.2000_-93.6000', 'A and 1 more place', 'A and 2 more places', '[["1.0000_2.0000",2]]']), `transforms (${JSON.stringify(tr)})`);
  await ctx.close();

  // 10. Phones: the box is in the layers sheet; a zone opens in the sheet.
  const pctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true });
  const ph = await pctx.newPage();
  const pw = watch(ph, 'snowkite phone');
  await ph.goto(`${base}/map/${Q}`);
  await ready(ph, { start: false });
  await ph.locator('#layers-toggle').click();
  await ph.locator('#kite-box summary').click();
  await ph.locator('label[for="kite-toggle"]').click();
  await ph.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.on, null, { timeout: 15000 });
  await ph.waitForTimeout(600);
  check(await ph.locator('#kite-search').isVisible() && await ph.locator('.kite-chip').first().isVisible(), 'phones: the sheet shows the filters');
  await shot(ph, 'kite-phone-box.png');
  await ph.locator('.kite-zone-link').first().click();
  await ph.waitForFunction(() => new URL(location.href).searchParams.has('zone'), null, { timeout: 8000 });
  await ph.waitForTimeout(800);
  check(await ph.evaluate(() => document.getElementById('panel-heading').textContent.length > 3 && !document.getElementById('layers-panel').classList.contains('is-open')), 'phones: choosing a zone closes the sheet and shows the report');
  await shot(ph, 'kite-phone-zone.png');
  check(await ph.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'phones: no horizontal page scroll');
  await axeCheck(ph, 'snowkite phone');
  await pw.assertClean();
  await pctx.close();
}

// The real build's snowkite.json (zones may be partial while research runs): every zone loads and the layer draws.
async function realKiteChecks(browser, base) {
  let file = null;
  try { file = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'snowkite.json'), 'utf8')); } catch { file = null; }
  if (!file || !file.zones || !file.zones.length) { log('\nReal snowkite: none in data/build yet, skipped'); return; }
  log('\nReal snowkite (data/build)');
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const w = watch(page, 'real snowkite');
  await page.goto(`${base}/map/?kite=1`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.loaded, null, { timeout: 30000 });
  await page.waitForFunction(() => window.__careerMap.mapCtl.map.getLayer('kite-zones'), null, { timeout: 20000 });
  const mapped = file.zones.filter((z) => z.location).length;
  const real = await page.evaluate(() => ({ n: window.__careerMap.kite.model.zones.length,
    drawn: window.__careerMap.kite.drawn.zones.length, events: window.__careerMap.kite.drawn.events.length }));
  check(real.n === file.zones.length && real.drawn === mapped, `real: every zone loads (${real.n}) and every zone with a point is drawn (${real.drawn} of ${mapped})`);
  check(real.events === file.events.length, `real: every snowkite event is drawn (${real.events})`);
  const pinned = new Set((file.videos || []).filter((v) => v.point).map((v) => `${v.point.lat.toFixed(4)}_${v.point.lon.toFixed(4)}`)).size;
  const more = await page.evaluate(() => ({ outlines: window.__careerMap.kite.drawn.outlines.length, pins: window.__careerMap.kite.drawn.pins.length }));
  check(more.outlines === file.zones.filter((z) => z.outline).length && more.pins === pinned, `real: every outline (${more.outlines}) and every video pin (${more.pins}) is drawn`);
  check(!(await page.evaluate(() => /MUST NEVER|DRAFT/.test(document.body.textContent))), 'real: no draft text on the page');
  await page.locator('.kite-state-box summary').first().click();   // states open on their own only for a short list
  await page.locator('.kite-zone-link').first().click();
  await page.waitForFunction(() => new URL(location.href).searchParams.has('zone'), null, { timeout: 8000 });
  check(await page.locator('.kite-facts .fact').count() >= 5, 'real: a zone report lists its facts');
  await axeCheck(page, 'real snowkite zone');
  await w.assertClean();
  await page.close();
}

// Freestyle layer (docs/map/FREESTYLE.md; ROADMAP item 27): lazy loading, park signs sized by the largest feature
// size, off snow venue and club marks, filters, the park report with sourced facts, deep links, search, the resort
// panel link, phones.
async function freestyleChecks(browser, base) {
  log('\nFreestyle layer');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const w = watch(page, 'freestyle');
  const quiet = trackInflight(page);
  const parkReq = (re = /\/(freestyle\.(js|css)|freestyle\.json)(\?|$)/) => w.requests.filter((u) => re.test(u));
  const drawn = (p = page) => p.evaluate(() => window.__careerMap.park.drawn);
  const status = (text) => page.waitForFunction((x) => document.querySelector('#park-body .park-status').textContent.startsWith(x), text, { timeout: 5000 }).then(() => true, () => false);

  // 1. Nothing of the layer loads with the page or the map; a closed box with the layer off.
  await page.goto(`${base}/map/${Q}`);
  await ready(page);
  await mapIdle(page);
  await quiet();
  const box = page.locator('#park-box');
  check(parkReq().length === 0, `lazy: no freestyle module, stylesheet or file before the layer is turned on (${parkReq().length})`);
  check(await box.isVisible() && (await box.locator('summary').textContent()).trim().startsWith('Freestyle') && !(await box.evaluate((d) => d.open))
    && !(await page.locator('#park-toggle').isChecked()), 'the Layers panel holds a closed Freestyle box with the layer off');

  // 2. Turning it on loads the file once and draws park signs, off snow venues and clubs.
  await box.locator('summary').click();
  await page.locator('label[for="park-toggle"]').click();
  await page.waitForFunction(() => window.__careerMap.park && window.__careerMap.park.on && window.__careerMap.mapCtl.map.getLayer('park-resorts'), null, { timeout: 15000 });
  await mapIdle(page);
  check(parkReq(/freestyle\.json(\?|$)/).length === 1 && parkReq(/freestyle\.js(\?|$)/).length === 1, `turning it on loads the file and module once (${parkReq().length})`);
  check(new URL(page.url()).searchParams.get('park') === '1', 'the address bar carries ?park=1');
  const d0 = await drawn();
  check(d0.resorts.join() === 'alpha-peak,bravo-bowl,foxtrot-basin,hotel-lake,kilo-notch' && d0.venues.length === 3 && d0.clubs.length === 3,
    `5 resorts with parks, 3 off snow venues and 3 club marks (${JSON.stringify(d0)})`);
  const signs = await page.evaluate(() => Object.fromEntries(window.__careerMap.mapCtl.map.querySourceFeatures('park-resorts').map((f) => [f.properties.id, f.properties.size])));
  check(signs['alpha-peak'] === 'extra_large' && signs['foxtrot-basin'] === 'pro' && signs['bravo-bowl'] === 'small' && signs['hotel-lake'] === 'none' && signs['kilo-notch'] === 'none',
    `each sign carries the largest feature size its parks list (${JSON.stringify(signs)})`);
  const st = await page.evaluate(() => ({ status: document.querySelector('#park-body .park-status').textContent,
    legend: [...document.querySelectorAll('.map-legend .ml-park li')].map((li) => li.textContent), badge: document.querySelector('#park-box .park-on').hidden }));
  check(st.status === '5 resorts with 7 named terrain parks in 4 states. 3 off snow venues and 3 clubs.' && !st.badge, `the box counts what it holds (${st.status})`);
  check(st.legend[0] === 'Freestyle' && st.legend.some((x) => /Off snow venue/.test(x)) && st.legend.some((x) => /Club or team/.test(x)), `the legend names the three marks (${st.legend.join(', ')})`);
  const hotel = await page.evaluate(() => document.querySelector('#park-body li[data-park="hotel-lake"] .park-meta').textContent);
  check(hotel === 'Park count unknown', `a resort with only a park summary reads Park count unknown (${hotel})`);
  await shot(page, 'freestyle-desktop-on.png');
  await w.assertClean();

  // 3. Filters: feature size, style, uphill, halfpipe and night narrow the map, the list and the count.
  const chip = (group, id) => page.locator(`#park-body .park-chip[data-group="${group}"][data-id="${id}"]`);
  await chip('difficulties', 'pro').click();
  check(await status('Showing 1 of 5 resorts') && (await drawn()).resorts.join() === 'foxtrot-basin', 'the PRO size chip keeps the resort with a pro park');
  await chip('difficulties', 'pro').click();
  await chip('only', 'halfpipe').click();
  check((await drawn()).resorts.join() === 'alpha-peak,foxtrot-basin', 'Halfpipe keeps the resorts with a halfpipe');
  await chip('only', 'night').click();
  check((await drawn()).resorts.join() === 'alpha-peak', 'Night park narrows to the night park');
  await page.locator('#park-body .park-reset').click();
  check((await drawn()).resorts.length === 5 && await page.locator('#park-body .park-reset').isHidden(), 'Show every park clears the filters');
  await page.locator('#park-body .park-uphill .park-chip[data-id="rope_tow"]').click();
  check((await drawn()).resorts.join() === 'alpha-peak,kilo-notch' && await chip('uphill', 'rope_tow').first().getAttribute('aria-pressed') === 'true', 'an uphill chip keeps the rope tow parks');
  await page.locator('#park-body .park-reset').click();
  await chip('styles', 'jib').click();
  check((await drawn()).resorts.join() === 'alpha-peak,bravo-bowl', 'a feature style chip keeps the jib parks');
  await page.locator('#park-body .park-reset').click();
  await page.locator('#park-search').fill('main line');
  check((await drawn()).resorts.join() === 'alpha-peak', 'the box search finds a resort by a park name');
  await page.locator('#park-search').fill('');
  await page.locator('label[for="park-venues-toggle"]').click();
  check((await drawn()).venues.length === 0, 'the Off snow venues checkbox removes the venue marks');
  await page.locator('label[for="park-venues-toggle"]').click();
  check((await drawn()).venues.length === 3, 'and brings them back');

  // 4. A click on a park sign opens the park report; every fact carries its badge, date and source.
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-106.37, 39.64], zoom: 7 }));
  await mapIdle(page);
  const sign = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map; const p = m.project([-106.37, 39.64]); const r = m.getContainer().getBoundingClientRect();
    for (let dy = 8; dy < 50; dy += 2) if (m.queryRenderedFeatures([p.x, p.y - dy], { layers: ['park-resorts'] }).length) return { x: r.left + p.x, y: r.top + p.y - dy - 2 };
    return null;
  });
  check(Boolean(sign), 'the park sign stands above the resort dot');
  if (sign) await page.mouse.click(sign.x, sign.y);
  await page.waitForFunction(() => new URL(location.href).searchParams.get('parkat') === 'alpha-peak', null, { timeout: 8000 }).catch(() => {});
  check(new URL(page.url()).searchParams.get('parkat') === 'alpha-peak', 'clicking the sign opens the park report (?parkat=)');
  check(await heading(page) === 'Terrain parks at Alpha Peak', 'the report is headed by the resort');
  const rep = await page.evaluate(() => {
    const root = document.getElementById('panel-content');
    const facts = [...root.querySelectorAll('.park-section .park-facts > .fact')].filter((f) => !f.classList.contains('park-missing'));
    const sourced = facts.filter((f) => f.querySelector('.badge') && /Last verified \w+ \d+, \d{4}/.test((f.querySelector('.fact-meta') || {}).textContent || '') && f.querySelector('.fact-meta a'));
    return { n: facts.length, sourced: sourced.length, text: root.textContent,
      h3: [...root.querySelectorAll('h3')].map((x) => x.textContent), tags: [...root.querySelectorAll('.park-tags .tier')].map((t) => t.textContent),
      events: [...root.querySelectorAll('.park-event h4')].map((x) => x.textContent), clubs: [...root.querySelectorAll('.park-club h4')].map((x) => x.textContent),
      venues: [...root.querySelectorAll('.park-venue')].map((x) => x.textContent), overview: (root.querySelector('.park-summary') || {}).textContent || null };
  });
  check(rep.n >= 20 && rep.sourced === rep.n, `every park fact shows a confidence badge, its date and a source link (${rep.sourced} of ${rep.n})`);
  check(rep.tags.join() === '3 parks,Up to extra large features,Colorado', `count, largest size and state tags (${rep.tags})`);
  check(rep.h3.join('|') === 'All parks together|Fixture Main Line|Fixture Tow Park|Fixture Start Park|Rail jams and comps|Clubs and teams|Off snow progression nearby', `sections (${rep.h3.join('|')})`);
  check(!/FIXTURE DRAFT|MUST NEVER|FIXTURE HELD/.test(rep.text) && rep.overview === 'Fixture Main Line anchors a fictional park scene. Fixture crews rebuild the jump line every week.',
    'a reviewed overview renders; a draft overview and a held venue never do');
  check(/Insurance\s*The fixture operator says its insurer set the 60 ft jump cap/.test(rep.text) && /Limits\s*Inverted tricks/.test(rep.text), 'a stated limit and a sourced insurance note show as the source words them');
  check(rep.events.join() === 'Alpha Peak Night Rail Jam' && rep.clubs.join() === 'Fixture Freeski Club', `the resort's rail jam and club (${rep.events}; ${rep.clubs})`);
  check(rep.venues.length === 1 && /Fixture Bounce Barn/.test(rep.venues[0]) && /About 6 miles from the base area/.test(rep.venues[0]), 'the off snow venue within reach, with its distance');
  check(/Not yet verifiedSize and jump shape/.test(rep.text) && !/Not yet verified[^.]*insurance/i.test(rep.text), 'missing core facts are named; limits and insurance are never asked for');
  check((await page.evaluate(() => document.querySelector('.mh-name').textContent)) === 'Terrain parks at Alpha Peak', 'the sub bar names the report');
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getFilter('park-halo')[2]) === 'alpha-peak', 'the open resort is ringed on the map');
  await shot(page, 'freestyle-desktop-report.png');
  await axeCheck(page, 'freestyle park report');
  await w.assertClean();

  // 5. Deep links: a resort with only a summary, a venue, a club, an unknown id.
  const open = async (q) => {
    await page.goto(`${base}/map/${Q}&${q}`);
    await ready(page, { start: false });
    await page.waitForFunction(() => window.__careerMap.park && window.__careerMap.park.loaded && document.querySelector('#panel-content .crumbs') && !document.querySelector('#panel-content .loading'), null, { timeout: 20000 });
    return page.evaluate(() => ({ h: document.getElementById('panel-heading').textContent, text: document.getElementById('panel-content').textContent,
      checked: document.getElementById('park-toggle').checked, url: location.search }));
  };
  let v = await open('parkat=hotel-lake');
  check(v.h === 'Terrain parks at Hotel Lake' && v.checked && /park=1/.test(v.url), 'a ?parkat= link turns the layer on and opens the report');
  check(/Park count unknown/.test(v.text) && /The parks here are unnamed in the sources/.test(v.text) && /The parks together/.test(v.text) && !/Not yet verified/.test(v.text),
    'a resort with only a summary says its parks are unnamed and its count unknown');
  v = await open('offsnow=fixture-water-ramp-ut');
  check(v.h === 'Fixture Water Ramp' && /Foxtrot Basin\s*About 3 miles from the base area in a straight line\. A source ties it to this resort\./.test(v.text), 'a ?offsnow= link opens the venue with the resorts it serves');
  v = await open('club=fixture-ridge-academy');
  check(v.h === 'Fixture Ridge Academy' && /Map point\s*44\.480, -72\.700/.test(v.text) && /The center of the town/.test(v.text), 'a ?club= link opens the club with its sourced point');
  v = await open('offsnow=fixture-bounce-barn-co');
  check(/A fixture story counts three trampolines/.test(v.text) && /Last verified Feb 5, 2020/.test(v.text), 'an old fact shows its own date');
  v = await open('parkat=no-such-resort');
  check(/missing from this build/.test(v.text) && v.checked, 'an unknown id keeps the layer on with a note');
  await w.assertClean();

  // 6. The resort panel links to the park report before the layer loads; the header search finds a park by name.
  w.requests.length = 0;
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  await page.evaluate(() => window.__careerMap.router.go({ level: 'resort', stateCode: 'CO', clusterId: 'fixture-front-range', resortId: 'alpha-peak' }));
  const plink = page.locator('#panel-content .parks-here a');
  await plink.waitFor({ timeout: 10000 });
  check((await plink.textContent()) === 'Park report: 3 terrain parks' && parkReq().length === 0, 'the resort panel links to its park report and loads nothing of the layer');
  await plink.click();
  await page.waitForFunction(() => document.getElementById('panel-heading') && document.getElementById('panel-heading').textContent === 'Terrain parks at Alpha Peak', null, { timeout: 15000 });
  check(new URL(page.url()).searchParams.get('parkat') === 'alpha-peak', 'the link opens the park report');
  await page.goto(`${base}/map/${Q}`);
  await ready(page, { start: false });
  const input = page.getByRole('combobox', { name: 'Search resorts, clusters, states and events' });
  await input.focus();
  await page.keyboard.type('pro park');
  const opt = page.locator('#map-search-list').getByRole('option', { name: /Fixture Pro Park/ });
  await opt.waitFor({ timeout: 5000 });
  check(/Terrain park at Foxtrot Basin, Utah/.test(await opt.innerText()), 'search lists a park by its name with its resort');
  await opt.click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get('parkat') === 'foxtrot-basin' && document.getElementById('panel-heading').textContent === 'Terrain parks at Foxtrot Basin', null, { timeout: 15000 }).catch(() => {});
  check(new URL(page.url()).searchParams.get('parkat') === 'foxtrot-basin', 'choosing it opens the park report');
  await page.waitForTimeout(1500);
  await w.assertClean();

  // 7. EVENTS mode hides the layer; turning it off clears the address and leaves the park view.
  await page.goto(`${base}/map/events/${Q}&park=1`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.park && window.__careerMap.park.loaded && window.__careerMap.mapCtl.map.getLayer('park-resorts'), null, { timeout: 20000 });
  await mapIdle(page);
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getLayoutProperty('park-resorts', 'visibility')) === 'none', 'EVENTS mode hides the park marks');
  await page.evaluate(() => window.__careerMap.router.go({ level: 'park', parkResortId: 'kilo-notch' }));
  await page.waitForFunction(() => document.getElementById('panel-heading').textContent === 'Terrain parks at Kilo Notch', null, { timeout: 8000 });
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getLayoutProperty('park-resorts', 'visibility')) === 'visible', 'a park report shows them again');
  await page.locator('#park-box summary').click().catch(() => {});
  if (!(await page.locator('label[for="park-toggle"]').isVisible())) await page.locator('#park-box summary').click();
  await page.locator('label[for="park-toggle"]').click();
  await page.waitForFunction(() => !new URL(location.href).searchParams.has('park') && !new URL(location.href).searchParams.has('parkat'), null, { timeout: 5000 });
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getLayoutProperty('park-resorts', 'visibility')) === 'none' && await heading(page) === 'United States',
    'turning the layer off hides the marks, clears the address and leaves the report');

  // 8. Transforms.
  const tr = await page.evaluate(async () => {
    const m = await import('/map/js/freestyle.js');
    const rank = new Map([['small', 0], ['medium', 1], ['large', 2]]);
    const t = m.resortTraits({ parks: [{ difficulty: { value: ['small', 'large'] }, feature_style: { value: ['halfpipe'] }, uphill: { method: 'j_bar' } }], summary: [{ night: { value: true } }] }, rank);
    const r = { name: 'A', state: 'CO', parks: [{ name: 'Rail Yard' }], events: [], traits: t };
    const f = (o) => ({ difficulties: new Set(), styles: new Set(), uphill: new Set(), halfpipe: false, night: false, events: false, query: '', ...o });
    return [t.top, t.halfpipe, t.night, [...t.uphill].join(), m.matchesResort(r, f({ uphill: new Set(['j_bar']) })), m.matchesResort(r, f({ events: true })),
      m.matchesResort(r, f({ query: 'rail colo' }), () => 'Colorado'), m.sizeText({ features: 40, jumps: 6, rails: null, acres: 12.5, length_ft: 2600 }),
      m.sizeText({ features: null, jumps: null, rails: null, acres: null, length_ft: null }), m.miles(9), m.miles(0.4), m.listWords(['Small', 'Medium', 'Large'])];
  });
  check(JSON.stringify(tr) === JSON.stringify(['large', true, true, 'j_bar', true, false, true, '40 features, 6 jumps, 12.5 acres, 2,600 ft long', null, 6, 1, 'Small, medium and large']),
    `transforms (${JSON.stringify(tr)})`);
  await w.assertClean();
  await ctx.close();

  // 9. Phones: the box sits in the layers sheet; a park report opens from the list.
  const pctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true });
  const ph = await pctx.newPage();
  const pw = watch(ph, 'freestyle phone');
  await ph.goto(`${base}/map/${Q}`);
  await ready(ph, { start: false });
  await ph.locator('#layers-toggle').click();
  await ph.locator('#park-box summary').click();
  await ph.locator('label[for="park-toggle"]').click();
  await ph.waitForFunction(() => window.__careerMap.park && window.__careerMap.park.on, null, { timeout: 15000 });
  await ph.waitForTimeout(600);
  check(await ph.locator('#park-search').isVisible() && await ph.locator('.park-chip').first().isVisible(), 'phones: the sheet shows the filters');
  await shot(ph, 'freestyle-phone-box.png');
  await ph.locator('#park-body li[data-park="alpha-peak"] a').click();
  await ph.waitForFunction(() => new URL(location.href).searchParams.get('parkat') === 'alpha-peak', null, { timeout: 8000 });
  await ph.waitForTimeout(800);
  check(await ph.evaluate(() => document.getElementById('panel-heading').textContent === 'Terrain parks at Alpha Peak' && !document.getElementById('layers-panel').classList.contains('is-open')),
    'phones: choosing a park closes the sheet and shows the report');
  await shot(ph, 'freestyle-phone-report.png');
  check(await ph.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'phones: no horizontal page scroll');
  await axeCheck(ph, 'freestyle phone');
  await pw.assertClean();
  await pctx.close();
}

// The real build's freestyle.json: every resort with parks, every venue and every club with a point is drawn; a park
// report opens with sourced facts and no draft text.
async function realFreestyleChecks(browser, base) {
  let file = null;
  try { file = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'freestyle.json'), 'utf8')); } catch { file = null; }
  if (!file || !file.resorts || !file.resorts.length) { log('\nReal freestyle: none in data/build yet, skipped'); return; }
  log('\nReal freestyle (data/build)');
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const w = watch(page, 'real freestyle');
  await page.goto(`${base}/map/?park=1`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.park && window.__careerMap.park.loaded && window.__careerMap.mapCtl.map.getLayer('park-resorts'), null, { timeout: 30000 });
  await mapIdle(page);
  const real = await page.evaluate(() => ({ n: window.__careerMap.park.model.resorts.length, ...window.__careerMap.park.drawn }));
  const groups = new Set(file.clubs.filter((k) => k.point).map((k) => `${k.point.lat.toFixed(4)}_${k.point.lon.toFixed(4)}`)).size;
  check(real.n === file.resorts.length && real.resorts.length === file.resorts.length, `real: every resort with parks loads and is drawn (${real.resorts.length} of ${file.resorts.length})`);
  check(real.venues.length === file.venues.length && real.clubs.length === groups, `real: every off snow venue (${real.venues.length}) and club place (${real.clubs.length}) is drawn`);
  const busiest = [...file.resorts].sort((a, b) => (b.park_count || 0) - (a.park_count || 0))[0];
  await page.evaluate((id) => window.__careerMap.router.go({ level: 'park', parkResortId: id }), busiest.id);
  await page.waitForFunction((n) => document.getElementById('panel-heading').textContent === `Terrain parks at ${n}`, busiest.name, { timeout: 10000 });
  const rep = await page.evaluate(() => {
    const facts = [...document.querySelectorAll('#panel-content .park-facts > .fact')].filter((f) => !f.classList.contains('park-missing'));
    return { n: facts.length, sourced: facts.filter((f) => f.querySelector('.badge') && f.querySelector('.fact-meta a')).length, text: document.getElementById('panel-content').textContent };
  });
  check(rep.n > 0 && rep.sourced === rep.n, `real: every fact in the largest park report is sourced (${rep.sourced} of ${rep.n}, ${busiest.name})`);
  check(!/\bdraft\b/i.test(rep.text), 'real: no draft overview on the page');
  await shot(page, 'freestyle-real-report.png');
  await axeCheck(page, 'real freestyle report');
  await w.assertClean();
  await page.close();
}

// Ideal snowkite zones (docs/map/SNOWKITE.md "Ideal zones (phase 25)"; ROADMAP item 25): the group in the Snowkite
// box, lazy files by tier, marks apart from the kite marks and video pins, the zone panel, deep links, phones.
async function idealChecks(browser, base) {
  log('\nIdeal snowkite zones');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const w = watch(page, 'ideal zones');
  const req = (re) => w.requests.filter((u) => re.test(u));
  const IDEAL = /\/(kiteideal\.js|snowkite_ideal(_good)?\.json)(\?|$)/;
  const shown = () => page.evaluate(() => { const a = window.__careerMap.kite.ideal.api; return a ? a.shown.map((s) => s.zone.id).sort() : []; });
  const q = () => new URL(page.url()).searchParams;

  // 1. The group sits in the Snowkite box, every list off; nothing of it loads until a list is turned on.
  await page.goto(`${base}/map/${Q}&kite=1`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.loaded && window.__careerMap.mapCtl.map.getLayer('kite-zones'), null, { timeout: 20000 });
  await mapIdle(page);
  const grp = await page.evaluate(() => {
    const g = document.querySelector('#kite-body .kite-ideal-group');
    return g && { legend: g.querySelector('legend').textContent, boxes: [...g.querySelectorAll('input[type=checkbox]')].map((i) => [i.dataset.idealList, i.checked]),
      radios: [...g.querySelectorAll('input[type=radio]')].map((i) => [i.closest('label').textContent, i.checked]) };
  });
  check(grp && grp.legend === 'Ideal zones (computed)' && grp.boxes.map((b) => b[0]).join() === 'flat_ice,flat_land,freeride' && grp.boxes.every((b) => !b[1]),
    `the Snowkite box holds the Ideal zones group with Flat ice, Flat land and Freeride off (${JSON.stringify(grp)})`);
  check(grp && grp.radios.map((r) => r[0]).join('|') === 'Outstanding|Outstanding and good' && grp.radios[0][1], 'the tier choice defaults to Outstanding');
  check(req(IDEAL).length === 0, `lazy: no ideal zone module or file before a list is on (${req(IDEAL).length})`);

  // 2. A list on loads the first tier's file only and draws its marks under the kite marks.
  await page.locator('label[for="kite-ideal-flat_ice"]').click();
  await page.waitForFunction(() => window.__careerMap.kite.ideal.api && window.__careerMap.kite.ideal.api.shown.length > 0, null, { timeout: 15000 });
  await mapIdle(page);
  check(req(/snowkite_ideal\.json/).length === 1 && req(/snowkite_ideal_good\.json/).length === 0 && req(/kiteideal\.js/).length === 1, 'Flat ice loads the outstanding file and the module once, not the good file');
  check((await shown()).join() === 'fx-ice-1' && q().get('ideal') === 'flat_ice' && q().get('kite') === '1' && !q().has('itier'), `one outstanding flat ice zone; the address carries ideal=flat_ice (${await shown()})`);
  const layers = await page.evaluate(() => {
    const m = window.__careerMap.mapCtl.map; const order = m.getStyle().layers.map((l) => l.id);
    return { order, vis: m.getLayoutProperty('kite-ideal', 'visibility'), dash: m.getPaintProperty('kite-ideal-outlines-line', 'line-dasharray'),
      icons: m.querySourceFeatures('kite-ideal').map((f) => f.properties.icon) };
  });
  check(layers.vis === 'visible' && layers.order.indexOf('kite-ideal') < layers.order.indexOf('kite-zones') && layers.order.indexOf('kite-ideal-outlines-line') < layers.order.indexOf('kite-outlines-fill'),
    'ideal marks and outlines draw under the established zones');
  check(Array.isArray(layers.dash) && layers.icons.every((i) => /^ki-flat_ice-0$/.test(i)), `computed outlines are dashed and the marks use their own images (${layers.icons})`);
  const colors = await page.evaluate(() => { const f = window.__careerMap.kite.model.file; return { ideal: f.ideal.lists.map((l) => l.color), kite: [...f.surfaces.map((s) => s.color), f.video ? f.video.color : '#ff1493'] }; });
  check(colors.ideal.every((c) => !colors.kite.includes(c)) && new Set(colors.ideal).size === 3, `list colors stand apart from the surface colors and the video pink (${colors.ideal})`);
  const legend = await page.evaluate(() => [...document.querySelectorAll('.map-legend .ml-kite li')].map((li) => li.textContent));
  check(legend.includes('Flat ice, computed'), `the legend names the list on the map (${legend.join(', ')})`);

  // 3. More lists and the wider tier: the good file loads only then.
  await page.locator('label[for="kite-ideal-flat_land"]').click();
  await page.locator('label[for="kite-ideal-freeride"]').click();
  await page.waitForFunction(() => window.__careerMap.kite.ideal.api.shown.length === 3, null, { timeout: 8000 }).catch(() => {});
  check((await shown()).join() === 'fx-free-1,fx-ice-1,fx-land-1' && q().get('ideal') === 'flat_ice,flat_land,freeride', `three lists show three outstanding zones (${await shown()})`);
  await page.locator('label[for="kite-ideal-tier-good"]').click();
  await page.waitForFunction(() => window.__careerMap.kite.ideal.api.shown.length === 6, null, { timeout: 10000 }).catch(() => {});
  check((await shown()).length === 6 && req(/snowkite_ideal_good\.json/).length === 1 && q().get('itier') === 'good', `Outstanding and good loads the good file once and shows 6 zones (${(await shown()).length})`);
  const counts = await page.evaluate(() => [...document.querySelectorAll('.kite-ideal-group > label .kite-n')].map((n) => n.textContent));
  check(counts.join() === '3,2,2', `each list counts its zones in the chosen tiers (${counts})`);
  await shot(page, 'ideal-desktop-on.png');
  await w.assertClean();

  // 4. A click on a mark opens the zone panel: caution, ranks, the five inputs as bars, months, terrain, access.
  await page.evaluate(() => window.__careerMap.mapCtl.map.jumpTo({ center: [-93.62, 46.2], zoom: 10.5 }));
  await mapIdle(page);
  await clickMapAt(page, [-93.62, 46.2]);
  await page.waitForFunction(() => new URL(location.href).searchParams.get('izone') === 'fx-ice-1', null, { timeout: 8000 }).catch(() => {});
  check(q().get('izone') === 'fx-ice-1' && q().get('ideal') === 'flat_ice,flat_land,freeride', 'clicking a mark opens the zone (?izone=) and keeps the lists on');
  const p = await page.evaluate(() => {
    const root = document.getElementById('panel-content');
    const facts = Object.fromEntries([...root.querySelectorAll('.kite-ideal-facts .fact')].map((f) => [f.querySelector('dt').textContent, f.querySelector('dd').textContent]));
    return { h: document.getElementById('panel-heading').textContent, caution: (root.querySelector('.kite-ideal-caution') || {}).textContent,
      bars: [...root.querySelectorAll('.kite-ideal-bar')].map((b) => `${b.querySelector('.kite-ideal-bar-label').textContent}:${b.querySelector('.kite-ideal-bar-value').textContent}`),
      ranks: [...root.querySelectorAll('.kite-ideal-ranks li')].map((l) => l.textContent), facts, text: root.textContent,
      months: [...root.querySelectorAll('.kite-ideal-months tbody tr')].length, caption: (root.querySelector('.kite-ideal-months caption') || {}).textContent,
      est: (root.querySelector('.kite-ideal-established a') || {}).textContent, estimates: root.querySelectorAll('.kite-ideal-est .badge').length };
  });
  check(p.h === '3 km N of Fixture Flat Lake', `the panel is headed by the zone (${p.h})`);
  check(p.caution === 'A computed estimate from wind, snow, terrain and access data. Check ice thickness, avalanche conditions and land rules on site.', 'the standing caution line');
  check(p.bars.map((b) => b.split(':')[0]).join() === 'Wind,Surface,Terrain,Access,Season' && p.bars.map((b) => b.split(' of ')[1]).join() === '35,20,20,15,10', `the five inputs as bars with their maximums (${p.bars})`);
  check(p.ranks.length === 1 && /Flat ice: rank 1 of \d+|Flat ice: rank 1\./.test(p.ranks[0]) && /Outstanding/.test(p.ranks[0]), `its list, rank and tier (${p.ranks})`);
  check(p.months >= 3 && /rider of 80 kg/.test(p.caption) && /Prevailing wind/.test(p.text), `usable wind and kite size by month for an 80 kg rider (${p.months} months)`);
  check(/Measured at 2 weather stations\. The nearest is FIXTURE FIELD AIRPORT/.test(p.facts['Wind basis'] || ''), `the wind basis in plain words (${p.facts['Wind basis']})`);
  check(['Rider class', 'Ground', 'Area', 'Elevation', 'Nearest road', 'Nearest airport', 'Season'].every((k) => p.facts[k]) && /Size rating/.test(p.facts.Area), `rider class, area and size rating, elevation, access (${Object.keys(p.facts)})`);
  check(p.est === 'Fixture Flat Lake' && p.estimates === 4, 'a link to the established zone; every block is marked as an estimate');
  check(!/illegal|prohibited|not allowed|permitted|banned/i.test(p.text), 'the panel states no legal conclusion');
  check(await page.evaluate(() => window.__careerMap.mapCtl.map.getFilter('kite-ideal-halo')[2]) === 'fx-ice-1', 'the open zone is ringed on the map');
  await shot(page, 'ideal-desktop-panel.png');
  await axeCheck(page, 'ideal zone panel');
  await page.locator('.kite-ideal-established a').click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get('zone') === 'fixture-flat-lake-mn', null, { timeout: 8000 }).catch(() => {});
  check(await heading(page) === 'Fixture Flat Lake', 'the link opens the established zone');
  await w.assertClean();

  // 5. Deep links: a zone turns its own list (and tier) on; a land note; the Freeride face; an unknown id.
  const open = async (qs) => {
    await page.goto(`${base}/map/${Q}&${qs}`);
    await ready(page, { start: false });
    await page.waitForFunction(() => document.querySelector('#panel-content .kite-ideal-caution, #panel-content .notice'), null, { timeout: 20000 });
    return page.evaluate(() => ({ h: document.getElementById('panel-heading').textContent, text: document.getElementById('panel-content').textContent, url: location.search }));
  };
  let v = await open('izone=fx-land-1');
  check(v.h === '4 km E of Fixture High Plateau' && /ideal=flat_land/.test(v.url) && /kite=1/.test(v.url), `?izone= turns the Snowkite layer and the zone's list on (${v.url})`);
  check(/Inside Fixture Peaks National Park\. Check the unit's rules\./.test(v.text) && /Model wind corrected by station bias\./.test(v.text), 'the land note and wind basis read as written');
  check(/Freeride score: 74\.5 of 100/.test(v.text) && /Freeride face\s*Faces/.test(v.text), 'a flat zone that also ranks in Freeride shows the Freeride score and its face');
  v = await open('izone=fx-free-1');
  check(/Freeride score: 88\.8 of 100/.test(v.text) && /Terrain, freeride face/.test(v.text) && /Model wind blended with free air wind\./.test(v.text), 'a Freeride zone scores its face in place of terrain');
  w.requests.length = 0;
  v = await open('izone=fx-ice-3');
  check(v.h === '30 km NW of Fixture Bay' && /itier=good/.test(v.url) && req(/snowkite_ideal_good\.json/).length === 1, `a good tier zone loads the good file and sets the tier (${v.url})`);
  await page.goto(`${base}/map/${Q}&kite=1&ideal=freeride&itier=good`);
  await ready(page, { start: false });
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.ideal && window.__careerMap.kite.ideal.api && window.__careerMap.kite.ideal.api.shown.length === 2, null, { timeout: 15000 }).catch(() => {});
  check((await page.evaluate(() => window.__careerMap.kite.ideal.lists.join())) === 'freeride' && (await page.evaluate(() => document.getElementById('kite-ideal-tier-good').checked)), 'a ?ideal=&itier= link sets the lists and tier');
  v = await open('izone=no-such-zone');
  check(/missing from this build/.test(v.text), 'an unknown zone says so');
  await w.assertClean();

  // 6. Turning every list off clears the marks and the address.
  await page.goto(`${base}/map/${Q}&kite=1&ideal=flat_ice`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.ideal && window.__careerMap.kite.ideal.api && window.__careerMap.kite.ideal.api.shown.length === 1, null, { timeout: 20000 });
  await page.locator('label[for="kite-ideal-flat_ice"]').click();
  await page.waitForFunction(() => !new URL(location.href).searchParams.has('ideal'), null, { timeout: 5000 }).catch(() => {});
  await mapIdle(page);
  check(!q().has('ideal') && await page.evaluate(() => window.__careerMap.mapCtl.map.getLayoutProperty('kite-ideal', 'visibility')) === 'none', 'every list off hides the marks and clears the address');

  // 7. Transforms.
  const tr = await page.evaluate(async () => {
    const m = await import('/map/js/kiteideal.js');
    const z = { lists: { flat_land: { score: 80, rank: 3, tier: 'good' }, freeride: { score: 90, rank: 1, tier: 'outstanding' } }, score: { wind: 30, surface: 10, terrain: 5, access: 10, season: 8, face: 18 },
      season: [1, 2], wind: { usable: [0.5, 0.7, null], from: ['W', null, 'N'] }, prevailing: 'NW', kite: [[9, 12], 'light', null], kite_face: null };
    const wts = { wind: 35, surface: 20, terrain: 20, access: 15, season: 10 };
    const sb = m.scoreBlock(z, wts);
    return [m.idealHit(z, new Set(['flat_land']), ['outstanding']), m.idealHit(z, new Set(['flat_land', 'freeride']), ['outstanding', 'good']).list, sb.list, sb.total, sb.bars[2].key,
      m.kiteText([9.8, 13.3]), m.kiteText([7, 7]), m.kiteText('light'), m.monthRows(z, [12, 1, 2]).map((r) => `${r.month}:${r.inSeason}:${r.from}`).join(),
      m.landNoteText({ unit: 'A Park', relation: 'near', km: 14 }), m.windBasisText({ wind_basis: 'station', station: { name: 'X', km: 4, stations: 1 } }, {}), m.feet(1000)];
  });
  check(JSON.stringify(tr) === JSON.stringify([null, 'freeride', 'freeride', 90, 'face', '9.8 to 13.3 m²', '7 m²', 'Largest kites, light wind', '12:false:W,1:true:null', 'A Park is about 14 km away.', 'Measured at the weather station X, 4 km (2.5 mi) away.', 3280]),
    `transforms (${JSON.stringify(tr)})`);
  await w.assertClean();
  await ctx.close();

  // 8. Phones: the group sits in the layers sheet; a zone opens from its list.
  const pctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true });
  const ph = await pctx.newPage();
  const pw = watch(ph, 'ideal phone');
  await ph.goto(`${base}/map/${Q}&kite=1&ideal=flat_ice,flat_land`);
  await ready(ph, { start: false });
  await ph.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.ideal && window.__careerMap.kite.ideal.api && window.__careerMap.kite.ideal.api.shown.length === 2, null, { timeout: 20000 });
  await ph.locator('#layers-toggle').click();
  if (!(await ph.evaluate(() => document.getElementById('kite-box').open))) await ph.locator('#kite-box > summary').click();
  await ph.locator('.kite-ideal-group').scrollIntoViewIfNeeded();
  check(await ph.locator('label[for="kite-ideal-flat_ice"]').isVisible(), 'phones: the sheet shows the ideal zone group');
  await shot(ph, 'ideal-phone-box.png');
  await ph.locator('.kite-ideal-box > summary').click();
  await ph.locator('.kite-ideal-box .kite-state-box > summary').first().click();
  await ph.locator('.kite-ideal-box li[data-izone] a').first().click();
  await ph.waitForFunction(() => new URL(location.href).searchParams.has('izone'), null, { timeout: 8000 });
  await ph.waitForTimeout(800);
  check(await ph.evaluate(() => Boolean(document.querySelector('#panel-content .kite-ideal-caution')) && !document.getElementById('layers-panel').classList.contains('is-open')), 'phones: a zone opens from the list and the sheet closes');
  await shot(ph, 'ideal-phone-panel.png');
  check(await ph.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'phones: no horizontal page scroll');
  await axeCheck(ph, 'ideal phone');
  await pw.assertClean();
  await pctx.close();
}

// The real build's ideal zones: every outstanding zone of the three lists loads and draws; the good file loads on ask.
async function realIdealChecks(browser, base) {
  let file = null;
  try { file = JSON.parse(fs.readFileSync(path.join(REPO, 'data', 'build', 'snowkite_ideal.json'), 'utf8')); } catch { file = null; }
  if (!file || !file.zones || !file.zones.length) { log('\nReal ideal zones: none in data/build yet, skipped'); return; }
  log('\nReal ideal zones (data/build)');
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const w = watch(page, 'real ideal zones');
  await page.goto(`${base}/map/?kite=1&ideal=flat_ice,flat_land,freeride`);
  await ready(page);
  await page.waitForFunction(() => window.__careerMap.kite && window.__careerMap.kite.ideal && window.__careerMap.kite.ideal.api && window.__careerMap.kite.ideal.api.shown.length > 0, null, { timeout: 30000 });
  await mapIdle(page);
  const want = file.zones.filter((z) => Object.values(z.lists).some((e) => e.tier === 'outstanding')).length;
  const n = await page.evaluate(() => window.__careerMap.kite.ideal.api.shown.length);
  check(n === want, `real: every outstanding zone of the three lists is drawn (${n} of ${want})`);
  await page.evaluate((id) => window.__careerMap.router.go({ level: 'kite', idealId: id }), file.zones[0].id);
  await page.waitForFunction(() => document.querySelector('#panel-content .kite-ideal-caution'), null, { timeout: 10000 });
  check(await page.locator('#panel-content .kite-ideal-bar').count() === 5, 'real: the top zone shows its five inputs');
  await shot(page, 'ideal-real-panel.png');
  await axeCheck(page, 'real ideal zone');
  await page.locator('label[for="kite-ideal-tier-good"]').click();
  await page.waitForFunction(() => window.__careerMap.kite.ideal.api.loadedFiles.length === 2, null, { timeout: 20000 }).catch(() => {});
  await mapIdle(page);
  check(await page.evaluate(() => window.__careerMap.kite.ideal.api.shown.length) > n, 'real: the good tier adds zones');
  await w.assertClean();
  await page.close();
}

// MAP_TEST_ONLY=eventsChecks,passChecks runs only the named suites (all of them by default).
const ONLY = (process.env.MAP_TEST_ONLY || '').split(',').map((s) => s.trim()).filter(Boolean);
const runs = (name) => !ONLY.length || ONLY.includes(name);
// MAP_TEST_PORT moves both servers (repository, stub site) so parallel runs do not collide; default 8811 and 8812.
const PORT = Number(process.env.MAP_TEST_PORT) || 8811;
const REPO_BASE = `http://127.0.0.1:${PORT}`;
const STUB_BASE = `http://127.0.0.1:${PORT + 1}`;
const servers = [];
let stubRoot = null;
try {
  const executablePath = findChromium();
  const browser = await chromium.launch({
    executablePath,
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
  });
  // Imagery tiles (config.basemap.imagery) come from a synthetic local tile: the USGS service is outside the
  // test sandbox. Every context gets the route.
  const tile = fs.readFileSync(path.join(REPO, 'tests', 'map', 'fixtures', 'imagery-tile.png'));
  const newContext = browser.newContext.bind(browser);
  browser.newContext = async (opts) => {
    const c = await newContext(opts);
    await c.route(/basemap\.nationalmap\.gov\//, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: tile, headers: { 'Access-Control-Allow-Origin': '*' } }));
    return c;
  };
  browser.newPage = async (opts) => (await browser.newContext(opts)).newPage();
  servers.push(await serve(REPO, PORT));
  stubRoot = makeStubSite();
  servers.push(await serve(stubRoot, PORT + 1));

  if (runs('imageryOutage')) await imageryOutage(browser, REPO_BASE);
  if (runs('underlayChecks')) await underlayChecks(browser, REPO_BASE, STUB_BASE);
  if (runs('desktop')) await desktop(browser, REPO_BASE);
  if (runs('desktopStub')) await desktopStub(browser, STUB_BASE);
  if (runs('phone')) await phone(browser, STUB_BASE);
  if (runs('searchChecks')) await searchChecks(browser, REPO_BASE, STUB_BASE);
  if (runs('eventSearchChecks')) await eventSearchChecks(browser, REPO_BASE, STUB_BASE);
  if (runs('officialFallbackChecks')) await officialFallbackChecks(browser, STUB_BASE);
  if (runs('liveLinksChecks')) await liveLinksChecks(browser, STUB_BASE);
  if (runs('housingChecks')) await housingChecks(browser, STUB_BASE);
  if (runs('hiringChecks')) await hiringChecks(browser, REPO_BASE);
  if (runs('consoleChecks')) await consoleChecks(browser, REPO_BASE, STUB_BASE);
  if (runs('passChecks')) await passChecks(browser, REPO_BASE, STUB_BASE);
  if (runs('eventsChecks')) await eventsChecks(browser, REPO_BASE, STUB_BASE);
  if (runs('jetStreamChecks')) await jetStreamChecks(browser, REPO_BASE, STUB_BASE);
  if (runs('kiteChecks')) await kiteChecks(browser, REPO_BASE, STUB_BASE);
  if (runs('idealChecks')) await idealChecks(browser, REPO_BASE);
  if (runs('freestyleChecks')) await freestyleChecks(browser, REPO_BASE);
  if (runs('realData')) await realData(browser, REPO_BASE);
  if (runs('realEventsChecks')) await realEventsChecks(browser, REPO_BASE);
  if (runs('realJetStreamChecks')) await realJetStreamChecks(browser, REPO_BASE);
  if (runs('realKiteChecks')) await realKiteChecks(browser, REPO_BASE);
  if (runs('realFreestyleChecks')) await realFreestyleChecks(browser, REPO_BASE);
  if (runs('realIdealChecks')) await realIdealChecks(browser, REPO_BASE);
  await browser.close();
} catch (err) {
  failures.push(`crashed: ${err.stack || err}`);
  log(err);
} finally {
  for (const s of servers) s.kill();
  if (stubRoot) fs.rmSync(stubRoot, { recursive: true, force: true });
}

log(`\nScreenshots: ${SHOTS}`);
if (failures.length) {
  log(`\n${failures.length} failure(s):\n - ${failures.join('\n - ')}`);
  process.exit(1);
}
log('\nAll browser checks passed.');
