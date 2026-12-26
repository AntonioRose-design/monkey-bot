(() => {
  'use strict';
  /* Auto-update watcher — iPhone/Android PWA, web and desktop webviews
     (Beard standing rule, 2026-12-25: no platform left behind the
     browser). Polls the shared /api/build-info; when the build changes
     under an open page it purges shell caches, updates the service
     worker and reloads exactly once for that build. Where a surface
     has no build display of its own, a passive (non-button) build
     label is shown so any screenshot proves which build is running.
     It is never a second What's New entry: each universe surface has
     exactly one What's New control. Native store builds do not exist —
     this is the real PWA/web update path, not a store claim. */
  const BUILD_URL = '/api/build-info';
  const POLL_MS = 60 * 1000;
  const STORAGE_KEY = 'monkeybot-build-id';
  const RELOAD_KEY = 'monkeybot-reloaded-for-build';
  let currentBuild = null;
  let reloading = false;

  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault();
    window.__monkeybotInstallPrompt = event;
  });
  window.addEventListener('appinstalled', () => { window.__monkeybotInstallPrompt = null; });

  function buildLabel(info) {
    if (!info) return 'Build …';
    const id = info.runningBuildId || info.buildId || '';
    if (info.stamp && info.stamp !== 'unknown' && id) {
      return `${info.stamp} · ${info.universe || 'monkeybot'} ${id}`;
    }
    return id ? `Build ${id}` : `MonkeyBot v${info.version || '—'}`;
  }

  function showChip(info) {
    // MonkeyBot already shows its build in the top bar (#buildHash);
    // a second floating Build label there was a duplicate old-style
    // What's New button. Only surfaces without a build display
    // (Monkey MultiPlayer) get the passive label, and it is a plain
    // span: no click handler, no What's New wording.
    if (document.getElementById('buildHash')) return;
    let chip = document.getElementById('monkeybot-build-chip');
    if (!chip) {
      chip = document.createElement('span');
      chip.id = 'monkeybot-build-chip';
      chip.setAttribute('aria-label', 'Running build');
      Object.assign(chip.style, {
        position: 'fixed', left: '10px', zIndex: '2147483000',
        bottom: 'calc(54px + env(safe-area-inset-bottom, 0px))',
        padding: '5px 10px', borderRadius: '999px',
        border: '1px solid rgba(250,204,21,.45)', background: 'rgba(12,16,23,.88)',
        color: '#fde68a', font: '700 11px system-ui,sans-serif',
      });
      document.body.appendChild(chip);
    }
    chip.textContent = buildLabel(info);
    chip.dataset.buildId = (info && (info.runningBuildId || info.buildId)) || '';
    chip.dataset.stamp = (info && info.stamp) || '';
  }

  async function purgeAndReload(buildId) {
    if (reloading) return;
    try {
      if (sessionStorage.getItem(RELOAD_KEY) === buildId) return;
      sessionStorage.setItem(RELOAD_KEY, buildId);
    } catch (error) { /* storage unavailable: still reload once via flag */ }
    reloading = true;
    try {
      if ('caches' in window) {
        const keys = await caches.keys();
        await Promise.all(keys
          .filter(key => key.startsWith('monkeybot-shell-'))
          .map(key => caches.delete(key)));
      }
      if ('serviceWorker' in navigator) {
        const registration = await navigator.serviceWorker.getRegistration('/');
        if (registration) {
          if (registration.active) registration.active.postMessage({ type: 'CLEAR_CACHES' });
          await registration.update().catch(() => {});
        }
      }
    } catch (error) { /* cache purge must never block the update reload */ }
    const url = new URL(window.location.href);
    url.searchParams.set('v', buildId);
    window.location.replace(url.toString());
  }

  async function checkBuild() {
    let info = null;
    try {
      const response = await fetch(BUILD_URL, { cache: 'no-store', credentials: 'same-origin' });
      if (response.ok) info = await response.json();
    } catch (error) { return; }
    if (!info) return;
    showChip(info);
    const buildId = info.buildId ? `${info.stamp || 'unknown'}+${info.buildId}` : '';
    if (!buildId || buildId.endsWith('+unknown')) return;
    let stored = null;
    try { stored = localStorage.getItem(STORAGE_KEY); } catch (error) {}
    if (currentBuild === null) {
      currentBuild = buildId;
      try { localStorage.setItem(STORAGE_KEY, buildId); } catch (error) {}
      if (stored && stored !== buildId) purgeAndReload(buildId);
      return;
    }
    if (buildId !== currentBuild) {
      currentBuild = buildId;
      try { localStorage.setItem(STORAGE_KEY, buildId); } catch (error) {}
      purgeAndReload(buildId);
    }
  }

  if ('serviceWorker' in navigator && window.isSecureContext) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js', { scope: '/', updateViaCache: 'none' })
        .then(registration => {
          registration.update().catch(() => {});
          window.setInterval(() => registration.update().catch(() => {}), POLL_MS);
        })
        .catch(() => {});
    }, { once: true });
  }
  window.addEventListener('load', () => { checkBuild(); }, { once: true });
  window.setInterval(checkBuild, POLL_MS);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') checkBuild();
  });
  window.addEventListener('online', checkBuild);
  window.__monkeybotCheckBuild = checkBuild;
})();
