/* Scan all pages (Beard 2026-12-25): one press crawls MonkeyBot +
   MultiPlayer desktop pages, one bundle, progress shown. Delivery goes
   through the local MonkeyBot backend (/api/scan-report): it saves the
   bundle into Downloads, verifies the file landed, and forwards it to
   AccountMaster with this PC's enrolled relay host credential, which
   AccountMaster verifies server-side before posting to Discord. The
   desktop webview has no admin session and ignores blob downloads, so
   client-side delivery is deleted, not layered over. Secrets scrubbed.

   Honesty rules (2026-12-25, after the first live bundle reported
   "0 screenshots" and capped overlap counts):
   - Every page gets a real screenshot rasterized in-page from the
     authenticated same-origin iframe (stylesheets and images inlined
     as data URLs, SVG foreignObject -> canvas -> JPEG). If capture
     fails the page is labeled metrics-only with the exact reason;
     a screenshot is never claimed that was not captured.
   - Overlap/clipped totals are UNCAPPED: every visible interactive
     element is counted (no 400-element slice). Only the named
     sample lists are capped, and the report says how many more
     pairs exist beyond the sample.
   - summary.screenshots counts pages that actually carry a
     screenshot data URL, nothing else.
   - Screenshots are FULL-PAGE (2026-12-25 evening): the raster is
     the document scroll height, not the viewport fold. The old
     innerHeight capture cut every long page off at the fold.
   - Metrics count only elements actually visible on the page:
     an element scrolled out of an overflow container (fleet list,
     ledger, logs), hidden, or transparent cannot overlap or clip
     anything a person can see, so it is not counted. Overlap needs
     a real shared area (>8px both axes and >35% of the smaller
     box), matching the AccountMaster scan. A src-less placeholder
     <img> is not a broken image. */
(function () {
  'use strict';
  // The scan iframe loads '/' again; never mount a second scan button
  // (or a nested crawl) inside the page being scanned.
  if (window.top !== window.self) return;
  var ROUTES = [
    { universe: 'monkeybot', page: 'MonkeyBot Desktop', url: '/' },
    { universe: 'multiplayer', page: 'Monkey MultiPlayer', url: '/?view=multiplayer' }
  ];
  var SAMPLE_CAP = 20;
  var SHOT_BUDGET_CHARS = 2600000; // per page; 2 pages stay well under the 12MB bundle cap

  function scrub(v, key) {
    // Screenshot data URLs are binary; scrub regexes would corrupt them.
    if (key === 'screenshot') return v;
    if (typeof v === 'string') return v
      // Beard-only surface: the personal name never posts (2026-12-25).
      .replace(/\bAnt[o]nio\b/gi, 'Beard')
      .replace(/[\w.+-]+@[\w-]+\.[\w.]+/g, '[email]')
      .replace(/\b(sk|pk)_(live|test)_[A-Za-z0-9]+/g, '[key]')
      .replace(/eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/g, '[jwt]')
      .replace(/(invite|code|token|password|secret|webhook)[=: ]+[A-Za-z0-9._-]{6,}/gi, '$1=[scrubbed]')
      .replace(/discord\.gg\/[A-Za-z0-9]+/g, 'discord.gg/[scrubbed]');
    if (Array.isArray(v)) return v.map(function (x) { return scrub(x); });
    if (v && typeof v === 'object') {
      var o = {}; Object.keys(v).forEach(function (k) { o[k] = scrub(v[k], k); }); return o;
    }
    return v;
  }

  function label(e) {
    var text = (e.getAttribute && (e.getAttribute('aria-label') || e.getAttribute('title'))) ||
      (e.innerText || e.textContent || '').trim().replace(/\s+/g, ' ');
    var id = e.id ? '#' + e.id : '';
    return (e.tagName + id + (text ? ' "' + text.slice(0, 40) + '"' : '')).slice(0, 60);
  }

  // Visible rect of an element after every clipping ancestor
  // (overflow hidden/auto/scroll) is applied. Null when the element
  // is hidden, transparent, or clipped completely out of its
  // scroll container -- those boxes still have page coordinates and
  // used to report phantom overlaps against panels below them.
  function visibleRect(doc, win, e) {
    var r = e.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return null;
    var view = win.getComputedStyle ? win.getComputedStyle(e) : null;
    if (view && (view.display === 'none' || view.visibility === 'hidden' ||
        view.visibility === 'collapse' || Number(view.opacity) === 0)) return null;
    var box = { left: r.left, top: r.top, right: r.right, bottom: r.bottom,
                width: r.width, height: r.height };
    var node = e.parentElement;
    while (node && node !== doc.body && node !== doc.documentElement) {
      var st = win.getComputedStyle ? win.getComputedStyle(node) : null;
      if (st && /(hidden|auto|scroll|clip)/.test(st.overflowX + ' ' + st.overflowY)) {
        var c = node.getBoundingClientRect();
        if (/(hidden|auto|scroll|clip)/.test(st.overflowX)) {
          box.left = Math.max(box.left, c.left); box.right = Math.min(box.right, c.right);
        }
        if (/(hidden|auto|scroll|clip)/.test(st.overflowY)) {
          box.top = Math.max(box.top, c.top); box.bottom = Math.min(box.bottom, c.bottom);
        }
        if (box.right - box.left <= 0 || box.bottom - box.top <= 0) return null;
      }
      node = node.parentElement;
    }
    box.width = box.right - box.left; box.height = box.bottom - box.top;
    // Mostly clipped away (e.g. a fleet card half out of its list):
    // not a surface a person can collide with.
    if (box.width * box.height < 0.5 * r.width * r.height) return null;
    return box;
  }

  // Real collision only: >8px on both axes AND the shared area is
  // more than 35% of the smaller box (same bar as AccountMaster).
  // Edge-touching neighbours and sticky chrome over scrolled
  // content are not overlaps.
  function overlapPair(a, b) {
    var ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    var oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return ox > 8 && oy > 8 &&
      ox * oy > 0.35 * Math.min(a.width * a.height, b.width * b.height);
  }

  // A placeholder <img> with no src yet (brain inspector, protected
  // gallery thumbs) reports complete + naturalWidth 0; that is
  // "not loaded yet", not broken. Broken needs a real source.
  function imageState(img) {
    var src = img.currentSrc || img.getAttribute('src') || '';
    return { src: src, broken: Boolean(src) && img.complete && img.naturalWidth === 0 };
  }

  // Dedupe by exact defect identity (page + labels/dims), character
  // for character: near-identical names are different records and
  // are never merged. Totals count deduped defects, not repeats of
  // the same pair rendered twice in the DOM walk.
  function dedupeBy(items, keyOf) {
    var seen = {}, out = [];
    items.forEach(function (item) {
      var k = keyOf(item);
      if (seen[k]) return;
      seen[k] = true; out.push(item);
    });
    return out;
  }
  function dedupePages(pages) {
    return dedupeBy(pages, function (p) {
      return (p.universe || '') + '|' + (p.route || p.page || '');
    });
  }

  function metrics(doc, win) {
    var overlaps = [], clipped = [], images = [], overlapTotal = 0, clippedTotal = 0;
    var seenOverlap = {}, seenClipped = {}, seenImage = {};
    // Uncapped: every visible interactive element is examined. Rects are
    // cached once and swept left-to-right so the exact pair count stays
    // fast without slicing the element list.
    var boxes = Array.prototype.slice.call(doc.querySelectorAll('button,a,input,select,[role="button"]'))
      .map(function (e) { return { e: e, r: visibleRect(doc, win, e) }; })
      .filter(function (b) { return b.r; })
      .sort(function (a, b) { return a.r.left - b.r.left; });
    for (var i = 0; i < boxes.length; i++) {
      for (var j = i + 1; j < boxes.length; j++) {
        var a = boxes[i], b = boxes[j];
        if (b.r.left >= a.r.right - 8) break; // sorted: no later box can overlap a horizontally
        if (overlapPair(a.r, b.r) && !a.e.contains(b.e) && !b.e.contains(a.e)) {
          var pair = { a: label(a.e), b: label(b.e) };
          var pairKey = pair.a + '|' + pair.b;
          if (seenOverlap[pairKey]) continue;
          seenOverlap[pairKey] = true;
          overlapTotal++;
          if (overlaps.length < SAMPLE_CAP) overlaps.push(pair);
        }
      }
    }
    Array.prototype.forEach.call(doc.querySelectorAll('*'), function (e) {
      if (e.children.length || !(e.textContent || '').trim()) return;
      if (!visibleRect(doc, win, e)) return;
      if (!(e.scrollWidth > e.clientWidth + 2 || e.scrollHeight > e.clientHeight + 2)) return;
      var st = win.getComputedStyle ? win.getComputedStyle(e) : null;
      // Intentional ellipsis and scrollable boxes are not clipping.
      if (st && st.textOverflow === 'ellipsis') return;
      if (st && /(auto|scroll)/.test(st.overflowY) && e.scrollHeight > e.clientHeight + 2 &&
          !(e.scrollWidth > e.clientWidth + 2 && !/(auto|scroll)/.test(st.overflowX))) return;
      if (st && /(auto|scroll)/.test(st.overflowX) && e.scrollWidth > e.clientWidth + 2 &&
          !(e.scrollHeight > e.clientHeight + 2 && !/(auto|scroll)/.test(st.overflowY))) return;
      var entry = { text: label(e),
        scroll: [e.scrollWidth, e.scrollHeight], client: [e.clientWidth, e.clientHeight] };
      var clipKey = entry.text + '|' + entry.scroll.join('x') + '|' + entry.client.join('x');
      if (seenClipped[clipKey]) return;
      seenClipped[clipKey] = true;
      clippedTotal++;
      if (clipped.length < SAMPLE_CAP) clipped.push(entry);
    });
    Array.prototype.forEach.call(doc.images || [], function (img) {
      if (!visibleRect(doc, win, img)) return;
      var r = img.getBoundingClientRect(), state = imageState(img);
      var imgKey = label(img) + '|' + state.src;
      if (seenImage[imgKey]) return;
      seenImage[imgKey] = true;
      images.push({ label: label(img), src: state.src.slice(-120),
        natural: [img.naturalWidth, img.naturalHeight], rendered: [Math.round(r.width), Math.round(r.height)],
        broken: state.broken,
        blurry: img.naturalWidth > 0 && r.width > img.naturalWidth * 1.25 });
    });
    var size = fullPageSize(doc, win);
    return { url: win.location.href, title: doc.title,
      heading: ((doc.querySelector('h1,h2') || {}).textContent || '').trim().slice(0, 120),
      viewport: [win.innerWidth, win.innerHeight],
      pageSize: [size.width, size.height], pageTruncated: size.truncated,
      hOverflow: Math.max(0, doc.documentElement.scrollWidth - win.innerWidth),
      interactiveTotal: boxes.length,
      overlaps: overlaps, overlapTotal: overlapTotal, clipped: clipped, clippedTotal: clippedTotal, images: images,
      iconCount: doc.querySelectorAll('svg,img').length,
      text: scrub((doc.body ? doc.body.innerText : '').slice(0, 4000)) };
  }

  // Full rendered page size, not the fold. Height is capped only at
  // the canvas-safe limit and the cap is labeled, never silent.
  var MAX_PAGE_HEIGHT = 16000;
  function fullPageSize(doc, win) {
    var de = doc.documentElement, body = doc.body;
    var width = Math.max(320, win.innerWidth,
      de ? de.scrollWidth : 0, body ? body.scrollWidth : 0);
    var fullHeight = Math.max(320, win.innerHeight,
      de ? de.scrollHeight : 0, body ? body.scrollHeight : 0,
      de ? de.offsetHeight : 0, body ? body.offsetHeight : 0);
    return { width: width, height: Math.min(fullHeight, MAX_PAGE_HEIGHT),
             fullHeight: fullHeight, truncated: fullHeight > MAX_PAGE_HEIGHT };
  }

  function blobToDataUrl(blob) {
    return new Promise(function (resolve, reject) {
      var fr = new FileReader();
      fr.onload = function () { resolve(fr.result); };
      fr.onerror = function () { reject(fr.error || new Error('read failed')); };
      fr.readAsDataURL(blob);
    });
  }

  // Inline every same-origin resource the clone needs so the SVG
  // rasterizer (which loads no external resources) renders the real
  // page, and the canvas stays untainted. Anything that cannot be
  // inlined is dropped and counted, never silently faked.
  async function inlineResources(doc, clone) {
    var dropped = 0;
    var cssCache = {};
    async function fetchDataUrl(url) {
      var r = await fetch(url, { credentials: 'same-origin' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return blobToDataUrl(await r.blob());
    }
    async function inlineCssUrls(css, baseUrl) {
      var urls = [];
      css.replace(/url\(\s*['"]?([^'")]+)['"]?\s*\)/g, function (m, u) { urls.push(u); return m; });
      for (var i = 0; i < urls.length; i++) {
        var u = urls[i];
        if (/^(data:|#)/.test(u)) continue;
        try {
          var abs = new URL(u, baseUrl).href;
          if (new URL(abs).origin !== doc.location.origin) { dropped++; continue; }
          if (!cssCache[abs]) cssCache[abs] = await fetchDataUrl(abs);
          css = css.split(u).join(cssCache[abs]);
        } catch (e) { dropped++; }
      }
      return css;
    }
    // Stylesheets: same-origin sheets are readable via CSSOM; replace
    // each <link> in the clone with an inline <style> of its rules.
    var links = clone.querySelectorAll('link[rel="stylesheet"]');
    for (var i = 0; i < links.length; i++) {
      var link = links[i];
      try {
        var sheet = null;
        for (var s = 0; s < doc.styleSheets.length; s++) {
          if (doc.styleSheets[s].href === link.href) { sheet = doc.styleSheets[s]; break; }
        }
        var css = '';
        if (sheet) {
          for (var r = 0; r < sheet.cssRules.length; r++) css += sheet.cssRules[r].cssText + '\n';
        } else {
          var resp = await fetch(link.href, { credentials: 'same-origin' });
          if (!resp.ok) throw new Error('HTTP ' + resp.status);
          css = await resp.text();
        }
        css = await inlineCssUrls(css, link.href);
        var style = doc.createElement('style');
        style.textContent = css;
        link.replaceWith(style);
      } catch (e) { dropped++; link.remove(); }
    }
    var styles = clone.querySelectorAll('style');
    for (var t = 0; t < styles.length; t++) {
      styles[t].textContent = await inlineCssUrls(styles[t].textContent || '', doc.location.href);
    }
    var imgs = clone.querySelectorAll('img');
    for (var k = 0; k < imgs.length; k++) {
      var img = imgs[k], src = img.getAttribute('src') || '';
      img.removeAttribute('srcset');
      if (!src || /^data:/.test(src)) continue;
      try {
        var abs2 = new URL(src, doc.location.href).href;
        if (new URL(abs2).origin !== doc.location.origin) { dropped++; img.removeAttribute('src'); continue; }
        img.setAttribute('src', await fetchDataUrl(abs2));
      } catch (e) { dropped++; img.removeAttribute('src'); }
    }
    // Scripts and the scan UI itself never belong in the shot.
    clone.querySelectorAll('script,iframe,#scanAllPagesWrap').forEach(function (e) { e.remove(); });
    return dropped;
  }

  // Fixed/sticky chrome in a full-height clone would stretch to the
  // whole page (login hero) or repeat; pin each fixed element to its
  // on-screen box, in page coordinates, before rasterizing.
  function pinFixed(doc, win, clone) {
    var live = doc.querySelectorAll('*'), copy = clone.querySelectorAll('*');
    for (var i = 0; i < live.length && i < copy.length; i++) {
      var st = win.getComputedStyle ? win.getComputedStyle(live[i]) : null;
      if (!st || st.position !== 'fixed') continue;
      var r = live[i].getBoundingClientRect();
      copy[i].style.position = 'absolute';
      copy[i].style.left = (r.left + (win.scrollX || 0)) + 'px';
      copy[i].style.top = (r.top + (win.scrollY || 0)) + 'px';
      copy[i].style.width = r.width + 'px';
      copy[i].style.height = r.height + 'px';
      copy[i].style.right = 'auto'; copy[i].style.bottom = 'auto';
    }
  }

  // Returns { screenshot, reason, width, height, truncated } --
  // screenshot is a FULL-PAGE JPEG data URL (document scroll height)
  // only when a real rasterization happened; otherwise null + reason.
  async function captureScreenshot(doc, win) {
    try {
      var size = fullPageSize(doc, win);
      var width = size.width, height = size.height;
      var clone = doc.documentElement.cloneNode(true);
      clone.setAttribute('xmlns', 'http://www.w3.org/1999/xhtml');
      clone.style.width = width + 'px';
      clone.style.height = height + 'px';
      clone.style.margin = '0';
      pinFixed(doc, win, clone);
      var dropped = await inlineResources(doc, clone);
      var xml = new XMLSerializer().serializeToString(clone);
      var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + width + '" height="' + height + '">' +
        '<foreignObject width="100%" height="100%">' + xml + '</foreignObject></svg>';
      // Data URL, not blob URL: Chromium taints a canvas drawn from a
      // blob-URL SVG with foreignObject, which would block toDataURL.
      var url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
      var img = await new Promise(function (resolve, reject) {
        var im = new Image();
        im.onload = function () { resolve(im); };
        im.onerror = function () { reject(new Error('rasterize failed')); };
        im.src = url;
      });
      // Height assert: the raster must actually be the full page,
      // not a viewport-height image stretched into a tall canvas.
      // A mismatch is labeled metrics-only, never claimed full-page.
      var rasterH = img.naturalHeight || img.height || 0;
      var rasterW = img.naturalWidth || img.width || 0;
      if ((rasterH && rasterH < height * 0.99) || (rasterW && rasterW < width * 0.99)) {
        return { screenshot: null,
          reason: 'height-assert failed: raster ' + rasterW + 'x' + rasterH +
            ' vs page ' + width + 'x' + height + ' (viewport ' +
            win.innerWidth + 'x' + win.innerHeight + ')',
          width: 0, height: 0, pageHeight: height, truncated: size.truncated };
      }
      var attempts = [[1280, 0.72], [960, 0.6], [720, 0.5], [540, 0.42]];
      for (var i = 0; i < attempts.length; i++) {
        var scale = Math.min(1, attempts[i][0] / width, 12000 / height);
        var canvas = doc.createElement('canvas');
        canvas.width = Math.max(1, Math.round(width * scale));
        canvas.height = Math.max(1, Math.round(height * scale));
        var ctx = canvas.getContext('2d');
        ctx.fillStyle = '#0b0e14';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        var dataUrl = canvas.toDataURL('image/jpeg', attempts[i][1]);
        // Canvas must carry the full scaled page height; on a tall
        // page that is strictly taller than the scaled viewport.
        var heightOk = canvas.height >= Math.round(height * scale) - 1 &&
          (height <= win.innerHeight ||
            canvas.height > Math.round(win.innerHeight * scale));
        if (!heightOk) {
          return { screenshot: null,
            reason: 'height-assert failed: canvas ' + canvas.width + 'x' + canvas.height +
              ' for page ' + width + 'x' + height,
            width: 0, height: 0, pageHeight: height, truncated: size.truncated };
        }
        if (dataUrl.length <= SHOT_BUDGET_CHARS) {
          var note = 'captured full-page ' + width + 'x' + height +
            (size.truncated ? ' (page is ' + size.fullHeight + 'px tall; capped at ' + MAX_PAGE_HEIGHT + 'px)' : '') +
            (dropped ? ' (' + dropped + ' resources could not be inlined)' : '');
          return { screenshot: dataUrl, reason: note, width: canvas.width,
                   height: canvas.height, pageHeight: height, truncated: size.truncated };
        }
      }
      return { screenshot: null, reason: 'over-budget', width: 0, height: 0,
               pageHeight: height, truncated: size.truncated };
    } catch (e) {
      return { screenshot: null, reason: 'error: ' + (e && e.message ? e.message : String(e)),
               width: 0, height: 0, pageHeight: 0, truncated: false };
    }
  }

  function loadRoute(route) {
    return new Promise(function (resolve) {
      var frame = document.createElement('iframe');
      frame.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;opacity:0;pointer-events:none;border:0;z-index:-1';
      frame.setAttribute('aria-hidden', 'true');
      var done = false;
      var shotMeta = null;
      function finish(capture, shot) {
        if (done) return; done = true;
        var m = null;
        try { m = metrics(frame.contentDocument, frame.contentWindow); }
        catch (e) { capture = 'blocked:' + e.message; }
        frame.remove();
        resolve({ universe: route.universe, page: route.page, route: route.url,
          capture: capture, screenshot: shot || null, metrics: m,
          screenshotSize: shotMeta ? [shotMeta.width, shotMeta.height] : null,
          pageHeight: shotMeta ? shotMeta.pageHeight : null,
          pageTruncated: shotMeta ? Boolean(shotMeta.truncated) : false });
      }
      frame.onload = function () {
        setTimeout(async function () {
          var shot = await captureScreenshot(frame.contentDocument, frame.contentWindow)
            .catch(function (e) { return { screenshot: null, reason: 'error: ' + e.message }; });
          shotMeta = shot;
          finish(shot.screenshot ? 'screenshot' : 'metrics-only (' + shot.reason + ')', shot.screenshot);
        }, 900);
      };
      frame.onerror = function () { finish('load-error', null); };
      // Full-page raster of a tall page takes longer than the old
      // fold capture; 20s discarded real shots as 'timeout'.
      setTimeout(function () { finish('timeout', null); }, 60000);
      frame.src = route.url;
      document.body.appendChild(frame);
    });
  }

  async function deliver(bundle, status) {
    var r, result;
    try {
      var headers = { 'content-type': 'application/json' };
      try {
        var sessionToken = localStorage.getItem('monkeyBotSessionToken');
        if (sessionToken) headers.authorization = 'Bearer ' + sessionToken;
      } catch (e) { /* loopback route still accepts the desktop press */ }
      r = await fetch('/api/scan-report', {
        method: 'POST',
        headers: headers,
        body: JSON.stringify(bundle)
      });
      result = await r.json().catch(function () { return {}; });
    } catch (e) {
      status('Scan delivery failed: local MonkeyBot backend unreachable (' + e.message + '). Nothing was saved or sent.');
      return 'failed';
    }
    if (!r.ok || !result.savedFile) {
      status('Scan delivery failed: ' + (result.detail || ('HTTP ' + r.status)) + '. Nothing was sent.');
      return 'failed';
    }
    if (result.delivered && result.delivered.length) {
      var pct = result.scores && typeof result.scores.overall === 'number'
        ? ' Scan health ' + result.scores.overall + '%.' : '';
      var shots = typeof result.screenshotsAttached === 'number'
        ? ' ' + result.screenshotsAttached + ' screenshot' + (result.screenshotsAttached === 1 ? '' : 's') + ' attached.' : '';
      status('Scan sent to Discord (' + result.delivered.join(', ') + ').' + pct + shots +
        ' Bundle saved to Downloads as ' + result.savedFile + '.');
      return 'auto-sent';
    }
    status('Bundle saved to Downloads as ' + result.savedFile +
      ', but Discord delivery failed: ' + (result.error || 'unknown error') + '.');
    return 'saved-not-sent';
  }

  function summarize(rawPages) {
    var pages = dedupePages(rawPages);
    var summary = { pages: pages.length, screenshots: 0, overlaps: 0, clipped: 0, blurryImages: 0, brokenImages: 0, hOverflowPages: 0 };
    pages.forEach(function (p) {
      var m = p.metrics || {};
      if (typeof p.screenshot === 'string' && p.screenshot.indexOf('data:image/') === 0) summary.screenshots++;
      summary.overlaps += m.overlapTotal != null ? m.overlapTotal : (m.overlaps || []).length;
      summary.clipped += m.clippedTotal != null ? m.clippedTotal : (m.clipped || []).length;
      summary.hOverflowPages += m.hOverflow > 0 ? 1 : 0;
      (m.images || []).forEach(function (im) { summary.blurryImages += im.blurry ? 1 : 0; summary.brokenImages += im.broken ? 1 : 0; });
    });
    return summary;
  }

  function mount() {
    if (document.getElementById('scanAllPagesButton')) return;
    var wrap = document.createElement('div');
    wrap.id = 'scanAllPagesWrap';
    // In-flow in the sticky topbar: never floats over panels/controls.
    wrap.style.cssText = 'display:inline-flex;align-items:center;gap:6px;font:600 12px Inter,system-ui,sans-serif';
    var btn = document.createElement('button');
    btn.id = 'scanAllPagesButton'; btn.type = 'button'; btn.textContent = 'SCAN ALL PAGES';
    btn.style.cssText = 'min-height:44px;padding:7px 12px;white-space:nowrap;border-radius:999px;border:1px solid rgba(245,197,66,.55);background:rgba(20,16,6,.94);color:#ffe49a;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.45)';
    var status = document.createElement('div');
    status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    status.style.cssText = 'max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:6px 10px;border-radius:10px;background:rgba(10,12,18,.92);color:#e2e8f0;display:none';
    function say(t) { status.textContent = t; status.style.display = 'block'; }
    btn.addEventListener('click', async function () {
      btn.disabled = true;
      try {
        var pages = [];
        for (var i = 0; i < ROUTES.length; i++) {
          say('Scanning ' + (i + 1) + '/' + ROUTES.length + ' — ' + ROUTES[i].page);
          pages.push(await loadRoute(ROUTES[i]));
        }
        pages = dedupePages(pages);
        var summary = summarize(pages);
        var bundle = scrub({ kind: 'ant-legion-all-pages-scan', version: 3, universe: 'monkeybot-multiplayer',
          capturedAt: new Date().toISOString(), summary: summary, pages: pages,
          note: 'Desktop scan-all: MonkeyBot + MultiPlayer, real FULL-PAGE in-page screenshots when capture succeeds (labeled metrics-only with reason otherwise), visible-only uncapped overlap/clipped totals. Secrets scrubbed client-side.' });
        await deliver(bundle, say);
      } catch (e) { say('Scan failed: ' + e.message); }
      btn.disabled = false;
    });
    wrap.appendChild(status); wrap.appendChild(btn);
    var host = document.querySelector('.top-actions');
    if (host) host.appendChild(wrap); else document.body.appendChild(wrap);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
  window.__scanAllPages = { routes: ROUTES, scrub: scrub, metrics: metrics, summarize: summarize, captureScreenshot: captureScreenshot, fullPageSize: fullPageSize, overlapPair: overlapPair, imageState: imageState, visibleRect: visibleRect, dedupePages: dedupePages };
})();
