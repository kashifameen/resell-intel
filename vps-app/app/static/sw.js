// The service worker: keeps the app's own scripts, styles, fonts and icons on the phone, and shows a page when there is no
// connection. Deals, prices and anything that belongs to an account are never kept: they always come from the server.
const VERSION = '__VERSION__';
const SHELL = ['__SHELL__'];
const CACHE = 'resell-intel-' + VERSION;

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(names.filter((n) => n.startsWith('resell-intel-') && n !== CACHE).map((n) => caches.delete(n))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request, url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => caches.match('/offline').then((page) => page || Response.error())));
    return;
  }
  if (!url.pathname.startsWith('/static/')) return;
  event.respondWith(
    caches.match(request).then((kept) => kept || fetch(request).then((reply) => {
      // an address with ?v= never changes what it holds
      if (reply.ok && (url.searchParams.has('v') || url.pathname.startsWith('/static/fonts/'))) {
        const copy = reply.clone();
        event.waitUntil(caches.open(CACHE).then((cache) => cache.put(request, copy)));
      }
      return reply;
    }))
  );
});
