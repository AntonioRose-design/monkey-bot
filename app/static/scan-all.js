/* Scan all pages (Antonio 2026-12-25): one press crawls MonkeyBot +
   MultiPlayer desktop pages, one bundle, progress shown. Report is
   auto-sent to the AccountMaster scan endpoint when a Supabase admin
   session is present in this browser; otherwise the bundle downloads
   as an honest fallback (never a fake "sent"). Secrets scrubbed. */
(function () {
  'use strict';
  var ROUTES = [
    { universe: 'monkeybot', page: 'MonkeyBot Desktop', url: '/' },
    { universe: 'multiplayer', page: 'Monkey MultiPlayer', url: '/?view=multiplayer' }
  ];
  function scrub(v) {
    if (typeof v === 'string') return v
      .replace(/[\w.+-]+@[\w-]+\.[\w.]+/g, '[email]')
      .replace(/\b(sk|pk)_(live|test)_[A-Za-z0-9]+/g, '[key]')
      .replace(/eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/g, '[jwt]')
      .replace(/(invite|code|token|password|secret|webhook)[=: ]+[A-Za-z0-9._-]{6,}/gi, '$1=[scrubbed]')
      .replace(/discord\.gg\/[A-Za-z0-9]+/g, 'discord.gg/[scrubbed]');
    if (Array.isArray(v)) return v.map(scrub);
    if (v && typeof v === 'object') {
      var o = {}; Object.keys(v).forEach(function (k) { o[k] = scrub(v[k]); }); return o;
    }
    return v;
  }
  function metrics(doc, win) {
    var overlaps = [], clipped = [], images = [];
    var els = Array.prototype.slice.call(doc.querySelectorAll('button,a,input,select,[role="button"]'))
      .filter(function (e) { var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }).slice(0, 400);
    for (var i = 0; i < els.length; i++) for (var j = i + 1; j < els.length; j++) {
      var a = els[i].getBoundingClientRect(), b = els[j].getBoundingClientRect();
      var ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      var oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (ox > 4 && oy > 4 && !els[i].contains(els[j]) && !els[j].contains(els[i]))
        overlaps.push({ a: els[i].tagName, b: els[j].tagName });
      if (overlaps.length >= 20) break;
    }
    Array.prototype.forEach.call(doc.querySelectorAll('*'), function (e) {
      if (clipped.length >= 20 || e.children.length) return;
      if (e.scrollHeight > e.clientHeight + 4 && e.clientHeight > 0 && (e.textContent || '').trim())
        clipped.push({ text: (e.textContent || '').trim().slice(0, 40) });
    });
    Array.prototype.forEach.call(doc.images || [], function (img) {
      var r = img.getBoundingClientRect();
      images.push({ natural: [img.naturalWidth, img.naturalHeight], rendered: [Math.round(r.width), Math.round(r.height)],
        broken: img.complete && img.naturalWidth === 0,
        blurry: img.naturalWidth > 0 && r.width > img.naturalWidth * 1.25 });
    });
    return { url: win.location.href, title: doc.title,
      heading: ((doc.querySelector('h1,h2') || {}).textContent || '').trim().slice(0, 120),
      viewport: [win.innerWidth, win.innerHeight],
      hOverflow: Math.max(0, doc.documentElement.scrollWidth - win.innerWidth),
      overlaps: overlaps, clipped: clipped, images: images,
      iconCount: doc.querySelectorAll('svg,img').length,
      text: scrub((doc.body ? doc.body.innerText : '').slice(0, 4000)) };
  }
  function loadRoute(route) {
    return new Promise(function (resolve) {
      var frame = document.createElement('iframe');
      frame.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;opacity:0;pointer-events:none;border:0;z-index:-1';
      frame.setAttribute('aria-hidden', 'true');
      var done = false;
      function finish(capture) {
        if (done) return; done = true;
        var m = null;
        try { m = metrics(frame.contentDocument, frame.contentWindow); } catch (e) { capture = 'blocked:' + e.message; }
        frame.remove();
        resolve({ universe: route.universe, page: route.page, route: route.url, capture: capture, metrics: m });
      }
      frame.onload = function () { setTimeout(function () { finish('metrics'); }, 900); };
      frame.onerror = function () { finish('load-error'); };
      setTimeout(function () { finish('timeout'); }, 12000);
      frame.src = route.url;
      document.body.appendChild(frame);
    });
  }
  function supabaseToken() {
    try {
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (/^sb-.*-auth-token$/.test(k)) {
          var v = JSON.parse(localStorage.getItem(k) || '{}');
          return v.access_token || (v.currentSession && v.currentSession.access_token) || '';
        }
      }
    } catch (e) { /* no session */ }
    return '';
  }
  async function deliver(bundle, status) {
    var token = supabaseToken();
    if (token) {
      try {
        var r = await fetch('https://accountmaster.pages.dev/api/scan-report', {
          method: 'POST',
          headers: { 'content-type': 'application/json', authorization: 'Bearer ' + token },
          body: JSON.stringify(bundle)
        });
        if (r.ok) { status('Scan sent automatically. Muse gets the report.'); return 'auto-sent'; }
        status('Auto-send not set up yet (one Cloudflare secret) — bundle downloaded as fallback.');
      } catch (e) { status('Auto-send unreachable — bundle downloaded as fallback.'); }
    } else {
      status('No admin session here for auto-send — bundle downloaded. AccountMaster Scan all pages sends automatically once its secret is set.');
    }
    var blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'scan-monkeybot-multiplayer-' + Date.now() + '.json';
    a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 4000);
    return 'downloaded';
  }
  function mount() {
    if (document.getElementById('scanAllPagesButton')) return;
    var wrap = document.createElement('div');
    wrap.style.cssText = 'position:fixed;right:calc(14px + env(safe-area-inset-right));bottom:calc(14px + env(safe-area-inset-bottom));z-index:900;display:flex;flex-direction:column;gap:6px;align-items:flex-end;font:600 12px Inter,system-ui,sans-serif';
    var btn = document.createElement('button');
    btn.id = 'scanAllPagesButton'; btn.type = 'button'; btn.textContent = 'SCAN ALL PAGES';
    btn.style.cssText = 'min-height:44px;padding:10px 16px;border-radius:999px;border:1px solid rgba(245,197,66,.55);background:rgba(20,16,6,.94);color:#ffe49a;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.45)';
    var status = document.createElement('div');
    status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    status.style.cssText = 'max-width:320px;padding:6px 10px;border-radius:10px;background:rgba(10,12,18,.92);color:#e2e8f0;display:none';
    function say(t) { status.textContent = t; status.style.display = 'block'; }
    btn.addEventListener('click', async function () {
      btn.disabled = true;
      try {
        var pages = [];
        for (var i = 0; i < ROUTES.length; i++) {
          say('Scanning ' + (i + 1) + '/' + ROUTES.length + ' — ' + ROUTES[i].page);
          pages.push(await loadRoute(ROUTES[i]));
        }
        var summary = { pages: pages.length, screenshots: 0, overlaps: 0, clipped: 0, blurryImages: 0, brokenImages: 0, hOverflowPages: 0 };
        pages.forEach(function (p) { var m = p.metrics || {};
          summary.overlaps += (m.overlaps || []).length;
          summary.clipped += (m.clipped || []).length;
          summary.hOverflowPages += m.hOverflow > 0 ? 1 : 0;
          (m.images || []).forEach(function (im) { summary.blurryImages += im.blurry ? 1 : 0; summary.brokenImages += im.broken ? 1 : 0; });
        });
        var bundle = scrub({ kind: 'ant-legion-all-pages-scan', version: 2, universe: 'monkeybot-multiplayer',
          capturedAt: new Date().toISOString(), summary: summary, pages: pages,
          note: 'Desktop scan-all: MonkeyBot + MultiPlayer metrics in one bundle. Secrets scrubbed client-side.' });
        await deliver(bundle, say);
      } catch (e) { say('Scan failed: ' + e.message); }
      btn.disabled = false;
    });
    wrap.appendChild(status); wrap.appendChild(btn);
    document.body.appendChild(wrap);
    // Reserve scroll space so the fixed button never covers page controls.
    document.body.style.paddingBottom = 'calc(84px + env(safe-area-inset-bottom))';
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
  window.__scanAllPages = { routes: ROUTES, scrub: scrub };
})();
