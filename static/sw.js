// Network-only: confidential inventory data is never cached by the service worker.
const OFFLINE_HTML = `<!doctype html>
<html lang="pt-MZ">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <meta name="theme-color" content="#123d35">
    <title>Stokly — Sem ligação</title>
    <style>
      body {
        margin: 0;
        min-height: 100dvh;
        display: grid;
        place-items: center;
        padding: 24px;
        font-family: Inter, system-ui, -apple-system, sans-serif;
        background: #f4f6f3;
        color: #192e29;
      }
      .box {
        max-width: 380px;
        width: 100%;
        background: #fff;
        border: 1px solid #dfe7e1;
        border-radius: 14px;
        padding: 24px;
        text-align: center;
      }
      h1 { margin: 0 0 8px; font-size: 1.25rem; color: #123d35; }
      p { margin: 0 0 18px; color: #697c75; line-height: 1.5; }
      button {
        width: 100%;
        min-height: 44px;
        border: 0;
        border-radius: 10px;
        background: #176b58;
        color: #fff;
        font-weight: 650;
        font-size: 0.95rem;
        cursor: pointer;
      }
    </style>
  </head>
  <body>
    <div class="box">
      <h1>Sem ligação à internet</h1>
      <p>O Stokly precisa de internet para sincronizar o stock em segurança.</p>
      <button type="button" onclick="location.reload()">Tentar novamente</button>
    </div>
  </body>
</html>`;

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(keys.map((k) => caches.delete(k)));
      await self.clients.claim();
    })()
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.mode !== "navigate") {
    return;
  }

  event.respondWith(
    fetch(request).catch(
      () =>
        new Response(OFFLINE_HTML, {
          status: 503,
          statusText: "Service Unavailable",
          headers: {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-store",
          },
        })
    )
  );
});