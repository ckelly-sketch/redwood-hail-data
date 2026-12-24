/* Redwood Doors offline helper: keeps saved map pieces, the app page and its libraries on the phone for weak signal. */
const TILES = 'rwd-tiles-v1', APP = 'rwd-app-v1', MAX = 3000;
function trim(c) { if (Math.random() > 0.02) return; c.keys().then(k => { if (k.length > MAX) k.slice(0, k.length - MAX).forEach(x => c.delete(x)); }); }
self.addEventListener('install', e => { self.skipWaiting(); });
self.addEventListener('activate', e => { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', e => {
  const u = e.request.url;
  if (e.request.method !== 'GET') return;
  if (/server\.arcgisonline\.com\/ArcGIS\/rest\/services\/World_Imagery|tile\.openstreetmap\.org/.test(u)) {
    e.respondWith(caches.open(TILES).then(c => c.match(e.request).then(hit => hit || fetch(e.request).then(r => { c.put(e.request, r.clone()); trim(c); return r; }))));
    return;
  }
  if (/cdnjs\.cloudflare\.com/.test(u)) {
    e.respondWith(caches.open(APP).then(c => c.match(e.request).then(hit => hit || fetch(e.request).then(r => { c.put(e.request, r.clone()); return r; }))));
    return;
  }
  if (e.request.mode === 'navigate' && /\/doors\//.test(u)) {
    e.respondWith(fetch(e.request).then(r => { const cp = r.clone(); caches.open(APP).then(c => c.put('/redwood-hail-data/doors/', cp)); return r; })
      .catch(() => caches.open(APP).then(c => c.match('/redwood-hail-data/doors/'))));
  }
});
