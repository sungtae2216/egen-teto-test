/* 리뷰헌터 PRO 서비스워커 — 앱 껍데기만 캐시, 데이터/버전은 항상 네트워크 우선 */
const CACHE = "rhpro-v1.4.0";
const ASSETS = ["./", "./index.html", "./manifest.webmanifest", "./version.json",
                "./icons/icon-192.png", "./icons/icon-512.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);

  // API·버전 정보는 캐시하지 않음 (PC서버 실시간 데이터 정확성 우선)
  if (url.pathname.includes("/api/") || url.pathname.endsWith("version.json")) {
    return; // 브라우저 기본 동작(네트워크)
  }

  if (req.mode === "navigate") {
    // 페이지: 네트워크 우선, 실패 시 캐시된 index
    e.respondWith(
      fetch(req).catch(() => caches.match("./index.html").then((r) => r || Response.error()))
    );
    return;
  }

  e.respondWith(
    caches.match(req).then((hit) => {
      if (hit) return hit;
      return fetch(req).then((res) => {
        if (res && res.status === 200 && url.origin === location.origin) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy));
        }
        return res;
      }).catch(() => hit || Response.error());
    })
  );
});
