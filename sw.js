/* Prop Board offline support.
   - The app itself opens instantly from the saved copy and quietly saves the newest version in the background.
   - Data files (*.json, from the GitHub repo or this site) always try the network first; with no signal they fall back to the last saved copy,
     marked with an X-PB-Saved header so the app can say it's offline. */
const CACHE = "pb-v6";   // bump when icons, shell or scoring change
const FONTS = "pb-fonts";   // Archivo + Inter from Google Fonts, kept so the app looks right offline
const SHELL = ["./", "index.html", "nba.html", "manifest.webmanifest", "logo.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE && k !== FONTS).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const req = e.request, url = new URL(req.url);
  if (req.method === "GET" && (url.hostname === "fonts.googleapis.com" || url.hostname === "fonts.gstatic.com")) {
    e.respondWith(caches.open(FONTS).then(c => c.match(req).then(hit => hit || fetch(req).then(r => { if (r.ok || r.type === "opaque") c.put(req, r.clone()); return r; }))));
    return;
  }
  if (req.method === "GET" && url.hostname === "raw.githubusercontent.com" && url.pathname.endsWith(".json")) {
    e.respondWith(dataFirst(req, url, e)); return;                      // data files straight from the GitHub repo
  }
  if (req.method !== "GET" || url.origin !== location.origin) return;   // headshots, logos: browser handles them
  if (url.searchParams.has("check")) return;                            // update checks go straight to the network
  if (url.pathname.endsWith(".json")) { e.respondWith(dataFirst(req, url, e)); return; }
  if (url.pathname.endsWith("nba.html")) { e.respondWith(appFirst(e, "nba.html")); return; }   // the NBA research page
  if (req.mode === "navigate" || url.pathname.endsWith("/") || url.pathname.endsWith("index.html")) { e.respondWith(appFirst(e)); return; }
  e.respondWith(caches.match(req).then(r => r || fetch(req)));
});

async function appFirst(e, page = "index.html") {
  const cache = await caches.open(CACHE);
  const saved = await cache.match(page);
  const fresh = fetch(page, {cache: "no-store"})
    .then(r => r.ok ? cache.put(page, r.clone()).then(() => r) : r).catch(() => null);
  e.waitUntil(fresh);                                                    // let the background refresh finish on iOS
  return saved || (await fresh) || new Response("Offline and nothing saved yet.", {status: 503});
}

function withTimeout(p, ms) { return Promise.race([p, new Promise((_, rej) => setTimeout(() => rej(new Error("timeout")), ms))]); }

async function dataFirst(req, url, e) {
  const cache = await caches.open(CACHE), key = url.pathname;
  try {
    const r = await withTimeout(fetch(req, {cache: "no-cache"}), 8000);   // revalidate: an unchanged file comes back as a quick 304, not a full download
    if (r.ok) { e.waitUntil(cache.put(key, r.clone())); return r; }
    if (r.status === 404) return r;                                      // file doesn't exist yet: not an offline case
    throw new Error("bad status");
  } catch (err) {
    const saved = await cache.match(key);
    if (!saved) return new Response("", {status: 504});
    const h = new Headers(saved.headers); h.set("X-PB-Saved", "1");
    return new Response(await saved.blob(), {status: 200, headers: h});
  }
}
