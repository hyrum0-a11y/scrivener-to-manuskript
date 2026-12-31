// Service worker, served from /sw.js so it covers the whole site. It keeps only
// the app's own look and the "You're offline" page. Books, job pages and
// downloads are never stored. Everything is network first, so a deploy shows up
// right away; bump VERSION only when the SHELL list changes.
const VERSION = "authortools-v1";
const OFFLINE = "/offline";
const SHELL = [OFFLINE, "/static/style.css", "/static/app.js", "/static/status.js", "/static/upload.js",
  "/static/logo.svg", "/static/icons/icon-192.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(VERSION).then((c) =>
    c.addAll(SHELL.map((u) => new Request(u, { cache: "no-cache" })))));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (k !== VERSION) await caches.delete(k);
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  // Downloads and covers go straight to the browser.
  if (/^\/jobs\/[^/]+\/./.test(url.pathname) || url.pathname.endsWith(".zip")) return;

  if (e.request.mode === "navigate") {
    e.respondWith(fetch(e.request).catch(() => caches.match(OFFLINE)));
  } else if (SHELL.includes(url.pathname)) {
    e.respondWith((async () => {
      try {
        const res = await fetch(e.request);
        if (res.ok) {
          const copy = res.clone();
          e.waitUntil(caches.open(VERSION).then((c) => c.put(url.pathname, copy)));
        }
        return res;
      } catch (err) {
        return (await caches.match(url.pathname)) || Response.error();
      }
    })());
  }
});
