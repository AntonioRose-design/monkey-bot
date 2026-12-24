(() => {
  'use strict';
  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault();
    window.__monkeybotInstallPrompt = event;
  });
  window.addEventListener('appinstalled', () => { window.__monkeybotInstallPrompt = null; });
  if ('serviceWorker' in navigator && window.isSecureContext) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js', { scope: '/', updateViaCache: 'none' }).catch(() => {});
    }, { once: true });
  }
})();
