/* LedgerPilot Installable Mobile PWA Service Worker.
 * Security invariant: NEVER cache authenticated API, auth, health, or metrics traffic.
 */
const SHELL_CACHE = "ledgerpilot-shell-v1";
const SHELL_ASSETS = [
  "/",
  "/manifest.webmanifest",
  "/favicon.svg",
  "/favicon-32.png",
  "/icon-192.png",
  "/icon-512.png",
  "/apple-touch-icon.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then((cache) => cache.addAll(SHELL_ASSETS))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.filter((k) => k !== SHELL_CACHE).map((k) => caches.delete(k)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never cache dynamic or authenticated API/auth endpoints.
  if (
    url.pathname.startsWith("/api/") ||
    url.pathname.startsWith("/auth/") ||
    url.pathname.startsWith("/public/") ||
    url.pathname.startsWith("/health/") ||
    url.pathname.startsWith("/metrics")
  ) {
    return;
  }

  // Immutable Vite hashed bundles & icons: cache-first.
  if (
    url.pathname.startsWith("/assets/") ||
    /\.(?:png|svg|ico|woff2?|css|js|webmanifest)$/i.test(url.pathname)
  ) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((resp) => {
          if (resp.ok && resp.type === "basic") {
            const copy = resp.clone();
            void caches.open(SHELL_CACHE).then((c) => c.put(req, copy));
          }
          return resp;
        });
      }),
    );
    return;
  }

  // SPA navigation routes: network-first with cached shell fallback.
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp.ok && resp.type === "basic") {
            const copy = resp.clone();
            void caches.open(SHELL_CACHE).then((c) => c.put("/", copy));
          }
          return resp;
        })
        .catch(async () => (await caches.match("/")) || caches.match(req)),
    );
  }
});
