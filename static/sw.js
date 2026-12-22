// Network-only: confidential inventory data is never cached by the service worker.
self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.mode !== "navigate") {
    return;
  }

  event.respondWith(
    fetch(request).catch(
      () =>
        new Response(
          "Stokly precisa de internet para sincronizar o stock.",
          {
            status: 503,
            statusText: "Service Unavailable",
            headers: {
              "Content-Type": "text/plain; charset=utf-8",
              "Cache-Control": "no-store",
            },
          }
        )
    )
  );
});