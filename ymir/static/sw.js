// Ymir service worker: only here so a phone offers "Install app". It caches nothing and never answers a request
// itself, so the page always comes fresh from your server.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
