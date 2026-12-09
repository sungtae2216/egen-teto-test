/* MY TRAVEL AI service worker — offline shell, never caches API responses
   V3.4.1: 캐시 이름을 올리고(v11 → v12), index.html·루트·version.json 은 항상
   network-first + cache:no-store 로 받아 구버전 화면이 고착되지 않게 한다.
   새 버전 배포 시 이 값과 APP_VERSION(index.html)·version.json 을 함께 올린다. */
const CACHE = 'mta-v12';
const ASSETS = ['./', './index.html', './version.json', './manifest.webmanifest', './icons/icon-192.png', './icons/icon-512.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

/* 페이지에서 "새 버전 적용"을 누르면 대기 중인 워커를 바로 활성화한다. */
self.addEventListener('message', (e) => {
  if (e.data && e.data.type === 'SKIP_WAITING') self.skipWaiting();
});

function isShell(url) {
  const p = url.pathname;
  return p.endsWith('/') || p.endsWith('/index.html') || p.endsWith('/version.json');
}

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return; // weather/FX/AI calls go straight to the network

  // 앱 껍데기(페이지·version.json)는 항상 서버에서 새로 받는다.
  if (isShell(url) || req.mode === 'navigate') {
    e.respondWith(
      fetch(req, { cache: 'no-store' }).then(res => {
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put('./index.html', copy)).catch(() => {});
        return res;
      }).catch(() => caches.match(req).then(hit => hit || caches.match('./index.html')))
    );
    return;
  }

  e.respondWith(
    caches.match(req).then(hit => hit || fetch(req).then(res => {
      const copy = res.clone();
      caches.open(CACHE).then(c => c.put(req, copy)).catch(() => {});
      return res;
    }).catch(() => caches.match('./index.html')))
  );
});
