/* 리뷰캠 PRO V2.0 — 풀스크린 iPhone Camera + Leica/Halide 미니멀리즘 (사파리 독립 PWA)
 * ‣ 100dvh 풀스크린 <video> 위에 반투명 플로팅 바 + 반투명 시트만.
 * ‣ 실시간 미리보기 보정은 100% GPU 가속 CSS filter() + soft-light 틴트(프레임마다 CPU 픽셀 루프 0).
 * ‣ 무거운 Canvas 보정(언샤프·WB 채널게인·그림자)·크롭·EXIF 제거는 셔터 순간 딱 1번만 실행.
 * ‣ 외부 유료 API 0원 · AI 이미지 0회 · 순수 브라우저 기술(getUserMedia·CSS filter·Canvas 2D·DeviceOrientationEvent·IndexedDB/localStorage·Web Share·Service Worker)
 */
(() => {
'use strict';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const VERSION = '2.0';
const STORE_KEY = 'rcpro_v2_state';
const DB_NAME = 'reviewcam-pro-v1';        // V1.0 사진과 호환(업데이트해도 기존 사진 유지)
const DB_STORE = 'photos';
const CLIP_TH = 0.045;                      // 하이라이트 날림 경고 임계값
const WB_NEUTRAL = 5200;
const GUIDE_LABEL = '구도 가이드 · 20종';

/* ───────────────────────── 정의 ───────────────────────── */
const CUTS = [
  { id: 'exterior', short: '외관', full: '외관' },
  { id: 'inside',   short: '내부', full: '내부' },
  { id: 'menu',     short: '메뉴', full: '메뉴판' },
  { id: 'main',     short: '대표', full: '대표메뉴' },
  { id: 'detail',   short: '디테일', full: '디테일' },
  { id: 'all',      short: '전체', full: '전체컷' },
];

const MI = {
  exterior: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 10l1.5-5h13L20 10"/><path d="M5 10v9h14v-9"/><path d="M9.5 19v-5h5v5"/></svg>',
  food:     '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12h16a8 8 0 0 1-16 0z"/><path d="M9 8c0-1 .8-1.4.8-2.4M13.2 8c0-1 .8-1.4.8-2.4"/></svg>',
  landscape:'<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 18l6-8 4 5 3-3 5 6z"/><circle cx="17" cy="6.2" r="1.9"/></svg>',
  portrait: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="3.5"/><path d="M5 20c1-4 4-6 7-6s6 2 7 6"/></svg>',
  menu:     '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="3" width="14" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/></svg>',
  blog:     '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="3"/><rect x="7.5" y="7.5" width="9" height="9" rx="1" stroke-dasharray="2 2"/></svg>',
};

const MODES = [
  { id: 'exterior',  label: '매장·외관', short: '매장',  desc: '수직 기둥선 · 수평계 · 빛번짐 경고', defaultGuide: 'vertical',  icon: MI.exterior },
  { id: 'food',      label: '음식·카페', short: '음식',  desc: '삼각구도 · 45°/90° 각도 · 노란조명 보정', defaultGuide: 'triangle', icon: MI.food },
  { id: 'landscape', label: '풍경',      short: '풍경',  desc: '지평선 1/3 · 황금나선 · 소실점', defaultGuide: 'horizon',   icon: MI.landscape },
  { id: 'portrait',  label: '인물',      short: '인물',  desc: '반신 아이레벨 · 헤드룸 · 어깨선', defaultGuide: 'halfbody',  icon: MI.portrait },
  { id: 'menu',      label: '메뉴판',    short: '메뉴판', desc: '프레임 정렬 · 문서 선명·대비', defaultGuide: 'menuframe', icon: MI.menu },
  { id: 'blog',      label: '블로그 1:1', short: '블로그', desc: '정사각 1:1 · 안전영역 · 6컷 체크', defaultGuide: 'blog1x1',  icon: MI.blog },
];

const RATIOS = ['full', '4:3', '16:9', '1:1'];
const RATIO_LABELS = { full: '전체', '4:3': '4:3', '16:9': '16:9', '1:1': '1:1' };

const WB_PRESETS = [
  { id: 'yellow', label: '노란보정', k: 4800 },
  { id: 'neutral', label: '뉴트럴', k: 5200 },
  { id: 'warm', label: '따뜻함', k: 5600 },
  { id: 'sky', label: '맑은하늘', k: 4400 },
];

/* 전문 구도 18종 + 공통 2종 = 20종 */
const GUIDES = {
  none:       { name: '없음',              bar: '없음',      cat: 'common' },
  thirds:     { name: '3분할 격자',        bar: '3분할',     cat: 'common' },
  triangle:   { name: '삼각구도',          bar: '삼각구도',  cat: 'food' },
  diagonal:   { name: '대각선',            bar: '대각선',    cat: 'food' },
  cshape:     { name: 'C자 구도',          bar: 'C자',       cat: 'food' },
  scurve:     { name: 'S자 구도',          bar: 'S자',       cat: 'food' },
  lshape:     { name: 'L자 구도',          bar: 'L자',       cat: 'food' },
  topview:    { name: '90° 탑뷰',          bar: '90°탑뷰',   cat: 'food' },
  spiral:     { name: '황금나선',          bar: '황금나선',  cat: 'landscape' },
  vanishing:  { name: '소실점(원근)',      bar: '소실점',    cat: 'landscape' },
  horizon:    { name: '지평선 1/3',        bar: '지평선1/3', cat: 'landscape' },
  reflection: { name: '반영 대칭',         bar: '반영대칭',  cat: 'landscape' },
  fullbody:   { name: '전신 3:7',          bar: '전신3:7',   cat: 'portrait' },
  halfbody:   { name: '반신 아이레벨',     bar: '반신',      cat: 'portrait' },
  headroom:   { name: '헤드룸',            bar: '헤드룸',    cat: 'portrait' },
  shoulder:   { name: '어깨선 가이드',     bar: '어깨선',    cat: 'portrait' },
  vertical:   { name: '수직 기둥선',       bar: '수직기둥',  cat: 'store' },
  symmetry:   { name: '대칭 정면',         bar: '대칭',      cat: 'store' },
  menuframe:  { name: '메뉴판 프레임',     bar: '메뉴판',    cat: 'store' },
  blog1x1:    { name: '블로그 1:1 안전영역', bar: '1:1 안전', cat: 'store' },
};
const GUIDE_CATS = [
  { id: 'common', name: '공통 / 없음' },
  { id: 'food', name: '음식·카페' },
  { id: 'landscape', name: '풍경' },
  { id: 'portrait', name: '인물' },
  { id: 'store', name: '매장·메뉴' },
];
const DEFAULT_SETTINGS = { ev: 0, wbK: WB_NEUTRAL, sat: 0, sharp: 0, shadow: 0 };

const state = {
  mode: 'exterior',
  cut: 'exterior',
  ratio: 'full',
  ratioPrev: 'full',
  guideByMode: { exterior: 'vertical', food: 'triangle', landscape: 'horizon', portrait: 'halfbody', menu: 'menuframe', blog: 'blog1x1' },
  settings: { ...DEFAULT_SETTINGS },
  cutsDone: {},
  facing: 'environment',
  mirror: true,
  sensorOn: false,
  sensorGot: false,
  roll: 0,
  beta: 45,
  levelOn: false,
  compare: false,        // 전/후 (실시간 미리보기 원본 보기)
  blurType: 'gaussian',
  brush: 60,
  blurOn: true,
};

const modeById = (id) => MODES.find(m => m.id === id) || MODES[0];
const cutById = (id) => CUTS.find(c => c.id === id) || CUTS[0];
const cutFull = (id) => cutById(id).full;
const wbName = (k) => { const p = WB_PRESETS.find(p => p.k === Number(k)); return p ? p.label : `${Math.round(k)}K`; };
const curGuide = () => state.guideByMode[state.mode] || modeById(state.mode).defaultGuide;
const evFmt = (v) => (v > 0 ? '+' : '') + Number(v).toFixed(1);

/* ───────────────────────── 저장 (localStorage 상태 + IndexedDB 사진) ───────────────────────── */
let saveTimer = null;
function saveState() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify({
        mode: state.mode, cut: state.cut, ratio: state.ratio, ratioPrev: state.ratioPrev,
        guideByMode: state.guideByMode, settings: state.settings, cutsDone: state.cutsDone,
        blurType: state.blurType, brush: state.brush, mirror: state.mirror,
      }));
    } catch (e) { /* 저장소 차단 환경 무시 */ }
  }, 120);
}
function loadState() {
  try {
    const raw = localStorage.getItem(STORE_KEY);
    if (!raw) return;
    const s = JSON.parse(raw);
    if (s.mode && MODES.some(m => m.id === s.mode)) state.mode = s.mode;
    if (s.cut && CUTS.some(c => c.id === s.cut)) state.cut = s.cut;
    if (RATIOS.includes(s.ratio)) state.ratio = s.ratio;
    if (RATIOS.includes(s.ratioPrev)) state.ratioPrev = s.ratioPrev;
    if (s.guideByMode && typeof s.guideByMode === 'object') {
      for (const k of Object.keys(state.guideByMode)) if (GUIDES[s.guideByMode[k]]) state.guideByMode[k] = s.guideByMode[k];
    }
    if (s.settings) state.settings = { ...DEFAULT_SETTINGS, ...s.settings };
    if (s.cutsDone && typeof s.cutsDone === 'object') state.cutsDone = { ...s.cutsDone };
    if (s.blurType === 'mosaic' || s.blurType === 'gaussian') state.blurType = s.blurType;
    if (Number.isFinite(s.brush)) state.brush = Math.min(120, Math.max(18, s.brush));
    if (typeof s.mirror === 'boolean') state.mirror = s.mirror;
    if (state.mode === 'blog' && state.ratio !== '1:1') { state.ratioPrev = state.ratio; state.ratio = '1:1'; }
  } catch (e) { /* 손상된 저장값 무시 */ }
}

let dbPromise = null;
function dbOpen() {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((res, rej) => {
    if (!('indexedDB' in window)) return rej(new Error('no-indexeddb'));
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(DB_STORE)) db.createObjectStore(DB_STORE, { keyPath: 'id' });
    };
    req.onsuccess = () => res(req.result);
    req.onerror = () => rej(req.error || new Error('idb-open-failed'));
  }).catch(e => { dbPromise = null; throw e; });
  return dbPromise;
}
const memPhotos = [];
const photoStore = {
  async put(rec) {
    try {
      const db = await dbOpen();
      await new Promise((res, rej) => {
        const tx = db.transaction(DB_STORE, 'readwrite');
        tx.objectStore(DB_STORE).put(rec);
        tx.oncomplete = () => res(); tx.onerror = () => rej(tx.error); tx.onabort = () => rej(tx.error);
      });
    } catch (e) {
      const i = memPhotos.findIndex(p => p.id === rec.id);
      if (i >= 0) memPhotos[i] = rec; else memPhotos.push(rec);
    }
  },
  async all() {
    try {
      const db = await dbOpen();
      const rows = await new Promise((res, rej) => {
        const tx = db.transaction(DB_STORE, 'readonly');
        const rq = tx.objectStore(DB_STORE).getAll();
        rq.onsuccess = () => res(rq.result || []); rq.onerror = () => rej(rq.error);
      });
      const merged = [...rows];
      for (const m of memPhotos) if (!merged.some(r => r.id === m.id)) merged.push(m);
      return merged.sort((a, b) => a.createdAt - b.createdAt);
    } catch (e) {
      return [...memPhotos].sort((a, b) => a.createdAt - b.createdAt);
    }
  },
};

/* ───────────────────────── 이미지 처리 (셔터 순간 1회만 실행) ───────────────────────── */
function processPixels(data, w, h, s, sharpScale) {
  const evF = Math.pow(2, s.ev);
  const t = (s.wbK - WB_NEUTRAL) / 1000;          // -1.0 .. +0.8 (낮을수록 차갑게 = 노란조명 보정)
  const rG = 1 + 0.21 * t, gG = 1 - 0.015 * t, bG = 1 - 0.27 * t;
  const sat = 1 + s.sat / 100;
  const sh = Math.max(0, s.shadow) / 100 * 0.9;
  const sharpAmt = Math.max(0, s.sharp) / 100 * 1.9 * Math.max(0.25, Math.min(1, sharpScale));
  const n = w * h;
  const luma = sharpAmt > 0.01 ? new Float32Array(n) : null;

  for (let i = 0, p = 0; i < n; i++, p += 4) {
    let r = data[p] * rG * evF, g = data[p + 1] * gG * evF, b = data[p + 2] * bG * evF;
    if (sh > 0) {
      let nr = r > 255 ? 1 : r / 255, ng = g > 255 ? 1 : g / 255, nb = b > 255 ? 1 : b / 255;
      nr += sh * (1 - nr) * (1 - nr); ng += sh * (1 - ng) * (1 - ng); nb += sh * (1 - nb) * (1 - nb);
      r = nr * 255; g = ng * 255; b = nb * 255;
    }
    if (sat !== 1) {
      const L = 0.299 * r + 0.587 * g + 0.114 * b;
      r = L + (r - L) * sat; g = L + (g - L) * sat; b = L + (b - L) * sat;
    }
    r = r < 0 ? 0 : r > 255 ? 255 : r; g = g < 0 ? 0 : g > 255 ? 255 : g; b = b < 0 ? 0 : b > 255 ? 255 : b;
    data[p] = r; data[p + 1] = g; data[p + 2] = b;
    if (luma) luma[i] = 0.299 * r + 0.587 * g + 0.114 * b;
  }

  if (luma) {
    const tmp = new Float32Array(n);
    for (let y = 0; y < h; y++) {
      const row = y * w;
      for (let x = 0; x < w; x++) {
        const i = row + x;
        const a = luma[x > 0 ? i - 1 : i], c = luma[x < w - 1 ? i + 1 : i];
        tmp[i] = (a + luma[i] * 2 + c) * 0.25;
      }
    }
    for (let y = 0; y < h; y++) {
      const row = y * w, up = (y > 0 ? y - 1 : y) * w, dn = (y < h - 1 ? y + 1 : y) * w;
      for (let x = 0; x < w; x++) {
        const i = row + x;
        const blur = (tmp[up + x] + tmp[i] * 2 + tmp[dn + x]) * 0.25;
        const d = (luma[i] - blur) * sharpAmt * 2.0;
        if (d !== 0) {
          const p = i * 4;
          let r = data[p] + d, g = data[p + 1] + d, b = data[p + 2] + d;
          data[p] = r < 0 ? 0 : r > 255 ? 255 : r;
          data[p + 1] = g < 0 ? 0 : g > 255 ? 255 : g;
          data[p + 2] = b < 0 ? 0 : b > 255 ? 255 : b;
        }
      }
    }
  }
}

function loadImg(src) {
  return new Promise((res, rej) => {
    const im = new Image();
    im.onload = () => res(im);
    im.onerror = () => rej(new Error('img-load-failed'));
    im.src = src;
  });
}
function canvasToBlob(c, type = 'image/jpeg', q = 0.92) {
  return new Promise((res) => c.toBlob(b => res(b), type, q));
}
function blobToU8(blob) { return blob.arrayBuffer().then(b => new Uint8Array(b)); }
function saveBlob(blob, name) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1800);
}

/* ───────────────────────── 뷰포트·프레임·크롭 계산 (WYSIWYG: 보이는 그대로 저장) ───────────────────────── */
let vw = 390, vh = 844;
function measureViewport() { vw = window.innerWidth || 390; vh = window.innerHeight || 844; }

function ratioAspect(ratio) {
  const r = { '4:3': 4 / 3, '16:9': 16 / 9, '1:1': 1 }[ratio] || 1;
  return vw <= vh ? 1 / r : r;         // 세로 화면: 3:4 · 9:16 · 1:1
}
function frameFor(ratio) {
  if (ratio === 'full') return { x: 0, y: 0, w: vw, h: vh };
  const ar = ratioAspect(ratio);
  let w, h;
  if (vw / vh > ar) { h = vh; w = vh * ar; } else { w = vw; h = vw / ar; }
  return { x: (vw - w) / 2, y: (vh - h) / 2, w, h };
}
function frameRect() { return frameFor(state.ratio); }
function guideFrame() {
  if (state.ratio !== 'full') return frameRect();
  const top = 58, bottom = 144;          // 상·하단 플로팅 바를 피한 구도 프레임
  return { x: 0, y: top, w: vw, h: Math.max(120, vh - top - bottom) };
}
function outputFor(ratio) {
  const f = frameFor(ratio);
  const ar = f.w / f.h;
  if (ar >= 1) return { w: 1080, h: Math.max(1, Math.round(1080 / ar)) };
  return { w: Math.max(1, Math.round(1080 * ar)), h: 1080 };
}
/* object-fit: cover 로 보이는 화면(frame) → 원본 픽셀 영역 */
function sourceRectFor(srcW, srcH, frame) {
  const s = Math.max(vw / srcW, vh / srcH);
  const visW = vw / s, visH = vh / s;
  const ox = (srcW - visW) / 2, oy = (srcH - visH) / 2;
  let sx = ox + frame.x / s, sy = oy + frame.y / s, sw = frame.w / s, sh = frame.h / s;
  sx = Math.max(0, Math.min(srcW - 1, sx)); sy = Math.max(0, Math.min(srcH - 1, sy));
  sw = Math.max(1, Math.min(srcW - sx, sw)); sh = Math.max(1, Math.min(srcH - sy, sh));
  return { x: sx, y: sy, w: sw, h: sh };
}

/* ───────────────────────── DOM & 카메라 ───────────────────────── */
const stage = $('#stage');
const video = $('#video'), albumImgEl = $('#albumImg'), wbTint = $('#wbTint'), guidesSvg = $('#guides');
const albumInput = $('#albumInput');

let stream = null, cameraOn = false, cameraBusy = false, camErr = null;
let albumUrl = null;
let photos = [];
let curPhoto = null, edIdx = -1, edBaseCanvas = null, origImgEl = null, edCompare = false;

const albumActive = () => !albumImgEl.classList.contains('hidden') && !!albumImgEl.getAttribute('src');

function stopCamera() {
  if (stream) { try { stream.getTracks().forEach(t => t.stop()); } catch (e) {} }
  stream = null; cameraOn = false;
  try { video.srcObject = null; } catch (e) {}
}
async function startCamera() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    camErr = 'unsupported'; updateCamUI(); return false;
  }
  stopCamera();
  cameraBusy = true; camErr = null; updateCamUI();
  const constraints = {
    audio: false,
    video: {
      facingMode: state.facing === 'user' ? { ideal: 'user' } : { ideal: 'environment' },
      width: { ideal: 1920 }, height: { ideal: 1440 },
    },
  };
  try {
    stream = await navigator.mediaDevices.getUserMedia(constraints);
    video.srcObject = stream;
    try { await video.play(); } catch (e) {}
    cameraOn = true;
    applyPreviewFilter();
    return true;
  } catch (err) {
    cameraOn = false; stream = null;
    camErr = (err && err.name) || 'Error';
    return false;
  } finally {
    cameraBusy = false; updateCamUI();
    setTimeout(sampleHistogram, 350);
  }
}
async function switchFacing(mode) {
  if (state.facing === mode) return;
  state.facing = mode;
  applyPreviewFilter();
  if (!cameraOn || !stream) return;
  const track = stream.getVideoTracks()[0];
  let applied = false;
  if (track && track.applyConstraints) {
    try {
      await track.applyConstraints({ facingMode: { ideal: mode } });
      const st = track.getSettings ? track.getSettings() : {};
      if (!st.facingMode || st.facingMode === mode) applied = true;
    } catch (e) { applied = false; }
  }
  if (!applied) await startCamera();
}

function updateCamUI() {
  const panel = $('#camPanel');
  const albumOn = albumActive();
  const showPanel = !cameraOn && !albumOn;
  panel.classList.toggle('hidden', !showPanel);
  if (showPanel) {
    let msg = '카메라를 켜면 풀스크린 뷰파인더가 열려요';
    if (cameraBusy) msg = '카메라를 켜는 중…';
    else if (camErr === 'NotAllowedError' || camErr === 'SecurityError') msg = '카메라 권한이 거부됐어요 · 아래 [사진 불러오기(앨범)]로도 보정·구도·블러·저장을 전부 쓸 수 있어요';
    else if (camErr === 'NotFoundError' || camErr === 'DevicesNotFoundError' || camErr === 'OverconstrainedError') msg = '카메라를 찾을 수 없어요 · 사진 불러오기(앨범)로 진행해 주세요';
    else if (camErr === 'NotReadableError') msg = '카메라가 다른 앱에서 사용 중이에요 · 잠시 후 다시 시도해 주세요';
    else if (camErr === 'unsupported') msg = '이 브라우저에서는 실시간 카메라를 지원하지 않아요(HTTPS 필요) · 사진 불러오기(앨범)로 진행해 주세요';
    panel.innerHTML = `
      <div class="ico">📷</div>
      <p class="title">${msg}</p>
      <div class="btns">
        <button class="amber-btn sm" data-act="start">카메라 켜기</button>
        <button class="ghost-btn sm" data-act="album">사진 불러오기(앨범)</button>
      </div>
      <p class="note">앨범 사진만으로도 보정·구도 가이드·터치 블러·1080px 저장 전부 사용할 수 있어요</p>`;
  }
  albumImgEl.classList.toggle('hidden', !albumOn);
  $('#albumChip').classList.toggle('hidden', !albumOn);
  $('#btnAlbum').classList.toggle('album-on', albumOn);
  renderGuides();
}

/* ── 앨범 사진 (같은 풀스크린 <img>) ── */
function loadAlbumFile(file) {
  if (!file) return;
  if (!/^image\//.test(file.type || '') && !/\.(jpe?g|png|webp|heic|heif|gif|bmp)$/i.test(file.name || '')) {
    toast('이미지 파일을 선택해 주세요'); return;
  }
  const url = URL.createObjectURL(file);
  const prev = albumUrl;
  albumImgEl.onload = () => {
    if (prev) { try { URL.revokeObjectURL(prev); } catch (e) {} }
    albumUrl = url;
    albumImgEl.classList.remove('hidden');
    updateCamUI(); applyPreviewFilter(); sampleHistogram();
    toast('사진을 불러왔어요 · 보정이 실시간 반영돼요');
  };
  albumImgEl.onerror = () => {
    try { URL.revokeObjectURL(url); } catch (e) {}
    toast('이 이미지는 열 수 없어요 (HEIC는 사진 앱에서 JPEG로 저장 후 선택)');
  };
  albumImgEl.src = url;
}
function loadAlbumDataURL(dataUrl) {
  return new Promise((res) => {
    const prev = albumUrl;
    albumImgEl.onload = () => {
      if (prev) { try { URL.revokeObjectURL(prev); } catch (e) {} }
      albumUrl = null;
      albumImgEl.classList.remove('hidden');
      updateCamUI(); applyPreviewFilter(); sampleHistogram();
      res(true);
    };
    albumImgEl.onerror = () => res(false);
    albumImgEl.src = dataUrl;
  });
}
function closeAlbum() {
  if (!albumActive()) return;
  albumImgEl.classList.add('hidden');
  albumImgEl.removeAttribute('src');
  if (albumUrl) { try { URL.revokeObjectURL(albumUrl); } catch (e) {} albumUrl = null; }
  updateCamUI(); applyPreviewFilter(); sampleHistogram();
  toast(cameraOn ? '카메라 미리보기로 돌아왔어요' : '앨범 사진을 닫았어요');
}

/* ───────────────────────── 실시간 미리보기: 100% GPU CSS filter() + soft-light 틴트 ───────────────────────── */
function previewFilterCSS() {
  const s = state.settings;
  const evF = Math.pow(2, s.ev);
  const sh = Math.max(0, s.shadow) / 100;
  const bright = evF * (1 + sh * 0.22);
  const contrast = Math.max(0.55, 1 - sh * 0.24 + Math.max(0, s.sharp) / 100 * 0.16);
  const sat = Math.max(0, 1 + s.sat / 100 + sh * 0.06);
  return `brightness(${bright.toFixed(3)}) contrast(${contrast.toFixed(3)}) saturate(${sat.toFixed(3)})`;
}
function applyPreviewFilter() {
  stage.style.setProperty('--rc-filter', previewFilterCSS());
  // 화이트밸런스: 따뜻함(+)은 주황, 차가움(−, 노란조명 보정)은 파랑 soft-light 틴트
  const t = (state.settings.wbK - WB_NEUTRAL) / 1000;    // -1.0 .. +0.8
  if (t > 0.01) { wbTint.style.background = '#ffa64d'; wbTint.style.opacity = Math.min(0.5, t * 0.55).toFixed(3); }
  else if (t < -0.01) { wbTint.style.background = '#4090ff'; wbTint.style.opacity = Math.min(0.5, -t * 0.55).toFixed(3); }
  else { wbTint.style.opacity = '0'; }
  stage.classList.toggle('mirror', state.facing === 'user' && state.mirror);
  stage.classList.toggle('raw', state.compare);
}

/* ───────────────────────── 구도 가이드 20종 (투명 SVG 오버레이) ───────────────────────── */
function maskSvg(W, H, f) {
  const F1 = n => (+n).toFixed(1);
  const x2 = f.x + f.w, y2 = f.y + f.h;
  const bg = 'rgba(0,0,0,.62)';
  let o = '';
  o += `<rect x="0" y="0" width="${W}" height="${F1(f.y)}" fill="${bg}"/>`;
  o += `<rect x="0" y="${F1(y2)}" width="${W}" height="${F1(Math.max(0, H - y2))}" fill="${bg}"/>`;
  o += `<rect x="0" y="${F1(f.y)}" width="${F1(f.x)}" height="${F1(f.h)}" fill="${bg}"/>`;
  o += `<rect x="${F1(x2)}" y="${F1(f.y)}" width="${F1(Math.max(0, W - x2))}" height="${F1(f.h)}" fill="${bg}"/>`;
  o += `<rect class="ratio-frame" x="${F1(f.x + .75)}" y="${F1(f.y + .75)}" width="${F1(f.w - 1.5)}" height="${F1(f.h - 1.5)}" fill="none" stroke="rgba(255,255,255,.72)" stroke-width="1.2"/>`;
  const L = 16;
  [[f.x, f.y, 1, 1], [x2, f.y, -1, 1], [f.x, y2, 1, -1], [x2, y2, -1, -1]].forEach(c => {
    o += `<line x1="${F1(c[0])}" y1="${F1(c[1])}" x2="${F1(c[0] + L * c[2])}" y2="${F1(c[1])}" stroke="#fff" stroke-width="2.4" opacity=".95"/>`;
    o += `<line x1="${F1(c[0])}" y1="${F1(c[1])}" x2="${F1(c[0])}" y2="${F1(c[1] + L * c[3])}" stroke="#fff" stroke-width="2.4" opacity=".95"/>`;
  });
  return o;
}

const SANS = "-apple-system,'Apple SD Gothic Neo','Noto Sans KR',sans-serif";
function guideSvg(id, X, Y, W, H) {
  const F1 = n => (+n).toFixed(1);
  const ln = (x1, y1, x2, y2, st = '#fff', w = 1, op = .5, dash) =>
    `<line x1="${F1(x1)}" y1="${F1(y1)}" x2="${F1(x2)}" y2="${F1(y2)}" stroke="${st}" stroke-width="${w}" opacity="${op}"${dash ? ` stroke-dasharray="${dash}"` : ''}/>`;
  const ci = (cx, cy, r, st = '#fff', w = 1.5, op = .9, fill = 'none') =>
    `<circle cx="${F1(cx)}" cy="${F1(cy)}" r="${F1(r)}" stroke="${st}" stroke-width="${w}" opacity="${op}" fill="${fill}"/>`;
  const rc = (x, y, w, h, st = '#fff', sw = 1.5, op = .8, rx = 0, dash) =>
    `<rect x="${F1(x)}" y="${F1(y)}" width="${F1(w)}" height="${F1(h)}" rx="${rx}" stroke="${st}" stroke-width="${sw}" opacity="${op}" fill="none"${dash ? ` stroke-dasharray="${dash}"` : ''}/>`;
  const tx = (x, y, t, fill = '#fff', size = 10.5, op = 1, anchor = 'middle') =>
    `<text x="${F1(x)}" y="${F1(y)}" fill="${fill}" font-size="${size}" font-weight="700" text-anchor="${anchor}" opacity="${op}" stroke="#06080c" stroke-width="3" style="paint-order:stroke" font-family="${SANS}">${t}</text>`;
  const px = f => X + f * W, py = f => Y + f * H;
  const A = '#f5c542', C = '#35d3e8';
  let o = '';

  switch (id) {
    case 'thirds': {
      [1 / 3, 2 / 3].forEach(f => {
        o += ln(px(f), Y, px(f), Y + H, '#fff', 1, .42);
        o += ln(X, py(f), X + W, py(f), '#fff', 1, .42);
      });
      o += ci(px(.5), py(.5), 2.6, '#fff', 1.4, .5);
      return o;
    }
    case 'triangle': {
      const pts = [
        { x: px(.50), y: py(.62), r: W * .175, t: '메인', c: '#e8743a' },
        { x: px(.27), y: py(.31), r: W * .085, t: '서브', c: '#e9edf5' },
        { x: px(.73), y: py(.42), r: W * .092, t: '사이드', c: '#4cc47a' },
      ];
      o += ln(pts[0].x, pts[0].y, pts[1].x, pts[1].y, A, 2, .95);
      o += ln(pts[0].x, pts[0].y, pts[2].x, pts[2].y, A, 2, .95);
      o += ln(pts[1].x, pts[1].y, pts[2].x, pts[2].y, A, 1.5, .65, '5 4');
      pts.forEach(p => {
        o += ci(p.x, p.y, p.r, '#f3f6fb', Math.max(3.5, p.r * .075), 1, 'rgba(9,11,17,.32)');
        o += ci(p.x, p.y, p.r * .60, 'none', 0, .96, p.c);
        o += tx(p.x, p.y + p.r * .16 + 4, p.t, '#fff', Math.max(9, Math.min(13, Math.round(p.r * .36))));
      });
      return o;
    }
    case 'diagonal': {
      o += ln(px(.08), py(.10), px(.92), py(.90), A, 2.2, .9);
      o += ln(px(.92), py(.10), px(.08), py(.90), A, 1.3, .3, '5 5');
      [.382, .618].forEach(f => {
        o += ln(px(f), Y, px(f), Y + H, '#fff', 1, .2, '4 4');
        o += ln(X, py(f), X + W, py(f), '#fff', 1, .2, '4 4');
      });
      const p1 = { x: px(.08 + .84 * .382), y: py(.10 + .80 * .382) };
      const p2 = { x: px(.08 + .84 * .618), y: py(.10 + .80 * .618) };
      [p1, p2].forEach((p, i) => {
        o += ci(p.x, p.y, W * .075, A, 2, .95, 'rgba(9,11,17,.25)');
        o += ci(p.x, p.y, 3, A, 0, .95, A);
        o += tx(p.x, p.y - W * .075 - 6, i ? '메인 포인트' : '서브 포인트', A, 10);
      });
      o += tx(px(.5), py(.5) - 10, '대각선 구도', A, 11);
      return o;
    }
    case 'cshape': {
      const cx = px(.54), cy = py(.50), R = Math.min(W * .33, H * .30);
      const a0 = 55 * Math.PI / 180, a1 = 305 * Math.PI / 180;
      const p0 = [cx + Math.cos(a0) * R, cy + Math.sin(a0) * R];
      const p1 = [cx + Math.cos(a1) * R, cy + Math.sin(a1) * R];
      o += `<path d="M ${F1(p0[0])} ${F1(p0[1])} A ${F1(R)} ${F1(R)} 0 1 1 ${F1(p1[0])} ${F1(p1[1])}" fill="none" stroke="${A}" stroke-width="2.2" opacity=".88" stroke-linecap="round"/>`;
      [90, 180, 270].forEach(d => {
        const a = d * Math.PI / 180;
        o += ci(cx + Math.cos(a) * R, cy + Math.sin(a) * R, 4, '#fff', 0, .95, '#fff');
      });
      o += ci(px(.80), py(.50), Math.min(W, H) * .085, '#fff', 2, .9, 'rgba(9,11,17,.25)');
      o += tx(px(.80), py(.50) + 4, '주제', '#fff', 11);
      o += tx(px(.50), py(.94), 'C자 구도 · 열린 쪽에 주제', A, 10.5);
      return o;
    }
    case 'scurve': {
      const P = (fx, fy) => `${F1(px(fx))} ${F1(py(fy))}`;
      const d = `M ${P(.20, .10)} C ${P(.92, .16)} ${P(.10, .40)} ${P(.50, .50)} C ${P(.90, .60)} ${P(.10, .84)} ${P(.80, .92)}`;
      o += `<path d="${d}" fill="none" stroke="${A}" stroke-width="2.2" opacity=".88" stroke-linecap="round"/>`;
      [[.20, .10], [.50, .50], [.80, .92]].forEach(p => o += ci(px(p[0]), py(p[1]), 5.5, '#fff', 2, .95, 'rgba(9,11,17,.3)'));
      o += tx(px(.50), py(.97), 'S자 구도 · 시선이 S를 따라가게', A, 10.5);
      return o;
    }
    case 'lshape': {
      o += ln(px(.16), py(.10), px(.16), py(.88), A, 3, .88);
      o += ln(px(.16), py(.88), px(.90), py(.88), A, 3, .88);
      o += ci(px(.58), py(.44), Math.min(W, H) * .12, '#fff', 2, .9, 'rgba(9,11,17,.25)');
      o += tx(px(.58), py(.44) + 4, '주제', '#fff', 11);
      o += tx(px(.54), py(.79), 'L자 구도 · 여백은 위·오른쪽', A, 10.5);
      return o;
    }
    case 'topview': {
      const side = Math.min(W * .64, H * .64);
      const x0 = X + (W - side) / 2, y0 = Y + (H - side) / 2, B = 18;
      o += rc(x0, y0, side, side, C, 2, .9, 10, '6 5');
      o += ln(px(.5), y0, px(.5), y0 + side, '#fff', 1, .3, '4 4');
      o += ln(x0, py(.5), x0 + side, py(.5), '#fff', 1, .3, '4 4');
      [[x0, y0, 1, 1], [x0 + side, y0, -1, 1], [x0, y0 + side, 1, -1], [x0 + side, y0 + side, -1, -1]].forEach(c => {
        o += ln(c[0], c[1], c[0] + B * c[2], c[1], '#f5b63f', 2.6, .95);
        o += ln(c[0], c[1], c[0], c[1] + B * c[3], '#f5b63f', 2.6, .95);
      });
      o += ci(px(.5), py(.5), 4, C, 0, .95, C);
      o += tx(px(.5), y0 - 10, '90° 탑뷰 · 수평!', '#8fe9f5', 11);
      return o;
    }
    case 'spiral': {
      const cx = px(.60), cy = py(.54);
      const r0 = Math.min(W, H) * .50, b = Math.log(1.618) / (Math.PI / 2);
      let d = '';
      const turns = 2.1;
      for (let i = 0; i <= 72; i++) {
        const th = (i / 72) * turns * Math.PI * 2;
        const r = r0 * Math.exp(-b * th);
        const x = cx + Math.cos(th + Math.PI) * r, y = cy + Math.sin(th + Math.PI) * r;
        d += (i ? ' L ' : 'M ') + F1(x) + ' ' + F1(y);
      }
      o += `<path d="${d}" fill="none" stroke="${A}" stroke-width="2" opacity=".88" stroke-linecap="round"/>`;
      [.382, .618].forEach(f => {
        o += ln(px(f), Y, px(f), Y + H, '#fff', 1, .2, '4 4');
        o += ln(X, py(f), X + W, py(f), '#fff', 1, .2, '4 4');
      });
      o += ci(px(.382), py(.382), 4.5, A, 1.6, .95);
      o += tx(px(.5), py(.95), '황금나선 · 주제를 나선 중심에', A, 10.5);
      return o;
    }
    case 'vanishing': {
      const vx = px(.5), vy = py(.36);
      o += ln(X, vy, X + W, vy, '#fff', 1.2, .55, '6 5');
      [[.04, 1.0], [.26, 1.0], [.74, 1.0], [.96, 1.0], [.04, .62], [.96, .62]].forEach(([fx, fy]) => {
        o += ln(px(fx), py(fy), vx, vy, A, 1.3, .62);
      });
      o += ci(vx, vy, 5, C, 1.8, .95, 'rgba(9,11,17,.4)');
      o += tx(vx, vy - 12, '소실점', '#8fe9f5', 10.5);
      o += tx(px(.5), py(.95), '소실점(원근) · 선을 소실점으로', A, 10.5);
      return o;
    }
    case 'horizon': {
      const hy = py(.333);
      o += ln(X, hy, X + W, hy, A, 2.2, .92);
      o += ln(X, py(.667), X + W, py(.667), '#fff', 1, .22, '4 4');
      o += ci(px(.72), py(.20), Math.min(W, H) * .055, '#fff', 1.6, .55);
      o += tx(px(.20), hy - 8, '지평선 1/3', A, 10.5);
      return o;
    }
    case 'reflection': {
      const wy = py(.56);
      o += ln(X, wy, X + W, wy, C, 2.4, .9);
      o += ln(px(.5), py(.06), px(.5), py(.94), '#fff', 1, .22, '5 5');
      const hill = (mirror) => {
        const sgn = mirror ? -1 : 1;
        const y0 = mirror ? wy + 2 : wy - 2;
        const d = `M ${F1(px(.10))} ${F1(y0)} Q ${F1(px(.30))} ${F1(wy - sgn * H * .20)} ${F1(px(.50))} ${F1(y0)} Q ${F1(px(.70))} ${F1(wy - sgn * H * .13)} ${F1(px(.90))} ${F1(y0)}`;
        return `<path d="${d}" fill="none" stroke="${mirror ? '#fff' : A}" stroke-width="${mirror ? 1.4 : 2}" opacity="${mirror ? .4 : .85}"${mirror ? ' stroke-dasharray="5 4"' : ''}/>`;
      };
      o += hill(false) + hill(true);
      o += tx(px(.5), py(.95), '반영 대칭 · 수면에 비춰보기', '#8fe9f5', 10.5);
      return o;
    }
    case 'fullbody': {
      const cx = px(.5);
      const topY = py(.12), botY = py(.90);
      const hr = W * .06;
      o += ci(cx, topY + hr, hr, '#fff', 2, .9);
      o += ln(cx - W * .11, topY + hr * 2 + W * .03, cx + W * .11, topY + hr * 2 + W * .03, A, 2.2, .9);
      o += rc(cx - W * .13, topY + hr * 2 + W * .03, W * .26, botY - (topY + hr * 2 + W * .03), 'rgba(255,255,255,.65)', 1.2, .8, 10, '5 4');
      const rx = px(.86);
      o += ln(rx, topY, rx, botY, '#fff', 1, .4);
      const mid = topY + (botY - topY) * 0.3;
      [topY, mid, botY].forEach(y => o += ln(rx - 7, y, rx + 7, y, A, 2, .95));
      o += tx(rx + 16, (topY + mid) / 2 + 4, '3', A, 11);
      o += tx(rx + 16, (mid + botY) / 2 + 4, '7', A, 11);
      o += tx(cx, py(.95), '전신 3:7 · 머리부터 발끝까지', A, 10.5);
      return o;
    }
    case 'halfbody': {
      const ey = py(.34);
      o += ln(X, ey, X + W, ey, A, 2, .9);
      o += tx(px(.24), ey - 7, '아이레벨', A, 10.5);
      o += `<ellipse cx="${F1(px(.5))}" cy="${F1(py(.56))}" rx="${F1(W * .23)}" ry="${F1(H * .25)}" fill="none" stroke="${C}" stroke-width="2" opacity=".9" stroke-dasharray="8 6"/>`;
      o += tx(px(.5), py(.92), '반신 아이레벨 · 눈높이에서', '#8fe9f5', 10.5);
      return o;
    }
    case 'headroom': {
      const hx = px(.5), hr = Math.min(W * .16, H * .12);
      const topY = py(.07), hy = py(.36);
      o += ln(X, topY, X + W, topY, '#fff', 1, .5, '6 4');
      o += ci(hx, hy, hr, '#fff', 2, .9);
      o += ln(hx, topY, hx, hy - hr, A, 2, .95);
      o += ln(hx - 7, topY + 7, hx, topY, A, 2, .95);
      o += ln(hx + 7, topY + 7, hx, topY, A, 2, .95);
      o += ln(hx - 7, hy - hr - 7, hx, hy - hr, A, 2, .95);
      o += ln(hx + 7, hy - hr - 7, hx, hy - hr, A, 2, .95);
      o += tx(hx + 40, (topY + hy - hr) / 2 + 4, '헤드룸', A, 10.5, 1, 'start');
      o += ln(X, hy, X + W, hy, '#fff', 1, .3, '4 4');
      o += tx(hx, py(.92), '헤드룸 · 머리 위 여백 8~10%', A, 10.5);
      return o;
    }
    case 'shoulder': {
      const cx = px(.5), sy = py(.42);
      o += ln(X, sy, X + W, sy, '#fff', 1, .3, '4 4');
      o += tx(px(.24), sy - 7, '눈높이', '#fff', 10, .7);
      o += `<path d="M ${F1(cx)} ${F1(sy + H * .06)} C ${F1(cx - W * .10)} ${F1(sy + H * .10)} ${F1(cx - W * .28)} ${F1(sy + H * .16)} ${F1(cx - W * .38)} ${F1(sy + H * .42)}" fill="none" stroke="${A}" stroke-width="2.2" opacity=".88" stroke-linecap="round"/>`;
      o += `<path d="M ${F1(cx)} ${F1(sy + H * .06)} C ${F1(cx + W * .10)} ${F1(sy + H * .10)} ${F1(cx + W * .28)} ${F1(sy + H * .16)} ${F1(cx + W * .38)} ${F1(sy + H * .42)}" fill="none" stroke="${A}" stroke-width="2.2" opacity=".88" stroke-linecap="round"/>`;
      o += `<ellipse cx="${F1(cx)}" cy="${F1(sy - H * .05)}" rx="${F1(W * .085)}" ry="${F1(H * .07)}" fill="none" stroke="${C}" stroke-width="2" opacity=".85" stroke-dasharray="6 5"/>`;
      o += tx(cx, py(.92), '어깨선 가이드 · 어깨를 사선으로', A, 10.5);
      return o;
    }
    case 'vertical': {
      [1 / 3, 2 / 3].forEach(f => {
        o += ln(px(f), Y, px(f), Y + H, '#fff', 1, .3);
        o += ln(X, py(f), X + W, py(f), '#fff', 1, .3);
      });
      [0.065, 0.235, 0.765, 0.935].forEach((f, i) => {
        o += ln(px(f), Y, px(f), Y + H, C, i % 2 === 0 ? 2.6 : 1.4, .92);
      });
      const cx = px(.5), cy = py(.55);
      o += ci(cx, cy, 16, C, 1.7, .95);
      o += ci(cx, cy, 2.4, C, 0, .95, C);
      [[cx - 28, cy, cx - 10, cy], [cx + 10, cy, cx + 28, cy], [cx, cy - 28, cx, cy - 10], [cx, cy + 10, cx, cy + 28]]
        .forEach(l => o += ln(l[0], l[1], l[2], l[3], C, 1.7, .95));
      o += tx(cx, py(.95), '수직 기둥선', '#8fe9f5', 10.5);
      return o;
    }
    case 'symmetry': {
      o += ln(px(.5), Y, px(.5), Y + H, C, 2, .9);
      [[.08, 1], [.92, -1]].forEach(([fx, dir]) => {
        const bx = px(fx), by = py(.16), bh = H * .68, bl = 22;
        o += ln(bx, by, bx + bl * dir, by, A, 2.6, .95);
        o += ln(bx, by, bx, by + bh, A, 2.6, .95);
        o += ln(bx, by + bh, bx + bl * dir, by + bh, A, 2.6, .95);
      });
      o += ln(px(.16), py(.5), px(.46), py(.5), '#fff', 1.2, .5, '4 4');
      o += ln(px(.54), py(.5), px(.84), py(.5), '#fff', 1.2, .5, '4 4');
      o += tx(px(.5), py(.93), '대칭 정면 · 좌우 반반', '#8fe9f5', 10.5);
      return o;
    }
    case 'menuframe': {
      const x0 = px(.09), x1 = px(.91), y0 = py(.17), y1 = py(.83), B = 20;
      o += rc(x0, y0, x1 - x0, y1 - y0, C, 1.8, .9, 8, '6 5');
      o += ln(px(.5), y0, px(.5), y1, '#fff', 1, .25, '4 4');
      o += ln(x0, py(.5), x1, py(.5), '#fff', 1, .25, '4 4');
      o += ln(px(.5) - 24, y0, px(.5) + 24, y0, '#f5b63f', 2.4, .95);
      o += ln(px(.5) - 24, y1, px(.5) + 24, y1, '#f5b63f', 2.4, .95);
      [[x0, y0, 1, 1], [x1, y0, -1, 1], [x0, y1, 1, -1], [x1, y1, -1, -1]].forEach(c => {
        o += ln(c[0], c[1], c[0] + B * c[2], c[1], '#f5b63f', 3, .98);
        o += ln(c[0], c[1], c[0], c[1] + B * c[3], '#f5b63f', 3, .98);
      });
      o += tx(px(.5), y0 + 19, '메뉴판을 프레임에 맞춰주세요', '#8fe9f5', 10.5);
      o += tx(px(.5), y1 - 10, '수평 0° · 수직 정렬', '#8fe9f5', 10);
      return o;
    }
    case 'blog1x1': {
      const side = Math.min(W, H);
      const sx = X + (W - side) / 2, sy = Y + (H - side) / 2;
      o += rc(sx, sy, side, side, '#fff', 1.4, .55, 0);
      const ix = sx + side * .10, iy = sy + side * .10, iw = side * .80, ih = side * .80, B = 20;
      o += rc(ix, iy, iw, ih, C, 2, .95, 0);
      [[ix, iy, 1, 1], [ix + iw, iy, -1, 1], [ix, iy + ih, 1, -1], [ix + iw, iy + ih, -1, -1]].forEach(c => {
        o += ln(c[0], c[1], c[0] + B * c[2], c[1], '#f5b63f', 3, 1);
        o += ln(c[0], c[1], c[0], c[1] + B * c[3], '#f5b63f', 3, 1);
      });
      o += tx(sx + side / 2, iy - 9, '안전영역 · 제목·썸네일 잘림 0%', '#8fe9f5', 10.5);
      return o;
    }
    default:
      return '';
  }
}

function levelSvg(f) {
  const F1 = n => (+n).toFixed(1);
  const cx = f.x + f.w / 2, cy = f.y + f.h / 2;
  const roll = state.sensorGot ? state.roll : 0;
  const ok = Math.abs(roll) < 1.5;
  const col = ok ? '#35d3e8' : '#f5b63f';
  const R = Math.min(f.w * .44, 210);
  const deg = (roll < 0 ? '-' : '') + Math.abs(roll).toFixed(1) + '°';
  let s = `<g class="lvl" transform="rotate(${roll.toFixed(2)} ${F1(cx)} ${F1(cy)})">`;
  s += `<line x1="${F1(cx - R)}" y1="${F1(cy)}" x2="${F1(cx + R)}" y2="${F1(cy)}" stroke="${col}" stroke-width="1.15" opacity=".9"/>`;
  s += `<line x1="${F1(cx - 16)}" y1="${F1(cy)}" x2="${F1(cx + 16)}" y2="${F1(cy)}" stroke="${col}" stroke-width="2.2"/>`;
  s += `<circle cx="${F1(cx)}" cy="${F1(cy)}" r="3.2" fill="${ok ? '#3ddc84' : '#f5b63f'}" stroke="#06080c" stroke-width="1"/>`;
  s += `<text x="${F1(cx + R)}" y="${F1(cy - 7)}" text-anchor="end" fill="${col}" font-size="11.5" font-weight="700" stroke="#06080c" stroke-width="3" style="paint-order:stroke" font-family="${SANS}">${deg}</text>`;
  s += `</g>`;
  if (state.mode === 'food' && state.sensorGot) {
    const d = Math.round(90 - state.beta);
    let tag = '권장 45°', c = '#ffffff';
    if (d >= 80) { tag = '탑뷰 수평!'; c = '#8fe9f5'; }
    else if (d >= 37 && d <= 53) { tag = '음식 최적!'; c = '#f5c542'; }
    s += `<text x="${F1(cx)}" y="${F1(cy - 14)}" text-anchor="middle" fill="${c}" font-size="11" font-weight="700" stroke="#06080c" stroke-width="3" style="paint-order:stroke" font-family="${SANS}">${d}° · ${tag}</text>`;
  }
  return s;
}

function renderGuides() {
  measureViewport();
  const W = vw, H = vh;
  guidesSvg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  guidesSvg.setAttribute('width', W);
  guidesSvg.setAttribute('height', H);
  const f = frameRect(), gf = guideFrame();
  let o = '';
  if (state.ratio !== 'full') o += maskSvg(W, H, f);
  const gid = curGuide();
  o += guideSvg(gid, gf.x, gf.y, gf.w, gf.h);
  if (state.levelOn) o += levelSvg(state.ratio !== 'full' ? f : gf);
  guidesSvg.innerHTML = o;
  guidesSvg.dataset.guide = gid;
  guidesSvg.dataset.frame = `${Math.round(f.x)},${Math.round(f.y)},${Math.round(f.w)},${Math.round(f.h)}`;
  guidesSvg.dataset.guideFrame = `${Math.round(gf.x)},${Math.round(gf.y)},${Math.round(gf.w)},${Math.round(gf.h)}`;
}

/* ── 시트용 작은 SVG 미리보기 아이콘 (48×34) ── */
function guideIcon(id) {
  const W = 48, H = 34;
  const F1 = n => (+n).toFixed(1);
  const ln = (x1, y1, x2, y2, c = '#dfe7f7', w = 1.2, op = .8, dash) => `<line x1="${F1(x1)}" y1="${F1(y1)}" x2="${F1(x2)}" y2="${F1(y2)}" stroke="${c}" stroke-width="${w}" opacity="${op}"${dash ? ` stroke-dasharray="${dash}"` : ''}/>`;
  const ci = (cx, cy, r, c = '#dfe7f7', w = 1.2, op = .85, fill = 'none') => `<circle cx="${F1(cx)}" cy="${F1(cy)}" r="${F1(r)}" stroke="${c}" stroke-width="${w}" opacity="${op}" fill="${fill}"/>`;
  const rc = (x, y, w, h, c = '#dfe7f7', sw = 1.2, op = .85, rx = 2, dash) => `<rect x="${F1(x)}" y="${F1(y)}" width="${F1(w)}" height="${F1(h)}" rx="${rx}" stroke="${c}" stroke-width="${sw}" opacity="${op}" fill="none"${dash ? ` stroke-dasharray="${dash}"` : ''}/>`;
  const C = '#4fd6ea', A = '#f5c542';
  let o = '';
  switch (id) {
    case 'none':
      o += ci(24, 17, 9, '#6b7890', 1.3, .9) + ln(17.5, 24.5, 30.5, 9.5, '#6b7890', 1.4, .9); break;
    case 'thirds':
      o += ln(16, 0, 16, H, '#fff', 1, .5) + ln(32, 0, 32, H, '#fff', 1, .5) + ln(0, 11.3, W, 11.3, '#fff', 1, .5) + ln(0, 22.7, W, 22.7, '#fff', 1, .5); break;
    case 'triangle':
      o += ln(24, 22, 12, 9, A, 1.3) + ln(24, 22, 36, 14, A, 1.3) + ln(12, 9, 36, 14, A, 1, .6, '3 2')
        + ci(24, 22, 7, '#fff', 1.4, .95, '#e8743a') + ci(12, 9, 4, '#fff', 1.2, .95, '#dfe7f7') + ci(36, 14, 4.2, '#fff', 1.2, .95, '#4cc47a'); break;
    case 'diagonal':
      o += ln(4, 4, 44, 30, A, 1.6) + ci(20, 15, 2.2, A, 0, 1, A) + ci(29, 20, 2.2, A, 0, 1, A); break;
    case 'cshape':
      o += `<path d="M 40 9 A 14 14 0 1 0 40 25" fill="none" stroke="${A}" stroke-width="1.8" opacity=".9" stroke-linecap="round"/>` + ci(41, 17, 3.2, '#fff', 1, .9, '#dfe7f7'); break;
    case 'scurve':
      o += `<path d="M 9 5 C 42 7 10 14 24 17 C 38 20 8 27 39 30" fill="none" stroke="${A}" stroke-width="1.8" opacity=".9" stroke-linecap="round"/>` + ci(9, 5, 2, A, 0, 1, A) + ci(39, 30, 2, A, 0, 1, A); break;
    case 'lshape':
      o += ln(10, 4, 10, 30, A, 2.4, .9) + ln(10, 30, 44, 30, A, 2.4, .9) + ci(27, 17, 5, '#fff', 1.2, .9, 'rgba(255,255,255,.15)'); break;
    case 'topview':
      o += rc(11, 2, 26, 30, C, 1.5, .9, 2, '3 2') + ln(24, 2, 24, 32, '#fff', .9, .35) + ln(11, 17, 37, 17, '#fff', .9, .35)
        + ln(11, 8, 17, 8, A, 1.8) + ln(11, 8, 11, 14, A, 1.8) + ln(37, 26, 31, 26, A, 1.8) + ln(37, 26, 37, 20, A, 1.8); break;
    case 'spiral': {
      let d = '';
      for (let i = 0; i <= 40; i++) {
        const th = (i / 40) * Math.PI * 4.2;
        const r = 17 * Math.exp(-0.24 * th);
        const x = 28 + Math.cos(th + Math.PI) * r, y = 18 + Math.sin(th + Math.PI) * r;
        d += (i ? ' L ' : 'M ') + F1(x) + ' ' + F1(y);
      }
      o += `<path d="${d}" fill="none" stroke="${A}" stroke-width="1.6" opacity=".9" stroke-linecap="round"/>` + ln(11, 1, 11, 33, '#fff', .8, .25, '2 2') + ln(37, 1, 37, 33, '#fff', .8, .25, '2 2'); break;
    }
    case 'vanishing':
      o += ln(0, 12, W, 12, '#fff', 1, .5, '3 2') + ln(4, 34, 24, 12, A, 1.2) + ln(44, 34, 24, 12, A, 1.2) + ln(14, 34, 24, 12, A, 1, .65) + ln(34, 34, 24, 12, A, 1, .65) + ci(24, 12, 2.2, C, 1.2, .95, C); break;
    case 'horizon':
      o += ln(0, 11, W, 11, A, 1.7) + ln(0, 23, W, 23, '#fff', .9, .3, '3 2') + ci(35, 6, 3, '#fff', 1.1, .7); break;
    case 'reflection':
      o += ln(0, 19, W, 19, C, 1.6) + `<path d="M 5 19 Q 15 7 25 19 Q 33 12 43 19" fill="none" stroke="${A}" stroke-width="1.5" opacity=".9"/>` + `<path d="M 5 19 Q 15 31 25 19 Q 33 26 43 19" fill="none" stroke="#fff" stroke-width="1.2" opacity=".45" stroke-dasharray="3 2"/>`; break;
    case 'fullbody':
      o += ci(24, 6, 4, '#fff', 1.4, .9) + rc(18, 11, 12, 21, '#fff', 1.2, .7, 4, '3 2') + ln(42, 3, 42, 32, '#fff', 1, .4) + ln(39, 12, 45, 12, A, 1.6); break;
    case 'halfbody':
      o += ln(0, 10, W, 10, A, 1.6) + `<ellipse cx="24" cy="22" rx="10" ry="10" fill="none" stroke="${C}" stroke-width="1.5" stroke-dasharray="4 3"/>`; break;
    case 'headroom':
      o += ln(2, 3, 46, 3, '#fff', 1.1, .7, '3 2') + ci(24, 19, 8, '#fff', 1.4, .9) + ln(24, 3, 24, 11, A, 1.5); break;
    case 'shoulder':
      o += ln(2, 12, 46, 12, '#fff', .9, .35, '3 2') + `<ellipse cx="24" cy="7" rx="5" ry="4" fill="none" stroke="${C}" stroke-width="1.3" stroke-dasharray="3 2"/>` + `<path d="M 24 12 C 20 14 12 15 7 27" fill="none" stroke="${A}" stroke-width="1.7"/><path d="M 24 12 C 28 14 36 15 41 27" fill="none" stroke="${A}" stroke-width="1.7"/>`; break;
    case 'vertical':
      o += ln(8, 0, 8, H, C, 1.8, .95) + ln(18, 0, 18, H, C, 1, .8) + ln(30, 0, 30, H, C, 1, .8) + ln(40, 0, 40, H, C, 1.8, .95) + ci(24, 17, 4, C, 1.2, .95); break;
    case 'symmetry':
      o += ln(24, 0, 24, H, C, 1.5) + ln(6, 5, 6, 29, A, 1.7) + ln(6, 5, 12, 5, A, 1.7) + ln(6, 29, 12, 29, A, 1.7) + ln(42, 5, 42, 29, A, 1.7) + ln(42, 5, 36, 5, A, 1.7) + ln(42, 29, 36, 29, A, 1.7) + ln(11, 17, 20, 17, '#fff', 1, .5, '2 2') + ln(28, 17, 37, 17, '#fff', 1, .5, '2 2'); break;
    case 'menuframe':
      o += rc(7, 5, 34, 24, C, 1.4, .9, 2, '3 2') + ln(24, 5, 24, 29, '#fff', .8, .3) + ln(7, 17, 41, 17, '#fff', .8, .3) + ln(7, 10, 13, 10, A, 1.8) + ln(7, 10, 7, 16, A, 1.8) + ln(41, 24, 35, 24, A, 1.8) + ln(41, 24, 41, 18, A, 1.8); break;
    case 'blog1x1':
      o += rc(10, 3, 28, 28, '#fff', 1.2, .6) + rc(13.5, 6.5, 21, 21, C, 1.5, .95, 1); break;
    default:
      o += ci(24, 17, 10, '#6b7890', 1.2, .9);
  }
  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">${o}</svg>`;
}

/* ───────────────────────── 반투명 시트 (모드 · 구도 · 비율 · 6컷 · 보정) ───────────────────────── */
let sheetType = null;

function modeSheetHTML() {
  return MODES.map(m => `<button class="list-item ${state.mode === m.id ? 'sel' : ''}" data-mode="${m.id}" aria-pressed="${state.mode === m.id}">
      <span class="li-ico">${m.icon}</span>
      <span class="li-txt"><b>${m.label}</b><small>${m.desc}</small></span>
      <i class="li-chk">${state.mode === m.id ? '✓' : ''}</i></button>`).join('');
}
function guideSheetHTML() {
  const cur = curGuide();
  let html = '';
  for (const cat of GUIDE_CATS) {
    const ids = Object.keys(GUIDES).filter(k => GUIDES[k].cat === cat.id);
    html += `<div class="g-cat"><span>${cat.name}</span><i>${ids.length}종</i></div><div class="g-grid">`;
    html += ids.map(id => `<button class="g-item ${cur === id ? 'sel' : ''}" data-guide="${id}" aria-pressed="${cur === id}">
        <span class="g-ico">${guideIcon(id)}</span><span class="g-name">${GUIDES[id].name}</span>${cur === id ? '<i class="g-chk">✓</i>' : ''}</button>`).join('');
    html += '</div>';
  }
  return html;
}
function ratioIcon(r) {
  const dim = r === 'full' ? [22, 30] : r === '4:3' ? [26, 20] : r === '16:9' ? [30, 17] : [24, 24];
  return `<svg viewBox="0 0 32 32" width="32" height="32" aria-hidden="true"><rect x="${(32 - dim[0]) / 2}" y="${(32 - dim[1]) / 2}" width="${dim[0]}" height="${dim[1]}" rx="3" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>`;
}
function ratioSheetHTML() {
  return `<div class="r-grid">${RATIOS.map(r => {
    const out = outputFor(r);
    return `<button class="r-item ${state.ratio === r ? 'sel' : ''}" data-ratio="${r}" aria-pressed="${state.ratio === r}">
        <span class="r-ico">${ratioIcon(r)}</span><b>${RATIO_LABELS[r]}</b><small>${out.w}×${out.h}</small></button>`;
  }).join('')}</div>
  <div class="sheet-note">선택한 비율 밖은 반투명 레터박스 마스크로 가려지고, <b>보이는 그대로</b> 크롭되어 긴 변 1080px JPEG로 저장돼요. (블로그 1:1 모드는 1:1 고정)</div>`;
}
function cutSheetHTML() {
  const done = CUTS.filter(c => state.cutsDone[c.id]).length;
  return `<div class="cut-grid">${CUTS.map(c => `<button class="cut-item ${state.cut === c.id ? 'sel' : ''} ${state.cutsDone[c.id] ? 'done' : ''}" data-cut="${c.id}" aria-pressed="${state.cut === c.id}">
      <span class="cut-name">${c.full}</span><span class="cut-st">${state.cutsDone[c.id] ? '✓ 촬영됨' : '미촬영'}</span></button>`).join('')}</div>
  <div class="sheet-note">현재 컷: <b>${cutFull(state.cut)}</b> · 촬영하면 자동으로 ✓ 체크되고 다음 미촬영 컷으로 넘어가요.<br>${done}/6 완료 · 저장 1080px · EXIF 위치 제거 ON</div>`;
}
const ADJ_PRESETS = {
  ev: [-0.7, -0.3, 0, 0.3, 0.7],
  wb: WB_PRESETS.map(p => p.k),
  sharp: [0, 18, 34, 50],
  sat: [-20, 0, 14, 30],
  shadow: [0, 12, 22, 40],
};
function adjValText(key) {
  const s = state.settings;
  if (key === 'ev') return evFmt(s.ev);
  if (key === 'wb') return wbName(s.wbK);
  if (key === 'sharp') return '+' + s.sharp;
  if (key === 'sat') return (s.sat > 0 ? '+' : '') + s.sat;
  return '+' + s.shadow;
}
function adjustSheetHTML() {
  const s = state.settings;
  const wbBtns = WB_PRESETS.map(p => `<button data-key="wb" data-v="${p.k}" class="${s.wbK === p.k ? 'on' : ''}">${p.label}</button>`).join('');
  const evBtns = ADJ_PRESETS.ev.map(v => `<button data-key="ev" data-v="${v}" class="${Math.abs(s.ev - v) < 1e-6 ? 'on' : ''}">${evFmt(v)}</button>`).join('');
  return `
  <div class="adj-quick">
    <button data-quick="yellow">노란조명 보정 · WB -400K</button>
    <button data-quick="doc">문서 선명·대비</button>
    <button data-quick="skin">피부톤</button>
  </div>
  <div class="adj-row"><label for="adjEv">EV</label><input id="adjEv" type="range" min="-1" max="1" step="0.1" value="${s.ev}"><span class="adj-val" id="adjEvVal">${adjValText('ev')}</span></div>
  <div class="adj-presets">${evBtns}</div>
  <div class="adj-row"><label for="adjWb">WB</label><input id="adjWb" type="range" min="4200" max="6000" step="50" value="${s.wbK}"><span class="adj-val" id="adjWbVal">${adjValText('wb')}</span></div>
  <div class="adj-presets">${wbBtns}</div>
  <div class="adj-row"><label for="adjSharp">선명도</label><input id="adjSharp" type="range" min="0" max="60" step="2" value="${s.sharp}"><span class="adj-val" id="adjSharpVal">${adjValText('sharp')}</span></div>
  <div class="adj-presets">${ADJ_PRESETS.sharp.map(v => `<button data-key="sharp" data-v="${v}" class="${s.sharp === v ? 'on' : ''}">${v === 0 ? '0' : '+' + v}</button>`).join('')}</div>
  <div class="adj-row"><label for="adjSat">채도</label><input id="adjSat" type="range" min="-50" max="50" step="2" value="${s.sat}"><span class="adj-val" id="adjSatVal">${adjValText('sat')}</span></div>
  <div class="adj-presets">${ADJ_PRESETS.sat.map(v => `<button data-key="sat" data-v="${v}" class="${s.sat === v ? 'on' : ''}">${v > 0 ? '+' : ''}${v}</button>`).join('')}</div>
  <div class="adj-row"><label for="adjShadow">그림자</label><input id="adjShadow" type="range" min="0" max="50" step="2" value="${s.shadow}"><span class="adj-val" id="adjShadowVal">${adjValText('shadow')}</span></div>
  <div class="adj-presets">${ADJ_PRESETS.shadow.map(v => `<button data-key="shadow" data-v="${v}" class="${s.shadow === v ? 'on' : ''}">${v === 0 ? '0' : '+' + v}</button>`).join('')}</div>
  <div class="adj-foot"><button id="adjReset" class="ghost-btn">기본값</button><button id="adjDone" class="amber-btn">완료</button></div>
  <div class="sheet-note">실시간 미리보기는 GPU CSS filter() · 선명도(언샤프)와 채널 보정은 셔터 순간 딱 1번 적용돼요.</div>`;
}

function openSheet(type) {
  const body = $('#sheetBody'), title = $('#sheetTitle');
  if (type === 'mode') { title.textContent = '촬영 모드'; body.innerHTML = modeSheetHTML(); }
  else if (type === 'guide') { title.textContent = GUIDE_LABEL; body.innerHTML = guideSheetHTML(); }
  else if (type === 'ratio') { title.textContent = '촬영 비율'; body.innerHTML = ratioSheetHTML(); }
  else if (type === 'cut') { title.textContent = '체험단 6컷 체크'; body.innerHTML = cutSheetHTML(); }
  else if (type === 'adjust') { title.textContent = '보정'; body.innerHTML = adjustSheetHTML(); }
  else return;
  sheetType = type;
  $('#sheet').classList.add('open');
  $('#sheet').setAttribute('aria-hidden', 'false');
  $('#sheetBack').classList.remove('hidden');
  body.scrollTop = 0;
  $('#histPop').classList.remove('show');
}
function closeSheet() {
  if (!sheetType) return;
  sheetType = null;
  $('#sheet').classList.remove('open');
  $('#sheet').setAttribute('aria-hidden', 'true');
  $('#sheetBack').classList.add('hidden');
}

/* ───────────────────────── 상단·하단 크롬 갱신 ───────────────────────── */
function updateGalleryThumb() {
  const b = $('#btnGallery'), th = $('#galThumb');
  if (photos.length) {
    th.style.backgroundImage = `url("${photos[photos.length - 1].proc}")`;
    b.classList.add('has-thumb');
  } else {
    th.style.backgroundImage = '';
    b.classList.remove('has-thumb');
  }
}
function updateChrome() {
  const md = modeById(state.mode);
  $('#modeLabel').textContent = md.short;
  $('#guideLabel').textContent = GUIDES[curGuide()].bar;
  $('#ratioLabel').textContent = RATIO_LABELS[state.ratio];
  const done = CUTS.filter(c => state.cutsDone[c.id]).length;
  $('#cutCount').textContent = `${done}/6`;
  $('#curCut').textContent = cutById(state.cut).short;
  $('#btnCompare').classList.toggle('on', state.compare);
  $('#btnCompare').setAttribute('aria-pressed', state.compare ? 'true' : 'false');
  $('#btnLevel').classList.toggle('on', state.levelOn);
  $('#btnLevel').setAttribute('aria-pressed', state.levelOn ? 'true' : 'false');
  $('#btnGallery').classList.toggle('all-done', done === 6);
  updateGalleryThumb();
}

/* ───────────────────────── 상태 변경 동작 ───────────────────────── */
function onSettingsChanged() {
  applyPreviewFilter();
  saveState();
  if ($('#histPop').classList.contains('show')) drawHistBig();
}
function setAdjust(key, value) {
  const s = state.settings;
  if (key === 'ev') s.ev = Math.round(Number(value) * 10) / 10;
  else if (key === 'wb') s.wbK = Math.round(Number(value));
  else if (key === 'sharp') s.sharp = Math.round(Number(value));
  else if (key === 'sat') s.sat = Math.round(Number(value));
  else if (key === 'shadow') s.shadow = Math.round(Number(value));
  else return;
  const map = { ev: 'adjEv', wb: 'adjWb', sharp: 'adjSharp', sat: 'adjSat', shadow: 'adjShadow' };
  const inp = document.getElementById(map[key]);
  if (inp && Number(inp.value) !== Number(value)) inp.value = value;
  const vs = document.getElementById(map[key] + 'Val');
  if (vs) vs.textContent = adjValText(key);
  const curV = key === 'wb' ? s.wbK : s[key];
  $$(`#sheetBody .adj-presets button[data-key="${key}"]`).forEach(b => b.classList.toggle('on', Number(b.dataset.v) === Number(curV)));
  onSettingsChanged();
}
function applyQuickPreset(kind) {
  if (kind === 'yellow') Object.assign(state.settings, { wbK: 4800 });
  else if (kind === 'doc') Object.assign(state.settings, { sharp: 30, ev: 0.2, shadow: 16, wbK: WB_NEUTRAL, sat: 0 });
  else if (kind === 'skin') Object.assign(state.settings, { wbK: 5600, ev: 0.2, sat: -6, shadow: 12, sharp: 6 });
  if (sheetType === 'adjust') $('#sheetBody').innerHTML = adjustSheetHTML();
  onSettingsChanged();
  toast(kind === 'yellow' ? '노란조명 보정 · WB -400K (4800K)' : kind === 'doc' ? '문서 선명·대비 프리셋 · 선명도 +30 · EV +0.2' : '피부톤 프리셋 · 5600K · 그림자 +12');
}
function setMode(mode) {
  if (!MODES.some(m => m.id === mode) || state.mode === mode) return;
  const prev = state.mode;
  if (prev === 'blog' && state.ratio === '1:1') {
    state.ratio = RATIOS.includes(state.ratioPrev) && state.ratioPrev !== '1:1' ? state.ratioPrev : 'full';
  }
  state.mode = mode;
  if (mode === 'blog' && state.ratio !== '1:1') { state.ratioPrev = state.ratio; state.ratio = '1:1'; }
  renderGuides(); updateChrome(); applyPreviewFilter(); saveState();
  setTimeout(sampleHistogram, 60);
  toast(`${modeById(mode).label} 모드 · 구도 ${GUIDES[curGuide()].name}`);
}
function setGuide(id) {
  if (!GUIDES[id]) return;
  state.guideByMode[state.mode] = id;
  renderGuides(); updateChrome(); saveState();
  toast(`구도: ${GUIDES[id].name}`);
}
function setRatio(r) {
  if (!RATIOS.includes(r)) return;
  if (state.mode === 'blog' && r !== '1:1') { toast('블로그 1:1 모드는 1:1 고정이에요'); return; }
  state.ratio = r;
  renderGuides(); updateChrome(); saveState();
  setTimeout(sampleHistogram, 60);
  const out = outputFor(r);
  toast(r === 'full' ? `비율 전체 · 화면 그대로 저장 (${out.w}×${out.h})` : `비율 ${r} · 저장 ${out.w}×${out.h}`);
}
function setCut(id) {
  if (!CUTS.some(c => c.id === id)) return;
  state.cut = id;
  updateChrome(); saveState();
}
function advanceCut() {
  const n = CUTS.length; const start = CUTS.findIndex(c => c.id === state.cut);
  for (let k = 1; k <= n; k++) {
    const c = CUTS[(start + k) % n];
    if (!state.cutsDone[c.id]) { state.cut = c.id; return; }
  }
  state.cut = CUTS[(start + 1) % n].id;
}
function toggleCompare() {
  state.compare = !state.compare;
  applyPreviewFilter(); updateChrome();
  toast(state.compare ? '원본 보기 (보정 전) · 다시 탭하면 보정본' : '보정본 보기');
}
function flashVF() {
  const f = $('#flash');
  f.classList.remove('go'); void f.offsetWidth; f.classList.add('go');
  setTimeout(() => f.classList.remove('go'), 380);
}

/* ───────────────────────── 촬영 (셔터 순간 딱 1번 Canvas 처리) ───────────────────────── */
async function capture() {
  const useAlbum = albumActive();
  const src = useAlbum ? albumImgEl : (cameraOn && video.readyState >= 2 && video.videoWidth > 0 ? video : null);
  if (!src) { toast('카메라를 먼저 켜거나 사진을 불러와 주세요'); updateCamUI(); return null; }
  measureViewport();
  const srcW = useAlbum ? src.naturalWidth : src.videoWidth;
  const srcH = useAlbum ? src.naturalHeight : src.videoHeight;
  if (!srcW || !srcH) { toast('사진을 아직 불러오는 중이에요'); return null; }

  const f = frameRect();
  const sr = sourceRectFor(srcW, srcH, f);
  const out = outputFor(state.ratio);
  const ow = out.w, oh = out.h;

  const cOrig = document.createElement('canvas'); cOrig.width = ow; cOrig.height = oh;
  const co = cOrig.getContext('2d');
  co.imageSmoothingQuality = 'high';
  const mirrored = state.facing === 'user' && state.mirror;
  if (mirrored) { co.translate(ow, 0); co.scale(-1, 1); }
  co.drawImage(src, sr.x, sr.y, sr.w, sr.h, 0, 0, ow, oh);
  const origUrl = cOrig.toDataURL('image/jpeg', 0.88);

  const cProc = document.createElement('canvas'); cProc.width = ow; cProc.height = oh;
  const cp = cProc.getContext('2d', { willReadFrequently: true });
  cp.drawImage(cOrig, 0, 0);
  const im = cp.getImageData(0, 0, ow, oh);
  processPixels(im.data, ow, oh, state.settings, ow / 1080);
  cp.putImageData(im, 0, 0);
  const procUrl = cProc.toDataURL('image/jpeg', 0.92);

  const rec = {
    id: 'p' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
    cut: state.cut, mode: state.mode, ratio: state.ratio, outW: ow, outH: oh,
    createdAt: Date.now(), orig: origUrl, proc: procUrl, blur: [], edited: false,
  };
  await photoStore.put(rec);
  photos.push(rec);

  const wasAllDone = CUTS.every(c => state.cutsDone[c.id]);
  state.cutsDone[state.cut] = true;
  const doneCount = CUTS.filter(c => state.cutsDone[c.id]).length;
  const label = cutFull(state.cut);
  flashVF();
  if (doneCount === 6 && !wasAllDone) toast(`체험단 6컷 완성! · ${label} 저장 (${ow}×${oh})`);
  else toast(`${label} 컷 저장 완료 (${doneCount}/6) · ${ow}×${oh}`);
  advanceCut();
  updateChrome(); saveState();
  return rec;
}

/* ───────────────────────── 수평계 (DeviceOrientationEvent) ───────────────────────── */
let lastOrientUI = 0;
function onOrient(e) {
  if (typeof e.beta !== 'number' && typeof e.gamma !== 'number') return;
  if (typeof e.beta === 'number') state.beta = e.beta;
  if (typeof e.gamma === 'number') state.roll = e.gamma;
  state.sensorGot = true;
  const now = performance.now();
  if (now - lastOrientUI < 80) return;
  lastOrientUI = now;
  renderGuides();
}
let orientListening = false;
async function toggleLevel() {
  if (state.levelOn) {
    state.levelOn = false;
    updateChrome(); renderGuides();
    toast('수평계 OFF');
    return true;
  }
  if (typeof DeviceOrientationEvent === 'undefined') {
    toast('이 브라우저는 기기 수평 센서를 지원하지 않아요 · 기본값(0.0°)으로 표시할게요');
    state.levelOn = true; updateChrome(); renderGuides();
    return false;
  }
  try {
    if (typeof DeviceOrientationEvent.requestPermission === 'function') {
      const r = await DeviceOrientationEvent.requestPermission();
      if (r !== 'granted') { toast('센서 권한이 거부돼 기본값(0.0°)으로 표시할게요'); updateChrome(); return false; }
    }
  } catch (e) {
    toast('센서 권한 요청을 할 수 없어요 · 버튼을 다시 눌러 주세요'); return false;
  }
  if (!orientListening) { window.addEventListener('deviceorientation', onOrient, true); orientListening = true; }
  state.sensorOn = true; state.levelOn = true;
  updateChrome(); renderGuides();
  toast('수평계 ON · 기기를 기울여 보세요');
  setTimeout(() => { if (!state.sensorGot) toast('센서 값을 기다리는 중… (PC·일부 브라우저는 값이 오지 않을 수 있어요)'); }, 1600);
  return true;
}

/* ───────────────────────── 히스토그램 (rAF 루프 밖 · 128×96 초소형 샘플 0.8초 간격) ───────────────────────── */
const histCv = document.createElement('canvas'); histCv.width = 128; histCv.height = 96;
const histCx = histCv.getContext('2d', { willReadFrequently: true });
let lastHist = null;
function sampleHistogram() {
  const src = albumActive() ? albumImgEl : (cameraOn && video.readyState >= 2 && video.videoWidth > 0 ? video : null);
  if (!src) return;
  try {
    const srcW = src === video ? video.videoWidth : src.naturalWidth;
    const srcH = src === video ? video.videoHeight : src.naturalHeight;
    if (!srcW || !srcH) return;
    measureViewport();
    const sr = sourceRectFor(srcW, srcH, frameRect());
    histCx.imageSmoothingEnabled = false;
    histCx.drawImage(src, sr.x, sr.y, sr.w, sr.h, 0, 0, histCv.width, histCv.height);
    const d = histCx.getImageData(0, 0, histCv.width, histCv.height).data;
    const hist = new Uint32Array(64);
    let clip = 0, dark = 0, total = 0;
    for (let p = 0; p < d.length; p += 4) {
      const L = 0.299 * d[p] + 0.587 * d[p + 1] + 0.114 * d[p + 2];
      hist[Math.min(63, L >> 2)]++;
      if (L >= 250) clip++;
      if (L < 12) dark++;
      total++;
    }
    lastHist = { hist, clip: total ? clip / total : 0, dark: total ? dark / total : 0 };
    drawHistMini(lastHist.hist);
    if ($('#histPop').classList.contains('show')) drawHistBig();
  } catch (e) { /* 샘플 실패 무시 */ }
}
function drawHistMini(hist) {
  const c = $('#histMini'), x = c.getContext('2d'), W = c.width, H = c.height;
  x.clearRect(0, 0, W, H);
  if (!hist) { x.fillStyle = 'rgba(255,255,255,.22)'; x.fillRect(4, H - 5, W - 8, 3); return; }
  let max = 1; for (let i = 0; i < 64; i++) if (hist[i] > max) max = hist[i];
  const bw = W / 64;
  for (let i = 0; i < 64; i++) {
    const h = Math.max(2, Math.round(Math.pow(hist[i] / max, 0.6) * (H - 6)));
    x.fillStyle = i >= 60 ? '#ff5d5d' : 'rgba(240,244,252,.95)';
    x.fillRect(i * bw + 1, H - h, Math.max(1.5, bw - 2), h);
  }
}
function drawHistBig() {
  const c = $('#histBig'), x = c.getContext('2d'), W = c.width, H = c.height;
  x.clearRect(0, 0, W, H);
  const info = $('#histInfo'), fix = $('#histFix');
  if (!lastHist) { info.textContent = '카메라를 켜거나 사진을 불러오면 히스토그램이 표시돼요'; fix.classList.add('hidden'); return; }
  let max = 1; for (let i = 0; i < 64; i++) if (lastHist.hist[i] > max) max = lastHist.hist[i];
  const bw = W / 64;
  for (let i = 0; i < 64; i++) {
    const h = Math.max(1, Math.round(Math.pow(lastHist.hist[i] / max, 0.6) * (H - 8)));
    x.fillStyle = i >= 60 ? '#ff5d5d' : 'rgba(240,244,252,.92)';
    x.fillRect(i * bw + 1, H - h, bw - 2, h);
  }
  x.fillStyle = 'rgba(255,93,93,.8)'; x.fillRect(60 * bw, H - 6, 4 * bw, 3);
  const clip = (lastHist.clip * 100).toFixed(1), dark = (lastHist.dark * 100).toFixed(1);
  const hot = lastHist.clip >= CLIP_TH;
  info.innerHTML = `하이라이트 날림 <b>${clip}%</b>${hot ? ' · 빛번짐 주의 → EV -0.3 추천' : ' · 노출 양호'}<br>어두운 영역 ${dark}% · 64단계 밝기 분포 · 원본(필터 전) 기준`;
  fix.classList.toggle('hidden', !hot);
  fix.onclick = () => {
    setAdjust('ev', -0.3);
    if (sheetType === 'adjust') $('#sheetBody').innerHTML = adjustSheetHTML();
    toast('빛번짐 보정 EV -0.3 적용');
  };
}
function toggleHist() {
  const pop = $('#histPop');
  if (pop.classList.contains('show')) { pop.classList.remove('show'); return; }
  pop.classList.add('show');
  sampleHistogram(); drawHistBig();
}

/* ───────────────────────── 후기 마무리 편집기 (V1.0 그대로 유지) ───────────────────────── */
const edCanvas = $('#edCanvas'), edCtx = edCanvas.getContext('2d', { willReadFrequently: true });
let edSaveTimer = null, brushLast = null;

function applyBlurSpot(ctx, sp, W, H) {
  const cx = sp.x * W, cy = sp.y * H, r = sp.r * W;
  if (r < 2) return;
  const s = Math.ceil(r * 2) + 2, half = s / 2;
  const t = document.createElement('canvas'); t.width = s; t.height = s;
  const tc = t.getContext('2d');
  tc.save();
  tc.beginPath(); tc.arc(half, half, r, 0, Math.PI * 2); tc.clip();
  if ((sp.type || 'gaussian') === 'mosaic') {
    const block = Math.max(4, Math.round(r * 0.22));
    const sw = Math.max(2, Math.round(s / block));
    const sm = document.createElement('canvas'); sm.width = sw; sm.height = sw;
    const smc = sm.getContext('2d'); smc.imageSmoothingEnabled = false;
    smc.drawImage(ctx.canvas, cx - half, cy - half, s, s, 0, 0, sw, sw);
    tc.imageSmoothingEnabled = false;
    tc.drawImage(sm, 0, 0, sw, sw, 0, 0, s, s);
  } else {
    tc.filter = `blur(${Math.max(3, Math.round(r * 0.16))}px)`;
    tc.drawImage(ctx.canvas, cx - half, cy - half, s, s, 0, 0, s, s);
    tc.filter = 'none';
  }
  tc.restore();
  tc.globalCompositeOperation = 'destination-in';
  const g = tc.createRadialGradient(half, half, r * 0.72, half, half, r);
  g.addColorStop(0, 'rgba(0,0,0,1)'); g.addColorStop(1, 'rgba(0,0,0,0)');
  tc.fillStyle = g; tc.fillRect(0, 0, s, s);
  tc.globalCompositeOperation = 'source-over';
  ctx.drawImage(t, cx - half, cy - half);
}

function checkCardHTML(w, h) {
  const done = CUTS.filter(c => state.cutsDone[c.id]);
  const todo = CUTS.filter(c => !state.cutsDone[c.id]);
  return `<div class="chk-title">체험단 6컷 체크 <span>(${done.length}/6 완료)</span></div>
    <div class="chk-items">${done.map(c => `<span class="chk-item done">${c.full}✓</span>`).join('')}${todo.map(c => `<span class="chk-item todo">${c.full}(미촬영)</span>`).join('')}</div>
    <div class="chk-meta">저장: ${w}×${h} · EXIF 위치 제거 ON</div>`;
}
function renderEdCheck() {
  const out = curPhoto ? { w: curPhoto.outW, h: curPhoto.outH } : outputFor(state.ratio);
  $('#edCheckCard').innerHTML = checkCardHTML(out.w, out.h);
}
function renderEdThumbs() {
  const el = $('#edThumbs');
  if (!photos.length) { el.innerHTML = '<span class="empty">아직 촬영한 사진이 없어요 · 뷰파인더에서 [촬영]하거나 [사진 불러오기(앨범)] 후 촬영해 보세요</span>'; return; }
  el.innerHTML = photos.map((p, i) =>
    `<button class="thumb ${i === edIdx ? 'sel' : ''}" data-i="${i}" aria-label="${cutFull(p.cut)} 사진"><img src="${p.proc}" alt=""><span class="tl">${cutFull(p.cut)}</span></button>`
  ).join('');
}
function updateEdTools() {
  const tb = $('#edToolBlur');
  tb.classList.toggle('off', !state.blurOn); tb.querySelector('b').textContent = state.blurOn ? '켜짐' : '꺼짐';
  $('#edToolSize').querySelector('b').textContent = '1080px';
  $('#edToolBatch').querySelector('b').textContent = `${photos.length}장`;
  $('#edUndo').disabled = !curPhoto || !(curPhoto.blur && curPhoto.blur.length);
  const cmp = $('#edCompare');
  cmp.classList.toggle('on', edCompare);
  cmp.textContent = edCompare ? '원본 보기 ON' : '전/후 비교';
  edCanvas.style.display = curPhoto ? 'block' : 'none';
  $('#edEmpty').style.display = curPhoto ? 'none' : 'flex';
  if (!curPhoto) $('#edEmpty').innerHTML = '사진을 촬영하면 여기에서 손님 얼굴 블러 · 전/후 비교 · 1080px 저장을 할 수 있어요';
  $('#edBrushVal').textContent = `${state.brush}px`;
  $$('#edBlurType button').forEach(b => b.classList.toggle('on', b.dataset.type === state.blurType));
  if (edCompare) $('#edSpotInfo').textContent = '원본(보정 전) 보기';
}
async function renderEd() {
  if (!curPhoto || !edBaseCanvas) return;
  const W = edCanvas.width, H = edCanvas.height;
  edCtx.setTransform(1, 0, 0, 1, 0, 0);
  edCtx.clearRect(0, 0, W, H);
  if (edCompare) {
    if (origImgEl) edCtx.drawImage(origImgEl, 0, 0, W, H);
    return;
  }
  edCtx.drawImage(edBaseCanvas, 0, 0);
  for (const sp of (curPhoto.blur || [])) applyBlurSpot(edCtx, sp, W, H);
  const n = (curPhoto.blur || []).length;
  $('#edSpotInfo').textContent = n ? `블러 ${n}곳 · ${state.blurType === 'mosaic' ? '모자이크' : '가우시안'}` : '터치해서 손님 얼굴 블러';
}
async function selectPhoto(idx) {
  if (!photos.length) return;
  idx = Math.max(0, Math.min(photos.length - 1, idx));
  edIdx = idx; curPhoto = photos[idx];
  edCanvas.width = curPhoto.outW; edCanvas.height = curPhoto.outH;
  const [procImg, origImg] = await Promise.all([loadImg(curPhoto.proc), loadImg(curPhoto.orig).catch(() => null)]);
  origImgEl = origImg;
  edBaseCanvas = document.createElement('canvas');
  edBaseCanvas.width = curPhoto.outW; edBaseCanvas.height = curPhoto.outH;
  edBaseCanvas.getContext('2d').drawImage(procImg, 0, 0);
  if (edCompare) edCompare = false;
  renderEdCheck(); renderEdThumbs(); updateEdTools();
  await renderEd();
}
function persistCurPhotoSoon(immediate) {
  if (!curPhoto) return Promise.resolve();
  clearTimeout(edSaveTimer);
  const doSave = async () => {
    curPhoto.edited = (curPhoto.blur || []).length > 0;
    photos[edIdx] = curPhoto;
    try { await photoStore.put(curPhoto); } catch (e) {}
    updateGalleryThumb();
  };
  if (immediate) return doSave();
  edSaveTimer = setTimeout(doSave, 250);
  return Promise.resolve();
}
async function openEditor(photoId) {
  photos = await photoStore.all();
  let idx = photoId ? photos.findIndex(p => p.id === photoId) : photos.length - 1;
  if (idx < 0) idx = photos.length - 1;
  if (photos.length) await selectPhoto(idx);
  else { curPhoto = null; edIdx = -1; renderEdCheck(); renderEdThumbs(); updateEdTools(); }
  updateEdTools();
  $('#editor').classList.add('open');
  $('#histPop').classList.remove('show');
  closeSheet();
}
function closeEditor() {
  if (curPhoto) persistCurPhotoSoon(true);
  $('#editor').classList.remove('open');
  curPhoto = null; edIdx = -1; edCompare = false;
  updateChrome();
}
function setCompare(v) {
  edCompare = !!v;
  updateEdTools();
  renderEd();
}
function addSpotAt(e) {
  if (!curPhoto || !state.blurOn || edCompare) return;
  const rect = edCanvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const nx = (e.clientX - rect.left) / rect.width;
  const ny = (e.clientY - rect.top) / rect.height;
  if (nx < 0 || nx > 1 || ny < 0 || ny > 1) return;
  const rNorm = (state.brush / 2) / rect.width;
  const sp = { x: +nx.toFixed(4), y: +ny.toFixed(4), r: +Math.min(0.4, rNorm).toFixed(4), type: state.blurType };
  curPhoto.blur = curPhoto.blur || [];
  curPhoto.blur.push(sp);
  brushLast = { cx: e.clientX, cy: e.clientY };
  renderEd(); updateEdTools();
}
async function undoBlur() {
  if (!curPhoto || !(curPhoto.blur && curPhoto.blur.length)) return;
  curPhoto.blur.pop();
  await renderEd(); updateEdTools(); await persistCurPhotoSoon(true);
  toast('블러 되돌리기 1단계');
}
async function renderPhotoToCanvas(photo) {
  const base = await loadImg(photo.proc);
  const c = document.createElement('canvas'); c.width = photo.outW; c.height = photo.outH;
  const x = c.getContext('2d');
  x.drawImage(base, 0, 0, c.width, c.height);
  for (const sp of (photo.blur || [])) applyBlurSpot(x, sp, c.width, c.height);
  return c;
}
function photoFileName(photo, i) {
  return `리뷰캠PRO_${cutFull(photo.cut)}_${photo.outW}x${photo.outH}${i != null ? '_' + (i + 1) : ''}.jpg`;
}
async function exportCurrentBlob() {
  if (!curPhoto) return null;
  const c = await renderPhotoToCanvas(curPhoto);
  return canvasToBlob(c, 'image/jpeg', 0.92);
}
async function downloadCurrent() {
  if (!curPhoto) { toast('저장할 사진이 없어요'); return; }
  const blob = await exportCurrentBlob();
  saveBlob(blob, photoFileName(curPhoto));
  toast(`1080px JPEG 저장 · ${curPhoto.outW}×${curPhoto.outH} · EXIF 위치·기기 정보 제거됨`);
}
async function shareCurrent() {
  if (!curPhoto) { toast('공유할 사진이 없어요'); return; }
  const blob = await exportCurrentBlob();
  const file = new File([blob], photoFileName(curPhoto), { type: 'image/jpeg' });
  if (navigator.canShare && navigator.canShare({ files: [file] })) {
    try { await navigator.share({ files: [file], title: '리뷰캠 PRO' }); }
    catch (e) { /* 사용자가 취소 */ }
  } else {
    toast('이 브라우저는 사진 공유를 지원하지 않아요 · [1080px 저장]을 사용해 주세요');
  }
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
async function downloadZipAll() {
  if (!photos.length) { toast('저장할 사진이 없어요'); return; }
  const files = [];
  for (let i = 0; i < photos.length; i++) {
    const c = await renderPhotoToCanvas(photos[i]);
    const blob = await canvasToBlob(c, 'image/jpeg', 0.92);
    files.push({ name: photoFileName(photos[i], i), data: await blobToU8(blob) });
  }
  const zip = buildZip(files);
  saveBlob(zip, `리뷰캠PRO_후기사진_${files.length}장.zip`);
  toast(`${files.length}장 ZIP 저장 완료 (${(zip.size / 1024 / 1024).toFixed(1)}MB)`);
}

/* ───────────────────────── 토스트 · 포커스 링 ───────────────────────── */
let toastTimer = null;
function toast(msg, ms = 2200) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), ms);
}
let focusTimer = null;
function showFocusRing(x, y) {
  const ring = $('#focusRing');
  ring.style.left = x + 'px'; ring.style.top = y + 'px';
  ring.classList.remove('hidden');
  ring.style.animation = 'none'; void ring.offsetWidth; ring.style.animation = '';
  clearTimeout(focusTimer);
  focusTimer = setTimeout(() => ring.classList.add('hidden'), 900);
}

/* ───────────────────────── 이벤트 바인딩 ───────────────────────── */
function bindEvents() {
  // 상단 바
  $('#btnMode').addEventListener('click', () => openSheet('mode'));
  $('#btnGuide').addEventListener('click', () => openSheet('guide'));
  $('#btnRatio').addEventListener('click', () => openSheet('ratio'));
  $('#btnLevel').addEventListener('click', toggleLevel);
  $('#btnAlbum').addEventListener('click', () => albumInput.click());
  $('#albumChip').addEventListener('click', closeAlbum);

  // 하단 바
  $('#btnCuts').addEventListener('click', () => openSheet('cut'));
  $('#btnAdjust').addEventListener('click', () => openSheet('adjust'));
  $('#btnCompare').addEventListener('click', toggleCompare);
  $('#btnHist').addEventListener('click', (e) => { e.stopPropagation(); toggleHist(); });
  $('#btnShutter').addEventListener('click', () => capture());
  $('#btnGallery').addEventListener('click', () => openEditor());
  $('#btnFlip').addEventListener('click', async () => {
    const next = state.facing === 'user' ? 'environment' : 'user';
    await switchFacing(next);
    toast(`카메라 전환: ${next === 'user' ? '전면(셀카)' : '후면'}`);
    sampleHistogram();
  });

  albumInput.addEventListener('change', () => {
    const f = albumInput.files && albumInput.files[0];
    loadAlbumFile(f);
    albumInput.value = '';
  });

  // 카메라 시작 패널
  $('#camPanel').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-act]'); if (!b) return;
    if (b.dataset.act === 'start') startCamera();
    else albumInput.click();
  });

  // 뷰파인더 탭-투-포커스
  stage.addEventListener('pointerdown', (e) => {
    if (e.target.closest('button, #camPanel')) return;
    const rect = stage.getBoundingClientRect();
    const x = e.clientX - rect.left, y = e.clientY - rect.top;
    showFocusRing(x, y);
    if (cameraOn && stream) {
      const track = stream.getVideoTracks()[0];
      try {
        const caps = track && track.getCapabilities ? track.getCapabilities() : {};
        if (caps && caps.pointsOfInterest !== undefined) {
          const pt = { x: Math.max(0, Math.min(1, x / rect.width)), y: Math.max(0, Math.min(1, y / rect.height)) };
          track.applyConstraints({ advanced: [{ pointsOfInterest: [pt] }] }).catch(() => {});
        }
      } catch (err) { /* 미지원 기기 무시 */ }
    }
  });

  // 시트
  $('#sheetClose').addEventListener('click', closeSheet);
  $('#sheetBack').addEventListener('click', closeSheet);
  $('#sheetBody').addEventListener('input', (e) => {
    const t = e.target;
    if (!t || t.tagName !== 'INPUT' || t.type !== 'range') return;
    const map = { adjEv: 'ev', adjWb: 'wb', adjSharp: 'sharp', adjSat: 'sat', adjShadow: 'shadow' };
    const key = map[t.id];
    if (key) setAdjust(key, t.value);
  });
  $('#sheetBody').addEventListener('click', (e) => {
    const q = e.target.closest('button');
    if (!q) return;
    if (q.dataset.mode) { setMode(q.dataset.mode); closeSheet(); return; }
    if (q.dataset.guide) { setGuide(q.dataset.guide); closeSheet(); return; }
    if (q.dataset.ratio) { setRatio(q.dataset.ratio); closeSheet(); return; }
    if (q.dataset.cut) { setCut(q.dataset.cut); closeSheet(); return; }
    if (q.dataset.quick) { applyQuickPreset(q.dataset.quick); return; }
    if (q.dataset.key && q.dataset.v != null) { setAdjust(q.dataset.key, q.dataset.v); return; }
    if (q.id === 'adjReset') {
      Object.assign(state.settings, DEFAULT_SETTINGS);
      $('#sheetBody').innerHTML = adjustSheetHTML();
      onSettingsChanged(); toast('보정 기본값으로 초기화'); return;
    }
    if (q.id === 'adjDone') { closeSheet(); return; }
  });

  // 히스토그램 팝오버 바깥 탭 → 닫기
  document.addEventListener('pointerdown', (e) => {
    if (!e.target.closest('#histPop') && !e.target.closest('#btnHist')) $('#histPop').classList.remove('show');
  });

  // 편집기
  $('#edClose').addEventListener('click', closeEditor);
  $('#edUndo').addEventListener('click', undoBlur);
  $('#edCompare').addEventListener('click', () => setCompare(!edCompare));
  $('#edThumbs').addEventListener('click', async (e) => {
    const b = e.target.closest('.thumb'); if (!b) return;
    if (curPhoto) await persistCurPhotoSoon(true);
    edCompare = false;
    await selectPhoto(Number(b.dataset.i));
  });
  $('#edToolBlur').addEventListener('click', () => {
    state.blurOn = !state.blurOn; updateEdTools();
    toast(`블러 터치 ${state.blurOn ? '켜짐' : '꺼짐'}`);
  });
  $('#edToolExif').addEventListener('click', () => {
    toast('Canvas 재인코딩으로 GPS 위치·촬영 기기·촬영 시각 메타가 자동 제거돼요 (EXIF 제거 ON)');
  });
  $('#edToolSize').addEventListener('click', () => {
    if (curPhoto) toast(`저장 크기 ${curPhoto.outW}×${curPhoto.outH} JPEG · 1080px 고화질 · EXIF 제거됨`);
  });
  $('#edToolBatch').addEventListener('click', downloadZipAll);
  $('#edBlurType').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-type]'); if (!b) return;
    state.blurType = b.dataset.type; saveState(); updateEdTools();
    if (curPhoto) renderEd();
  });
  $('#edBrush').addEventListener('input', (e) => {
    state.brush = Number(e.target.value);
    $('#edBrushVal').textContent = `${state.brush}px`;
    saveState();
  });
  $('#edSave').addEventListener('click', downloadCurrent);
  $('#edShare').addEventListener('click', shareCurrent);
  $('#edZip').addEventListener('click', downloadZipAll);

  edCanvas.addEventListener('pointerdown', (e) => {
    if (!curPhoto || !state.blurOn || edCompare) return;
    e.preventDefault();
    try { edCanvas.setPointerCapture(e.pointerId); } catch (err) {}
    brushLast = null;
    addSpotAt(e);
  });
  edCanvas.addEventListener('pointermove', (e) => {
    if (!curPhoto || !state.blurOn || edCompare || !brushLast) return;
    const d = Math.hypot(e.clientX - brushLast.cx, e.clientY - brushLast.cy);
    if (d >= Math.max(8, state.brush * 0.35)) addSpotAt(e);
  });
  const endBrush = async () => { if (brushLast) { brushLast = null; await persistCurPhotoSoon(true); } };
  edCanvas.addEventListener('pointerup', endBrush);
  edCanvas.addEventListener('pointercancel', endBrush);

  // 리사이즈
  let rz = null;
  const onResize = () => { cancelAnimationFrame(rz); rz = requestAnimationFrame(() => { measureViewport(); renderGuides(); }); };
  window.addEventListener('resize', onResize);
  window.addEventListener('orientationchange', () => setTimeout(() => { measureViewport(); renderGuides(); }, 250));
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      $('#histPop').classList.remove('show');
      if (sheetType) closeSheet();
      else if ($('#editor').classList.contains('open')) closeEditor();
    }
  });
}

/* ───────────────────────── 초기화 ───────────────────────── */
function registerSW() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('./sw.js').catch(() => {});
  }
}
async function refreshPhotosInit() {
  try { photos = await photoStore.all(); } catch (e) { photos = []; }
  updateGalleryThumb();
}
function init() {
  measureViewport();
  loadState();
  bindEvents();
  updateChrome();
  renderGuides();
  applyPreviewFilter();
  drawHistMini(null);
  updateCamUI();
  registerSW();

  // 내장 테스트 훅 (QA·검증용, UI 동작에는 영향 없음)
  window.__rc = {
    version: VERSION,
    get state() { return { ...state, settings: { ...state.settings }, guideByMode: { ...state.guideByMode }, cutsDone: { ...state.cutsDone } }; },
    get photos() { return photos.map(p => ({ id: p.id, cut: p.cut, mode: p.mode, ratio: p.ratio, outW: p.outW, outH: p.outH, blur: (p.blur || []).length, edited: !!p.edited })); },
    get camera() { return { on: cameraOn, busy: cameraBusy, err: camErr, facing: state.facing, w: video.videoWidth, h: video.videoHeight, album: albumActive() }; },
    get view() { measureViewport(); const f = frameRect(), gf = guideFrame(); return { vw, vh, frame: f, guideFrame: gf, output: outputFor(state.ratio), portrait: vw <= vh }; },
    get layout() { measureViewport(); const f = frameRect(), gf = guideFrame(); return { W: vw, H: vh, frame: f, guideFrame: gf, ar: f.w / f.h, portrait: vw <= vh }; },
    get filter() {
      const cs = getComputedStyle(video), tint = getComputedStyle(wbTint);
      return { css: stage.style.getPropertyValue('--rc-filter').trim(), computed: cs.filter, tintBg: tint.backgroundColor, tintOp: +tint.opacity, raw: state.compare, mirror: stage.classList.contains('mirror') };
    },
    get sheet() { return sheetType; },
    get guideId() { return curGuide(); },
    get hist() { return lastHist ? { clip: lastHist.clip, dark: lastHist.dark, max: Math.max(...lastHist.hist) } : null; },
    get editor() { return { open: $('#editor').classList.contains('open'), idx: edIdx, w: edCanvas.width, h: edCanvas.height, compare: edCompare, blur: curPhoto ? (curPhoto.blur || []).length : 0 }; },
    async photosFromDB() { return (await photoStore.all()).map(p => ({ id: p.id, cut: p.cut, mode: p.mode, ratio: p.ratio, outW: p.outW, outH: p.outH, procLen: p.proc.length, origLen: p.orig.length, blur: (p.blur || []).length, edited: !!p.edited })); },
    setMode, setCut, setRatio, setGuide, openSheet, closeSheet, openEditor, closeEditor, toggleLevel, toggleCompare, capture, closeAlbum, sampleHistogram,
    applySettings(patch) { Object.assign(state.settings, patch); onSettingsChanged(); if (sheetType === 'adjust') $('#sheetBody').innerHTML = adjustSheetHTML(); },
    loadAlbumDataURL,
    canvasDigest() {
      return edCanvas.toDataURL('image/jpeg', 0.5).length + ':' + edCanvas.toDataURL('image/jpeg', 0.5).slice(-64);
    },
    async exportInfo() {
      if (!curPhoto) return null;
      const c = await renderPhotoToCanvas(curPhoto);
      const blob = await canvasToBlob(c, 'image/jpeg', 0.92);
      const buf = new Uint8Array(await blob.arrayBuffer());
      let hasExif = false;
      for (let i = 0; i + 6 < Math.min(buf.length, 65536); i++) {
        if (buf[i] === 0x45 && buf[i + 1] === 0x78 && buf[i + 2] === 0x69 && buf[i + 3] === 0x66) { hasExif = true; break; }
      }
      return { w: c.width, h: c.height, bytes: blob.size, hasExif, mime: blob.type };
    },
    async waitRender() { await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r()))); },
  };

  refreshPhotosInit();
  if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) startCamera();
  else { camErr = 'unsupported'; updateCamUI(); }

  // 히스토그램은 rAF 루프 밖에서 0.8초마다 128×96 초소형 샘플만 (CPU 픽셀 루프는 프레임 애니메이션에 없음)
  setInterval(sampleHistogram, 800);
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
else init();
})();
