'use strict';
/* MonkeyBot offline shell. The dashboard controls a live bot, so navigation
   is network-first and /api is never intercepted or cached: a stale control
   surface must never be served as if it were live. Only static assets use
   stale-while-revalidate, and the cached page is an offline fallback only.
   A hard reload (F5 / Ctrl+R / Refresh, see hard-reload.js) navigates with
   ?_mb_reload=<stamp>: that request and any reload/no-cache request bypass
   the shell cache entirely and go to the network. */
const CACHE_NAME = 'monkeybot-shell-v4';
const CACHE_PREFIX = 'monkeybot-shell-';
const APP_SHELL = ['/', '/manifest.webmanifest', '/static/mobile.css', '/static/t-hero.css', '/static/pwa.js', '/static/hard-reload.js', '/static/monkeybot-icon.svg'];
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(APP_SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(key => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME).map(key => caches.delete(key))))
    .then(() => self.clients.claim()));
});
self.addEventListener('message', event => {
  if (!event.data) return;
  if (event.data.type === 'SKIP_WAITING') self.skipWaiting();
  if (event.data.type === 'CLEAR_CACHES') {
    event.waitUntil(caches.keys()
      .then(keys => Promise.all(keys.filter(key => key.startsWith(CACHE_PREFIX)).map(key => caches.delete(key)))));
  }
});
self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname === '/health') return;
  const hardReload = url.searchParams.has('_mb_reload')
    || request.cache === 'reload' || request.cache === 'no-cache' || request.cache === 'no-store';
  if (request.mode === 'navigate') {
    event.respondWith(fetch(request, hardReload ? { cache: 'reload' } : undefined).then(response => {
      /* Only the dashboard is the offline fallback: never cache the
         MultiPlayer view (?view=multiplayer) as if it were '/'. */
      const isDashboard = url.pathname === '/'
        && (url.searchParams.get('view') || '').toLowerCase() !== 'multiplayer';
      if (response.ok && isDashboard) {
        caches.open(CACHE_NAME).then(cache => cache.put('/', response.clone()));
      }
      return response;
    }).catch(async () => (await caches.match('/')) || Response.error()));
    return;
  }
  if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.webmanifest' || url.pathname === '/favicon.png') {
    if (hardReload) {
      event.respondWith(fetch(request, { cache: 'reload' }).then(response => {
        if (response.ok) {
          caches.open(CACHE_NAME).then(cache => cache.put(request, response.clone()));
        }
        return response;
      }).catch(async () => (await caches.match(request)) || Response.error()));
      return;
    }
    event.respondWith(caches.open(CACHE_NAME).then(async cache => {
      const cached = await cache.match(request);
      const refresh = fetch(request).then(response => {
        if (response.ok) cache.put(request, response.clone());
        return response;
      }).catch(() => cached);
      return cached || refresh;
    }));
  }
});
