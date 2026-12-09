// Keeps Notebook on the device so it opens at once, with or without signal. Notes themselves are cached by the app.
const CACHE = 'notebook-app-v16', FILES = ['./', './index.html', './manifest.webmanifest', './icon-180.png', './icon-192.png', './icon-512.png'];
self.addEventListener('install', e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES))); self.skipWaiting(); });
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
const isPage = r => r.mode === 'navigate' || /\/(index\.html)?$/.test(new URL(r.url).pathname);
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin) return;
  // the saved copy straight away; the newest version is fetched alongside and used next time
  e.respondWith(caches.open(CACHE).then(async c => {
    const key = isPage(e.request) ? './index.html' : e.request, saved = await c.match(key, { ignoreSearch: true }), before = saved && isPage(e.request) ? saved.clone() : null;
    const net = fetch(e.request, { cache: 'no-cache' }).then(async r => {
      if (r.ok && r.type === 'basic') {
        const fresh = r.clone(); await c.put(key, r.clone());
        if (before) { // tell the open app when the page itself has changed
          const [a, b] = await Promise.all([before.text(), fresh.text()]);
          if (a !== b) await new Promise(ok => setTimeout(ok, 3000)).then(() => self.clients.matchAll({ type: 'window' })).then(cs => cs.forEach(cl => cl.postMessage({ type: 'nb-updated' }))); // once the page has loaded
        }
      }
      return r;
    });
    if (saved) { e.waitUntil(net.catch(() => { })); return saved; }
    return net.catch(() => c.match('./index.html'));
  }));
});
