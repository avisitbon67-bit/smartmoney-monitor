// SmartMoney Monitor service worker. Works at the site root (bot on a computer) and under a
// sub-path (GitHub Pages: /<repo>/). The app shell opens offline, and the last data received stays
// viewable (marked as cached) when the bot or the network is unreachable.
const SHELL = "smm-shell-v10", DATA = "smm-data-v10";
const BASE = new URL("./", self.registration.scope);
const u = p => new URL(p, BASE).href;
const SHELL_FILES = ["./", "static/manifest.webmanifest", "static/icon-192.png", "static/icon-512.png"].map(u);
const isData = url => url.pathname.includes("/api/") ||
  (url.pathname.endsWith(".json") && !url.pathname.includes("/static/"));

self.addEventListener("install", e => {
  e.waitUntil(caches.open(SHELL).then(c => c.addAll(SHELL_FILES)).catch(() => {}).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== SHELL && k !== DATA).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || !url.href.startsWith(BASE.href)) return;
  if (isData(url)) {                         // network first, last good copy as fallback
    const key = url.origin + url.pathname;
    e.respondWith(fetch(e.request).then(r => {
      if (r.ok) { const copy = r.clone(); caches.open(DATA).then(c => c.put(key, copy)); }
      return r;
    }).catch(() => caches.open(DATA).then(c => c.match(key)).then(r => {
      if (!r) return new Response(JSON.stringify({offline: true}), {status: 503, headers: {"Content-Type": "application/json"}});
      const h = new Headers(r.headers); h.set("X-SMM-Cached", "1");
      return r.blob().then(b => new Response(b, {status: 200, headers: h}));
    })));
    return;
  }
  const page = e.request.mode === "navigate";
  const key = page ? u("./") : e.request;
  e.respondWith(fetch(page ? new Request(e.request.url, {cache: "no-cache", credentials: "same-origin"}) : e.request).then(r => {   // shell: network first (revalidated), cache for offline
    if (r.ok && r.type === "basic" && !r.redirected) { const copy = r.clone(); caches.open(SHELL).then(c => c.put(key, copy)); }
    return r;
  }).catch(() => caches.match(key)));
});
