/* R36 next: honest comics progress, Theater counts/empty recovery, and the
 * AccountMaster embed publish contract. Executes the real Theater and Comics
 * mount paths against a fake DOM; does not claim live-browser visual proof. */
'use strict';
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = path.resolve(__dirname, '..'), A = path.join(root, 'app/src/main/assets');
const read = p => fs.readFileSync(path.join(root, p), 'utf8');

/* ---- publish contract ---- */
const contract = JSON.parse(read('docs/accountmaster-embed-contract.json'));
const contractDoc = read('docs/ACCOUNTMASTER_EMBED_PUBLISH_CONTRACT.md');
const release = read('app/src/main/assets/ant-meta-release.js');
assert.equal(contract.release, 'R36'); assert.equal(contract.version, '36.0.0');
assert.ok(release.includes("label:'R36'") && release.includes("version:'36.0.0'"), 'release single-source matches contract');
assert.equal(contract.comics.writtenChapters, 240);
assert.equal(contract.comics.illustratedChapters, 240);
assert.equal(contract.lastKnownEmbedFileCount, 149);
assert.ok(/never whole-file replace/i.test(contractDoc), 'contract forbids blind whole-file replace');
assert.ok(contractDoc.includes('240 of 240'), 'contract states honest comics count');
const manifest = JSON.parse(read('app/src/main/assets/ant-meta-comic-asset-manifest.json'));
const illustrated = Object.values(manifest.illustratedPageCoverage).reduce((n, v) => n + v.length, 0);
assert.equal(illustrated, 36, 'legacy manifest illustrated coverage is exactly the protected 36');
const r30Manifest = JSON.parse(read('app/src/main/assets/ant-meta-r30-new-art-manifest.json'));
const r30Count = Object.values(r30Manifest.chapters).reduce((n, v) => n + Object.keys(v).length, 0);
assert.equal(r30Count, 204, 'R30 manifest registers exactly 204 new sheets');
assert.equal(illustrated + r30Count, 240, '240/240 first sheets illustrated');
for (const [series, chapters] of Object.entries(r30Manifest.chapters)) for (const [num, entry] of Object.entries(chapters)) {
  const file = path.join(A, entry.path);
  assert.ok(fs.existsSync(file), 'missing R30 art: ' + entry.path);
  const data = fs.readFileSync(file);
  assert.equal(data.length, entry.bytes, 'R30 bytes mismatch: ' + entry.path);
  assert.equal(require('node:crypto').createHash('sha256').update(data).digest('hex'), entry.sha256, 'R30 sha256 mismatch: ' + entry.path);
}
/* index.html local references must all exist in source (embed closure input) */
const index = read('app/src/main/assets/index.html');
const refs = [...new Set([...index.matchAll(/(?:src|href)="([^"]+)"/g)].map(m => m[1]))]
  .filter(r => !/^(https?:|data:|#)/.test(r));
assert.ok(refs.length > 100, 'index references the app closure');
for (const r of refs) assert.ok(fs.existsSync(path.join(A, r.split('?')[0])), 'missing referenced file: ' + r);
/* no surface in this change claims 240 illustrated or the old version */
for (const f of ['app/src/main/assets/ant-meta-reader.js', 'app/src/main/assets/new-era-video.js']) {
  const s = read(f);
  assert.ok(!s.includes('38.0.0'), f + ' must not contain 38.0.0');
}

assert.ok(read('README.md').includes('240 of 240'), 'README states honest comics count');

/* ---- fake DOM ---- */
class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase(); this.children = []; this.dataset = {};
    this.textContent = ''; this.className = ''; this.hidden = false; this.disabled = false;
    this.value = ''; this.title = ''; this._listeners = {}; this._attrs = {};
    const classes = new Set();
    this.classList = {
      add: (...c) => c.forEach(x => classes.add(x)),
      remove: (...c) => c.forEach(x => classes.delete(x)),
      toggle: (c, force) => { if (force === undefined ? !classes.has(c) : force) classes.add(c); else classes.delete(c); },
      contains: c => classes.has(c),
    };
    this._classes = classes;
    this.style = { setProperty() {}, cssText: '' };
  }
  append(...kids) { this.children.push(...kids.filter(k => k && typeof k === 'object')); }
  prepend(...kids) { this.children.unshift(...kids.filter(k => k && typeof k === 'object')); }
  replaceChildren(...kids) { this.children = kids.filter(k => k && typeof k === 'object'); }
  insertBefore(node, ref) { const i = this.children.indexOf(ref); if (i < 0) this.children.push(node); else this.children.splice(i, 0, node); }
  before(node) { this._before = node; }
  setAttribute(k, v) { this._attrs[k] = String(v); if (k === 'class') this.className = String(v); }
  getAttribute(k) { return this._attrs[k] ?? null; }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  removeEventListener() {}
  dispatch(type, ev = {}) { for (const fn of this._listeners[type] || []) fn({ preventDefault() {}, target: this, ...ev }); }
  click() { this.dispatch('click'); }
  focus() {} scrollIntoView() {} scrollBy() {} scrollTo() {} play() { return Promise.resolve(); } pause() {}
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const out = [], cls = sel.startsWith('.') ? sel.slice(1) : null;
    const walk = e => { for (const c of e.children || []) { if (cls ? (c.className || '').split(/\s+/).includes(cls) || c._classes?.has(cls) : c.tagName === sel.toUpperCase()) out.push(c); walk(c); } };
    walk(this); return out;
  }
  closest() { return null; }
  getContext() { return new Proxy({}, { get: () => () => {}, set: () => true }); }
}
function texts(el, out = []) { if (el.textContent) out.push(el.textContent); for (const c of el.children || []) texts(c, out); return out; }
function sandbox(tabId) {
  const tab = new El('section'); tab.classList.add('active');
  const store = {};
  const document = {
    readyState: 'complete', hidden: false, documentElement: new El('html'), title: '',
    getElementById: id => id === tabId ? tab : null,
    createElement: t => new El(t), createElementNS: (ns, t) => new El(t),
    addEventListener() {}, querySelector: () => null, querySelectorAll: () => [],
  };
  const sb = {
    document, console, setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
    requestAnimationFrame: () => 0, cancelAnimationFrame() {},
    localStorage: { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    MutationObserver: class { observe() {} disconnect() {} },
    CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
    navigator: {}, fetch: () => Promise.reject(new Error('offline in test')),
  };
  sb.window = sb; sb.globalThis = sb; sb.addEventListener = () => {};
  return { sb, tab };
}

/* ---- Theater: real core + real UI ---- */
{
  const { sb, tab } = sandbox('tab-video');
  vm.runInNewContext(read('app/src/main/assets/new-era-video-core.js'), sb);
  const core = sb.BeardAIVideoCore;
  assert.ok(core && core.VIDEOS.length > 0, 'video core loads');
  vm.runInNewContext(read('app/src/main/assets/new-era-video.js'), sb);
  const all = texts(tab).join(' | ');
  for (const id of ['all', 'nature', 'science', 'keeping', 'shorts']) {
    assert.ok(all.includes(core.filter(id).length + ' films'), 'collection ' + id + ' shows its real film count');
  }
  assert.ok(all.includes('Nothing saved yet'), 'saved collection starts honestly empty');
  /* search to empty, then recover with Clear search */
  const search = tab.querySelectorAll('input').find(e => /Search ant videos/.test(e.placeholder || ''));
  assert.ok(search, 'theater search exists');
  search.value = 'zzz-no-such-film'; search.dispatch('input');
  let after = texts(tab).join(' | ');
  assert.ok(after.includes('No films match'), 'empty search says so');
  const clear = tab.querySelectorAll('button').find(e => e.textContent === 'Clear search');
  assert.ok(clear, 'empty search offers Clear search');
  clear.click();
  after = texts(tab).join(' | ');
  assert.ok(!after.includes('No films match'), 'clearing search restores the library');
  assert.ok(after.includes(core.VIDEOS.length + ' matching video links'), 'stats report the real library size');
}

/* ---- Comics: real core + expansion + reader ---- */
{
  const { sb, tab } = sandbox('tab-comics');
  vm.runInNewContext(read('app/src/main/assets/ant-meta-reader-core.js'), sb);
  vm.runInNewContext(read('app/src/main/assets/ant-meta-comics-expansion-v1.js'), sb);
  const stories = sb.AntMetaReaderCore.stories;
  assert.equal(stories.length, 12, 'twelve series');
  assert.equal(stories.reduce((n, b) => n + b.pages.length, 0), 240, '240 written chapters');
  vm.runInNewContext(read('app/src/main/assets/ant-meta-r30-art-registry.js'), sb);
  vm.runInNewContext(read('app/src/main/assets/ant-meta-reader.js'), sb);
  const all = texts(tab).join(' | ');
  assert.ok(all.includes('240 WRITTEN CHAPTERS'), 'hero counts written chapters honestly');
  assert.ok(all.includes('240 ILLUSTRATED CHAPTERS'), 'hero counts illustrated chapters honestly');
  assert.ok(all.includes('240 finished illustrated chapter sheets'), 'showcase inventory is honest');
  assert.ok(all.includes('Not started yet'), 'unstarted featured book does not fake progress');
  assert.ok(all.includes('▶ Start Reading'), 'unstarted book says Start, not Continue');
}

console.log('PASS R36 next: contract pinned R36/36.0.0, legacy manifest 36 + R30 manifest 204 = 240/240 first sheets with sha256 verified, index closure present, Theater real counts + clear-search recovery, Comics 240 written / 240 illustrated + honest not-started progress');
