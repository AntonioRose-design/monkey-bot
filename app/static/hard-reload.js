(() => {
  'use strict';
  /* Hard reload for every MonkeyBot view (dashboard + MultiPlayer).
     The desktop shell is a webview with no browser chrome, so F5 / Ctrl+R
     do nothing there and a plain reload can pair fresh HTML with stale
     cached JS/CSS/service-worker shell after a pull. This intercepts the
     usual reload keys and the top-bar Refresh button, clears the
     service-worker caches, unregisters the worker (pwa.js re-registers
     the fresh one on the next load), and navigates to a cache-busted URL
     that preserves the current view (e.g. ?view=multiplayer). */
  const BUST_PARAM = '_mb_reload';
  const CACHE_PREFIX = 'monkeybot-shell-';
  const CLEAR_TIMEOUT_MS = 900;
  let reloading = false;

  function isHardReloadKey(event) {
    if (!event || event.altKey) return false;
    const key = String(event.key || '');
    if (key === 'F5' || event.keyCode === 116) return true;
    const modifier = event.ctrlKey || event.metaKey;
    return Boolean(modifier && (key.toLowerCase() === 'r' || event.keyCode === 82));
  }

  function cacheBustUrl(href, stamp) {
    const url = new URL(href);
    url.searchParams.set(BUST_PARAM, String(stamp));
    return url.toString();
  }

  function withTimeout(promise, ms) {
    return Promise.race([
      Promise.resolve(promise).catch(() => {}),
      new Promise(resolve => setTimeout(resolve, ms)),
    ]);
  }

  async function clearShellCaches(win) {
    const jobs = [];
    if (win.caches && typeof win.caches.keys === 'function') {
      jobs.push(win.caches.keys().then(keys => Promise.all(
        keys.filter(key => String(key).startsWith(CACHE_PREFIX))
          .map(key => win.caches.delete(key)),
      )));
    }
    const nav = win.navigator || {};
    if (nav.serviceWorker && typeof nav.serviceWorker.getRegistrations === 'function') {
      jobs.push(nav.serviceWorker.getRegistrations().then(registrations => Promise.all(
        registrations.map(registration => registration.unregister()),
      )));
    }
    await withTimeout(Promise.all(jobs), CLEAR_TIMEOUT_MS);
  }

  async function hardReload(win) {
    const target = win || window;
    if (reloading) return false;
    reloading = true;
    try {
      await clearShellCaches(target);
    } catch (error) {
      /* Cache clearing must never block the reload itself. */
    }
    target.location.replace(cacheBustUrl(target.location.href, Date.now()));
    return true;
  }

  function stripBustParam(win) {
    try {
      const url = new URL(win.location.href);
      if (!url.searchParams.has(BUST_PARAM)) return;
      url.searchParams.delete(BUST_PARAM);
      win.history.replaceState(win.history.state, '', url.toString());
    } catch (error) {
      /* A leftover bust param is harmless; never break page load. */
    }
  }

  function wire(win, doc) {
    stripBustParam(win);
    doc.addEventListener('keydown', event => {
      if (event.repeat || !isHardReloadKey(event)) return;
      event.preventDefault();
      hardReload(win);
    }, true);
    doc.addEventListener('click', event => {
      const button = event.target && typeof event.target.closest === 'function'
        ? event.target.closest('[data-hard-reload]')
        : null;
      if (!button) return;
      event.preventDefault();
      event.stopPropagation();
      hardReload(win);
    }, true);
  }

  const api = { BUST_PARAM, isHardReloadKey, cacheBustUrl, clearShellCaches, hardReload, stripBustParam, wire };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined' && typeof document !== 'undefined') {
    window.monkeybotHardReload = () => hardReload(window);
    wire(window, document);
  }
})();
