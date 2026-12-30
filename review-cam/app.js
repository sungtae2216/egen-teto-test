/* 리뷰캠 PRO V1.0 — 체험단 매장방문 PRO 카메라 (사파리 독립 PWA)
 * 순수 브라우저 기술만 사용: getUserMedia · Canvas 2D · DeviceOrientationEvent · IndexedDB/localStorage · Web Share · Service Worker
 * 외부 유료 API 0원 · AI 이미지 0회
 */
(() => {
'use strict';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const VERSION = '1.0';
const STORE_KEY = 'rcpro_v1_state';
const DB_NAME = 'reviewcam-pro-v1';
const DB_STORE = 'photos';
const CLIP_TH = 0.045;       // 하이라이트 날림 경고 임계값
const WB_NEUTRAL = 5200;

const CUTS = [
  { id: 'exterior', short: '외관', full: '외관' },
  { id: 'inside',   short: '내부', full: '내부' },
  { id: 'menu',     short: '메뉴', full: '메뉴판' },
  { id: 'main',     short: '대표', full: '대표메뉴' },
  { id: 'detail',   short: '디테일', full: '디테일' },
  { id: 'all',      short: '전체', full: '전체컷' },
];
const MODES = [
  { id: 'exterior', label: '외관·매장' },
  { id: 'food',     label: '음식·카페' },
  { id: 'menu',     label: '메뉴판' },
  { id: 'selfie',   label: '셀카' },
  { id: 'blog',     label: '블로그1:1' },
];
const RATIOS = { '1:1': { w: 1, h: 1 }, '4:3': { w: 4, h: 3 }, '16:9': { w: 16, h: 9 } };
const RATIO_ORDER = ['1:1', '4:3', '16:9'];
const WB_PRESETS = [
  { id: 'yellow', label: '노란보정', k: 4800 },
  { id: 'neutral', label: '뉴트럴', k: 5200 },
  { id: 'warm', label: '따뜻함', k: 5600 },
  { id: 'sky', label: '맑은하늘', k: 4400 },
];
const GUIDE_NAMES = ['삼각구도', '대각선', '원형 45°', '90° 탑뷰'];
const GUIDE_SHORT = ['삼각', '대각선', '원형45°', '90°탑뷰'];
const DEFAULT_SETTINGS = { ev: 0, wbK: WB_NEUTRAL, sat: 0, sharp: 0, shadow: 0 };

const state = {
  mode: 'exterior',
  cut: 'exterior',
  ratio: '4:3',
  ratioPrev: '4:3',
  guideIdx: 0,
  vertical: true,
  mirror: true,
  settings: { ...DEFAULT_SETTINGS },
  cutsDone: {},
  facing: 'environment',
  sensorOn: false,
  sensorGot: false,
  roll: 0,
  beta: 45,
  blurType: 'gaussian',
  brush: 60,
  blurOn: true,
  compare: false,
};

const cutById = (id) => CUTS.find(c => c.id === id) || CUTS[0];
const cutFull = (id) => cutById(id).full;
const wbName = (k) => { const p = WB_PRESETS.find(p => p.k === Number(k)); return p ? p.label : `${Math.round(k)}K`; };

/* ───────────────────────── 저장 (localStorage 상태 + IndexedDB 사진) ───────────────────────── */
let saveTimer = null;
function saveState() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify({
        mode: state.mode, cut: state.cut, ratio: state.ratio, ratioPrev: state.ratioPrev,
        guideIdx: state.guideIdx, vertical: state.vertical, mirror: state.mirror,
        settings: state.settings, cutsDone: state.cutsDone,
        blurType: state.blurType, brush: state.brush,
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
    if (s.ratio && RATIOS[s.ratio]) state.ratio = s.ratio;
    if (s.ratioPrev && RATIOS[s.ratioPrev]) state.ratioPrev = s.ratioPrev;
    if (Number.isInteger(s.guideIdx)) state.guideIdx = ((s.guideIdx % 4) + 4) % 4;
    if (typeof s.vertical === 'boolean') state.vertical = s.vertical;
    if (typeof s.mirror === 'boolean') state.mirror = s.mirror;
    if (s.settings) state.settings = { ...DEFAULT_SETTINGS, ...s.settings };
    if (s.cutsDone && typeof s.cutsDone === 'object') state.cutsDone = { ...s.cutsDone };
    if (s.blurType === 'mosaic' || s.blurType === 'gaussian') state.blurType = s.blurType;
    if (Number.isFinite(s.brush)) state.brush = Math.min(120, Math.max(18, s.brush));
    if (state.mode === 'blog') { if (state.ratio !== '1:1') { state.ratioPrev = state.ratio; state.ratio = '1:1'; } }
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
  async del(id) {
    try {
      const db = await dbOpen();
      await new Promise((res, rej) => {
        const tx = db.transaction(DB_STORE, 'readwrite');
        tx.objectStore(DB_STORE).delete(id);
        tx.oncomplete = () => res(); tx.onerror = () => rej(tx.error);
      });
    } catch (e) { /* ignore */ }
    const i = memPhotos.findIndex(p => p.id === id); if (i >= 0) memPhotos.splice(i, 1);
  },
};

/* ───────────────────────── 이미지 처리 (미리보기·촬영 동일 파이프라인) ───────────────────────── */
function processPixels(data, w, h, s, sharpScale) {
  const evF = Math.pow(2, s.ev);
  const t = (s.wbK - WB_NEUTRAL) / 1000;          // -0.8 .. +0.8 (낮을수록 차갑게 = 노란조명 보정)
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

function computeHist(data) {
  const hist = new Uint32Array(64);
  let clip = 0, dark = 0, total = 0;
  for (let p = 0; p < data.length; p += 28) {          // 7픽셀마다 샘플
    const L = 0.299 * data[p] + 0.587 * data[p + 1] + 0.114 * data[p + 2];
    hist[Math.min(63, L >> 2)]++;
    if (L >= 250) clip++;
    if (L < 12) dark++;
    total++;
  }
  return { hist, clip: total ? clip / total : 0, dark: total ? dark / total : 0 };
}

function centerCrop(sw, sh, ar) {
  const srcAr = sw / sh;
  if (srcAr > ar) { const w = Math.round(sh * ar); return { x: Math.round((sw - w) / 2), y: 0, w, h: sh }; }
  const h = Math.round(sw / ar); return { x: 0, y: Math.round((sh - h) / 2), w: sw, h };
}
function outputSize(ratio, portrait) {
  const r = RATIOS[ratio];
  const ar = portrait ? r.h / r.w : r.w / r.h;
  if (ar >= 1) return { w: 1080, h: Math.round(1080 / ar) };
  return { w: Math.round(1080 * ar), h: 1080 };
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

/* ───────────────────────── DOM & 카메라 ───────────────────────── */
const appEl = $('#app');
const vf = $('#vf'), vfWrap = $('#vfWrap'), video = $('#video'), preview = $('#preview');
const pctx = preview.getContext('2d', { willReadFrequently: true });
const histMini = $('#histMini'), histBig = $('#histBig');
const albumInput = $('#albumInput');

let stream = null, cameraOn = false, cameraBusy = false, camErr = null;
let albumImg = null;
let layout = { W: 0, H: 0, ar: 0.75 };
let vfPortrait = true;
let lastHist = null;
let previewDirty = true, processing = false, lastProc = 0;
let photos = [];
let curPhoto = null, edIdx = -1, edBaseCanvas = null, origImgEl = null;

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
    cameraOn = true; albumImg = null;
    return true;
  } catch (err) {
    cameraOn = false; stream = null;
    camErr = (err && err.name) || 'Error';
    return false;
  } finally {
    cameraBusy = false; updateCamUI(); previewDirty = true;
  }
}

async function switchFacing(mode) {
  if (state.facing === mode) return;
  state.facing = mode;
  updateCamUI();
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
  const showPanel = !cameraOn && !albumImg;
  panel.classList.toggle('hidden', !showPanel);
  if (showPanel) {
    let msg = '카메라를 켜면 실시간 뷰파인더가 열려요';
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
  $('#albumFlag').classList.toggle('hidden', !albumImg);
  $('#btnFlip').textContent = state.facing === 'user' ? '전면' : '후면';
  $('#btnFlip').title = `현재 ${state.facing === 'user' ? '전면(셀카)' : '후면'} 카메라 · 탭해서 전환`;
  previewDirty = true;
}

function loadAlbumFile(file) {
  if (!file) return;
  if (!/^image\//.test(file.type || '') && !/\.(jpe?g|png|webp|heic|heif|gif|bmp)$/i.test(file.name || '')) {
    toast('이미지 파일을 선택해 주세요'); return;
  }
  const url = URL.createObjectURL(file);
  const img = new Image();
  img.onload = () => {
    URL.revokeObjectURL(url);
    albumImg = img;
    layoutVF(); previewDirty = true; updateCamUI();
    toast('사진을 불러왔어요 · 보정이 실시간 반영돼요');
  };
  img.onerror = () => { URL.revokeObjectURL(url); toast('이 이미지는 열 수 없어요 (HEIC는 사진 앱에서 JPEG로 저장 후 선택)'); };
  img.src = url;
}
function loadAlbumDataURL(dataUrl, name = 'album') {
  return new Promise((res) => {
    const img = new Image();
    img.onload = () => { albumImg = img; layoutVF(); previewDirty = true; updateCamUI(); res(true); };
    img.onerror = () => res(false);
    img.src = dataUrl;
  });
}

/* ── 실시간 미리보기 루프 ── */
function drawPreview(src, isVideo) {
  const srcW = isVideo ? src.videoWidth : src.naturalWidth;
  const srcH = isVideo ? src.videoHeight : src.naturalHeight;
  if (!srcW || !srcH || !layout.W) return;
  const ar = layout.ar;
  const capLong = isVideo ? 640 : 1000;
  let pw, ph;
  if (ar >= 1) { pw = Math.min(capLong, srcW); ph = Math.max(1, Math.round(pw / ar)); }
  else { ph = Math.min(capLong, srcH); pw = Math.max(1, Math.round(ph * ar)); }
  if (preview.width !== pw || preview.height !== ph) { preview.width = pw; preview.height = ph; }
  const crop = centerCrop(srcW, srcH, ar);
  pctx.setTransform(1, 0, 0, 1, 0, 0);
  pctx.clearRect(0, 0, pw, ph);
  pctx.save();
  if (state.mode === 'selfie' && state.mirror) { pctx.translate(pw, 0); pctx.scale(-1, 1); }
  pctx.drawImage(src, crop.x, crop.y, crop.w, crop.h, 0, 0, pw, ph);
  pctx.restore();

  const imgd = pctx.getImageData(0, 0, pw, ph);
  processPixels(imgd.data, pw, ph, state.settings, pw / 1080);
  pctx.putImageData(imgd, 0, 0);

  lastHist = computeHist(imgd.data);
  drawHistMini(lastHist.hist);
  updateClipUI(lastHist.clip);
}

function loop(ts) {
  requestAnimationFrame(loop);
  if (processing) return;
  const hasVideo = cameraOn && video.readyState >= 2 && video.videoWidth > 0;
  if (!albumImg && !hasVideo) return;
  if (albumImg && !previewDirty) return;
  const minGap = albumImg ? 0 : 55;        // 동영상은 ~18fps 상한
  if (ts - lastProc < minGap) return;
  processing = true;
  try {
    if (albumImg) { drawPreview(albumImg, false); previewDirty = false; }
    else drawPreview(video, true);
  } catch (e) { /* 프레임 드롭 무시 */ }
  processing = false;
  lastProc = ts;
}

/* ── 히스토그램 ── */
function drawHistMini(hist) {
  const x = histMini.getContext('2d'); const W = histMini.width, H = histMini.height;
  x.clearRect(0, 0, W, H);
  if (!hist) { x.fillStyle = 'rgba(255,255,255,.2)'; x.fillRect(2, H - 3, W - 4, 2); return; }
  let max = 1; for (let i = 0; i < 64; i++) if (hist[i] > max) max = hist[i];
  const bw = W / 64;
  for (let i = 0; i < 64; i++) {
    const h = Math.max(1, Math.round(Math.pow(hist[i] / max, 0.6) * (H - 4)));
    x.fillStyle = i >= 60 ? '#ff5d5d' : 'rgba(235,240,249,.92)';
    x.fillRect(i * bw + 0.4, H - h, Math.max(1, bw - 0.8), h);
  }
}
function drawHistBig() {
  const x = histBig.getContext('2d'); const W = histBig.width, H = histBig.height;
  x.clearRect(0, 0, W, H);
  const info = $('#histInfo');
  if (!lastHist) { info.textContent = '카메라를 켜거나 사진을 불러오면 히스토그램이 표시돼요'; return; }
  let max = 1; for (let i = 0; i < 64; i++) if (lastHist.hist[i] > max) max = lastHist.hist[i];
  const bw = W / 64;
  for (let i = 0; i < 64; i++) {
    const h = Math.max(1, Math.round(Math.pow(lastHist.hist[i] / max, 0.6) * (H - 6)));
    x.fillStyle = i >= 60 ? '#ff5d5d' : 'rgba(235,240,249,.92)';
    x.fillRect(i * bw + 1, H - h, bw - 2, h);
  }
  // 하이라이트 경고 구간 표시
  x.fillStyle = 'rgba(255,93,93,.75)';
  x.fillRect(60 * bw, H - 6, 4 * bw, 2);
  const clip = (lastHist.clip * 100).toFixed(1), dark = (lastHist.dark * 100).toFixed(1);
  info.innerHTML = `하이라이트 날림 <b>${clip}%</b>${lastHist.clip >= CLIP_TH ? ' · 빛번짐 주의 → EV -0.3 추천' : ' · 노출 양호'}<br>어두운 영역 ${dark}% · 64단계 밝기 분포`;
}
function updateClipUI(clip) {
  const show = state.mode === 'exterior' && clip >= CLIP_TH;
  $('#clipBadge').classList.toggle('hidden', !show);
  if ($('#histPop').classList.contains('show')) drawHistBig();
}

/* ───────────────────────── 레이아웃 & 가이드 오버레이 ───────────────────────── */
function layoutVF() {
  const rw = Math.max(50, vfWrap.clientWidth - 16), rh = Math.max(50, vfWrap.clientHeight - 4);
  const r = RATIOS[state.ratio];
  const portrait = rh >= rw;
  vfPortrait = portrait;
  // 블로그 1:1 모드는 화면은 3:4 프레임 그대로 보여주고 가운데 1:1 정사각 마스크로 자른다
  let ar;
  if (state.mode === 'blog') ar = portrait ? 3 / 4 : 4 / 3;
  else ar = portrait ? r.h / r.w : r.w / r.h;     // width / height
  let W = Math.min(rw, rh * ar), H = W / ar;
  if (H > rh) { H = rh; W = H * ar; }
  W = Math.round(W); H = Math.round(H);
  vf.style.width = W + 'px'; vf.style.height = H + 'px';
  layout = { W, H, ar };
  renderGuides();
  renderDials();
  updatePills();
  updateBlogCard();
  previewDirty = true;
}

function renderGuides() {
  const svg = $('#guides');
  const W = layout.W, H = layout.H;
  if (!W || !H) return;
  const mode = state.mode;
  let o = '';
  const ln = (x1, y1, x2, y2, st, w, op, dash) => `<line x1="${(+x1).toFixed(1)}" y1="${(+y1).toFixed(1)}" x2="${(+x2).toFixed(1)}" y2="${(+y2).toFixed(1)}" stroke="${st}" stroke-width="${w}" opacity="${op}"${dash ? ` stroke-dasharray="${dash}"` : ''}/>`;
  const ci = (cx, cy, r, st, w, op, fill) => `<circle cx="${(+cx).toFixed(1)}" cy="${(+cy).toFixed(1)}" r="${(+r).toFixed(1)}" stroke="${st}" stroke-width="${w}" opacity="${op}" fill="${fill || 'none'}"/>`;
  const rc = (x, y, w, h, st, sw, op, rx, dash) => `<rect x="${(+x).toFixed(1)}" y="${(+y).toFixed(1)}" width="${(+w).toFixed(1)}" height="${(+h).toFixed(1)}" rx="${rx || 0}" stroke="${st}" stroke-width="${sw}" opacity="${op}" fill="none"${dash ? ` stroke-dasharray="${dash}"` : ''}/>`;
  const tx = (x, y, s, fill, size, op) => `<text x="${(+x).toFixed(1)}" y="${(+y).toFixed(1)}" fill="${fill}" font-size="${size}" font-weight="700" text-anchor="middle" opacity="${op == null ? 1 : op}" stroke="#0b0d13" stroke-width="3" style="paint-order:stroke" font-family="-apple-system,'Apple SD Gothic Neo','Noto Sans KR',sans-serif">${s}</text>`;

  if (mode === 'exterior') {
    // 3분할
    [1 / 3, 2 / 3].forEach(f => { o += ln(W * f, 0, W * f, H, '#ffffff', 1, .42); o += ln(0, H * f, W, H * f, '#ffffff', 1, .42); });
    // 기둥 수직선 가이드 (cyan)
    if (state.vertical) {
      [0.065, 0.235, 0.765, 0.935].forEach((f, i) => {
        o += ln(W * f, 0, W * f, H, '#35d3e8', i % 2 === 0 ? 2.6 : 1.4, .92);
      });
    }
    // 중앙 포커스 레티클
    const cx = W / 2, cy = H * 0.55;
    o += ci(cx, cy, 16, '#35d3e8', 1.7, .95);
    o += ci(cx, cy, 2.4, '#35d3e8', 0, .95, '#35d3e8');
    [[cx - 28, cy, cx - 10, cy], [cx + 10, cy, cx + 28, cy], [cx, cy - 28, cx, cy - 10], [cx, cy + 10, cx, cy + 28]]
      .forEach(l => o += ln(l[0], l[1], l[2], l[3], '#35d3e8', 1.7, .95));
    // 2축 수평계 (롤·피치)
    const ly = H * 0.40;
    const roll = state.sensorGot ? state.roll : 0;
    const off = Math.max(-1, Math.min(1, roll / 10)) * W * 0.14;
    const level = Math.abs(roll) < 1.5 ? '#35d3e8' : '#f5b63f';
    o += ln(W * 0.24, ly, cx - 22 + off, ly, level, 2.2, .95);
    o += ln(cx + 22 + off, ly, W * 0.76, ly, level, 2.2, .95);
    o += ln(cx + off - 14, ly, cx + off + 14, ly, level, 2.2, .95, '3 3');
    o += `<circle cx="${(cx + off).toFixed(1)}" cy="${ly.toFixed(1)}" r="5.5" fill="${Math.abs(roll) < 1.5 ? '#3ddc84' : '#f5b63f'}" stroke="#0b0d13" stroke-width="1.6"/>`;
  } else if (mode === 'food') {
    const g = state.guideIdx, Y = '#f5c542';
    if (g === 0) {
      // 삼각구도
      const pts = [
        { x: W * 0.50, y: H * 0.62, r: W * 0.175, t: '메인', c: '#e8743a' },
        { x: W * 0.27, y: H * 0.31, r: W * 0.085, t: '서브', c: '#e9edf5' },
        { x: W * 0.73, y: H * 0.42, r: W * 0.092, t: '사이드', c: '#4cc47a' },
      ];
      o += ln(pts[0].x, pts[0].y, pts[1].x, pts[1].y, Y, 2, .95);
      o += ln(pts[0].x, pts[0].y, pts[2].x, pts[2].y, Y, 2, .95);
      o += ln(pts[1].x, pts[1].y, pts[2].x, pts[2].y, Y, 1.5, .65, '5 4');
      pts.forEach(p => {
        o += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${p.r.toFixed(1)}" fill="rgba(9,11,17,.32)" stroke="#f3f6fb" stroke-width="${Math.max(3.5, p.r * 0.075).toFixed(1)}"/>`;
        o += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${(p.r * 0.60).toFixed(1)}" fill="${p.c}" opacity=".96"/>`;
        o += tx(p.x, p.y + p.r * 0.16, p.t, '#ffffff', Math.max(9, Math.min(13, Math.round(p.r * 0.36))));
      });
    } else if (g === 1) {
      // 대각선 구도
      o += ln(W * 0.08, H * 0.10, W * 0.92, H * 0.90, Y, 2.2, .9);
      o += ln(W * 0.92, H * 0.10, W * 0.08, H * 0.90, Y, 1.3, .3, '5 5');
      [0.382, 0.618].forEach(f => { o += ln(W * f, 0, W * f, H, '#ffffff', 1, .22, '4 4'); o += ln(0, H * f, W, H * f, '#ffffff', 1, .22, '4 4'); });
      const p1 = { x: W * 0.08 + W * 0.84 * 0.382, y: H * 0.10 + H * 0.80 * 0.382 };
      const p2 = { x: W * 0.08 + W * 0.84 * 0.618, y: H * 0.10 + H * 0.80 * 0.618 };
      [p1, p2].forEach((p, i) => {
        o += ci(p.x, p.y, W * 0.075, Y, 2, .95, 'rgba(9,11,17,.25)');
        o += ci(p.x, p.y, 3, Y, 0, .95, Y);
        o += tx(p.x, p.y - W * 0.075 - 7, i ? '메인 포인트' : '서브 포인트', Y, 10);
      });
      o += tx(W / 2, H * 0.5 - 10, '대각선 구도', Y, 11);
    } else if (g === 2) {
      // 원형 45°
      const cx = W / 2, cy = H * 0.5, R = W * 0.37;
      o += ci(cx, cy, R, '#35d3e8', 2, .9);
      o += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${(R * 0.72).toFixed(1)}" fill="none" stroke="#35d3e8" stroke-width="1.4" opacity=".55" stroke-dasharray="5 5"/>`;
      const ex = cx + Math.cos(-Math.PI / 4) * R * 0.72, ey = cy + Math.sin(-Math.PI / 4) * R * 0.72;
      o += ln(cx, cy, ex, ey, Y, 2, .95);
      o += ln(cx, cy, cx - R * 0.72, cy, Y, 1.4, .7);
      o += ci(cx, cy, 3.5, Y, 0, .95, Y);
      o += tx(cx + R * 0.30, cy - R * 0.17, '45°', Y, 12);
      o += tx(cx, cy + R + 18, '원형 45° 구도', '#8fe9f5', 10.5);
    } else {
      // 90° 탑뷰
      const side = W * 0.62, x0 = (W - side) / 2, y0 = (H - side) / 2, B = 18;
      o += rc(x0, y0, side, side, '#35d3e8', 2, .9, 10, '6 5');
      o += ln(W / 2, y0, W / 2, y0 + side, '#ffffff', 1, .3, '4 4');
      o += ln(x0, H / 2, x0 + side, H / 2, '#ffffff', 1, .3, '4 4');
      [[x0, y0, 1, 1], [x0 + side, y0, -1, 1], [x0, y0 + side, 1, -1], [x0 + side, y0 + side, -1, -1]].forEach(c => {
        o += ln(c[0], c[1], c[0] + B * c[2], c[1], '#f5b63f', 2.6, .95);
        o += ln(c[0], c[1], c[0], c[1] + B * c[3], '#f5b63f', 2.6, .95);
      });
      o += ci(W / 2, H / 2, 4, '#35d3e8', 0, .95, '#35d3e8');
      o += tx(W / 2, y0 - 8, '90° 탑뷰 · 수평!', '#8fe9f5', 11);
    }
  } else if (mode === 'menu') {
    // 메뉴판 직사각형 수평/수직 정렬 프레임
    const x0 = W * 0.09, x1 = W * 0.91, y0 = H * 0.17, y1 = H * 0.83, B = 20;
    o += rc(x0, y0, x1 - x0, y1 - y0, '#35d3e8', 1.8, .9, 8, '6 5');
    o += ln(W / 2, y0, W / 2, y1, '#ffffff', 1, .25, '4 4');
    o += ln(x0, H / 2, x1, H / 2, '#ffffff', 1, .25, '4 4');
    o += ln(W / 2 - 24, y0, W / 2 + 24, y0, '#f5b63f', 2.4, .95);
    o += ln(W / 2 - 24, y1, W / 2 + 24, y1, '#f5b63f', 2.4, .95);
    [[x0, y0, 1, 1], [x1, y0, -1, 1], [x0, y1, 1, -1], [x1, y1, -1, -1]].forEach(c => {
      o += ln(c[0], c[1], c[0] + B * c[2], c[1], '#f5b63f', 3, .98);
      o += ln(c[0], c[1], c[0], c[1] + B * c[3], '#f5b63f', 3, .98);
    });
    o += tx(W / 2, y0 + 19, '메뉴판을 프레임에 맞춰주세요', '#8fe9f5', 10.5);
    o += tx(W / 2, y1 - 10, '수평 0° · 수직 정렬', '#8fe9f5', 10);
  } else if (mode === 'selfie') {
    const cx = W / 2, cy = H * 0.42, rx = W * 0.27, ry = H * 0.30;
    o += `<ellipse cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" rx="${rx.toFixed(1)}" ry="${ry.toFixed(1)}" fill="none" stroke="#35d3e8" stroke-width="2.2" opacity=".92" stroke-dasharray="8 6"/>`;
    o += `<ellipse cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" rx="${(rx * 0.78).toFixed(1)}" ry="${(ry * 0.80).toFixed(1)}" fill="none" stroke="#ffffff" stroke-width="1" opacity=".35" stroke-dasharray="4 5"/>`;
    o += ln(0, H / 3, W, H / 3, '#ffffff', 1, .2) + ln(0, H * 2 / 3, W, H * 2 / 3, '#ffffff', 1, .2);
    o += tx(cx, cy + ry + 22, '얼굴을 타원에 맞춰주세요', '#8fe9f5', 10.5);
  } else if (mode === 'blog') {
    // 1:1 정사각 마스크 + 중앙 안전영역
    const side = Math.min(W, H);
    const sqX = (W - side) / 2, sqY = (H - side) / 2;
    if (sqY > 0.5) {
      o += `<rect x="0" y="0" width="${W}" height="${sqY.toFixed(1)}" fill="rgba(4,6,10,.74)"/>`;
      o += `<rect x="0" y="${(sqY + side).toFixed(1)}" width="${W}" height="${(H - sqY - side).toFixed(1)}" fill="rgba(4,6,10,.74)"/>`;
    }
    if (sqX > 0.5) {
      o += `<rect x="0" y="0" width="${sqX.toFixed(1)}" height="${H}" fill="rgba(4,6,10,.74)"/>`;
      o += `<rect x="${(sqX + side).toFixed(1)}" y="0" width="${(W - sqX - side).toFixed(1)}" height="${H}" fill="rgba(4,6,10,.74)"/>`;
    }
    o += rc(sqX, sqY, side, side, '#ffffff', 1.4, .55, 0);
    const ix = sqX + side * 0.10, iy = sqY + side * 0.10, iw = side * 0.80, ih = side * 0.80, B = 20;
    o += rc(ix, iy, iw, ih, '#35d3e8', 2, .95, 0);
    [[ix, iy, 1, 1], [ix + iw, iy, -1, 1], [ix, iy + ih, 1, -1], [ix + iw, iy + ih, -1, -1]].forEach(c => {
      o += ln(c[0], c[1], c[0] + B * c[2], c[1], '#f5b63f', 3, 1);
      o += ln(c[0], c[1], c[0], c[1] + B * c[3], '#f5b63f', 3, 1);
    });
    o += tx(sqX + side / 2, iy - 9, '안전영역 · 제목·썸네일 잘림 0%', '#8fe9f5', 10.5);
  }
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.innerHTML = o;
}

/* ───────────────────────── 칩·모드·다이얼·필 ───────────────────────── */
function renderCuts() {
  $('#cutRow').innerHTML = CUTS.map(c => {
    const done = !!state.cutsDone[c.id];
    return `<button class="chip ${state.cut === c.id ? 'active' : ''} ${done ? 'done' : ''}" data-cut="${c.id}" aria-pressed="${state.cut === c.id}">${c.short}${done ? '<i class="tick">✓</i>' : ''}</button>`;
  }).join('');
  const n = CUTS.filter(c => state.cutsDone[c.id]).length;
  $('#cutCount').textContent = `${n}/6`;
  $('#btnGallery').classList.toggle('all-done', n === 6);
}
function renderModes() {
  $('#modeRow').innerHTML = MODES.map(m =>
    `<button class="mode ${state.mode === m.id ? 'active' : ''}" data-mode="${m.id}" aria-pressed="${state.mode === m.id}"><span>${m.label}</span><i class="dot"></i></button>`
  ).join('');
}
function dialTiles() {
  const s = state.settings;
  const evTxt = (s.ev > 0 ? '+' : '') + Number(s.ev).toFixed(1);
  const wbTxt = wbName(s.wbK);
  const satTxt = (s.sat > 0 ? '+' : '') + s.sat;
  const shTxt = (s.shadow > 0 ? '+' : '') + s.shadow;
  const sharpTxt = (s.sharp > 0 ? '+' : '') + s.sharp;
  switch (state.mode) {
    case 'exterior': return [
      { key: 'ev', label: 'EV', val: evTxt, alt: s.ev !== 0 },
      { key: 'wb', label: 'WB', val: wbTxt, alt: s.wbK !== WB_NEUTRAL },
      { key: 'sharp', label: '선명도', val: sharpTxt, alt: s.sharp !== 0 },
      { key: 'vertical', label: '수직보정', val: state.vertical ? 'ON' : 'OFF', alt: state.vertical },
    ];
    case 'food': return [
      { key: 'wb', label: 'WB', val: wbTxt, alt: s.wbK !== WB_NEUTRAL },
      { key: 'ev', label: 'EV', val: evTxt, alt: s.ev !== 0 },
      { key: 'sat', label: '채도', val: satTxt, alt: s.sat !== 0 },
      { key: 'shadow', label: '그림자', val: shTxt, alt: s.shadow !== 0 },
    ];
    case 'menu': return [
      { key: 'sharp', label: '선명도', val: sharpTxt, alt: s.sharp !== 0 },
      { key: 'ev', label: '대비(EV)', val: evTxt, alt: s.ev !== 0 },
      { key: 'wb', label: 'WB', val: wbTxt, alt: s.wbK !== WB_NEUTRAL },
      { key: 'shadow', label: '그림자', val: shTxt, alt: s.shadow !== 0 },
    ];
    case 'selfie': return [
      { key: 'wb', label: '피부톤', val: wbTxt, alt: s.wbK !== WB_NEUTRAL },
      { key: 'ev', label: 'EV', val: evTxt, alt: s.ev !== 0 },
      { key: 'sat', label: '채도', val: satTxt, alt: s.sat !== 0 },
      { key: 'shadow', label: '그림자', val: shTxt, alt: s.shadow !== 0 },
    ];
    default: return [
      { key: 'ratio', label: '비율', val: '1:1', alt: true },
      { key: 'ev', label: 'EV', val: evTxt, alt: s.ev !== 0 },
      { key: 'wb', label: 'WB', val: wbTxt, alt: s.wbK !== WB_NEUTRAL },
      { key: 'sharp', label: '선명도', val: sharpTxt, alt: s.sharp !== 0 },
    ];
  }
}
function renderDials() {
  $('#dialRow').innerHTML = dialTiles().map(t =>
    `<button class="dial ${t.alt ? 'alter' : ''}" data-key="${t.key}"><small>${t.label}</small><b>${t.val}</b></button>`
  ).join('');
}

function checkCardHTML(w, h) {
  const done = CUTS.filter(c => state.cutsDone[c.id]);
  const todo = CUTS.filter(c => !state.cutsDone[c.id]);
  return `<div class="chk-title">체험단 6컷 체크 <span>(${done.length}/6 완료)</span></div>
    <div class="chk-items">${done.map(c => `<span class="chk-item done">${c.full}✓</span>`).join('')}${todo.map(c => `<span class="chk-item todo">${c.full}(미촬영)</span>`).join('')}</div>
    <div class="chk-meta">저장: ${w}×${h} · EXIF 위치 제거 ON</div>`;
}
function updateBlogCard() {
  if (state.mode !== 'blog') return;
  const o = outputSize('1:1', vfPortrait);
  $('#blogCard').innerHTML = checkCardHTML(o.w, o.h);
}

function updatePills() {
  const mode = state.mode;
  $$('#ratioPill b').forEach(b => b.classList.toggle('on', b.dataset.r === state.ratio));
  $('#anglePill').classList.toggle('hidden', mode !== 'food');
  $('#guidePill').classList.toggle('hidden', mode !== 'food');
  $('#levelPill').classList.toggle('hidden', mode !== 'exterior');
  $('#clipBadge').classList.toggle('hidden', !(mode === 'exterior' && lastHist && lastHist.clip >= CLIP_TH));
  $('#wbPill').classList.toggle('hidden', mode !== 'food');
  $('#menuPill').classList.toggle('hidden', mode !== 'menu');
  $('#selfiePills').classList.toggle('hidden', mode !== 'selfie');
  $('#blogCard').classList.toggle('hidden', mode !== 'blog');
  $('#albumFlag').classList.toggle('hidden', !albumImg);
  $('#rawPill').textContent = `RAW·${state.ratio}·1x`;

  if (mode === 'food') {
    const s = state.settings;
    const deg = state.sensorGot ? Math.round(90 - state.beta) : 45;
    let tag = '권장 45°';
    if (deg >= 80) tag = '탑뷰 수평!';
    else if (deg >= 37 && deg <= 53) tag = '음식 최적!';
    const ap = $('#anglePill');
    ap.textContent = `현재 각도 ${deg}° · ${tag}`;
    ap.classList.toggle('amber', tag === '음식 최적!');
    ap.classList.toggle('cyan', tag === '탑뷰 수평!');
    ap.title = state.sensorGot ? '기기 기울기 센서 값' : '탭하면 수평 센서를 켜서 실제 각도를 표시해요';

    $('#guidePill').innerHTML = GUIDE_SHORT.map((n, i) => `${i ? '<i>·</i>' : ''}<b class="${i === state.guideIdx ? 'on' : ''}">${n}</b>`).join('');
    $('#guidePill').title = `구도 가이드: ${GUIDE_NAMES[state.guideIdx]} (탭해서 전환)`;
    $('#wbPill').textContent = s.wbK === 4800 ? '노란조명 보정 ON ✓ (WB -400K)' : '노란조명 자동 보정 (WB -400K)';
    $('#wbPill').classList.toggle('blue', s.wbK !== 4800);
  }
  if (mode === 'exterior') {
    const roll = state.sensorGot ? state.roll : 0;
    const tilt = state.sensorGot ? Math.round(90 - state.beta) : 0;
    const st = state.sensorGot ? '' : ' <span class="st">· 센서 대기</span>';
    const rollTxt = (roll < 0 ? '-' : '') + Math.abs(roll).toFixed(1);
    $('#levelPill').innerHTML = `수평 ${rollTxt}° · 기울기 ${tilt}°${st}`;
    $('#levelPill').title = state.sensorGot ? '기기 수평 센서 값' : '탭하거나 상단 [수평] 버튼으로 수평 자동 안내를 켜세요';
  }
  if (mode === 'menu') {
    const s = state.settings;
    const applied = s.sharp === 30 && Math.abs(s.ev - 0.2) < 0.001 && s.shadow === 16 && s.wbK === WB_NEUTRAL && s.sat === 0;
    $('#menuPill').textContent = applied ? '✓ 문서 선명·대비 프리셋 적용됨' : '문서 선명·대비 프리셋';
  }
  if (mode === 'selfie') {
    const s = state.settings;
    const skin = s.wbK === 5600 && Math.abs(s.ev - 0.2) < 0.001 && s.sat === -6 && s.shadow === 12;
    $('#skinPill').textContent = skin ? '피부톤 보정 ✓' : '피부톤 보정 프리셋';
    $('#mirrorPill').textContent = `좌우반전 ${state.mirror ? 'ON' : 'OFF'}`;
    $('#mirrorPill').classList.toggle('cyan', state.mirror);
  }
  $('#btnSensor').classList.toggle('on', state.sensorGot);
  $('#btnSensor').textContent = state.sensorGot ? '수평 ✓' : '수평';
}

/* ───────────────────────── 다이얼 시트 ───────────────────────── */
const DIAL_DEFS = {
  ev: { title: '노출 (EV)', min: -1, max: 1, step: 0.1, hint: '-1.0 ~ +1.0 · 밝기를 보정해요', presets: [-0.7, -0.3, 0, 0.3, 0.7], fmt: v => (v > 0 ? '+' : '') + Number(v).toFixed(1), get: () => state.settings.ev, set: v => { state.settings.ev = Math.round(v * 10) / 10; }, def: 0 },
  wb: { title: '화이트밸런스 (WB · 색온도)', min: 4200, max: 6000, step: 50, hint: '4200K ~ 6000K · 낮출수록 차갑게(노란조명 보정)', presets: WB_PRESETS.map(p => p.k), presetLabels: WB_PRESETS, fmt: v => { const n = wbName(v); return n === `${Math.round(v)}K` ? n : `${n} · ${Math.round(v)}K`; }, get: () => state.settings.wbK, set: v => { state.settings.wbK = Math.round(v); }, def: WB_NEUTRAL },
  sharp: { title: '선명도 (Sharpness)', min: 0, max: 60, step: 2, hint: '언샤프 마스크 · 0 ~ +60', presets: [0, 18, 34, 50], fmt: v => '+' + v, get: () => state.settings.sharp, set: v => { state.settings.sharp = Math.round(v); }, def: 0 },
  sat: { title: '채도 (Saturation)', min: -50, max: 50, step: 2, hint: '-50 ~ +50', presets: [-20, 0, 14, 30], fmt: v => (v > 0 ? '+' : '') + v, get: () => state.settings.sat, set: v => { state.settings.sat = Math.round(v); }, def: 0 },
  shadow: { title: '그림자 복구 (Shadow)', min: 0, max: 50, step: 2, hint: '어두운 부분만 밝게 · 0 ~ +50', presets: [0, 12, 22, 40], fmt: v => '+' + v, get: () => state.settings.shadow, set: v => { state.settings.shadow = Math.round(v); }, def: 0 },
};
let curDialKey = null;

function refreshDialSheet() {
  const d = DIAL_DEFS[curDialKey]; if (!d) return;
  const v = d.get();
  $('#dsValue').textContent = d.fmt(v);
  $('#dsHint').textContent = d.hint;
  const range = $('#dsRange');
  if (Number(range.value) !== Number(v)) range.value = v;
  $$('#dsPresets button').forEach(b => b.classList.toggle('on', Number(b.dataset.v) === Number(v) || (curDialKey === 'wb' && wbName(Number(b.dataset.v)) === wbName(v) && Number(b.dataset.v) === Number(v))));
}
function openDial(key) {
  const d = DIAL_DEFS[key]; if (!d) return;
  curDialKey = key;
  $('#dsTitle').textContent = d.title;
  const range = $('#dsRange');
  range.min = d.min; range.max = d.max; range.step = d.step; range.value = d.get();
  $('#dsPresets').innerHTML = d.presets.map((p, i) => {
    const label = d.presetLabels ? d.presetLabels[i].label : d.fmt(p);
    return `<button data-v="${p}">${label}</button>`;
  }).join('');
  refreshDialSheet();
  $('#sheetBack').classList.remove('hidden');
  $('#dialSheet').classList.add('open');
}
function closeDial() {
  $('#dialSheet').classList.remove('open');
  $('#sheetBack').classList.add('hidden');
  curDialKey = null;
}
function onSettingsChanged() {
  previewDirty = true;
  renderDials();
  updatePills();
  if (curDialKey) refreshDialSheet();
  saveState();
}
function onDialTap(key) {
  if (key === 'vertical') {
    state.vertical = !state.vertical; renderGuides(); renderDials(); updatePills(); saveState();
    toast(`기둥 수직선 가이드 ${state.vertical ? 'ON' : 'OFF'}`); return;
  }
  if (key === 'ratio') { cycleRatio(); return; }
  openDial(key);
}
function cycleRatio() {
  if (state.mode === 'blog') { toast('블로그 1:1 모드는 정사각(1:1) 고정이에요'); return; }
  state.ratio = RATIO_ORDER[(RATIO_ORDER.indexOf(state.ratio) + 1) % RATIO_ORDER.length];
  layoutVF(); saveState();
  const o = outputSize(state.ratio, vfPortrait);
  toast(`비율 ${state.ratio} · 저장 크기 ${o.w}×${o.h}`);
}
function cycleGuide() {
  state.guideIdx = (state.guideIdx + 1) % GUIDE_NAMES.length;
  renderGuides(); updatePills(); saveState();
  toast(`구도 가이드: ${GUIDE_NAMES[state.guideIdx]}`);
}

/* ───────────────────────── 모드 전환 · 컷 ───────────────────────── */
function setMode(mode) {
  if (!MODES.some(m => m.id === mode) || state.mode === mode) return;
  const prev = state.mode;
  if (prev === 'blog' && state.ratio === '1:1') state.ratio = state.ratioPrev || '4:3';
  state.mode = mode;
  if (mode === 'blog' && state.ratio !== '1:1') { state.ratioPrev = state.ratio; state.ratio = '1:1'; }
  if (mode === 'selfie') { if (state.facing !== 'user') switchFacing('user'); }
  else if (prev === 'selfie' && state.facing === 'user') { switchFacing('environment'); }
  if (state.compare) setCompare(false);
  layoutVF(); renderModes(); renderDials(); updatePills(); saveState(); previewDirty = true;
}
function setCut(id) {
  if (!CUTS.some(c => c.id === id)) return;
  state.cut = id; renderCuts(); updateBlogCard(); saveState();
}
function advanceCut() {
  const n = CUTS.length; const start = CUTS.findIndex(c => c.id === state.cut);
  for (let k = 1; k <= n; k++) {
    const c = CUTS[(start + k) % n];
    if (!state.cutsDone[c.id]) { state.cut = c.id; return; }
  }
}
function flashVF() {
  vf.classList.remove('flash'); void vf.offsetWidth; vf.classList.add('flash');
  setTimeout(() => vf.classList.remove('flash'), 320);
}

async function capture() {
  const useAlbum = !!albumImg;
  const src = useAlbum ? albumImg : (cameraOn && video.readyState >= 2 && video.videoWidth > 0 ? video : null);
  if (!src) { toast('카메라를 먼저 켜거나 사진을 불러와 주세요'); updateCamUI(); return null; }
  const srcW = useAlbum ? src.naturalWidth : src.videoWidth;
  const srcH = useAlbum ? src.naturalHeight : src.videoHeight;
  const { w: ow, h: oh } = outputSize(state.ratio, vfPortrait);
  const crop = centerCrop(srcW, srcH, ow / oh);

  const cOrig = document.createElement('canvas'); cOrig.width = ow; cOrig.height = oh;
  const co = cOrig.getContext('2d');
  co.imageSmoothingQuality = 'high';
  if (state.mode === 'selfie' && state.mirror) { co.translate(ow, 0); co.scale(-1, 1); }
  co.drawImage(src, crop.x, crop.y, crop.w, crop.h, 0, 0, ow, oh);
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

  const wasAllDone = CUTS.every(c => state.cutsDone[c.id]);
  state.cutsDone[state.cut] = true;
  const doneCount = CUTS.filter(c => state.cutsDone[c.id]).length;
  const label = cutFull(state.cut);
  flashVF();
  if (doneCount === 6 && !wasAllDone) toast(`체험단 6컷 완성! · ${label} 저장 (${ow}×${oh})`);
  else toast(`${label} 컷 저장 완료 (${doneCount}/6) · ${ow}×${oh}`);
  advanceCut();
  renderCuts(); renderDials(); updatePills(); updateBlogCard(); saveState();
  return rec;
}

/* ───────────────────────── 수평 센서 (DeviceOrientation) ───────────────────────── */
let lastOrientUI = 0;
function onOrient(e) {
  if (typeof e.beta !== 'number' && typeof e.gamma !== 'number') return;
  if (typeof e.beta === 'number') state.beta = e.beta;
  if (typeof e.gamma === 'number') state.roll = e.gamma;
  state.sensorGot = true;
  const now = performance.now();
  if (now - lastOrientUI < 80) return;
  lastOrientUI = now;
  updatePills();
  if (state.mode === 'exterior') renderGuides();
}
let orientListening = false;
async function enableSensor() {
  if (state.sensorGot) { toast('수평 자동 안내가 켜져 있어요 · 기기를 기울이면 수평계가 움직여요'); return true; }
  if (typeof DeviceOrientationEvent === 'undefined') { toast('이 브라우저는 기기 수평 센서를 지원하지 않아요 · 기본값(0.0°)으로 표시할게요'); return false; }
  try {
    if (typeof DeviceOrientationEvent.requestPermission === 'function') {
      const r = await DeviceOrientationEvent.requestPermission();
      if (r !== 'granted') { toast('센서 권한이 거부돼 기본값(0.0°)으로 표시할게요'); return false; }
    }
  } catch (e) {
    toast('센서 권한 요청을 할 수 없어요 · 버튼을 다시 눌러 주세요'); return false;
  }
  if (!orientListening) { window.addEventListener('deviceorientation', onOrient, true); orientListening = true; }
  state.sensorOn = true;
  updatePills();
  toast('수평 자동 안내 ON · 기기를 기울여 보세요');
  setTimeout(() => {
    if (!state.sensorGot) toast('센서 값을 기다리는 중… (PC·일부 브라우저는 값이 오지 않을 수 있어요)');
  }, 1600);
  return true;
}

/* ───────────────────────── 후기 마무리 편집기 ───────────────────────── */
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

function renderEdCheck() {
  const w = curPhoto ? curPhoto.outW : outputSize(state.ratio, vfPortrait).w;
  const h = curPhoto ? curPhoto.outH : outputSize(state.ratio, vfPortrait).h;
  $('#edCheckCard').innerHTML = checkCardHTML(w, h);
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
  cmp.classList.toggle('on', state.compare);
  cmp.textContent = state.compare ? '원본 보기 ON' : '전/후 비교';
  edCanvas.style.display = curPhoto ? 'block' : 'none';
  $('#edEmpty').style.display = curPhoto ? 'none' : 'flex';
  if (!curPhoto) $('#edEmpty').innerHTML = '사진을 촬영하면 여기에서 손님 얼굴 블러 · 전/후 비교 · 1080px 저장을 할 수 있어요';
  $('#edBrushVal').textContent = `${state.brush}px`;
  $$('#edBlurType button').forEach(b => b.classList.toggle('on', b.dataset.type === state.blurType));
  if (state.compare) $('#edSpotInfo').textContent = '원본(보정 전) 보기';
}

async function renderEd() {
  if (!curPhoto || !edBaseCanvas) return;
  const W = edCanvas.width, H = edCanvas.height;
  edCtx.setTransform(1, 0, 0, 1, 0, 0);
  edCtx.clearRect(0, 0, W, H);
  if (state.compare) {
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
  if (state.compare) state.compare = false;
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
}
function closeEditor() {
  if (curPhoto) persistCurPhotoSoon(true);
  $('#editor').classList.remove('open');
  if (curPhoto) { curPhoto = null; photos = []; edIdx = -1; }
  updatePills(); renderCuts();
}
function setCompare(v) {
  state.compare = !!v;
  updateEdTools();
  renderEd();
}
function addSpotAt(e) {
  if (!curPhoto || !state.blurOn || state.compare) return;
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
  // 6컷 칩
  $('#cutRow').addEventListener('click', (e) => {
    const b = e.target.closest('.chip'); if (b) setCut(b.dataset.cut);
  });
  // 모드
  $('#modeRow').addEventListener('click', (e) => {
    const b = e.target.closest('.mode'); if (b) setMode(b.dataset.mode);
  });
  // 다이얼
  $('#dialRow').addEventListener('click', (e) => {
    const b = e.target.closest('.dial'); if (b) onDialTap(b.dataset.key);
  });
  // 시트
  $('#dsRange').addEventListener('input', (e) => {
    const d = DIAL_DEFS[curDialKey]; if (!d) return;
    d.set(Number(e.target.value));
    onSettingsChanged();
  });
  $('#dsPresets').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-v]'); if (!b) return;
    const d = DIAL_DEFS[curDialKey]; if (!d) return;
    d.set(Number(b.dataset.v)); onSettingsChanged();
  });
  $('#dsReset').addEventListener('click', () => {
    const d = DIAL_DEFS[curDialKey]; if (!d) return;
    d.set(d.def); onSettingsChanged();
  });
  $('#dsClose').addEventListener('click', closeDial);
  $('#dsDone').addEventListener('click', closeDial);
  $('#sheetBack').addEventListener('click', closeDial);

  // 상단 버튼
  $('#btnSensor').addEventListener('click', enableSensor);
  $('#btnAlbum').addEventListener('click', () => albumInput.click());
  $('#btnFlip').addEventListener('click', async () => {
    const next = state.facing === 'user' ? 'environment' : 'user';
    await switchFacing(next);
    toast(`카메라 전환: ${next === 'user' ? '전면(셀카)' : '후면'}`);
  });
  albumInput.addEventListener('change', () => {
    const f = albumInput.files && albumInput.files[0];
    loadAlbumFile(f);
    albumInput.value = '';
  });
  $('#albumFlag').addEventListener('click', (e) => {
    e.stopPropagation();
    albumImg = null; previewDirty = true; updateCamUI(); updatePills();
    toast(cameraOn ? '카메라 미리보기로 돌아왔어요' : '앨범 사진을 닫았어요');
  });

  // 카메라 시작 패널
  $('#camPanel').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-act]'); if (!b) return;
    if (b.dataset.act === 'start') startCamera();
    else albumInput.click();
  });

  // 뷰파인더 탭-투-포커스
  vf.addEventListener('pointerdown', (e) => {
    if (e.target.closest('button, .vf-empty, #blogCard')) return;
    const rect = vf.getBoundingClientRect();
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

  // 필 버튼들
  $('#ratioPill').addEventListener('click', (e) => { e.stopPropagation(); cycleRatio(); });
  $('#guidePill').addEventListener('click', (e) => { e.stopPropagation(); cycleGuide(); });
  $('#anglePill').addEventListener('click', (e) => { e.stopPropagation(); enableSensor(); });
  $('#levelPill').addEventListener('click', (e) => { e.stopPropagation(); enableSensor(); });
  $('#clipBadge').addEventListener('click', (e) => {
    e.stopPropagation();
    state.settings.ev = -0.3; onSettingsChanged();
    toast('빛번짐 보정 EV -0.3 적용');
  });
  $('#wbPill').addEventListener('click', (e) => {
    e.stopPropagation();
    state.settings.wbK = 4800; onSettingsChanged();
    toast('노란조명 자동 보정 적용 · WB -400K (4800K)');
  });
  $('#menuPill').addEventListener('click', (e) => {
    e.stopPropagation();
    Object.assign(state.settings, { sharp: 30, ev: 0.2, shadow: 16, wbK: WB_NEUTRAL, sat: 0 });
    onSettingsChanged();
    toast('문서 선명·대비 프리셋 적용 · 선명도 +30 · EV +0.2');
  });
  $('#skinPill').addEventListener('click', (e) => {
    e.stopPropagation();
    Object.assign(state.settings, { wbK: 5600, ev: 0.2, sat: -6, shadow: 12, sharp: 6 });
    onSettingsChanged();
    toast('피부톤 보정 프리셋 적용 · 따뜻함 5600K · 그림자 +12');
  });
  $('#mirrorPill').addEventListener('click', (e) => {
    e.stopPropagation();
    state.mirror = !state.mirror; updatePills(); previewDirty = true; saveState();
    toast(`좌우반전 ${state.mirror ? 'ON' : 'OFF'}`);
  });

  // 하단
  $('#btnShutter').addEventListener('click', () => { capture(); });
  $('#btnGallery').addEventListener('click', () => { openEditor(); });
  $('#btnHist').addEventListener('click', (e) => {
    e.stopPropagation();
    const pop = $('#histPop');
    pop.classList.toggle('show');
    if (pop.classList.contains('show')) drawHistBig();
  });
  document.addEventListener('pointerdown', (e) => {
    if (!e.target.closest('#histPop') && !e.target.closest('#btnHist')) $('#histPop').classList.remove('show');
  });

  // 편집기
  $('#edClose').addEventListener('click', closeEditor);
  $('#edUndo').addEventListener('click', undoBlur);
  $('#edCompare').addEventListener('click', () => setCompare(!state.compare));
  $('#edThumbs').addEventListener('click', async (e) => {
    const b = e.target.closest('.thumb'); if (!b) return;
    if (curPhoto) await persistCurPhotoSoon(true);
    state.compare = false;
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
    if (!curPhoto || !state.blurOn || state.compare) return;
    e.preventDefault();
    try { edCanvas.setPointerCapture(e.pointerId); } catch (err) {}
    brushLast = null;
    addSpotAt(e);
  });
  edCanvas.addEventListener('pointermove', (e) => {
    if (!curPhoto || !state.blurOn || state.compare || !brushLast) return;
    const d = Math.hypot(e.clientX - brushLast.cx, e.clientY - brushLast.cy);
    if (d >= Math.max(8, state.brush * 0.35)) addSpotAt(e);
  });
  const endBrush = async () => { if (brushLast) { brushLast = null; await persistCurPhotoSoon(true); } };
  edCanvas.addEventListener('pointerup', endBrush);
  edCanvas.addEventListener('pointercancel', endBrush);

  // 리사이즈
  let rz = null;
  const onResize = () => { cancelAnimationFrame(rz); rz = requestAnimationFrame(() => { layoutVF(); }); };
  window.addEventListener('resize', onResize);
  window.addEventListener('orientationchange', () => setTimeout(layoutVF, 250));
  if ('ResizeObserver' in window) { try { new ResizeObserver(onResize).observe(vfWrap); } catch (e) {} }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { closeDial(); if ($('#editor').classList.contains('open')) closeEditor(); }
  });
}

/* ───────────────────────── 초기화 ───────────────────────── */
function registerSW() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('./sw.js').catch(() => {});
  }
}
function renderAll() {
  renderCuts(); renderModes(); renderDials(); renderGuides(); updatePills(); updateBlogCard(); updateCamUI();
  drawHistMini(null);
}

function init() {
  loadState();
  bindEvents();
  renderAll();
  layoutVF();
  requestAnimationFrame(() => { layoutVF(); });
  registerSW();
  // 내장 테스트 훅 (QA·검증용, UI 동작에는 영향 없음)
  window.__rc = {
    version: VERSION,
    get state() { return { ...state, settings: { ...state.settings }, cutsDone: { ...state.cutsDone } }; },
    get photos() { return photos.map(p => ({ id: p.id, cut: p.cut, mode: p.mode, ratio: p.ratio, outW: p.outW, outH: p.outH, blur: (p.blur || []).length, edited: !!p.edited })); },
    get camera() { return { on: cameraOn, busy: cameraBusy, err: camErr, facing: state.facing, w: video.videoWidth, h: video.videoHeight, album: !!albumImg }; },
    get layout() { return { ...layout, portrait: vfPortrait }; },
    get hist() { return lastHist ? { clip: lastHist.clip, dark: lastHist.dark, max: Math.max(...lastHist.hist) } : null; },
    get editor() { return { open: $('#editor').classList.contains('open'), idx: edIdx, w: edCanvas.width, h: edCanvas.height, compare: state.compare, blur: curPhoto ? (curPhoto.blur || []).length : 0 }; },
    async photosFromDB() { return (await photoStore.all()).map(p => ({ id: p.id, cut: p.cut, mode: p.mode, ratio: p.ratio, outW: p.outW, outH: p.outH, procLen: p.proc.length, origLen: p.orig.length, blur: (p.blur || []).length, edited: !!p.edited })); },
    setMode, setCut, cycleRatio, cycleGuide, openDial, closeDial, openEditor, closeEditor, enableSensor,
    applySettings(patch) { Object.assign(state.settings, patch); onSettingsChanged(); },
    async capture() { return capture(); },
    loadAlbumDataURL,
    measurePreview() {
      if (!preview.width) return null;
      const c = document.createElement('canvas'); c.width = preview.width; c.height = preview.height;
      const x = c.getContext('2d'); x.drawImage(preview, 0, 0);
      const W = c.width, H = c.height;
      const d = x.getImageData(0, 0, W, H).data;
      let r = 0, g = 0, b = 0, n = 0, spread = 0, edge = 0, en = 0;
      for (let i = 0; i < d.length; i += 4 * 53) {
        r += d[i]; g += d[i + 1]; b += d[i + 2]; n++;
        spread += Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]);
      }
      for (let y = 0; y < H; y += 2) {
        for (let xx = 4; xx < W - 4; xx += 3) {
          const p = (y * W + xx) * 4, q = p + 12;
          const L1 = 0.299 * d[p] + 0.587 * d[p + 1] + 0.114 * d[p + 2];
          const L2 = 0.299 * d[q] + 0.587 * d[q + 1] + 0.114 * d[q + 2];
          edge += Math.abs(L1 - L2); en++;
        }
      }
      return { w: W, h: H, r: Math.round(r / n), g: Math.round(g / n), b: Math.round(b / n),
        mean: Math.round((r + g + b) / (3 * n)), spread: +(spread / n).toFixed(2), edge: +(edge / en).toFixed(3) };
    },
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
  if (state.mode === 'selfie') state.facing = 'user';
  updateCamUI();
  requestAnimationFrame(loop);
  if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) startCamera();
  else { camErr = 'unsupported'; updateCamUI(); }
}
async function refreshPhotosInit() {
  try { photos = await photoStore.all(); } catch (e) { photos = []; }
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
else init();
})();
