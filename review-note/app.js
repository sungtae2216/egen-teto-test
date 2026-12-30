/* 리뷰노트 PRO V1.0 — 체험단 현장 리뷰노트
 * 순수 브라우저 기술(localStorage + IndexedDB + Service Worker) + 기존 travel-naver-proxy 재사용 + 무료 Tesseract.js(CDN)
 * 외부 유료 API 0원 · AI 이미지 0회
 */
'use strict';

/* ─────────────────────────────────────────────────────────────
 * 0. 상수 · 유틸
 * ───────────────────────────────────────────────────────────── */
const PROXY = 'https://travel-naver-proxy.vercel.app';
const PLACE_INFO_API = PROXY + '/api/place-info'; // Naver blog/image/encyc 프록시 (travel-prep-sample과 동일 엔드포인트)
const LS_PLACES = 'rnpro_v1_places';
const LS_CURRENT = 'rnpro_v1_current';
const DB_NAME = 'reviewnote-pro-v1';
const DB_VER = 1;
const DB_STORE = 'photos';

const STATUS = { draft: '작성중', copied: 'ChatGPT 복사완료', published: '발행완료' };
const STATUS_SHORT = { draft: '작성중', copied: '복사완료', published: '발행완료' };
const STATUS_NEXT = { draft: 'copied', copied: 'published', published: 'draft' };
const CATS = ['맛집', '카페', '명소', '숙소', '기타'];

const QUICK = {
  taste: { label: '맛', items: ['존맛', '맛있음', '무난', '아쉬움'] },
  salt: { label: '간', items: ['딱좋음', '짭짤', '싱거움', '달달'] },
  amount: { label: '양', items: ['푸짐', '적당', '아쉬움'] },
};
const TAGS = ['친절', '분위기', '재방문', '주차', '혼밥 가능', '웨이팅', '가성비', '뷰 좋음', '조용함', '포장 가능'];
const PHOTO_TAGS = ['외관', '내부', '메뉴', '음식', '영수증'];
const COPY_MODES = [
  { id: 'promo', label: '체험단 후기용' },
  { id: 'money', label: '돈읽는곰 스타일' },
  { id: 'memo', label: '메모 원문만' },
];

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
const pad2 = (n) => String(n).padStart(2, '0');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const uid = (prefix) => prefix + '_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
const fmtWon = (n) => (Number(n) > 0 ? Number(n).toLocaleString('ko-KR') + '원' : '');
const starsStr = (r) => { const k = Math.max(0, Math.min(5, Number(r) || 0)); return '★'.repeat(k) + '☆'.repeat(5 - k); };
const hhmmss = () => { const d = new Date(); return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds()); };
const todayStr = () => { const d = new Date(); return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()); };
const nowTimeStr = () => { const d = new Date(); return pad2(d.getHours()) + ':' + pad2(d.getMinutes()); };
const naverMapUrl = (name) => 'https://map.naver.com/p/search/' + encodeURIComponent(String(name || '').trim());

function fmtVisit(p) {
  if (!p.visitDate) return '방문일 미입력';
  const parts = String(p.visitDate).split('-').map(Number);
  let wd = '';
  if (parts.length === 3 && parts[0] && parts[1] && parts[2]) {
    wd = ' (' + ['일', '월', '화', '수', '목', '금', '토'][new Date(parts[0], parts[1] - 1, parts[2]).getDay()] + ')';
  }
  return p.visitDate + wd + (p.visitTime ? ' ' + p.visitTime : '');
}
function sortKeyOf(p) {
  const d = p.visitDate || String(p.createdAt || '').slice(0, 10);
  return d + ' ' + (p.visitTime || '00:00') + ' ' + (p.createdAt || '');
}

function toast(msg, ms) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => t.classList.remove('show'), ms || 2300);
}

function loadImageFile(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('image_load_failed')); };
    img.src = url;
  });
}
function canvasToBlob(canvas, type, q) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('canvas_to_blob'))), type, q);
  });
}
function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

/* ─────────────────────────────────────────────────────────────
 * 1. 상태 · localStorage
 * ───────────────────────────────────────────────────────────── */
const state = {
  places: [],
  currentId: null,
  photos: [],
  photoCounts: {},
  filter: 'all',
  query: '',
  editingId: null,        // place sheet: null = 신규
  searchMeta: null,       // 네이버 검색 결과 (place sheet 표시용)
  menuEditing: null,      // menu sheet: null = 신규, 아니면 menu id
  menuStar: 0,
  ocr: { busy: false, candidates: [], checked: [], previewUrl: null, text: '', done: false },
  copyMode: null,
  viewerIdx: -1,
  photoTag: '음식',
  confirmAction: null,
};

function loadPlaces() {
  try {
    const raw = localStorage.getItem(LS_PLACES);
    const arr = raw ? JSON.parse(raw) : [];
    state.places = Array.isArray(arr) ? arr : [];
  } catch (e) { state.places = []; }
  state.places.forEach((p) => {
    if (!Array.isArray(p.menus)) p.menus = [];
    if (!Array.isArray(p.tags)) p.tags = [];
    if (!Array.isArray(p.highlights)) p.highlights = [];
    if (!p.status) p.status = 'draft';
  });
}
function savePlaces() {
  try { localStorage.setItem(LS_PLACES, JSON.stringify(state.places)); } catch (e) { /* 저장공간 초과 등 */ }
}
function getPlace(id) { return state.places.find((p) => p.id === id) || null; }
function currentPlace() { return getPlace(state.currentId); }
function touch(p) { p.updatedAt = new Date().toISOString(); }
function persist() { savePlaces(); }

function newPlace(fields) {
  const now = new Date().toISOString();
  return Object.assign({
    id: uid('p'), createdAt: now, updatedAt: now,
    name: '', address: '', phone: '', category: '맛집', naverUrl: '', naverSummary: '', highlights: [], thumbUrl: '',
    visitDate: todayStr(), visitTime: nowTimeStr(),
    status: 'draft', isPromo: false, promoDetail: '',
    rating: 0, taste: '', salt: '', amount: '', tags: [],
    memo: '', menus: [], copyMode: '', copyCount: 0, lastCopiedAt: null,
  }, fields || {});
}

/* ─────────────────────────────────────────────────────────────
 * 2. IndexedDB (사진)
 * ───────────────────────────────────────────────────────────── */
let _dbPromise = null;
function dbOpen() {
  if (_dbPromise) return _dbPromise;
  _dbPromise = new Promise((resolve, reject) => {
    if (!('indexedDB' in window)) { reject(new Error('no_indexeddb')); return; }
    const req = indexedDB.open(DB_NAME, DB_VER);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(DB_STORE)) {
        const os = db.createObjectStore(DB_STORE, { keyPath: 'id' });
        os.createIndex('placeId', 'placeId', { unique: false });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('idb_open_failed'));
  });
  return _dbPromise;
}
async function photoPut(rec) {
  const db = await dbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(DB_STORE, 'readwrite');
    tx.objectStore(DB_STORE).put(rec);
    tx.oncomplete = () => resolve(rec);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}
async function photoGetAll() {
  const db = await dbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(DB_STORE, 'readonly');
    const req = tx.objectStore(DB_STORE).getAll();
    req.onsuccess = () => resolve(req.result || []);
    req.onerror = () => reject(req.error);
  });
}
async function photoListFor(placeId) {
  const all = await photoGetAll();
  return all.filter((p) => p.placeId === placeId).sort((a, b) => (a.createdAt || 0) - (b.createdAt || 0));
}
async function photoDelete(id) {
  const db = await dbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(DB_STORE, 'readwrite');
    tx.objectStore(DB_STORE).delete(id);
    tx.oncomplete = () => resolve(true);
    tx.onerror = () => reject(tx.error);
  });
}
async function photoDeleteForPlace(placeId) {
  const list = await photoListFor(placeId);
  for (const p of list) await photoDelete(p.id);
}
async function refreshPhotoCounts() {
  try {
    const all = await photoGetAll();
    const counts = {};
    all.forEach((p) => { counts[p.placeId] = (counts[p.placeId] || 0) + 1; });
    state.photoCounts = counts;
  } catch (e) { state.photoCounts = {}; }
}

async function processImageToRecord(file, placeId, tag) {
  const img = await loadImageFile(file);
  const W = img.naturalWidth || img.width || 1;
  const H = img.naturalHeight || img.height || 1;
  const MAX = 1600;
  const sc = Math.min(1, MAX / Math.max(W, H));
  const w = Math.max(1, Math.round(W * sc)), h = Math.max(1, Math.round(H * sc));
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  const cx = c.getContext('2d');
  cx.fillStyle = '#ffffff'; cx.fillRect(0, 0, w, h);
  cx.drawImage(img, 0, 0, w, h);
  const blob = await canvasToBlob(c, 'image/jpeg', 0.86);

  const TS = 360;
  const tsc = Math.min(1, TS / Math.max(W, H));
  const tw = Math.max(1, Math.round(W * tsc)), th = Math.max(1, Math.round(H * tsc));
  const tc = document.createElement('canvas');
  tc.width = tw; tc.height = th;
  const tcx = tc.getContext('2d');
  tcx.fillStyle = '#ffffff'; tcx.fillRect(0, 0, tw, th);
  tcx.drawImage(img, 0, 0, tw, th);
  const thumb = tc.toDataURL('image/jpeg', 0.72);

  return { id: uid('ph'), placeId, tag: tag || '음식', createdAt: Date.now(), blob, thumb, w, h, name: file.name || '' };
}

/* ─────────────────────────────────────────────────────────────
 * 3. 시트 열기/닫기 · 확인 시트
 * ───────────────────────────────────────────────────────────── */
let activeSheets = [];
function openSheet(id, opts) {
  const sheet = $('#' + id);
  if (!sheet) return;
  activeSheets = [id];
  sheet.classList.remove('hidden');
  if (opts && opts.tall) sheet.classList.add('tall');
  const back = $('#sheetBack');
  back.classList.remove('hidden');
  requestAnimationFrame(() => back.classList.add('show'));
  if (opts && opts.focus) setTimeout(() => { const f = $('#' + opts.focus); if (f) f.focus(); }, 180);
}
function closeSheet(id) {
  const sheet = $('#' + (id || activeSheets[activeSheets.length - 1]));
  if (sheet) sheet.classList.add('hidden');
  if (!sheet || sheet.id === 'confirmSheet') $('#sheetBack').classList.remove('above');
  const anyOpen = $$('.sheet:not(.hidden)').length > 0;
  if (!anyOpen) {
    const back = $('#sheetBack');
    back.classList.remove('show');
    back.classList.add('hidden');
  }
  activeSheets = [];
}
function closeAllSheets() {
  $$('.sheet').forEach((s) => s.classList.add('hidden'));
  $('#sheetBack').classList.remove('show');
  $('#sheetBack').classList.add('hidden');
  $('#sheetBack').classList.remove('above');
  activeSheets = [];
}
function askConfirm(title, desc, okLabel, onOk) {
  $('#cfTitle').textContent = title;
  $('#cfDesc').textContent = desc;
  $('#cfOk').textContent = okLabel || '삭제';
  state.confirmAction = onOk;
  $('#sheetBack').classList.add('above');
  openSheet('confirmSheet');
}

/* ─────────────────────────────────────────────────────────────
 * 4. 라우터 · 뷰 전환
 * ───────────────────────────────────────────────────────────── */
function showHome() {
  state.currentId = null;
  state.copyMode = null;
  $('#viewDetail').classList.add('hidden');
  $('#viewHome').classList.remove('hidden');
  renderHome();
}

async function openPlace(id) {
  const p = getPlace(id);
  if (!p) { location.hash = ''; return; }
  state.currentId = id;
  state.copyMode = null;
  try { localStorage.setItem(LS_CURRENT, id); } catch (e) { /* ignore */ }
  $('#viewHome').classList.add('hidden');
  $('#viewDetail').classList.remove('hidden');
  try { state.photos = await photoListFor(id); } catch (e) { state.photos = []; }
  renderDetail();
  window.scrollTo(0, 0);
}

function route() {
  const m = location.hash.match(/^#p\/(.+)$/);
  if (m) {
    const id = decodeURIComponent(m[1]);
    if (getPlace(id)) { if (state.currentId !== id) openPlace(id); return; }
    location.hash = '';
    return;
  }
  showHome();
}

/* ─────────────────────────────────────────────────────────────
 * 5. 홈 (가게 리스트 · 방문 기록)
 * ───────────────────────────────────────────────────────────── */
function filteredPlaces() {
  const q = state.query.trim().toLowerCase();
  let list = state.places.slice();
  if (state.filter !== 'all') list = list.filter((p) => p.status === state.filter);
  if (q) {
    list = list.filter((p) => {
      const hay = [p.name, p.address, p.category, p.memo, (p.menus || []).map((m) => m.name).join(' '), p.promoDetail].join(' ').toLowerCase();
      return hay.indexOf(q) >= 0;
    });
  }
  list.sort((a, b) => sortKeyOf(b).localeCompare(sortKeyOf(a)));
  return list;
}

function renderHome() {
  const all = state.places;
  const c = { draft: 0, copied: 0, published: 0 };
  all.forEach((p) => { c[p.status] = (c[p.status] || 0) + 1; });
  $('#homeStats').textContent = all.length ? '전체 ' + all.length + '곳 · 작성중 ' + c.draft + ' · 복사완료 ' + c.copied + ' · 발행완료 ' + c.published : '';

  $$('#statusFilter .fchip').forEach((b) => b.classList.toggle('active', b.dataset.f === state.filter));

  const list = filteredPlaces();
  const wrap = $('#placeList');
  const empty = $('#homeEmpty');
  if (!list.length) {
    wrap.innerHTML = '';
    empty.classList.remove('hidden');
    if (all.length) {
      empty.querySelector('.empty-title').textContent = '조건에 맞는 가게가 없어요';
      empty.querySelector('.empty-sub').innerHTML = '검색어나 상태 필터를 바꿔 보세요.';
    } else {
      empty.querySelector('.empty-title').textContent = '아직 기록한 가게가 없어요';
      empty.querySelector('.empty-sub').innerHTML = '위 <b>＋ 새 가게 등록</b>을 눌러 상호명을 검색하면<br>카테고리·대표 메뉴·지도 링크를 자동으로 채워 드려요.';
    }
    return;
  }
  empty.classList.add('hidden');
  wrap.innerHTML = list.map((p) => {
    const cnt = state.photoCounts[p.id] || 0;
    const thumb = p.thumbUrl ? '<img src="' + esc(p.thumbUrl) + '" alt="" referrerpolicy="no-referrer" onerror="this.style.display=\'none\'">' : '📝';
    const sub = [];
    if (p.rating) sub.push('<span class="star">★ ' + p.rating + '</span>');
    if ((p.menus || []).length) sub.push('메뉴 ' + p.menus.length);
    if (cnt) sub.push('사진 ' + cnt);
    if (p.isPromo) sub.push('체험단');
    if (!sub.length) sub.push('기록 전');
    return '<article class="pcard" data-id="' + esc(p.id) + '" tabindex="0" role="button" aria-label="' + esc(p.name) + ' 상세 보기">' +
      '<div class="pc-thumb">' + thumb + '</div>' +
      '<div class="pc-main">' +
        '<div class="pc-title-row"><h3>' + esc(p.name || '이름 없는 가게') + '</h3>' +
          '<button class="badge st-' + esc(p.status) + '" data-act="cycle" data-id="' + esc(p.id) + '" title="눌러서 상태 변경">' + esc(STATUS[p.status] || STATUS.draft) + '</button></div>' +
        '<div class="pc-meta">' + esc((p.category || '') + (p.category ? ' · ' : '') + fmtVisit(p)) + '</div>' +
        '<div class="pc-sub">' + sub.join(' · ') + '</div>' +
        (p.address ? '<div class="pc-addr">' + esc(p.address) + '</div>' : '') +
      '</div>' +
    '</article>';
  }).join('');
}

function onPlaceListClick(e) {
  const cyc = e.target.closest('[data-act="cycle"]');
  if (cyc) {
    e.stopPropagation();
    const p = getPlace(cyc.dataset.id);
    if (!p) return;
    p.status = STATUS_NEXT[p.status] || 'draft';
    touch(p); persist();
    renderHome();
    toast('상태: ' + STATUS[p.status]);
    return;
  }
  const card = e.target.closest('.pcard');
  if (card && card.dataset.id) location.hash = '#p/' + encodeURIComponent(card.dataset.id);
}

/* ─────────────────────────────────────────────────────────────
 * 6. 상세 화면
 * ───────────────────────────────────────────────────────────── */
function infoCardHTML(p) {
  const url = p.naverUrl || (p.name ? naverMapUrl(p.name) : '');
  const thumb = p.thumbUrl ? '<img src="' + esc(p.thumbUrl) + '" alt="" referrerpolicy="no-referrer" onerror="this.parentNode.textContent=\'📝\'">' : '📝';
  const hl = (p.highlights || []).filter(Boolean);
  return '<section class="card info-card" id="secInfo">' +
    '<div class="info-head">' +
      '<div class="info-thumb">' + thumb + '</div>' +
      '<div class="info-title">' +
        '<h2 id="dName">' + esc(p.name || '이름 없는 가게') + '</h2>' +
        '<div class="info-meta"><span class="cat-pill">' + esc(p.category || '기타') + '</span><span>' + esc(fmtVisit(p)) + '</span></div>' +
      '</div>' +
      '<button class="badge st-' + esc(p.status) + '" id="dStatus" data-act="cycleStatus" title="눌러서 상태 변경 (작성중 → 복사완료 → 발행완료)">' + esc(STATUS[p.status] || STATUS.draft) + '</button>' +
    '</div>' +
    '<div class="info-rows">' +
      '<div class="irow"><span class="ik">주소</span><span class="iv' + (p.address ? '' : ' muted') + '">' + esc(p.address || '주소를 입력해 주세요') + '</span>' +
        (p.address ? '' : '<button class="iv-edit" data-act="editPlace">입력</button>') + '</div>' +
      '<div class="irow"><span class="ik">전화</span><span class="iv' + (p.phone ? '' : ' muted') + '">' + esc(p.phone || '전화번호 없음') + '</span>' +
        (p.phone ? '<a class="iv-edit" style="text-decoration:none" href="tel:' + esc(String(p.phone).replace(/[^0-9+]/g, '')) + '">📞 전화</a>' : '') + '</div>' +
      '<div class="irow"><span class="ik">네이버</span>' +
        (url ? '<a class="iv link" id="dNaverLink" href="' + esc(url) + '" target="_blank" rel="noopener">네이버 지도에서 보기 ↗</a>' : '<span class="iv muted">링크 없음</span>') +
      '</div>' +
    '</div>' +
    ((p.naverSummary || hl.length) ?
      '<div class="naver-sum" id="dNaverSum">' +
        (p.naverSummary ? '<div class="ns-line">🟢 ' + esc(p.naverSummary) + '</div>' : '') +
        (hl.length ? '<div class="hl-chips">' + hl.map((h) => '<button class="hl-chip" data-act="hlAdd" data-val="' + esc(h) + '"><i>＋</i>' + esc(h) + '</button>').join('') + '</div>' : '') +
      '</div>' : '') +
    '<div class="promo-row">' +
      '<label class="switch"><input type="checkbox" id="promoToggle"' + (p.isPromo ? ' checked' : '') + ' aria-label="체험단 토글"><span class="slider"></span></label>' +
      '<span class="pr-label">🎁 체험단 <span class="pr-sub">협찬·제공 받은 방문</span></span>' +
    '</div>' +
    (p.isPromo ?
      '<input id="promoDetail" class="promo-detail" type="text" placeholder="협찬·제공 내역 (예: 고기국수 2인 + 음료)" value="' + esc(p.promoDetail || '') + '" autocomplete="off">' : '') +
  '</section>';
}

function photoCardHTML(p) {
  const ph = state.photos || [];
  const cells = ph.map((ph0, i) =>
    '<button class="photo-cell" data-act="photoView" data-idx="' + i + '" aria-label="' + esc(ph0.tag) + ' 사진 크게 보기">' +
      '<img src="' + esc(ph0.thumb) + '" alt="' + esc(ph0.tag) + '" loading="lazy">' +
      '<span class="ptag">' + esc(ph0.tag) + '</span>' +
    '</button>').join('');
  return '<section class="card photo-card" id="secPhotos">' +
    '<div class="sec-head"><h3>📷 사진 <span class="cnt" id="photoCnt">' + ph.length + '</span></h3>' +
      '<div class="sec-actions">' +
        (ph.length ? '<button data-act="photoZip">⬇ 전체 ZIP</button>' : '') +
        '<button data-act="photoAdd">＋ 사진 추가</button>' +
      '</div></div>' +
    (ph.length ? '<div class="photo-grid" id="photoGrid">' + cells + '</div>'
      : '<div class="empty-line">현장 사진(외관·내부·메뉴·음식·영수증)을 찍거나 앨범에서 추가해 보세요. 이 기기의 IndexedDB에 저장돼 새로고침해도 남아요.</div>') +
  '</section>';
}

function menuCardHTML(p) {
  const menus = p.menus || [];
  let total = 0;
  menus.forEach((m) => { total += (Number(m.price) || 0) * (Number(m.qty) || 1); });
  const rows = menus.map((m) =>
    '<div class="menu-item" data-id="' + esc(m.id) + '">' +
      '<div class="mi-main">' +
        '<div class="mi-name">' + esc(m.name) + (Number(m.qty) > 1 ? '<span class="mi-qty">×' + esc(m.qty) + '</span>' : '') + '</div>' +
        (m.note ? '<div class="mi-note">' + esc(m.note) + '</div>' : '') +
      '</div>' +
      '<div class="mi-side">' +
        '<div class="mi-price">' + (Number(m.price) ? esc(fmtWon(m.price)) : '<span style="color:#a89c8a;font-weight:600;font-size:12px">가격 미입력</span>') + '</div>' +
        (m.rating ? '<div class="mi-stars">' + starsStr(m.rating) + '</div>' : '') +
      '</div>' +
      '<button class="mi-btn" data-act="menuEdit" data-id="' + esc(m.id) + '" aria-label="메뉴 수정">✏️</button>' +
      '<button class="mi-btn del" data-act="menuDel" data-id="' + esc(m.id) + '" aria-label="메뉴 삭제">🗑</button>' +
    '</div>').join('');
  return '<section class="card menu-card" id="secMenu">' +
    '<div class="sec-head"><h3>🍜 메뉴 <span class="cnt" id="menuCnt">' + menus.length + '</span></h3>' +
      '<div class="sec-actions"><button data-act="menuAdd">＋ 직접 추가</button><button data-act="menuOcr">📷 사진으로 추가</button></div></div>' +
    (menus.length ? '<div class="menu-list" id="menuList">' + rows + '</div>' +
      '<div class="menu-total"><span>총 ' + menus.length + '개 메뉴</span><span>총 금액 <b id="menuTotal">' + (total ? esc(fmtWon(total)) : '0원') + '</b></span></div>'
      : '<div class="empty-line">메뉴를 직접 추가하거나, 메뉴판·영수증 사진으로 한 번에 추가해 보세요.</div>') +
  '</section>';
}

function rateCardHTML(p) {
  const stars = [1, 2, 3, 4, 5].map((n) =>
    '<button class="star-btn' + (n <= (p.rating || 0) ? ' on' : '') + '" data-act="star" data-val="' + n + '" aria-label="전체 별점 ' + n + '점">★</button>').join('');
  const groups = Object.keys(QUICK).map((field) => {
    const g = QUICK[field];
    const cur = p[field] || '';
    return '<div class="chip-group" data-field="' + field + '"><span class="cg-label">' + g.label + '</span><div class="cg-chips">' +
      g.items.map((it) => '<button class="chip' + (cur === it ? ' on' : '') + '" data-act="chip" data-field="' + field + '" data-val="' + esc(it) + '">' + esc(it) + '</button>').join('') +
      '</div></div>';
  }).join('');
  const tagChips = TAGS.map((t) => '<button class="chip multi' + ((p.tags || []).includes(t) ? ' on' : '') + '" data-act="tag" data-val="' + esc(t) + '">' + esc(t) + '</button>').join('');
  return '<section class="card rate-card" id="secRate">' +
    '<div class="sec-head"><h3>⭐ 실시간 맛 평가</h3><span class="saved-hint" id="rateHint" style="color:#a89c8a">누르는 즉시 저장</span></div>' +
    '<div class="rate-overall"><span class="ro-label">전체 별점</span><div class="stars" id="starRow">' + stars + '</div><span class="ro-val" id="rateVal">' + (p.rating ? p.rating + '/5' : '-') + '</span></div>' +
    groups +
    '<div class="chip-group" data-field="tags"><span class="cg-label">태그</span><div class="cg-chips">' + tagChips + '</div></div>' +
  '</section>';
}

function memoCardHTML(p) {
  return '<section class="card memo-card" id="secMemo">' +
    '<div class="sec-head"><h3>📝 자유 메모</h3><span class="saved-hint" id="memoSaved">자동 저장</span></div>' +
    '<textarea id="memoInput" placeholder="맛·식감·팁·분위기… 아무때나 편하게 적으세요. 입력하는 그대로 자동 저장돼요.">' + esc(p.memo || '') + '</textarea>' +
  '</section>';
}

function renderDetail() {
  const p = currentPlace();
  if (!p) return;
  const sy = window.scrollY;
  const db = $('#detailBody');
  db.innerHTML = infoCardHTML(p) + photoCardHTML(p) + menuCardHTML(p) + rateCardHTML(p) + memoCardHTML(p);
  bindDetailInputs(p);
  window.scrollTo(0, sy);
}

let memoDebounce = null;
let promoDebounce = null;
function bindDetailInputs(p) {
  const memo = $('#memoInput');
  if (memo) {
    memo.addEventListener('input', (e) => {
      p.memo = e.target.value;
      const hint = $('#memoSaved');
      if (hint) { hint.textContent = '저장 중…'; hint.classList.add('saving'); }
      clearTimeout(memoDebounce);
      memoDebounce = setTimeout(() => {
        touch(p); persist();
        const h = $('#memoSaved');
        if (h) { h.textContent = '✓ 자동 저장됨 ' + hhmmss(); h.classList.remove('saving'); }
      }, 320);
    });
    memo.addEventListener('blur', () => {
      clearTimeout(memoDebounce);
      touch(p); persist();
      const h = $('#memoSaved');
      if (h) { h.textContent = '✓ 자동 저장됨 ' + hhmmss(); h.classList.remove('saving'); }
    });
  }
  const promo = $('#promoToggle');
  if (promo) {
    promo.addEventListener('change', (e) => {
      p.isPromo = !!e.target.checked;
      touch(p); persist();
      renderDetail();
      if (p.isPromo) {
        const el = $('#promoDetail');
        if (el) { el.focus(); setTimeout(() => el.scrollIntoView({ block: 'center', behavior: 'smooth' }), 120); }
      }
      toast(p.isPromo ? '체험단 모드 ON — 제공 내역을 적어 두면 복사문에 공정위 문구가 들어가요' : '체험단 모드 OFF');
    });
  }
  const pd = $('#promoDetail');
  if (pd) {
    pd.addEventListener('input', (e) => {
      p.promoDetail = e.target.value;
      clearTimeout(promoDebounce);
      promoDebounce = setTimeout(() => { touch(p); persist(); }, 320);
    });
    pd.addEventListener('blur', () => { clearTimeout(promoDebounce); touch(p); persist(); });
  }
}

function onDetailClick(e) {
  const p = currentPlace();
  if (!p) return;
  const el = e.target.closest('[data-act]');
  if (!el) return;
  const act = el.dataset.act;

  if (act === 'cycleStatus') {
    p.status = STATUS_NEXT[p.status] || 'draft';
    el.className = 'badge st-' + p.status;
    el.textContent = STATUS[p.status];
    touch(p); persist();
    toast('상태: ' + STATUS[p.status]);
    return;
  }
  if (act === 'editPlace') { openPlaceSheet(p); return; }
  if (act === 'hlAdd') {
    const name = el.dataset.val;
    if (!name) return;
    if ((p.menus || []).some((m) => m.name === name)) { toast('이미 메뉴에 있어요: ' + name); return; }
    p.menus.push({ id: uid('m'), name, price: 0, qty: 1, rating: 0, note: '' });
    touch(p); persist();
    renderDetail();
    toast('메뉴에 추가: ' + name + ' (가격은 ✏️에서 입력)');
    return;
  }
  if (act === 'photoAdd') { openPhotoSheet(); return; }
  if (act === 'photoZip') { downloadPhotoZip(p); return; }
  if (act === 'photoView') { openViewer(Number(el.dataset.idx)); return; }
  if (act === 'menuAdd') { openMenuSheet(null); return; }
  if (act === 'menuOcr') { openOcrSheet(); return; }
  if (act === 'menuEdit') { openMenuSheet(el.dataset.id); return; }
  if (act === 'menuDel') {
    const m = (p.menus || []).find((x) => x.id === el.dataset.id);
    if (!m) return;
    askConfirm('메뉴를 삭제할까요?', '「' + m.name + '」 메뉴를 이 가게에서 지워요.', '삭제', () => {
      p.menus = p.menus.filter((x) => x.id !== m.id);
      touch(p); persist(); renderDetail();
      toast('메뉴 삭제됨');
    });
    return;
  }
  if (act === 'star') {
    const v = Number(el.dataset.val);
    p.rating = (p.rating === v) ? 0 : v;
    touch(p); persist(); renderDetail();
    return;
  }
  if (act === 'chip') {
    const f = el.dataset.field, v = el.dataset.val;
    p[f] = (p[f] === v) ? '' : v;
    touch(p); persist(); renderDetail();
    return;
  }
  if (act === 'tag') {
    const v = el.dataset.val;
    const i = p.tags.indexOf(v);
    if (i >= 0) p.tags.splice(i, 1); else p.tags.push(v);
    touch(p); persist(); renderDetail();
    return;
  }
}

/* ─────────────────────────────────────────────────────────────
 * 7. 가게 등록·편집 시트 + 네이버 검색
 * ───────────────────────────────────────────────────────────── */
function openPlaceSheet(place) {
  state.editingId = place ? place.id : null;
  state.searchMeta = null;
  $('#psTitle').textContent = place ? '가게 편집' : '가게 등록';
  $('#npQuery').value = place ? (place.name || '') : '';
  $('#npType').value = place && ['맛집', '카페', '명소', '숙소'].includes(place.category) ? place.category : '맛집';
  $('#pfName').value = place ? (place.name || '') : '';
  $('#pfCategory').value = place ? (CATS.includes(place.category) ? place.category : '기타') : '맛집';
  $('#pfDate').value = place ? (place.visitDate || '') : todayStr();
  $('#pfTime').value = place ? (place.visitTime || '') : nowTimeStr();
  $('#pfAddress').value = place ? (place.address || '') : '';
  $('#pfPhone').value = place ? (place.phone || '') : '';
  $('#pfNaverUrl').value = place ? (place.naverUrl || '') : '';
  $('#npStatus').classList.remove('err');
  $('#npStatus').textContent = '상호명을 검색하면 카테고리·대표 메뉴·요약·네이버 지도 링크를 채워요.';
  $('#npResult').classList.add('hidden');
  $('#npResult').innerHTML = '';
  updateSheetNaverLink();
  openSheet('placeSheet', { tall: true });
}

function updateSheetNaverLink() {
  const name = ($('#npQuery').value || $('#pfName').value || '').trim();
  const a = $('#lnkNaverMapFromSheet');
  if (a) a.href = name ? naverMapUrl(name) : 'https://map.naver.com/';
}

async function naverSearch() {
  const q = ($('#npQuery').value || $('#pfName').value || '').trim();
  const status = $('#npStatus');
  if (!q) {
    status.textContent = '상호명을 입력해 주세요.';
    status.classList.add('err');
    return;
  }
  const type = $('#npType').value;
  status.classList.remove('err');
  status.textContent = '🟢 네이버 검색 중… (' + type + ' · ' + q + ')';
  const btn = $('#npSearchBtn');
  btn.disabled = true;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 14000);
  try {
    const url = PLACE_INFO_API + '?q=' + encodeURIComponent(q) + '&name=' + encodeURIComponent(q) + '&type=' + encodeURIComponent(type);
    const res = await fetch(url, { signal: ctrl.signal });
    clearTimeout(timer);
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const d = await res.json();
    applyNaverResult(q, type, d);
  } catch (err) {
    clearTimeout(timer);
    status.classList.add('err');
    status.textContent = '⚠️ 네이버 검색 실패 (' + (err && err.name === 'AbortError' ? '시간 초과' : '오프라인이거나 응답 없음') + '). 아래에 직접 입력해도 모든 기능이 똑같이 동작해요.';
  } finally {
    btn.disabled = false;
  }
}

function applyNaverResult(q, type, d) {
  const summary = String(d.summary || d.tagline || '').trim();
  const highlights = Array.isArray(d.highlights) ? d.highlights.filter(Boolean).slice(0, 4) : [];
  const thumb = String(d.thumbnail || '').trim();
  const kind = String(d.kind || '');
  const tagline = String(d.tagline || '');

  let cat = type;
  if (kind === 'cafe' || /카페/.test(tagline)) cat = '카페';
  else if (kind === 'food') cat = '맛집';

  const nameInput = $('#pfName');
  if (!nameInput.value.trim() || nameInput.value.trim() === q) nameInput.value = q;
  if (CATS.includes(cat)) { $('#pfCategory').value = cat; $('#npType').value = cat; }
  const urlInput = $('#pfNaverUrl');
  if (!urlInput.value.trim()) urlInput.value = naverMapUrl(nameInput.value.trim() || q);

  state.searchMeta = { summary, highlights, thumb, tagline, kind, query: q };
  const status = $('#npStatus');
  status.classList.remove('err');
  if (!summary && !highlights.length && !thumb) {
    status.textContent = '검색 결과가 비었어요. 상호명을 조금 더 구체적으로(지역 + 상호명) 써 보거나 직접 입력해 주세요.';
  } else {
    status.textContent = '✅ 네이버 검색 결과를 채웠어요 — 상호명·카테고리(' + cat + ')·지도 링크 자동. 주소·전화번호는 아래 지도 링크에서 확인 후 붙여넣어 주세요.';
  }
  const box = $('#npResult');
  box.classList.remove('hidden');
  box.innerHTML =
    '<div class="nbr-top">' +
      (thumb ? '<img class="nbr-thumb" src="' + esc(thumb) + '" alt="" referrerpolicy="no-referrer" onerror="this.remove()">' : '') +
      '<div class="nbr-sum">' + (summary ? esc(summary) : '요약 없음') + '</div>' +
    '</div>' +
    (highlights.length ? '<div class="nbr-hl">' + highlights.map((h) => '<span>' + esc(h) + '</span>').join('') + '</div>' : '') +
    '<div class="nbr-links">' +
      '<a href="' + esc(naverMapUrl(nameInput.value.trim() || q)) + '" target="_blank" rel="noopener">🟢 네이버 지도에서 주소·전화 보기 ↗</a>' +
    '</div>' +
    '<div class="nbr-note">대표 메뉴 후보는 가게를 저장한 뒤 상세 화면에서 눌러 메뉴에 추가할 수 있어요.</div>';
  updateSheetNaverLink();
}

function savePlaceSheet() {
  const name = ($('#pfName').value || '').trim() || ($('#npQuery').value || '').trim();
  if (!name) { toast('상호명을 입력해 주세요'); $('#pfName').focus(); return; }
  const fields = {
    name,
    category: $('#pfCategory').value || '기타',
    visitDate: $('#pfDate').value || '',
    visitTime: $('#pfTime').value || '',
    address: ($('#pfAddress').value || '').trim(),
    phone: ($('#pfPhone').value || '').trim(),
    naverUrl: ($('#pfNaverUrl').value || '').trim() || naverMapUrl(name),
  };
  let p;
  if (state.editingId) {
    p = getPlace(state.editingId);
    if (!p) return;
    Object.assign(p, fields);
    touch(p);
  } else {
    p = newPlace(fields);
    state.places.push(p);
  }
  if (state.searchMeta) {
    p.naverSummary = state.searchMeta.summary || p.naverSummary || '';
    if (state.searchMeta.highlights && state.searchMeta.highlights.length) p.highlights = state.searchMeta.highlights.slice();
    if (state.searchMeta.thumb) p.thumbUrl = state.searchMeta.thumb;
  }
  persist();
  closeSheet('placeSheet');
  toast(state.editingId ? '저장 완료' : '가게를 등록했어요');
  if (state.editingId) {
    renderDetail();
  } else {
    location.hash = '#p/' + encodeURIComponent(p.id);
  }
  renderHome();
}

/* ─────────────────────────────────────────────────────────────
 * 8. 메뉴 직접 추가·수정 시트
 * ───────────────────────────────────────────────────────────── */
function renderMenuStarRow(v) {
  state.menuStar = v || 0;
  const row = $('#mfStars');
  row.innerHTML = [1, 2, 3, 4, 5].map((n) =>
    '<button type="button" class="star-btn' + (n <= state.menuStar ? ' on' : '') + '" data-mstar="' + n + '" aria-label="메뉴 별점 ' + n + '점">★</button>').join('');
}

function openMenuSheet(menuId) {
  const p = currentPlace();
  if (!p) return;
  state.menuEditing = menuId || null;
  const m = menuId ? (p.menus || []).find((x) => x.id === menuId) : null;
  $('#msTitle').textContent = m ? '메뉴 수정' : '메뉴 추가';
  $('#mfName').value = m ? m.name : '';
  $('#mfPrice').value = m && m.price ? m.price : '';
  $('#mfQty').value = m ? (m.qty || 1) : 1;
  $('#mfNote').value = m ? (m.note || '') : '';
  renderMenuStarRow(m ? (m.rating || 0) : 0);
  openSheet('menuSheet', { tall: true, focus: m ? 'mfName' : 'mfName' });
  $('#msBody').scrollTop = 0;
}

function saveMenuSheet() {
  const p = currentPlace();
  if (!p) return;
  const name = ($('#mfName').value || '').trim();
  if (!name) { toast('메뉴명을 입력해 주세요'); $('#mfName').focus(); return; }
  const price = Math.max(0, parseInt($('#mfPrice').value || '0', 10) || 0);
  const qty = Math.max(1, parseInt($('#mfQty').value || '1', 10) || 1);
  const note = ($('#mfNote').value || '').trim();
  const rating = state.menuStar || 0;
  if (state.menuEditing) {
    const m = (p.menus || []).find((x) => x.id === state.menuEditing);
    if (m) Object.assign(m, { name, price, qty, note, rating });
  } else {
    p.menus.push({ id: uid('m'), name, price, qty, note, rating });
  }
  touch(p); persist();
  closeSheet('menuSheet');
  renderDetail();
  toast(state.menuEditing ? '메뉴를 수정했어요' : '메뉴를 추가했어요');
}

/* ─────────────────────────────────────────────────────────────
 * 9. 사진으로 메뉴 추가 (Tesseract.js OCR)
 * ───────────────────────────────────────────────────────────── */
let ocrWorker = null;
let ocrWorkerPromise = null;
let ocrScriptPromise = null;

function ensureTesseractLoaded() {
  if (window.Tesseract && typeof window.Tesseract.createWorker === 'function') return Promise.resolve();
  if (ocrScriptPromise) return ocrScriptPromise;
  ocrScriptPromise = new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = 'https://cdn.jsdelivr.net/npm/tesseract.js@5/dist/tesseract.min.js';
    s.integrity = 'sha384-GJqSu7vueQ9qN0E9yLPb3Wtpd7OrgK8KmYzC8T1IysG1bcvxvIO4qtYR/D3A991F';
    s.crossOrigin = 'anonymous';
    s.onload = () => resolve();
    s.onerror = () => { ocrScriptPromise = null; reject(new Error('ocr_load_failed')); };
    document.head.appendChild(s);
  });
  return ocrScriptPromise;
}
function ocrProgress(text, pct) {
  $('#ocrProg').classList.remove('hidden');
  $('#ocrProgText').textContent = text;
  $('#ocrBarFill').style.width = Math.max(0, Math.min(100, Math.round(pct || 0))) + '%';
}
function getOcrWorker() {
  if (ocrWorker) return Promise.resolve(ocrWorker);
  if (ocrWorkerPromise) return ocrWorkerPromise;
  ocrWorkerPromise = ensureTesseractLoaded().then(() => window.Tesseract.createWorker('kor+eng', 1, {
    logger: (m) => {
      if (!m || !state.ocr.busy) return;
      const pct = Math.round((Number(m.progress) || 0) * 100);
      if (m.status === 'recognizing text') ocrProgress('사진에서 글자 읽는 중… ' + pct + '%', pct);
      else if (m.status === 'loading language traineddata') ocrProgress('한국어·영어 글자 데이터 불러오는 중… ' + pct + '%', pct);
      else if (m.status === 'loading tesseract core') ocrProgress('글자 인식 엔진 불러오는 중… ' + pct + '%', pct);
      else if (m.status === 'initializing tesseract' || m.status === 'initializing api') ocrProgress('글자 읽을 준비 중…', 6);
    },
  })).then((w) => { ocrWorker = w; ocrWorkerPromise = null; return w; })
    .catch((err) => { ocrWorkerPromise = null; throw err; });
  return ocrWorkerPromise;
}

function openOcrSheet() {
  state.ocr = { busy: false, candidates: [], checked: [], previewUrl: null, text: '', done: false };
  $('#ocrPreviewWrap').classList.add('hidden');
  $('#ocrProg').classList.add('hidden');
  $('#ocrRawWrap').classList.add('hidden');
  $('#ocrMsg').textContent = '';
  $('#ocrMsg').className = 'ocr-msg';
  $('#ocrCands').innerHTML = '';
  $('#ocrAddBtn').disabled = true;
  $('#ocrAddBtn').textContent = '선택한 메뉴 추가 (0)';
  $('#fileOcrCam').value = '';
  $('#fileOcrAlbum').value = '';
  openSheet('ocrSheet', { tall: true });
}

async function prepareOcrBlob(file) {
  // 너무 큰 사진은 긴 변 1500px로 줄여 인식 속도↑
  try {
    const img = await loadImageFile(file);
    const W = img.naturalWidth || img.width || 1, H = img.naturalHeight || img.height || 1;
    const MAX = 1500;
    if (Math.max(W, H) <= MAX) return { blob: file, w: W, h: H };
    const sc = MAX / Math.max(W, H);
    const w = Math.round(W * sc), h = Math.round(H * sc);
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    const cx = c.getContext('2d');
    cx.fillStyle = '#fff'; cx.fillRect(0, 0, w, h);
    cx.drawImage(img, 0, 0, w, h);
    const blob = await canvasToBlob(c, 'image/jpeg', 0.9);
    return { blob, w, h };
  } catch (e) {
    return { blob: file, w: 0, h: 0 };
  }
}

async function runOcrOnFile(file) {
  if (!file) return;
  if (state.ocr.previewUrl) { try { URL.revokeObjectURL(state.ocr.previewUrl); } catch (e) { /* ignore */ } }
  state.ocr = { busy: true, candidates: [], checked: [], previewUrl: URL.createObjectURL(file), text: '', done: false };
  const pv = $('#ocrPreview');
  pv.src = state.ocr.previewUrl;
  $('#ocrPreviewWrap').classList.remove('hidden');
  $('#ocrCands').innerHTML = '';
  $('#ocrRawWrap').classList.add('hidden');
  const msg = $('#ocrMsg');
  msg.className = 'ocr-msg';
  msg.textContent = '사진을 준비하고 있어요…';
  $('#ocrAddBtn').disabled = true;
  ocrProgress('글자 인식 준비 중…', 2);
  try {
    const { blob } = await prepareOcrBlob(file);
    const w = await getOcrWorker();
    const res = await w.recognize(blob);
    const text = (res && res.data && res.data.text) ? res.data.text : '';
    state.ocr.text = text;
    state.ocr.done = true;
    state.ocr.busy = false;
    $('#ocrProg').classList.add('hidden');
    state.ocr.candidates = parseMenuCandidates(text);
    state.ocr.checked = state.ocr.candidates.map(() => true);
    renderOcrCandidates();
    $('#ocrRaw').textContent = text || '(인식된 글자 없음)';
    $('#ocrRawWrap').classList.remove('hidden');
    if (!state.ocr.candidates.length) {
      msg.className = 'ocr-msg err';
      msg.textContent = '사진에서 메뉴 후보를 찾지 못했어요. 글자가 또렷한 사진으로 다시 찍거나, [＋ 직접 추가]로 메뉴를 입력해 주세요.';
    } else {
      msg.className = 'ocr-msg ok';
      msg.textContent = '후보 ' + state.ocr.candidates.length + '개를 찾았어요. 추가할 메뉴를 체크한 뒤 [선택한 메뉴 추가]를 눌러 주세요. (승인번호·사업자번호·전화·합계 줄은 자동으로 제외했어요)';
    }
  } catch (err) {
    state.ocr.busy = false;
    state.ocr.done = false;
    $('#ocrProg').classList.add('hidden');
    msg.className = 'ocr-msg err';
    msg.textContent = '⚠️ 글자 인식 엔진을 불러오지 못했어요 (오프라인이거나 CDN 차단). 화면의 [닫기] 후 [＋ 직접 추가]로 메뉴를 직접 입력해 주세요.';
    $('#ocrCands').innerHTML = '<button class="btn-ghost big block" id="ocrFallbackBtn" style="margin-top:4px">＋ 직접 메뉴 추가로 이동</button>';
    const fb = $('#ocrFallbackBtn');
    if (fb) fb.addEventListener('click', () => { closeSheet('ocrSheet'); openMenuSheet(null); });
  }
}

const OCR_SKIP_RE = /(영수증|매출\s*전표|신용\s*카드|체크\s*카드|가맹점|대표\s*자|사업자|주\s*소|전\s*화|승\s*인|카드\s*번호|결제|합\s*계|총\s*액|총\s*금액|부가\s*세|과세|면세|받을\s*금|거스름|할\s*인|쿠폰|포인트|테이블|주문\s*번호|일\s*시|매\s*장|고객\s*용|감사합니다|TEL|FAX|www\.|http)/i;
const OCR_HEADER_RE = /^(메\s*뉴\s*판?|MENU|메뉴\s*이미지|가격|수량)$/i;

function parseMenuCandidates(rawText) {
  const text = String(rawText || '');
  const lines = text.split(/\r?\n/).map((l) => l.replace(/[\u00a0\u2000-\u200b]/g, ' ').replace(/\s+/g, ' ').trim()).filter(Boolean);
  const out = [];
  const seen = new Set();
  const push = (name, price) => {
    const nm = String(name || '').replace(/^[•·\-\*\.\s]+/, '').replace(/[\s:·,]+$/, '').trim();
    if (nm.length < 2 || nm.length > 40) return;
    if (!/[가-힣A-Za-z]{2,}/.test(nm)) return;
    if (OCR_SKIP_RE.test(nm) || OCR_HEADER_RE.test(nm)) return;
    if (!price && /(메뉴판|메\s*뉴)$/.test(nm)) return; // 제목 줄(예: "자매국수 메뉴판")
    const key = nm.replace(/\s/g, '') + '|' + price;
    if (seen.has(key)) return;
    seen.add(key);
    out.push({ name: nm, price: price || 0 });
  };

  let lastNoPrice = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    // 명백한 제외 줄
    if (/\d{3}\s*[-–]\s*\d{2}\s*[-–]\s*\d{5}/.test(line)) continue;              // 사업자등록번호
    if (/승인\s*(번호)?|APPROVAL/i.test(line) && /\d{5,}/.test(line)) continue;     // 승인번호
    if (/\d{4}\s*[-*\s]\s*\d{4}\s*[-*\s]\s*\d{4}\s*[-*\s]\s*\d{4}/.test(line)) continue; // 카드번호
    if (/(^|[^\d])0\d{1,2}\s*[-.)\s]\s*\d{3,4}\s*[-.\s]\s*\d{4}(\D|$)/.test(line)) continue; // 전화번호
    if (/\d{4}\s*[-./]\s*\d{1,2}\s*[-./]\s*\d{1,2}/.test(line)) continue;          // 날짜
    if (/\d{1,2}\s*:\s*\d{2}/.test(line)) continue;                                  // 시간
    if (OCR_SKIP_RE.test(line)) continue;
    if (OCR_HEADER_RE.test(line)) continue;

    // 가격만 있는 줄 → 직전 가격 없는 후보에 가격 붙이기
    const purePrice = line.match(/^[₩\\]?\s*(\d{1,3}(?:[.,]\d{3})+|\d{3,})\s*(원)?$/);
    if (purePrice) {
      if (lastNoPrice && !lastNoPrice.price) lastNoPrice.price = parseInt(purePrice[1].replace(/[.,]/g, ''), 10);
      continue;
    }

    // 가격 추출 (3자리 이상 숫자, 쉼표·점 천 단위 허용, 원 옵션)
    const priceMatches = [];
    const re = /(\d{1,3}(?:[.,]\d{3})+|\d{3,})\s*(원)?/g;
    let m;
    while ((m = re.exec(line))) {
      const n = parseInt(m[1].replace(/[.,]/g, ''), 10);
      if (n >= 500 && n <= 3000000) priceMatches.push({ n, start: m.index, end: m.index + m[0].length, raw: m[0] });
    }

    if (priceMatches.length) {
      const price = priceMatches[0].n;
      let name = line;
      // 뒤에서부터 가격 토큰 제거
      for (let k = priceMatches.length - 1; k >= 0; k--) {
        name = name.slice(0, priceMatches[k].start) + ' ' + name.slice(priceMatches[k].end);
      }
      name = name.replace(/[₩\\]/g, ' ').replace(/\s+/g, ' ').trim();
      const before = out.length;
      push(name, price);
      if (out.length > before) lastNoPrice = null;
    } else {
      if (/\d/.test(line)) continue; // 숫자가 남은 줄(수량·번호 등)은 메뉴 후보에서 제외
      const before = out.length;
      push(line, 0);
      if (out.length > before) lastNoPrice = out[out.length - 1];
    }
  }
  return out;
}

function renderOcrCandidates() {
  const wrap = $('#ocrCands');
  const cands = state.ocr.candidates;
  wrap.innerHTML = cands.map((c, i) =>
    '<label class="cand' + (state.ocr.checked[i] ? '' : ' off') + '" data-i="' + i + '">' +
      '<input type="checkbox" class="cand-chk" data-i="' + i + '"' + (state.ocr.checked[i] ? ' checked' : '') + '>' +
      '<span class="cand-name">' + esc(c.name) + '</span>' +
      '<span class="cand-price' + (c.price ? '' : ' none') + '">' + (c.price ? esc(fmtWon(c.price)) : '가격 미상') + '</span>' +
    '</label>').join('');
  updateOcrAddBtn();
}
function updateOcrAddBtn() {
  const n = state.ocr.checked.filter(Boolean).length;
  const btn = $('#ocrAddBtn');
  btn.textContent = '선택한 메뉴 추가 (' + n + ')';
  btn.disabled = n === 0 || state.ocr.busy;
}

function ocrAddSelected() {
  const p = currentPlace();
  if (!p) return;
  const picked = state.ocr.candidates.filter((c, i) => state.ocr.checked[i]);
  if (!picked.length) { toast('추가할 메뉴를 체크해 주세요'); return; }
  picked.forEach((c) => {
    p.menus.push({ id: uid('m'), name: c.name, price: c.price || 0, qty: 1, rating: 0, note: '' });
  });
  touch(p); persist();
  closeSheet('ocrSheet');
  renderDetail();
  toast('사진에서 메뉴 ' + picked.length + '개를 추가했어요');
}

/* ─────────────────────────────────────────────────────────────
 * 10. 사진 추가 · 확대 보기 · ZIP
 * ───────────────────────────────────────────────────────────── */
function openPhotoSheet() {
  state.photoTag = '음식';
  renderPhotoTagPick();
  $('#filePhotoCam').value = '';
  $('#filePhotoAlbum').value = '';
  openSheet('photoSheet');
}
function renderPhotoTagPick() {
  $('#photoTagPick').innerHTML = PHOTO_TAGS.map((t) =>
    '<button type="button" class="' + (state.photoTag === t ? 'on' : '') + '" data-ptag="' + esc(t) + '">' + esc(t) + '</button>').join('');
}

async function addPhotoFiles(fileList) {
  const p = currentPlace();
  if (!p || !fileList || !fileList.length) return;
  const files = Array.from(fileList);
  let ok = 0;
  toast('사진 저장 중…', 1200);
  for (const f of files) {
    try {
      const rec = await processImageToRecord(f, p.id, state.photoTag);
      await photoPut(rec);
      ok++;
    } catch (e) {
      toast('이 사진은 열 수 없어요 (HEIC는 JPEG로 저장 후 선택해 주세요)');
    }
  }
  closeSheet('photoSheet');
  if (ok) {
    state.photos = await photoListFor(p.id);
    await refreshPhotoCounts();
    renderDetail();
    toast('사진 ' + ok + '장을 저장했어요 (이 기기의 IndexedDB)');
  }
}

function openViewer(idx) {
  if (!state.photos.length) return;
  state.viewerIdx = Math.max(0, Math.min(state.photos.length - 1, idx));
  renderViewer();
  $('#photoViewer').classList.remove('hidden');
}
function renderViewer() {
  const ph = state.photos[state.viewerIdx];
  if (!ph) return;
  const old = $('#pvImg').dataset.url;
  if (old) { try { URL.revokeObjectURL(old); } catch (e) { /* ignore */ } }
  const url = URL.createObjectURL(ph.blob);
  const img = $('#pvImg');
  img.dataset.url = url;
  img.src = url;
  $('#pvTag').textContent = ph.tag;
  $('#pvCount').textContent = (state.viewerIdx + 1) + ' / ' + state.photos.length;
}
function closeViewer() {
  $('#photoViewer').classList.add('hidden');
  const img = $('#pvImg');
  if (img.dataset.url) { try { URL.revokeObjectURL(img.dataset.url); } catch (e) { /* ignore */ } img.dataset.url = ''; }
  img.removeAttribute('src');
  state.viewerIdx = -1;
}
function viewerStep(d) {
  if (!state.photos.length) return;
  state.viewerIdx = (state.viewerIdx + d + state.photos.length) % state.photos.length;
  renderViewer();
}
function viewerSave() {
  const ph = state.photos[state.viewerIdx];
  if (!ph) return;
  const p = currentPlace();
  const name = (p ? p.name : '사진') + '_' + ph.tag + '_' + (state.viewerIdx + 1) + '.jpg';
  saveBlob(ph.blob, name.replace(/[\\/:*?"<>|]/g, '_'));
  toast('사진을 저장했어요');
}
function viewerDelete() {
  const ph = state.photos[state.viewerIdx];
  if (!ph) return;
  askConfirm('사진을 삭제할까요?', '이 사진을 이 기기(IndexedDB)에서 지워요. 되돌릴 수 없어요.', '삭제', async () => {
    try { await photoDelete(ph.id); } catch (e) { /* ignore */ }
    const p = currentPlace();
    if (p) state.photos = await photoListFor(p.id);
    await refreshPhotoCounts();
    closeViewer();
    renderDetail();
    toast('사진을 삭제했어요');
  });
}

/* ZIP (무압축 store) */
function crc32(buf) {
  let crc = 0xFFFFFFFF;
  for (let i = 0; i < buf.length; i++) {
    crc ^= buf[i];
    for (let k = 0; k < 8; k++) crc = (crc >>> 1) ^ (0xEDB88320 & -(crc & 1));
  }
  return (crc ^ 0xFFFFFFFF) >>> 0;
}
function buildZip(files) {
  const enc = new TextEncoder();
  const chunks = [], central = [];
  let offset = 0;
  for (const f of files) {
    const name = enc.encode(f.name), data = f.data, crc = crc32(data);
    const lh = new DataView(new ArrayBuffer(30));
    lh.setUint32(0, 0x04034b50, true); lh.setUint16(4, 20, true); lh.setUint16(6, 0x0800, true); lh.setUint16(8, 0, true);
    lh.setUint16(10, 24576, true); lh.setUint16(12, 23966, true);
    lh.setUint32(14, crc, true); lh.setUint32(18, data.length, true); lh.setUint32(22, data.length, true);
    lh.setUint16(26, name.length, true); lh.setUint16(28, 0, true);
    chunks.push(new Uint8Array(lh.buffer), name, data);
    const ch = new DataView(new ArrayBuffer(46));
    ch.setUint32(0, 0x02014b50, true); ch.setUint16(4, 20, true); ch.setUint16(6, 20, true); ch.setUint16(8, 0x0800, true);
    ch.setUint16(10, 0, true); ch.setUint16(12, 24576, true); ch.setUint16(14, 23966, true);
    ch.setUint32(16, crc, true); ch.setUint32(20, data.length, true); ch.setUint32(24, data.length, true);
    ch.setUint16(28, name.length, true); ch.setUint16(30, 0, true); ch.setUint16(32, 0, true); ch.setUint16(34, 0, true);
    ch.setUint16(36, 0, true); ch.setUint32(38, 0, true); ch.setUint32(42, offset, true);
    central.push(new Uint8Array(ch.buffer), name);
    offset += 30 + name.length + data.length;
  }
  let centralSize = 0; for (const c of central) centralSize += c.length;
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true); end.setUint16(4, 0, true); end.setUint16(6, 0, true);
  end.setUint16(8, files.length, true); end.setUint16(10, files.length, true);
  end.setUint32(12, centralSize, true); end.setUint32(16, offset, true); end.setUint16(20, 0, true);
  return new Blob([...chunks, ...central, new Uint8Array(end.buffer)], { type: 'application/zip' });
}
async function downloadPhotoZip(p) {
  if (!state.photos.length) { toast('저장할 사진이 없어요'); return; }
  const files = [];
  for (let i = 0; i < state.photos.length; i++) {
    const ph = state.photos[i];
    const buf = new Uint8Array(await ph.blob.arrayBuffer());
    files.push({ name: pad2(i + 1) + '_' + ph.tag + '.jpg', data: buf });
  }
  const zip = buildZip(files);
  saveBlob(zip, (p.name || '리뷰노트').replace(/[\\/:*?"<>|\s]/g, '_') + '_사진_' + files.length + '장.zip');
  toast('사진 ' + files.length + '장을 ZIP으로 저장했어요 (' + (zip.size / 1024 / 1024).toFixed(2) + 'MB)');
}

/* ─────────────────────────────────────────────────────────────
 * 11. ChatGPT용 복사문 생성 · 클립보드
 * ───────────────────────────────────────────────────────────── */
function resolvedCopyMode(p, override) {
  const m = override || p.copyMode || '';
  if (COPY_MODES.some((c) => c.id === m)) return m;
  return p.isPromo ? 'promo' : 'money';
}

function buildCopyText(place, modeOverride) {
  const p = place;
  const mode = resolvedCopyMode(p, modeOverride);
  const memo = String(p.memo || '').trim();

  if (mode === 'memo') return memo || '(메모가 비어 있어요)';

  const L = [];
  L.push('■ 가게 정보');
  L.push('상호: ' + (p.name || ''));
  if (p.address) L.push('주소: ' + p.address);
  if (p.phone) L.push('전화: ' + p.phone);
  if (p.category) L.push('카테고리: ' + p.category);
  let link = p.naverUrl || (p.name ? naverMapUrl(p.name) : '');
  try { link = decodeURIComponent(link); } catch (e) { /* 인코딩 깨짐 무시 */ }
  link = link.replace(/\s/g, '%20');
  if (link) L.push('네이버 지도: ' + link);
  L.push('방문: ' + fmtVisit(p));
  if (p.isPromo) L.push('체험단: 협찬·제공' + (p.promoDetail ? ' — ' + p.promoDetail : ''));
  L.push('');

  const menus = p.menus || [];
  if (menus.length) {
    let total = 0;
    menus.forEach((m) => { total += (Number(m.price) || 0) * (Number(m.qty) || 1); });
    L.push('■ 주문 메뉴 (' + menus.length + '개' + (total ? ' · 총 ' + fmtWon(total) : '') + ')');
    menus.forEach((m) => {
      let line = '- ' + m.name;
      const qty = Number(m.qty) || 1;
      if (qty > 1) {
        line += ' ×' + qty;
        if (Number(m.price)) line += ' · ' + fmtWon(m.price) + '/개 (합 ' + fmtWon((Number(m.price) || 0) * qty) + ')';
      } else if (Number(m.price)) {
        line += ' · ' + fmtWon(m.price);
      }
      if (m.rating) line += ' · ' + starsStr(m.rating);
      if (m.note) line += ' · "' + m.note + '"';
      L.push(line);
    });
  } else {
    L.push('■ 주문 메뉴: (기록 없음)');
  }
  L.push('');

  const evals = [];
  if (p.taste) evals.push('맛 ' + p.taste);
  if (p.salt) evals.push('간 ' + p.salt);
  if (p.amount) evals.push('양 ' + p.amount);
  if (p.tags && p.tags.length) evals.push(p.tags.join(', '));
  if (p.rating || evals.length) {
    L.push('■ 평가');
    if (p.rating) L.push('전체: ' + starsStr(p.rating) + ' (' + p.rating + '/5)');
    if (evals.length) L.push(evals.join(' · '));
    L.push('');
  }

  L.push('■ 내가 적은 메모');
  L.push(memo || '(메모 없음)');
  L.push('');
  L.push('─────────');

  if (mode === 'promo') {
    L.push('[ChatGPT 지시문 · 체험단 후기용]');
    L.push('1) 위 메모를 바탕으로 네이버 블로그 체험단 후기를 써줘. 방문 날짜·제공 내역·메뉴·가격·맛 평가를 자연스럽게 녹이고, 직접 경험한 것만 과장 없이 써줘. 분량은 공백 제외 1,200~1,800자, 제목은 30자 이내.');
    L.push('2) 글 맨 아래에 "본 후기는 업체로부터 ' + (p.promoDetail || '제공 내역') + '을 제공받아 작성한 후기입니다." 라는 공정위 문구를 반드시 넣어줘. 가격·제공 내역은 내가 적은 그대로만 쓰고 추측하지 마.');
  } else {
    L.push('[ChatGPT 지시문 · 돈읽는곰 스타일]');
    L.push('1) 위 메모를 바탕으로 네이버 블로그 글을 써줘. 짧은 문장과 여백 위주로, ~함/~임/~됨 종결과 번호·소제목 없이 ~해요/~입니다체로 쓰고, 핵심 숫자와 내 돈 계산(가격·수량·총액·인당)을 앞세워줘. 분량은 공백 제외 1,500~2,300자, 제목은 34자 이내.');
    L.push('2) 본문에 1:1 정사각 이미지 7~8장 구성을 제안하고, 확인되지 않은 사실은 추측하지 말고 내 메모에 있는 내용만 써줘.');
  }
  return L.join('\n');
}

async function copyTextToClipboard(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (e) { /* fallback */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed'; ta.style.top = '-1000px'; ta.style.left = '0'; ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus(); ta.select();
    try { ta.setSelectionRange(0, text.length); } catch (e2) { /* ignore */ }
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch (e3) { return false; }
}

function markCopied(p, mode) {
  p.copyMode = mode;
  if (p.status === 'draft') p.status = 'copied';
  p.copyCount = (p.copyCount || 0) + 1;
  p.lastCopiedAt = new Date().toISOString();
  touch(p); persist();
  if (state.currentId === p.id) renderDetail();
  renderHome();
}

async function quickCopy() {
  const p = currentPlace();
  if (!p) return;
  const mode = resolvedCopyMode(p);
  const text = buildCopyText(p, mode);
  const ok = await copyTextToClipboard(text);
  window.__rn = window.__rn || {};
  window.__rn.lastCopied = ok ? text : '';
  if (ok) {
    markCopied(p, mode);
    const label = COPY_MODES.find((c) => c.id === mode).label;
    toast('📋 복사 완료! ChatGPT에 붙여넣기 (' + label + ')', 2600);
  } else {
    openCopySheet();
    toast('클립보드 권한이 없어 미리보기에서 직접 복사해 주세요');
  }
}

function openCopySheet() {
  const p = currentPlace();
  if (!p) return;
  state.copyMode = resolvedCopyMode(p);
  renderCopySheet();
  openSheet('copySheet', { tall: true });
}
function renderCopySheet() {
  const p = currentPlace();
  if (!p) return;
  const mode = state.copyMode || resolvedCopyMode(p);
  $$('#copyModes .cmode').forEach((b) => b.classList.toggle('active', b.dataset.mode === mode));
  $('#copyPromoNotice').classList.toggle('hidden', !(p.isPromo && mode !== 'memo'));
  $('#copyText').value = buildCopyText(p, mode);
}
async function copyFromSheet() {
  const p = currentPlace();
  if (!p) return;
  const text = $('#copyText').value;
  const ok = await copyTextToClipboard(text);
  window.__rn = window.__rn || {};
  window.__rn.lastCopied = ok ? text : '';
  if (ok) {
    markCopied(p, state.copyMode || resolvedCopyMode(p));
    state.copyMode = p.copyMode || state.copyMode;
    toast('📋 복사 완료! ChatGPT에 붙여넣기', 2400);
  } else {
    toast('복사 실패 — 텍스트를 길게 눌러 직접 복사해 주세요');
  }
}

/* ─────────────────────────────────────────────────────────────
 * 12. 이벤트 바인딩 · 초기화
 * ───────────────────────────────────────────────────────────── */
function bindStaticEvents() {
  // 홈
  $('#btnNewPlace').addEventListener('click', () => openPlaceSheet(null));
  $('#placeList').addEventListener('click', onPlaceListClick);
  $('#placeSearch').addEventListener('input', (e) => { state.query = e.target.value; renderHome(); });
  $('#statusFilter').addEventListener('click', (e) => {
    const b = e.target.closest('.fchip');
    if (!b) return;
    state.filter = b.dataset.f;
    renderHome();
  });

  // 상세
  $('#btnBack').addEventListener('click', () => { location.hash = ''; });
  $('#btnEditPlace').addEventListener('click', () => { const p = currentPlace(); if (p) openPlaceSheet(p); });
  $('#btnDeletePlace').addEventListener('click', () => {
    const p = currentPlace();
    if (!p) return;
    askConfirm('가게를 삭제할까요?', '「' + (p.name || '') + '」의 메뉴·메모·사진이 모두 이 기기에서 지워져요. 되돌릴 수 없어요.', '삭제', async () => {
      try { await photoDeleteForPlace(p.id); } catch (e) { /* ignore */ }
      state.places = state.places.filter((x) => x.id !== p.id);
      persist();
      await refreshPhotoCounts();
      closeAllSheets();
      location.hash = '';
      toast('가게를 삭제했어요');
    });
  });
  $('#detailBody').addEventListener('click', onDetailClick);
  $('#btnQuickCopy').addEventListener('click', quickCopy);
  $('#btnOpenCopySheet').addEventListener('click', openCopySheet);

  // 공통 시트 닫기
  $('#sheetBack').addEventListener('click', () => { closeSheet(); });
  document.addEventListener('click', (e) => {
    const c = e.target.closest('[data-close]');
    if (c) closeSheet(c.dataset.close);
  });

  // 가게 시트
  $('#npSearchBtn').addEventListener('click', naverSearch);
  $('#npQuery').addEventListener('input', updateSheetNaverLink);
  $('#npQuery').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); naverSearch(); } });
  $('#pfName').addEventListener('input', updateSheetNaverLink);
  $('#npSave').addEventListener('click', savePlaceSheet);

  // 메뉴 시트
  $('#mfStars').addEventListener('click', (e) => {
    const b = e.target.closest('[data-mstar]');
    if (!b) return;
    const v = Number(b.dataset.mstar);
    renderMenuStarRow(state.menuStar === v ? 0 : v);
  });
  $('#msSave').addEventListener('click', saveMenuSheet);

  // OCR 시트
  $('#fileOcrCam').addEventListener('change', (e) => { const f = e.target.files && e.target.files[0]; if (f) runOcrOnFile(f); });
  $('#fileOcrAlbum').addEventListener('change', (e) => { const f = e.target.files && e.target.files[0]; if (f) runOcrOnFile(f); });
  $('#ocrCands').addEventListener('change', (e) => {
    const chk = e.target.closest('.cand-chk');
    if (!chk) return;
    const i = Number(chk.dataset.i);
    state.ocr.checked[i] = chk.checked;
    const lab = chk.closest('.cand');
    if (lab) lab.classList.toggle('off', !chk.checked);
    updateOcrAddBtn();
  });
  $('#ocrAddBtn').addEventListener('click', ocrAddSelected);

  // 사진 시트
  $('#photoTagPick').addEventListener('click', (e) => {
    const b = e.target.closest('[data-ptag]');
    if (!b) return;
    state.photoTag = b.dataset.ptag;
    renderPhotoTagPick();
  });
  $('#filePhotoCam').addEventListener('change', (e) => addPhotoFiles(e.target.files));
  $('#filePhotoAlbum').addEventListener('change', (e) => addPhotoFiles(e.target.files));

  // 사진 뷰어
  $('#pvClose').addEventListener('click', closeViewer);
  $('#pvPrev').addEventListener('click', () => viewerStep(-1));
  $('#pvNext').addEventListener('click', () => viewerStep(1));
  $('#pvSave').addEventListener('click', viewerSave);
  $('#pvDel').addEventListener('click', viewerDelete);

  // 복사 시트
  $('#copyModes').addEventListener('click', (e) => {
    const b = e.target.closest('.cmode');
    if (!b) return;
    state.copyMode = b.dataset.mode;
    renderCopySheet();
  });
  $('#copyDoBtn').addEventListener('click', copyFromSheet);

  // 확인 시트
  $('#cfOk').addEventListener('click', () => {
    const fn = state.confirmAction;
    state.confirmAction = null;
    closeSheet('confirmSheet');
    if (typeof fn === 'function') fn();
  });

  // 키보드: 시트 본문 안 입력칸이 포커스되면 보이는 영역 가운데로 스크롤 (하단 버튼이 덮지 않게)
  document.addEventListener('focusin', (e) => {
    const body = e.target.closest && e.target.closest('.sheet-body');
    if (!body) return;
    setTimeout(() => {
      try { e.target.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (err) { /* ignore */ }
    }, 260);
  });

  // iOS visualViewport (키보드가 올라오면 시트 높이를 가시 영역에 맞춤)
  if (window.visualViewport) {
    const applyVV = () => {
      const vv = window.visualViewport;
      document.documentElement.style.setProperty('--vvh', Math.round(vv.height) + 'px');
    };
    window.visualViewport.addEventListener('resize', applyVV);
    window.visualViewport.addEventListener('scroll', applyVV);
    applyVV();
  }

  // 페이지 이탈/백그라운드 시 메모 저장 flush
  const flush = () => {
    const p = currentPlace();
    if (p && memoDebounce) { clearTimeout(memoDebounce); memoDebounce = null; touch(p); persist(); }
    if (p && promoDebounce) { clearTimeout(promoDebounce); promoDebounce = null; touch(p); persist(); }
  };
  window.addEventListener('pagehide', flush);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flush(); });
  window.addEventListener('hashchange', route);
}

function registerSW() {
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('./sw.js').catch(() => { /* 오프라인/미지원 무시 */ });
    });
  }
}

async function init() {
  loadPlaces();
  await refreshPhotoCounts();
  bindStaticEvents();
  registerSW();
  route();
  window.__rn = {
    state,
    getPlace,
    buildCopyText,
    parseMenuCandidates,
    lastCopied: '',
    version: '1.0',
  };
}

document.addEventListener('DOMContentLoaded', init);
