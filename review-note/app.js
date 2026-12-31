/* 리뷰노트 PRO V1.2 — 체험단 현장 리뷰노트
 * 순수 브라우저 기술(localStorage + IndexedDB + Service Worker) + 기존 travel-naver-proxy 재사용 + 무료 Tesseract.js(CDN)
 * V1.1: 빈 필터 CTA · 도중 튕김 자동 복원(rn_v11_session) · 💾 저장하고 목록으로 · 카테고리/이용 방식/지역 분류·필터
 * V1.2: 유형(맛집·카페·숙소·명소·쇼핑·체험/기타)별 맞춤 실시간 평가 문항·태그 · 유형 전환에도 evalByType으로 선택 보존
 *       맛집·카페 배달 시 '포장/배달' 보조 문항 · 복사문/미리보기 현재 유형 라벨 출력 · V1.1 데이터 100% 호환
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
const LS_SESSION = 'rn_v11_session';
const DB_NAME = 'reviewnote-pro-v1';
const DB_VER = 1;
const DB_STORE = 'photos';

const STATUS = { draft: '작성중', copied: 'ChatGPT 복사완료', published: '발행완료' };
const STATUS_SHORT = { draft: '작성중', copied: '복사완료', published: '발행완료' };
const STATUS_NEXT = { draft: 'copied', copied: 'published', published: 'draft' };
const CATS = ['맛집', '카페', '숙소', '명소', '쇼핑', '제품·기타']; // V1.2: 쇼핑 추가 · '제품·기타'는 저장값 유지(화면 표시는 체험/기타)
const CATS_FILTER = ['all'].concat(CATS);
const VISIT_TYPES = ['방문', '배달', '포장', '배송'];
const REGIONS = ['제주', '서울', '경기', '부산', '강원', '인천', '대구', '대전', '광주', '울산', '경북', '경남', '전북', '전남', '충북', '충남', '세종'];
const REGION_PATTERNS = [
  ['제주', /^(제주특별자치도|제주도|제주)/],
  ['서울', /^(서울특별시|서울)/],
  ['경기', /^(경기도|경기)/],
  ['부산', /^(부산광역시|부산)/],
  ['강원', /^(강원특별자치도|강원도|강원)/],
  ['인천', /^(인천광역시|인천)/],
  ['대구', /^(대구광역시|대구)/],
  ['대전', /^(대전광역시|대전)/],
  ['광주', /^(광주광역시|광주)/],
  ['울산', /^(울산광역시|울산)/],
  ['경북', /^(경상북도|경북)/],
  ['경남', /^(경상남도|경남)/],
  ['전북', /^(전북특별자치도|전라북도|전북)/],
  ['전남', /^(전라남도|전남)/],
  ['충북', /^(충청북도|충북)/],
  ['충남', /^(충청남도|충남)/],
  ['세종', /^(세종특별자치시|세종)/],
];
function inferRegion(address) {
  const s = String(address || '').trim();
  if (!s) return '';
  for (const pair of REGION_PATTERNS) { if (pair[1].test(s)) return pair[0]; }
  return '';
}
function normCategory(c) {
  if (!c) return '맛집';
  const s = String(c).trim();
  // V1.2: 체험/기타·기타·제품은 모두 V1.1 저장값 '제품·기타'로 매핑(기존 데이터 그대로 호환)
  if (s === '기타' || s === '제품' || s === '제품·기타' || s === '체험/기타' || s === '체험') return '제품·기타';
  return CATS.includes(s) ? s : '맛집';
}
function normVisitType(v) { return VISIT_TYPES.includes(v) ? v : '방문'; }
function catLabel(c) { const n = normCategory(c); return n === '제품·기타' ? '체험/기타' : n; }

/* V1.2: 유형별 맞춤 실시간 평가 정의 — 유형(카테고리)마다 3줄 핵심 문항 + 맞춤 태그 + (배달 시) 보조 문항 */
const EVAL_TYPES = {
  '맛집': {
    icon: '⭐', title: '⭐ 실시간 맛 평가', evalLabel: '맛 평가',
    fields: [
      { key: 'taste', label: '맛', items: ['존맛', '맛있음', '무난', '아쉬움'] },
      { key: 'salt', label: '간', items: ['딱좋음', '짭짤', '싱거움', '달달'] },
      { key: 'amount', label: '양', items: ['푸짐', '적당', '아쉬움'] },
    ],
    delivery: { key: 'delivery', label: '포장/배달', items: ['깔끔', '신속', '보통', '아쉬움'] },
    tags: ['친절', '분위기', '재방문', '주차', '혼밥 가능', '웨이팅', '가성비', '뷰 좋음', '조용함', '포장 가능'],
  },
  '카페': {
    icon: '☕', title: '☕ 실시간 카페 평가', evalLabel: '카페 평가',
    fields: [
      { key: 'drink', label: '음료/커피', items: ['인생맛', '맛있음', '무난', '아쉬움'] },
      { key: 'dessert', label: '디저트', items: ['훌륭', '맛있음', '보통', '아쉬움'] },
      { key: 'seat', label: '좌석/공간', items: ['넉넉', '적당', '협소'] },
    ],
    delivery: { key: 'delivery', label: '포장/배달', items: ['깔끔', '신속', '보통', '아쉬움'] },
    tags: ['분위기', '인테리어', '콘센트', '조용함', '뷰 좋음', '주차', '테이크아웃', '가성비', '재방문'],
  },
  '숙소': {
    icon: '🏨', title: '🏨 실시간 숙소 평가', evalLabel: '숙소 평가',
    fields: [
      { key: 'clean', label: '청결', items: ['아주깨끗', '깨끗', '보통', '아쉬움'] },
      { key: 'noise', label: '방음/침구', items: ['꿀잠', '좋음', '보통', '아쉬움'] },
      { key: 'location', label: '위치/접근성', items: ['최고', '편함', '보통', '멀음'] },
    ],
    tags: ['가성비', '친절', '뷰 좋음', '주차', '조식', '어메니티', '수압/온수', '체크인 편함', '조용함', '재방문'],
  },
  '명소': {
    icon: '🏞', title: '🏞 실시간 명소 평가', evalLabel: '명소 평가',
    fields: [
      { key: 'sight', label: '볼거리', items: ['최고', '좋음', '무난', '아쉬움'] },
      { key: 'crowd', label: '혼잡도', items: ['한적', '적당', '붐빔'] },
      { key: 'course', label: '동선/체력', items: ['편함', '보통', '힘듦'] },
    ],
    tags: ['인생샷', '뷰 좋음', '주차', '가족추천', '커플추천', '무료/가성비', '화장실', '재방문'],
  },
  '쇼핑': {
    icon: '🛍', title: '🛍 실시간 매장 평가', evalLabel: '매장 평가',
    fields: [
      { key: 'goods', label: '상품 구성', items: ['알참', '좋음', '보통', '아쉬움'] },
      { key: 'price', label: '가격대', items: ['가성비', '적당', '비쌈'] },
      { key: 'kindness', label: '친절도', items: ['아주친절', '친절', '보통', '아쉬움'] },
    ],
    tags: ['분위기', '주차', '포장/선물', '접근성', '신상/트렌디', '재방문'],
  },
  '체험/기타': {
    icon: '✨', title: '✨ 실시간 체험 평가', evalLabel: '체험 평가',
    fields: [
      { key: 'satisfy', label: '만족도', items: ['최고', '좋음', '보통', '아쉬움'] },
      { key: 'facility', label: '시설/위생', items: ['아주깨끗', '깨끗', '보통', '아쉬움'] },
      { key: 'service', label: '응대/설명', items: ['친절', '보통', '아쉬움'] },
    ],
    tags: ['가성비', '예약 편함', '주차', '분위기', '초보추천', '재방문'],
  },
};
const EVAL_TYPE_KEYS = ['맛집', '카페', '숙소', '명소', '쇼핑', '체험/기타']; // 빠른 전환 칩 순서
function evalTypeOf(category) { const c = normCategory(category); return c === '제품·기타' ? '체험/기타' : c; }
function evalTypeVal(t) { return t === '체험/기타' ? '제품·기타' : t; }
function copyEvalLabel(label) { return String(label || '').replace(/\//g, '·'); }

/* 유형별 평가 저장: p.evalByType[유형] = { fields:{문항키:값}, tags:[] } — 유형을 바꿔도 다른 유형의 선택은 그대로 남는다 */
function evalRecord(p, type, create) {
  const t = type || evalTypeOf(p.category);
  const map = (p.evalByType && typeof p.evalByType === 'object') ? p.evalByType : null;
  let rec = map ? map[t] : null;
  if (!rec && t === '맛집') {
    // V1.1 예전 맛 평가(taste / salt·seasoning / amount·portion / tags) 그대로 이어받기
    const legacySalt = p.salt || p.seasoning || '';
    const legacyAmount = p.amount || p.portion || '';
    if (p.taste || legacySalt || legacyAmount || (Array.isArray(p.tags) && p.tags.length)) {
      rec = { fields: {}, tags: (p.tags || []).slice() };
      if (p.taste) rec.fields.taste = p.taste;
      if (legacySalt) rec.fields.salt = legacySalt;
      if (legacyAmount) rec.fields.amount = legacyAmount;
      if (map) map[t] = rec;
      else if (create) { p.evalByType = {}; p.evalByType[t] = rec; }
    }
  }
  if (!rec && create) {
    if (!p.evalByType || typeof p.evalByType !== 'object') p.evalByType = {};
    rec = { fields: {}, tags: [] };
    p.evalByType[t] = rec;
  }
  if (rec) {
    if (!rec.fields || typeof rec.fields !== 'object') rec.fields = {};
    if (!Array.isArray(rec.tags)) rec.tags = [];
  }
  return rec;
}
function evalFieldValue(p, t, rec, key) {
  if (rec && rec.fields && rec.fields[key]) return rec.fields[key];
  if (t === '맛집') {
    if (key === 'taste') return p.taste || '';
    if (key === 'salt') return p.salt || p.seasoning || '';
    if (key === 'amount') return p.amount || p.portion || '';
  }
  return '';
}
function evalTagsOf(p, t, rec) {
  if (rec && Array.isArray(rec.tags) && rec.tags.length) return rec.tags;
  if (t === '맛집' && Array.isArray(p.tags)) return p.tags;
  return [];
}
function typeChipsHTML(p, chipClass) {
  const curType = evalTypeOf(p.category);
  return EVAL_TYPE_KEYS.map((t) =>
    '<button type="button" class="chip ' + chipClass + (curType === t ? ' on' : '') + '" data-act="classify" data-field="category" data-val="' + esc(evalTypeVal(t)) + '">' + esc(t) + '</button>'
  ).join('');
}
/* V1.2: 현재 유형 기준 평가 요약(복사문·미리보기 공용) — 예: 청결: 아주깨끗 / 방음·침구: 좋음 / 위치·접근성: 편함 / 태그: 가성비, 조용함 */
function evalSummaryParts(p) {
  const t = evalTypeOf(p.category);
  const def = EVAL_TYPES[t];
  const rec = evalRecord(p, t, false);
  const parts = [];
  def.fields.forEach((f) => {
    const v = evalFieldValue(p, t, rec, f.key);
    if (v) parts.push(copyEvalLabel(f.label) + ': ' + v);
  });
  if (def.delivery && normVisitType(p.visitType) === '배달') {
    const dv = evalFieldValue(p, t, rec, def.delivery.key);
    if (dv) parts.push(copyEvalLabel(def.delivery.label) + ': ' + dv);
  }
  const tags = evalTagsOf(p, t, rec);
  if (tags.length) parts.push('태그: ' + tags.join(', '));
  return parts;
}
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

function toast(msg, ms, pos) {
  const t = $('#toast');
  if (!t) return;
  t.textContent = msg;
  t.classList.toggle('top', pos === 'top');
  const detailOpen = $('#viewDetail') && !$('#viewDetail').classList.contains('hidden');
  t.classList.toggle('detail', detailOpen && pos !== 'top');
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
  catFilter: 'all',
  visitFilter: 'all',
  regionFilter: 'all',
  query: '',
  pinTopId: null,         // 💾 저장하고 목록으로 직후 방금 저장한 가게를 맨 위로
  session: null,          // rn_v11_session (자동 복원)
  regionTouched: false,   // 가게 시트: 지역을 직접 선택/입력했는지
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
    // V1.1 호환 마이그레이션: 기존 V1.0 데이터는 맛집/방문/주소에서 지역 자동 추정 (기존 값을 덮어쓰지 않음)
    p.category = normCategory(p.category);
    p.visitType = normVisitType(p.visitType);
    if (p.region == null) p.region = inferRegion(p.address);
    // V1.2: 유형별 평가 저장소 + V1.1 별칭(seasoning/portion) 호환 — 기존 값은 지우지 않음
    if (!p.evalByType || typeof p.evalByType !== 'object') p.evalByType = {};
    if (!p.salt && p.seasoning) p.salt = p.seasoning;
    if (!p.amount && p.portion) p.amount = p.portion;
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
    name: '', address: '', phone: '', category: '맛집', visitType: '방문', region: '', naverUrl: '', naverSummary: '', highlights: [], thumbUrl: '',
    visitDate: todayStr(), visitTime: nowTimeStr(),
    status: 'draft', isPromo: false, promoDetail: '',
    rating: 0, taste: '', salt: '', amount: '', tags: [], evalByType: {},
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
  // V1.1: 사용자가 직접 시트를 닫았으면(취소·✕·배경) 해당 드래프트는 버린다
  if (sheet && (sheet.id === 'placeSheet' || sheet.id === 'menuSheet') && state.session && state.session.sheet === sheet.id) {
    saveSession({ sheet: null, placeDraft: null, menuDraft: null, editingId: null });
  }
  activeSheets = [];
}
function closeAllSheets() {
  $$('.sheet').forEach((s) => s.classList.add('hidden'));
  $('#sheetBack').classList.remove('show');
  $('#sheetBack').classList.add('hidden');
  $('#sheetBack').classList.remove('above');
  if (state.session && state.session.sheet) saveSession({ sheet: null, placeDraft: null, menuDraft: null, editingId: null });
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
 * 4. 라우터 · 뷰 전환 · V1.1 세션(rn_v11_session)
 * ───────────────────────────────────────────────────────────── */
const SESSION_BASE = { v: 1, view: 'home', activeNoteId: null, sheet: null, editingId: null, placeDraft: null, menuDraft: null, detailDraft: null, scrollY: 0 };

function readSession() {
  try {
    const s = JSON.parse(localStorage.getItem(LS_SESSION) || 'null');
    return (s && typeof s === 'object' && s.v === 1) ? s : null;
  } catch (e) { return null; }
}
function saveSession(patch) {
  const cur = Object.assign({}, SESSION_BASE, state.session || {}, patch || {});
  cur.v = 1; cur.ts = Date.now();
  state.session = cur;
  try { localStorage.setItem(LS_SESSION, JSON.stringify(cur)); } catch (e) { /* 저장공간 초과 등 */ }
}
function clearSessionToList() {
  state.session = Object.assign({}, SESSION_BASE, { ts: Date.now() });
  try { localStorage.setItem(LS_SESSION, JSON.stringify(state.session)); } catch (e) { /* ignore */ }
}
let _placeDraftTimer = null;
let _menuDraftTimer = null;
function schedulePlaceDraftSave() {
  clearTimeout(_placeDraftTimer);
  _placeDraftTimer = setTimeout(() => {
    if (state.session && state.session.sheet === 'placeSheet') saveSession({ placeDraft: capturePlaceDraft() });
  }, 220);
}
function scheduleMenuDraftSave() {
  clearTimeout(_menuDraftTimer);
  _menuDraftTimer = setTimeout(() => {
    if (state.session && state.session.sheet === 'menuSheet') saveSession({ menuDraft: captureMenuDraft() });
  }, 220);
}

function showHomeCore() {
  state.currentId = null;
  state.copyMode = null;
  $('#viewDetail').classList.add('hidden');
  $('#viewHome').classList.remove('hidden');
  renderHome();
}
function showHome() {
  showHomeCore();
  saveSession({ view: 'home', activeNoteId: null, sheet: null, editingId: null, placeDraft: null, menuDraft: null, detailDraft: null, scrollY: 0 });
}

async function openPlaceCore(id, opts) {
  const p = getPlace(id);
  if (!p) return false;
  state.currentId = id;
  state.copyMode = null;
  state.pinTopId = null;
  try { localStorage.setItem(LS_CURRENT, id); } catch (e) { /* ignore */ }
  $('#viewHome').classList.add('hidden');
  $('#viewDetail').classList.remove('hidden');
  try { state.photos = await photoListFor(id); } catch (e) { state.photos = []; }
  renderDetail();
  if (!(opts && opts.keepScroll)) window.scrollTo(0, 0);
  return true;
}

async function openPlace(id) {
  const prev = state.session;
  const keepDetail = (prev && prev.view === 'detail' && prev.activeNoteId === id) ? prev.detailDraft : null;
  const ok = await openPlaceCore(id);
  if (!ok) { location.hash = ''; return; }
  saveSession({ view: 'detail', activeNoteId: id, sheet: null, editingId: null, placeDraft: null, menuDraft: null, detailDraft: keepDetail, scrollY: 0 });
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

function applyDetailDraft(p, d) {
  if (!p || !d || d.id !== p.id) return;
  let changed = false;
  if (typeof d.memo === 'string' && d.memo !== p.memo) { p.memo = d.memo; changed = true; }
  if (typeof d.promoDetail === 'string' && d.promoDetail !== p.promoDetail) { p.promoDetail = d.promoDetail; changed = true; }
  if (changed) { touch(p); persist(); }
}

function restoreSession() {
  const s = readSession();
  state.session = s;
  if (!s) {
    if (location.hash) route(); else showHome();
    return false;
  }
  const id = s.activeNoteId;
  const p = id ? getPlace(id) : null;
  // 1) 가게 등록·편집 시트 작성 중 튕긴 경우 → 시트 그대로 복원
  if (s.sheet === 'placeSheet' && s.placeDraft) {
    if (p) {
      openPlaceCore(p.id, { keepScroll: true });
      try { history.replaceState(null, '', '#p/' + encodeURIComponent(p.id)); } catch (e) { /* ignore */ }
    } else {
      showHomeCore();
      try { history.replaceState(null, '', location.pathname + location.search); } catch (e) { /* ignore */ }
    }
    saveSession({ view: p ? 'detail' : 'home', activeNoteId: p ? p.id : null, sheet: 'placeSheet', editingId: s.editingId || null, placeDraft: s.placeDraft, menuDraft: null, detailDraft: s.detailDraft || null, scrollY: s.scrollY || 0 });
    openPlaceSheetBase(p, s.placeDraft);
    toast('이전 작성 내용을 이어서 열었어요', 2600, 'top');
    return true;
  }
  // 2) 상세 화면(또는 메뉴 시트) 작성 중 튕긴 경우 → 같은 가게·입력 그대로 복원
  if (p && (s.view === 'detail' || s.sheet === 'menuSheet')) {
    applyDetailDraft(p, s.detailDraft);
    const reopenMenu = (s.sheet === 'menuSheet' && s.menuDraft) ? s.menuDraft : null;
    openPlaceCore(p.id, { keepScroll: true }).then(() => {
      if (reopenMenu) openMenuSheetBase(null, reopenMenu);
      if (s.scrollY) setTimeout(() => { try { window.scrollTo(0, s.scrollY); } catch (e) { /* ignore */ } }, 120);
    });
    try { history.replaceState(null, '', '#p/' + encodeURIComponent(p.id)); } catch (e) { /* ignore */ }
    saveSession({ view: 'detail', activeNoteId: p.id, sheet: reopenMenu ? 'menuSheet' : null, editingId: null, placeDraft: null, menuDraft: reopenMenu, detailDraft: s.detailDraft || null, scrollY: s.scrollY || 0 });
    toast('이전 작성 내용을 이어서 열었어요', 2600, 'top');
    return true;
  }
  // 3) 마지막이 목록이었으면 목록을 그대로 연다 (남아 있는 해시 무시)
  if (s.view === 'home' && !s.sheet) {
    try { history.replaceState(null, '', location.pathname + location.search); } catch (e) { /* ignore */ }
    showHomeCore();
    return false;
  }
  if (location.hash) route(); else showHome();
  return false;
}

/* ─────────────────────────────────────────────────────────────
 * 5. 홈 (가게 리스트 · 방문 기록)
 * ───────────────────────────────────────────────────────────── */
function filteredPlaces() {
  const q = state.query.trim().toLowerCase();
  let list = state.places.slice();
  if (state.filter !== 'all') list = list.filter((p) => p.status === state.filter);
  if (state.catFilter !== 'all') list = list.filter((p) => normCategory(p.category) === state.catFilter);
  if (state.visitFilter !== 'all') list = list.filter((p) => normVisitType(p.visitType) === state.visitFilter);
  if (state.regionFilter !== 'all') list = list.filter((p) => (p.region || '') === state.regionFilter);
  if (q) {
    list = list.filter((p) => {
      const hay = [p.name, p.address, p.category, p.visitType, p.region, p.memo, (p.menus || []).map((m) => m.name).join(' '), p.promoDetail].join(' ').toLowerCase();
      return hay.indexOf(q) >= 0;
    });
  }
  const pin = state.pinTopId;
  list.sort((a, b) => {
    if (pin && a.id === pin !== (b.id === pin)) return a.id === pin ? -1 : 1;
    return sortKeyOf(b).localeCompare(sortKeyOf(a));
  });
  return list;
}

function regionOptions() {
  const present = new Set(state.places.map((p) => p.region || '').filter(Boolean));
  const ordered = REGIONS.filter((r) => present.has(r));
  present.forEach((r) => { if (!REGIONS.includes(r)) ordered.push(r); });
  if (state.regionFilter !== 'all' && !ordered.includes(state.regionFilter)) ordered.push(state.regionFilter);
  return ordered;
}

function resetAllFilters() {
  state.filter = 'all';
  state.catFilter = 'all';
  state.visitFilter = 'all';
  state.regionFilter = 'all';
  state.query = '';
  const ps = $('#placeSearch');
  if (ps) ps.value = '';
  renderHome();
}

function renderHome() {
  const all = state.places;
  const c = { draft: 0, copied: 0, published: 0 };
  all.forEach((p) => { c[p.status] = (c[p.status] || 0) + 1; });
  $('#homeStats').textContent = all.length ? '전체 ' + all.length + '곳 · 작성중 ' + c.draft + ' · 복사완료 ' + c.copied + ' · 발행완료 ' + c.published : '';

  $$('#statusFilter .fchip').forEach((b) => b.classList.toggle('active', b.dataset.f === state.filter));
  $$('#catFilter .fchip').forEach((b) => b.classList.toggle('active', b.dataset.cat === state.catFilter));
  const visitSel = $('#visitFilter');
  if (visitSel) visitSel.value = state.visitFilter;
  const regSel = $('#regionFilter');
  if (regSel) {
    const opts = regionOptions();
    regSel.innerHTML = '<option value="all">전체 지역</option>' + opts.map((r) => '<option value="' + esc(r) + '">' + esc(r) + '</option>').join('');
    if (state.regionFilter !== 'all' && !opts.includes(state.regionFilter)) state.regionFilter = 'all';
    regSel.value = state.regionFilter;
  }
  const anyFilter = state.filter !== 'all' || state.catFilter !== 'all' || state.visitFilter !== 'all' || state.regionFilter !== 'all' || state.query.trim() !== '';
  const fr = $('#filterReset');
  if (fr) fr.classList.toggle('hidden', !anyFilter);

  const list = filteredPlaces();
  const wrap = $('#placeList');
  const empty = $('#homeEmpty');
  const showAllBtn = $('#btnShowAllPlaces');
  if (!list.length) {
    wrap.innerHTML = '';
    empty.classList.remove('hidden');
    if (all.length) {
      empty.querySelector('.empty-title').textContent = '조건에 맞는 가게가 없어요';
      empty.querySelector('.empty-sub').innerHTML = '(전체 ' + all.length + '곳 있음) — 선택한 필터에 맞는 가게가 없어요.<br>필터를 바꾸거나 아래 버튼으로 전체 목록을 보세요.';
      if (showAllBtn) { showAllBtn.textContent = '전체 ' + all.length + '곳 보기'; showAllBtn.classList.remove('hidden'); }
    } else {
      empty.querySelector('.empty-title').textContent = '아직 기록한 가게가 없어요';
      empty.querySelector('.empty-sub').innerHTML = '위 <b>＋ 새 가게 등록</b>을 눌러 상호명을 검색하면<br>카테고리·대표 메뉴·지도 링크를 자동으로 채워 드려요.';
      if (showAllBtn) showAllBtn.classList.add('hidden');
    }
    return;
  }
  empty.classList.add('hidden');
  if (showAllBtn) showAllBtn.classList.add('hidden');
  wrap.innerHTML = list.map((p) => {
    const cnt = state.photoCounts[p.id] || 0;
    const thumb = p.thumbUrl ? '<img src="' + esc(p.thumbUrl) + '" alt="" referrerpolicy="no-referrer" onerror="this.style.display=\'none\'">' : '📝';
    const sub = [];
    if (p.rating) sub.push('<span class="star">★ ' + p.rating + '</span>');
    if ((p.menus || []).length) sub.push('메뉴 ' + p.menus.length);
    if (cnt) sub.push('사진 ' + cnt);
    if (p.isPromo) sub.push('체험단');
    if (!sub.length) sub.push('기록 전');
    const cat = normCategory(p.category);
    const vt = normVisitType(p.visitType);
    return '<article class="pcard' + (state.pinTopId === p.id ? ' just-saved' : '') + '" data-id="' + esc(p.id) + '" tabindex="0" role="button" aria-label="' + esc(p.name) + ' 상세 보기">' +
      '<div class="pc-thumb">' + thumb + '</div>' +
      '<div class="pc-main">' +
        '<div class="pc-title-row"><h3>' + esc(p.name || '이름 없는 가게') + '</h3>' +
          '<button class="badge st-' + esc(p.status) + '" data-act="cycle" data-id="' + esc(p.id) + '" title="눌러서 상태 변경">' + esc(STATUS[p.status] || STATUS.draft) + '</button></div>' +
        '<div class="pc-badges">' +
          '<span class="tag-badge tb-cat">' + esc(catLabel(cat)) + '</span>' +
          '<span class="tag-badge tb-visit">' + esc(vt) + '</span>' +
          (p.region ? '<span class="tag-badge tb-region">' + esc(p.region) + '</span>' : '') +
        '</div>' +
        '<div class="pc-meta">' + esc(fmtVisit(p)) + '</div>' +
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
        '<div class="info-meta"><span class="cat-pill" id="dCatPill">' + esc(catLabel(p.category)) + '</span>' +
          '<span class="tag-badge tb-visit" id="dVisitBadge">' + esc(normVisitType(p.visitType)) + '</span>' +
          (p.region ? '<span class="tag-badge tb-region" id="dRegionBadge">' + esc(p.region) + '</span>' : '') +
          '<span>' + esc(fmtVisit(p)) + '</span></div>' +
      '</div>' +
      '<button class="badge st-' + esc(p.status) + '" id="dStatus" data-act="cycleStatus" title="눌러서 상태 변경 (작성중 → 복사완료 → 발행완료)">' + esc(STATUS[p.status] || STATUS.draft) + '</button>' +
    '</div>' +
    '<div class="type-bar" id="dTypeBar">' +
      '<span class="type-now" id="dTypeBadge">' + esc(EVAL_TYPES[evalTypeOf(p.category)].icon + ' ' + catLabel(p.category)) + '</span>' +
      '<div class="type-chips" id="dTypeChips" role="group" aria-label="유형 빠른 전환">' + typeChipsHTML(p, 'sm') + '</div>' +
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

function evalChipGroupHTML(p, t, rec, g, extra) {
  const cur = evalFieldValue(p, t, rec, g.key);
  const items = g.items.map((it) => '<button class="chip' + (cur === it ? ' on' : '') + '" data-act="chip" data-field="' + g.key + '" data-val="' + esc(it) + '">' + esc(it) + '</button>').join('');
  return '<div class="chip-group' + (extra ? ' eval-extra' : '') + '" data-field="' + g.key + '"' + (extra ? ' data-delivery-extra="1"' : '') + '><span class="cg-label">' + esc(g.label) + '</span><div class="cg-chips">' + items + '</div></div>';
}

function rateCardHTML(p) {
  const t = evalTypeOf(p.category);
  const def = EVAL_TYPES[t];
  const rec = evalRecord(p, t, false) || { fields: {}, tags: [] };
  const stars = [1, 2, 3, 4, 5].map((n) =>
    '<button class="star-btn' + (n <= (p.rating || 0) ? ' on' : '') + '" data-act="star" data-val="' + n + '" aria-label="전체 별점 ' + n + '점">★</button>').join('');
  const groups = def.fields.map((f) => evalChipGroupHTML(p, t, rec, f, false)).join('');
  const deliveryGroup = (def.delivery && normVisitType(p.visitType) === '배달') ? evalChipGroupHTML(p, t, rec, def.delivery, true) : '';
  const recTags = evalTagsOf(p, t, rec);
  const tagChips = def.tags.map((tag) => '<button class="chip multi' + (recTags.includes(tag) ? ' on' : '') + '" data-act="tag" data-val="' + esc(tag) + '">' + esc(tag) + '</button>').join('');
  return '<section class="card rate-card" id="secRate" data-eval-type="' + esc(t) + '">' +
    '<div class="sec-head"><h3 id="rateTitle">' + esc(def.title) + '</h3><span class="saved-hint" id="rateHint" style="color:#a89c8a">누르는 즉시 저장</span></div>' +
    '<div class="eval-type-row" id="evalTypeRow">' +
      '<span class="eval-type-now" id="evalTypeBadge">' + esc(def.icon + ' ' + t) + '</span>' +
      '<div class="eval-type-chips" id="evalTypeChips" role="group" aria-label="평가 유형 빠른 전환">' + typeChipsHTML(p, 'xs') + '</div>' +
    '</div>' +
    '<div class="rate-overall"><span class="ro-label">전체 별점</span><div class="stars" id="starRow">' + stars + '</div><span class="ro-val" id="rateVal">' + (p.rating ? p.rating + '/5' : '-') + '</span></div>' +
    groups +
    deliveryGroup +
    '<div class="chip-group" data-field="tags"><span class="cg-label">태그</span><div class="cg-chips">' + tagChips + '</div></div>' +
  '</section>';
}

function memoCardHTML(p) {
  return '<section class="card memo-card" id="secMemo">' +
    '<div class="sec-head"><h3>📝 자유 메모</h3><span class="saved-hint" id="memoSaved">자동 저장</span></div>' +
    '<textarea id="memoInput" placeholder="맛·식감·팁·분위기… 아무때나 편하게 적으세요. 입력하는 그대로 자동 저장돼요.">' + esc(p.memo || '') + '</textarea>' +
  '</section>';
}

function classifyCardHTML(p) {
  const cat = normCategory(p.category);
  const vt = normVisitType(p.visitType);
  const reg = p.region || '';
  const catChips = CATS.map((c) => '<button class="chip sm' + (cat === c ? ' on' : '') + '" data-act="classify" data-field="category" data-val="' + esc(c) + '">' + esc(catLabel(c)) + '</button>').join('');
  const visitChips = VISIT_TYPES.map((v) => '<button class="chip sm' + (vt === v ? ' on' : '') + '" data-act="classify" data-field="visitType" data-val="' + esc(v) + '">' + esc(v) + '</button>').join('');
  const regionList = REGIONS.slice();
  if (reg && !regionList.includes(reg)) regionList.unshift(reg);
  const regionChips = regionList.map((r) => '<button class="chip sm' + (reg === r ? ' on' : '') + '" data-act="classify" data-field="region" data-val="' + esc(r) + '">' + esc(r) + '</button>').join('');
  return '<section class="card classify-card" id="secClassify">' +
    '<div class="sec-head"><h3>🏷️ 분류</h3><span class="saved-hint" style="color:#a89c8a">누르는 즉시 저장</span></div>' +
    '<div class="chip-group" data-cfield="category"><span class="cg-label">종류</span><div class="cg-chips">' + catChips + '</div></div>' +
    '<div class="chip-group" data-cfield="visitType"><span class="cg-label">방식</span><div class="cg-chips">' + visitChips + '</div></div>' +
    '<div class="chip-group" data-cfield="region"><span class="cg-label">지역</span><div class="cg-chips region-scroll">' + regionChips + '</div></div>' +
    '<input id="dRegionInput" class="region-input" type="text" placeholder="지역 직접 입력 (예: 제주)" value="' + esc(reg) + '" autocomplete="off" aria-label="지역 직접 입력">' +
  '</section>';
}

function renderDetail() {
  const p = currentPlace();
  if (!p) return;
  const sy = window.scrollY;
  const db = $('#detailBody');
  db.innerHTML = infoCardHTML(p) + classifyCardHTML(p) + photoCardHTML(p) + menuCardHTML(p) + rateCardHTML(p) + memoCardHTML(p);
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
      saveSession({ detailDraft: { id: p.id, memo: e.target.value, promoDetail: p.promoDetail || '' } });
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
      saveSession({ detailDraft: { id: p.id, memo: p.memo || '', promoDetail: e.target.value } });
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
    // V1.2: 현재 유형의 평가 레코드(evalByType[유형])에 저장 — 맛집은 V1.1 필드(taste/salt/amount)도 같이 맞춰 둔다
    const field = el.dataset.field, v = el.dataset.val;
    const t = evalTypeOf(p.category);
    const rec = evalRecord(p, t, true);
    const cur = evalFieldValue(p, t, rec, field);
    const next = (cur === v) ? '' : v;
    if (next) rec.fields[field] = next; else delete rec.fields[field];
    if (t === '맛집' && (field === 'taste' || field === 'salt' || field === 'amount')) {
      p[field] = next;
      if (field === 'salt' && 'seasoning' in p) p.seasoning = next;
      if (field === 'amount' && 'portion' in p) p.portion = next;
    }
    touch(p); persist(); renderDetail();
    return;
  }
  if (act === 'classify') {
    const f = el.dataset.field, v = el.dataset.val;
    let changedType = '';
    if (f === 'category') {
      const prevType = evalTypeOf(p.category);
      p.category = normCategory(v);
      if (evalTypeOf(p.category) !== prevType) changedType = evalTypeOf(p.category);
    }
    else if (f === 'visitType') p.visitType = normVisitType(v);
    else if (f === 'region') p.region = v;
    touch(p); persist(); renderDetail();
    if (changedType) toast('유형: ' + catLabel(p.category) + ' — ' + EVAL_TYPES[changedType].evalLabel + ' 문항으로 바뀌었어요 (이전 선택은 그대로 보관)');
    return;
  }
  if (act === 'tag') {
    // V1.2: 유형별 맞춤 태그도 evalByType[유형].tags에 저장(맛집은 기존 p.tags와 동기화)
    const v = el.dataset.val;
    const t = evalTypeOf(p.category);
    const rec = evalRecord(p, t, true);
    const i = rec.tags.indexOf(v);
    if (i >= 0) rec.tags.splice(i, 1); else rec.tags.push(v);
    if (t === '맛집') p.tags = rec.tags.slice();
    touch(p); persist(); renderDetail();
    return;
  }
}

/* V1.1: 모든 입력 즉시 저장 + 메인 목록(전체 필터)으로 복귀 */
function flushDetailSaves(p) {
  if (!p) return;
  clearTimeout(memoDebounce); memoDebounce = null;
  clearTimeout(promoDebounce); promoDebounce = null;
  if (state.currentId === p.id) {
    const memo = $('#memoInput'); if (memo) p.memo = memo.value;
    const pd = $('#promoDetail'); if (pd) p.promoDetail = pd.value;
  }
  touch(p); persist();
}

function saveAndGoToList() {
  const p = currentPlace();
  if (!p) return;
  flushDetailSaves(p);
  state.filter = 'all'; state.catFilter = 'all'; state.visitFilter = 'all'; state.regionFilter = 'all'; state.query = '';
  const ps = $('#placeSearch'); if (ps) ps.value = '';
  state.pinTopId = p.id;
  clearSessionToList();
  saveSession({ view: 'home', activeNoteId: null, sheet: null, editingId: null, placeDraft: null, menuDraft: null, detailDraft: null, scrollY: 0 });
  if (location.hash) location.hash = '';
  showHomeCore();
  window.scrollTo(0, 0);
  toast('저장했어요!', 2400);
}

/* ─────────────────────────────────────────────────────────────
 * 7. 가게 등록·편집 시트 + 네이버 검색
 * ───────────────────────────────────────────────────────────── */
function setSheetChip(containerSel, hiddenSel, val) {
  const box = $(containerSel);
  const hidden = $(hiddenSel);
  if (hidden) hidden.value = val;
  if (box) $$('button.chip', box).forEach((b) => b.classList.toggle('on', b.dataset.val === val));
}
function getSheetChip(hiddenSel) { const h = $(hiddenSel); return h ? h.value : ''; }

function renderRegionChips() {
  const box = $('#pfRegionChips');
  if (!box) return;
  box.innerHTML = REGIONS.map((r) => '<button type="button" class="chip sm" data-val="' + esc(r) + '">' + esc(r) + '</button>').join('');
  syncRegionChipActive();
}
function syncRegionChipActive() {
  const el = $('#pfRegion');
  const v = el ? (el.value || '').trim() : '';
  $$('#pfRegionChips button').forEach((b) => b.classList.toggle('on', b.dataset.val === v && v !== ''));
}
function setSheetRegion(v) {
  const el = $('#pfRegion');
  if (el) el.value = v || '';
  syncRegionChipActive();
}

function capturePlaceDraft() {
  return {
    editingId: state.editingId,
    npQuery: $('#npQuery') ? $('#npQuery').value : '',
    npType: $('#npType') ? $('#npType').value : '맛집',
    pfName: $('#pfName') ? $('#pfName').value : '',
    pfCategory: getSheetChip('#pfCategory') || '맛집',
    pfVisitType: getSheetChip('#pfVisitType') || '방문',
    pfRegion: ($('#pfRegion') && $('#pfRegion').value || '').trim(),
    pfDate: $('#pfDate') ? $('#pfDate').value : '',
    pfTime: $('#pfTime') ? $('#pfTime').value : '',
    pfAddress: $('#pfAddress') ? $('#pfAddress').value : '',
    pfPhone: $('#pfPhone') ? $('#pfPhone').value : '',
    pfNaverUrl: $('#pfNaverUrl') ? $('#pfNaverUrl').value : '',
    searchMeta: state.searchMeta || null,
    npStatus: $('#npStatus') ? $('#npStatus').textContent : '',
    npStatusErr: $('#npStatus') ? $('#npStatus').classList.contains('err') : false,
    regionTouched: !!state.regionTouched,
  };
}

function openPlaceSheetBase(place, draft) {
  state.editingId = place ? place.id : (draft && draft.editingId ? draft.editingId : null);
  state.searchMeta = null;
  state.regionTouched = false;
  $('#psTitle').textContent = place ? '가게 편집' : '가게 등록';
  renderRegionChips();
  if (draft) {
    $('#npQuery').value = draft.npQuery || '';
    $('#npType').value = ['맛집', '카페', '명소', '숙소'].includes(draft.npType) ? draft.npType : '맛집';
    $('#pfName').value = draft.pfName || '';
    setSheetChip('#pfCategoryChips', '#pfCategory', normCategory(draft.pfCategory));
    setSheetChip('#pfVisitChips', '#pfVisitType', normVisitType(draft.pfVisitType));
    setSheetRegion(draft.pfRegion || '');
    state.regionTouched = !!draft.regionTouched;
    $('#pfDate').value = draft.pfDate || '';
    $('#pfTime').value = draft.pfTime || '';
    $('#pfAddress').value = draft.pfAddress || '';
    $('#pfPhone').value = draft.pfPhone || '';
    $('#pfNaverUrl').value = draft.pfNaverUrl || '';
    state.searchMeta = draft.searchMeta || null;
    const st = $('#npStatus');
    if (draft.npStatus) { st.textContent = draft.npStatus; st.classList.toggle('err', !!draft.npStatusErr); }
    renderNaverResultBox();
  } else {
    $('#npQuery').value = place ? (place.name || '') : '';
    $('#npType').value = place && ['맛집', '카페', '명소', '숙소'].includes(normCategory(place.category)) ? normCategory(place.category) : '맛집';
    $('#pfName').value = place ? (place.name || '') : '';
    setSheetChip('#pfCategoryChips', '#pfCategory', place ? normCategory(place.category) : '맛집');
    setSheetChip('#pfVisitChips', '#pfVisitType', place ? normVisitType(place.visitType) : '방문');
    setSheetRegion(place ? (place.region || '') : '');
    if (place) state.regionTouched = true; // 기존 저장값 유지
    $('#pfDate').value = place ? (place.visitDate || '') : todayStr();
    $('#pfTime').value = place ? (place.visitTime || '') : nowTimeStr();
    $('#pfAddress').value = place ? (place.address || '') : '';
    $('#pfPhone').value = place ? (place.phone || '') : '';
    $('#pfNaverUrl').value = place ? (place.naverUrl || '') : '';
    $('#npStatus').classList.remove('err');
    $('#npStatus').textContent = '상호명을 검색하면 카테고리·대표 메뉴·요약·네이버 지도 링크를 채워요.';
    $('#npResult').classList.add('hidden');
    $('#npResult').innerHTML = '';
  }
  updateSheetNaverLink();
  openSheet('placeSheet', { tall: true });
}

function openPlaceSheet(place) {
  openPlaceSheetBase(place, null);
  saveSession({ sheet: 'placeSheet', editingId: state.editingId, placeDraft: capturePlaceDraft(), menuDraft: null });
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

function renderNaverResultBox() {
  const m = state.searchMeta;
  const box = $('#npResult');
  if (!box) return;
  if (!m) { box.classList.add('hidden'); box.innerHTML = ''; return; }
  const q = m.query || '';
  const linkName = ($('#pfName').value || '').trim() || q;
  box.classList.remove('hidden');
  box.innerHTML =
    '<div class="nbr-top">' +
      (m.thumb ? '<img class="nbr-thumb" src="' + esc(m.thumb) + '" alt="" referrerpolicy="no-referrer" onerror="this.remove()">' : '') +
      '<div class="nbr-sum">' + (m.summary ? esc(m.summary) : '요약 없음') + '</div>' +
    '</div>' +
    (m.highlights && m.highlights.length ? '<div class="nbr-hl">' + m.highlights.map((h) => '<span>' + esc(h) + '</span>').join('') + '</div>' : '') +
    '<div class="nbr-links">' +
      '<a href="' + esc(naverMapUrl(linkName)) + '" target="_blank" rel="noopener">🟢 네이버 지도에서 주소·전화 보기 ↗</a>' +
    '</div>' +
    '<div class="nbr-note">대표 메뉴 후보는 가게를 저장한 뒤 상세 화면에서 눌러 메뉴에 추가할 수 있어요.</div>';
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
  cat = normCategory(cat);

  const nameInput = $('#pfName');
  if (!nameInput.value.trim() || nameInput.value.trim() === q) nameInput.value = q;
  if (CATS.includes(cat)) { setSheetChip('#pfCategoryChips', '#pfCategory', cat); if (['맛집', '카페', '명소', '숙소'].includes(cat)) $('#npType').value = cat; }
  const urlInput = $('#pfNaverUrl');
  if (!urlInput.value.trim()) urlInput.value = naverMapUrl(nameInput.value.trim() || q);

  state.searchMeta = { summary, highlights, thumb, tagline, kind, query: q };
  const status = $('#npStatus');
  status.classList.remove('err');
  if (!summary && !highlights.length && !thumb) {
    status.textContent = '검색 결과가 비었어요. 상호명을 조금 더 구체적으로(지역 + 상호명) 써 보거나 직접 입력해 주세요.';
  } else {
    status.textContent = '✅ 네이버 검색 결과를 채웠어요 — 상호명·카테고리(' + catLabel(cat) + ')·지도 링크 자동. 주소·전화번호는 아래 지도 링크에서 확인 후 붙여넣어 주세요.';
  }
  renderNaverResultBox();
  updateSheetNaverLink();
  schedulePlaceDraftSave();
}

function savePlaceSheet() {
  const name = ($('#pfName').value || '').trim() || ($('#npQuery').value || '').trim();
  if (!name) { toast('상호명을 입력해 주세요'); $('#pfName').focus(); return; }
  const address = ($('#pfAddress').value || '').trim();
  let region = ($('#pfRegion').value || '').trim();
  if (!region) region = inferRegion(address);
  const fields = {
    name,
    category: normCategory(getSheetChip('#pfCategory')),
    visitType: normVisitType(getSheetChip('#pfVisitType')),
    region,
    visitDate: $('#pfDate').value || '',
    visitTime: $('#pfTime').value || '',
    address,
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
  const wasEditing = !!state.editingId;
  state.regionTouched = false;
  closeSheet('placeSheet');
  toast(wasEditing ? '저장 완료' : '가게를 등록했어요');
  if (wasEditing) {
    saveSession({ sheet: null, placeDraft: null, editingId: null });
    renderDetail();
  } else {
    saveSession({ view: 'detail', activeNoteId: p.id, sheet: null, placeDraft: null, editingId: null, menuDraft: null });
    if (location.hash) { if (state.currentId === p.id) openPlaceCore(p.id); else location.hash = '#p/' + encodeURIComponent(p.id); }
    else location.hash = '#p/' + encodeURIComponent(p.id);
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

function captureMenuDraft() {
  return {
    editing: state.menuEditing || null,
    mfName: $('#mfName') ? $('#mfName').value : '',
    mfPrice: $('#mfPrice') ? $('#mfPrice').value : '',
    mfQty: $('#mfQty') ? $('#mfQty').value : '1',
    mfNote: $('#mfNote') ? $('#mfNote').value : '',
    star: state.menuStar || 0,
  };
}
function openMenuSheetBase(menuId, draft) {
  const p = currentPlace();
  if (!p) return;
  state.menuEditing = draft ? (draft.editing || null) : (menuId || null);
  const m = state.menuEditing ? (p.menus || []).find((x) => x.id === state.menuEditing) : null;
  $('#msTitle').textContent = (m || (draft && draft.editing)) ? '메뉴 수정' : '메뉴 추가';
  if (draft) {
    $('#mfName').value = draft.mfName || '';
    $('#mfPrice').value = draft.mfPrice || '';
    $('#mfQty').value = draft.mfQty || 1;
    $('#mfNote').value = draft.mfNote || '';
    renderMenuStarRow(draft.star || 0);
  } else {
    $('#mfName').value = m ? m.name : '';
    $('#mfPrice').value = m && m.price ? m.price : '';
    $('#mfQty').value = m ? (m.qty || 1) : 1;
    $('#mfNote').value = m ? (m.note || '') : '';
    renderMenuStarRow(m ? (m.rating || 0) : 0);
  }
  openSheet('menuSheet', { tall: true, focus: 'mfName' });
  $('#msBody').scrollTop = 0;
}
function openMenuSheet(menuId) {
  const p = currentPlace();
  if (!p) return;
  openMenuSheetBase(menuId, null);
  saveSession({ sheet: 'menuSheet', menuDraft: captureMenuDraft() });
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
  saveSession({ sheet: null, menuDraft: null });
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
  // V1.1: [카테고리 · 방문/배달 · 지역] 한 줄로
  const clsParts = [normCategory(p.category), normVisitType(p.visitType)];
  if (p.region) clsParts.push(p.region);
  L.push('카테고리: ' + clsParts.join(' · '));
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

  // V1.2: 현재 유형에 맞는 라벨로 평가 요약 출력 (숙소면 청결/방음·침구/위치·접근성, 맛집이면 맛/간/양)
  const evals = evalSummaryParts(p);
  if (p.rating || evals.length) {
    L.push('■ 평가');
    if (p.rating) L.push('전체: ' + starsStr(p.rating) + ' (' + p.rating + '/5)');
    if (evals.length) L.push(evals.join(' / ')); // V1.2: 청결: 아주깨끗 / 방음·침구: 좋음 / 위치·접근성: 편함 / 태그: 가성비, 조용함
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
    state.pinTopId = null;
    renderHome();
  });
  $('#catFilter').addEventListener('click', (e) => {
    const b = e.target.closest('.fchip');
    if (!b) return;
    state.catFilter = b.dataset.cat;
    state.pinTopId = null;
    renderHome();
  });
  $('#visitFilter').addEventListener('change', (e) => { state.visitFilter = e.target.value || 'all'; state.pinTopId = null; renderHome(); });
  $('#regionFilter').addEventListener('change', (e) => { state.regionFilter = e.target.value || 'all'; state.pinTopId = null; renderHome(); });
  $('#filterReset').addEventListener('click', () => { state.pinTopId = null; resetAllFilters(); });
  $('#btnShowAllPlaces').addEventListener('click', () => { state.pinTopId = null; resetAllFilters(); toast('전체 목록을 열었어요'); });

  // 상세
  $('#btnBack').addEventListener('click', () => {
    const p = currentPlace();
    if (p) flushDetailSaves(p);
    clearSessionToList();
    if (location.hash) location.hash = ''; else showHome();
  });
  $('#btnSaveListTop').addEventListener('click', saveAndGoToList);
  $('#btnSaveListBottom').addEventListener('click', saveAndGoToList);
  $('#detailBody').addEventListener('change', (e) => {
    if (e.target && e.target.id === 'dRegionInput') {
      const p = currentPlace();
      if (!p) return;
      const v = String(e.target.value || '').trim().slice(0, 12);
      if ((p.region || '') !== v) { p.region = v; touch(p); persist(); renderDetail(); toast(v ? ('지역: ' + v) : '지역을 비웠어요'); }
    }
  });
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
  // V1.1: 카테고리·이용 방식·지역 칩 + 직접 입력 · 드래프트 자동 저장
  $('#pfCategoryChips').addEventListener('click', (e) => {
    const b = e.target.closest('button.chip');
    if (!b) return;
    setSheetChip('#pfCategoryChips', '#pfCategory', b.dataset.val);
    schedulePlaceDraftSave();
  });
  $('#pfVisitChips').addEventListener('click', (e) => {
    const b = e.target.closest('button.chip');
    if (!b) return;
    setSheetChip('#pfVisitChips', '#pfVisitType', b.dataset.val);
    schedulePlaceDraftSave();
  });
  $('#pfRegionChips').addEventListener('click', (e) => {
    const b = e.target.closest('button.chip');
    if (!b) return;
    state.regionTouched = true;
    setSheetRegion(b.dataset.val);
    schedulePlaceDraftSave();
  });
  $('#pfRegion').addEventListener('input', () => { state.regionTouched = true; syncRegionChipActive(); schedulePlaceDraftSave(); });
  $('#pfAddress').addEventListener('input', (e) => {
    if (state.regionTouched) return;
    const guess = inferRegion(e.target.value);
    if (guess) { $('#pfRegion').value = guess; syncRegionChipActive(); }
    else if ($('#pfRegion').value && !REGIONS.includes($('#pfRegion').value.trim())) { /* 직접 입력값 유지 */ }
    else { $('#pfRegion').value = ''; syncRegionChipActive(); }
  });
  $('#placeSheet').addEventListener('input', schedulePlaceDraftSave);
  $('#placeSheet').addEventListener('change', schedulePlaceDraftSave);

  // 메뉴 시트
  $('#mfStars').addEventListener('click', (e) => {
    const b = e.target.closest('[data-mstar]');
    if (!b) return;
    const v = Number(b.dataset.mstar);
    renderMenuStarRow(state.menuStar === v ? 0 : v);
    scheduleMenuDraftSave();
  });
  $('#menuSheet').addEventListener('input', scheduleMenuDraftSave);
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

  // 페이지 이탈/백그라운드 시 메모 저장 flush + 시트 드래프트 즉시 저장
  let scrollTimer = null;
  window.addEventListener('scroll', () => {
    if ($('#viewDetail').classList.contains('hidden')) return;
    clearTimeout(scrollTimer);
    scrollTimer = setTimeout(() => { if (state.session && state.session.view === 'detail') saveSession({ scrollY: Math.round(window.scrollY) }); }, 180);
  }, { passive: true });
  const flush = () => {
    const p = currentPlace();
    if (p && memoDebounce) { clearTimeout(memoDebounce); memoDebounce = null; touch(p); persist(); }
    if (p && promoDebounce) { clearTimeout(promoDebounce); promoDebounce = null; touch(p); persist(); }
    if (state.session && state.session.sheet === 'placeSheet') { clearTimeout(_placeDraftTimer); saveSession({ placeDraft: capturePlaceDraft() }); }
    if (state.session && state.session.sheet === 'menuSheet') { clearTimeout(_menuDraftTimer); saveSession({ menuDraft: captureMenuDraft() }); }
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
  try { restoreSession(); } catch (e) { if (location.hash) route(); else showHome(); }
  window.__rn = {
    state,
    getPlace,
    buildCopyText,
    parseMenuCandidates,
    inferRegion,
    REGIONS,
    CATS,
    EVAL_TYPES,
    EVAL_TYPE_KEYS,
    evalTypeOf,
    evalRecord,
    evalSummaryParts,
    readSession,
    lastCopied: '',
    version: '1.2',
  };
}

document.addEventListener('DOMContentLoaded', init);
