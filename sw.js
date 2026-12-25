/* Prop Board offline support.
   - Shell assets live in a versioned cache (pb-v10); JSON data lives in a separate stable cache (pb-data)
     so app upgrades never wipe offline data or touch unrelated origin caches.
   - Optional assets are cached individually so a missing icon/manifest can never block SW installation. */
const CACHE = "pb-v10";
const DATA_CACHE = "pb-data";
const FONTS = "pb-fonts";
const CORE_SHELL = ["./", "index.html", "nba.html"];
const OPT_SHELL = ["manifest.webmanifest", "logo.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png"];

self.addEventListener("install", e => {
  e.waitUntil(
    caches.open(CACHE).then(async c => {
      await Promise.all(CORE_SHELL.map(async u => {
        const r = await fetch(u, {cache: "no-store"});
        if (!r.ok) throw new Error("could not save " + u);
        await c.put(u, await plain(r));
      }));
      await Promise.allSettled(OPT_SHELL.map(u => c.add(u)));
    }).then(() => self.skipWaiting())
  );
});
// Browsers refuse to open a page from a response that was redirected (Netlify can redirect nba.html to /nba), so save a plain copy.
async function plain(r) { return r.redirected ? new Response(await r.blob(), {status: 200, headers: {"Content-Type": r.headers.get("Content-Type") || "text/html; charset=utf-8"}}) : r; }
self.addEventListener("activate", e => {
  e.waitUntil(
    caches.keys()
      .then(ks => Promise.all(ks.filter(k => k.startsWith("pb-v") && k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});
self.addEventListener("fetch", e => {
  const req = e.request, url = new URL(req.url);
  if (req.method === "GET" && (url.hostname === "fonts.googleapis.com" || url.hostname === "fonts.gstatic.com")) {
    e.respondWith(caches.open(FONTS).then(c => c.match(req).then(hit => hit || fetch(req).then(r => { if (r.ok || r.type === "opaque") c.put(req, r.clone()); return r; }))));
    return;
  }
  if (req.method === "GET" && url.hostname === "raw.githubusercontent.com" && url.pathname.endsWith(".json")) {
    e.respondWith(dataFirst(req, url, e)); return;
  }
  if (req.method !== "GET" || url.origin !== location.origin) return;
  if (url.searchParams.has("check")) return;
  if (url.pathname.endsWith(".json")) { e.respondWith(dataFirst(req, url, e)); return; }
  if (/\/nba(\.html)?\/?$/.test(url.pathname)) {   // Netlify may shorten nba.html to /nba
    e.respondWith(appFirst(e, "nba.html")); return; }
  if (req.mode === "navigate" || url.pathname.endsWith("/") || url.pathname.endsWith("index.html")) { e.respondWith(appFirst(e)); return; }
  e.respondWith(caches.match(req).then(r => r || fetch(req)));
});

async function appFirst(e, page = "index.html") {
  const cache = await caches.open(CACHE);
  const saved = await cache.match(page);
  const fresh = fetch(page, {cache: "no-store"})
    .then(async r => { if (!r.ok) return r; r = await plain(r); await cache.put(page, r.clone()); return r; }).catch(() => null);
  e.waitUntil(fresh);
  return saved || (await fresh) || new Response("Offline and nothing saved yet.", {status: 503});
}

function withTimeout(p, ms) { return Promise.race([p, new Promise((_, rej) => setTimeout(() => rej(new Error("timeout")), ms))]); }

async function dataFirst(req, url, e) {
  const cache = await caches.open(DATA_CACHE), key = url.pathname;
  try {
    const r = await withTimeout(fetch(req, {cache: "no-cache"}), 8000);
    if (r.ok) { e.waitUntil(cache.put(key, r.clone())); return r; }
    if (r.status === 404) return r;
    throw new Error("bad status");
  } catch (err) {
    const saved = await cache.match(key);
    if (!saved) return new Response("", {status: 504});
    const h = new Headers(saved.headers); h.set("X-PB-Saved", "1");
    return new Response(await saved.blob(), {status: 200, headers: h});
  }
}
