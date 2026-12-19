const $ = (id) => document.getElementById(id);
const el = {};
['boot','bootClock','bootTerminal','bootLog','bootProgressBar','startBtn','bootError','bootErrorMsg','retryBtn',
 'app','statusDot','statusText','subjectCount','clockTime','clockMs','clockDate','soundBtn','feedRes','feedFps',
 'stage','video','overlay','stageScanlines','timecode','motionState','feedEmpty','callout','calloutNumber',
 'calloutTime','trackCount','signalValue','inferValue','feedNote','caseId','subjectName','roleChip',
 'classChip','poiNumber','numberNote','firstSeen','subjectStatus','headPose','ocular','expression','blinkRate',
 'lockBar','lockValue','meshToggle','scanToggle','godToggle','cameraSelect','logMeta','logBody',
 'videoFeed','accessGate','accessGateSub']
 .forEach((id) => { el[id] = $(id); });

const pad = (n, l = 2) => String(Math.trunc(Math.abs(n))).padStart(l, '0');
const signed = (n) => (n < 0 ? '-' : '+') + pad(Math.abs(Math.round(n)));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const nowTime = () => { const d = new Date(); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
const delay = (ms) => new Promise((r) => setTimeout(r, ms));

const state = {
  sound: true, audioCtx: null, stream: null, live: false, starting: false,
  mesh: false, god: false, subject: false, lock: 0, box: null, lastSeen: 0,
  lockSince: 0, frames: 0, fps: 0, procMs: 8.2, energy: 0, velX: 0, velY: 0,
  uptimeStart: 0, portraitAt: 0, teleAt: 0, statsAt: 0, exprIdx: 0, blink: 15,
  nodeLinked: false, nodeMissLogged: false, nodeHighAt: 0, nodeSeen: new Set(),
  relevantClass: false, godUntil: 0, lastResetDay: '',
  faceMode: false, faceData: null, faceBox: null, facePresent: false, lastFaceT: 0, facePrevC: null, adminUntil: 0,
};

function beep(freq = 880, dur = 0.07, vol = 0.04) {
  if (!state.sound) return;
  try {
    if (!state.audioCtx) state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const ctx = state.audioCtx;
    if (ctx.state === 'suspended') ctx.resume();
    const osc = ctx.createOscillator(), gain = ctx.createGain();
    osc.type = 'sine'; osc.frequency.value = freq;
    gain.gain.setValueAtTime(vol, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + dur);
    osc.connect(gain).connect(ctx.destination);
    osc.start(); osc.stop(ctx.currentTime + dur);
  } catch (e) { /* ses opsiyonel */ }
}
const beepDouble = () => { beep(1180, 0.09, 0.05); setTimeout(() => beep(1560, 0.12, 0.05), 130); };

function log(msg) {
  const row = document.createElement('div');
  row.textContent = `[${nowTime()}] ${msg}`;
  el.logBody.appendChild(row);
  while (el.logBody.children.length > 140) el.logBody.firstChild.remove();
  el.logBody.scrollTop = el.logBody.scrollHeight;
}

function tickClocks() {
  const d = new Date(), ms = d.getMilliseconds();
  const hms = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  el.bootClock.textContent = hms;
  el.clockTime.textContent = hms;
  el.clockMs.textContent = '.' + String(ms).padStart(3, '0');
  el.clockDate.textContent = d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' }).toUpperCase();
  el.timecode.textContent = `${hms}:${pad(ms / 40)}`;
  if (d.getHours() === 0 && d.getMinutes() === 0 && d.getSeconds() === 0) midnightReset();
  if (state.live && state.uptimeStart) {
    const s = Math.floor((Date.now() - state.uptimeStart) / 1000);
    let meta = `NODE 0x7F · UPTIME ${pad(s / 3600)}:${pad((s / 60) % 60)}:${pad(s % 60)}`;
    if (state.godUntil && state.godUntil > Date.now()) {
      const r = state.godUntil - Date.now();
      meta += ` · GOD ${pad(r / 3600000)}:${pad((r / 60000) % 60)}:${pad((r / 1000) % 60)}`;
    } else if (state.godUntil && state.godUntil <= Date.now()) {
      state.godUntil = 0;
      if (state.god) {
        state.god = false;
        setSwitch(el.godToggle, false);
        log('GOD MODE EXPIRED · ADMIN ACCESS REVOKED');
        if (state.subject) applySubjectUI(state.relevantClass);
      }
    }
    el.logMeta.textContent = meta;
  }
}
setInterval(tickClocks, 47);
tickClocks();

function bootRow(tag, text) {
  const row = document.createElement('div');
  row.className = 'row';
  row.innerHTML = `<span class="tag">${tag}</span><span>${text}</span><span class="status wait">…</span>`;
  el.bootLog.appendChild(row);
  requestAnimationFrame(() => row.classList.add('in'));
  return row.querySelector('.status');
}
function bootProgress(pct) { el.bootProgressBar.style.width = pct + '%'; }
document.querySelectorAll('#bootLines p').forEach((p, i) => {
  setTimeout(() => p.classList.add('in'), 450 + i * 230);
});

async function listCameras(selectedId) {
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const cams = devices.filter((d) => d.kind === 'videoinput');
    el.cameraSelect.innerHTML = '';
    cams.forEach((cam, i) => {
      const opt = document.createElement('option');
      opt.value = cam.deviceId;
      opt.textContent = cam.label || `CAM ${pad(i + 1, 2)}`;
      el.cameraSelect.appendChild(opt);
    });
    if (selectedId) el.cameraSelect.value = selectedId;
  } catch (e) { /* kamera listesi opsiyonel */ }
}

async function getFeed(deviceId) {
  const constraints = { video: deviceId ? { deviceId: { exact: deviceId }, width: { ideal: 1280 } } : { width: { ideal: 1280 } }, audio: false };
  return navigator.mediaDevices.getUserMedia(constraints);
}

async function attachFeed(stream) {
  if (state.stream) state.stream.getTracks().forEach((t) => t.stop());
  state.stream = stream;
  el.video.srcObject = stream;
  await el.video.play().catch(() => {});
  const track = stream.getVideoTracks()[0];
  const settings = track ? track.getSettings() : {};
  el.feedRes.textContent = settings.width ? `${settings.width}×${settings.height}` : '—';
  state.box = null; state.lock = 0; state.lockSince = 0;
  prevGray = null;
  return settings.deviceId || '';
}

async function probeNodeFace() {
  const deadline = Date.now() + 30000;
  let last = null;
  let fails = 0;
  while (Date.now() < deadline) {
    try {
      const res = await fetch('http://127.0.0.1:8798/api/face', { cache: 'no-store', signal: AbortSignal.timeout(2500) });
      fails = 0;
      if (res.ok) {
        last = await res.json();
        if (last.available) return last;
        if (last.reason && last.reason !== 'baslatilmadi') return last;
      }
    } catch (e) {
      if (++fails >= 3) break;
    }
    await delay(700);
  }
  return last;
}

async function startFeed(deviceId) {
  if (state.starting || state.live) return;
  state.starting = true;
  el.bootError.hidden = true;
  el.boot.classList.add('is-starting');
  el.bootTerminal.hidden = false;
  el.bootLog.innerHTML = '';
  bootProgress(4);
  const nodeFaceP = probeNodeFace();
  const r1 = bootRow('OPTIC', 'Kamera sinyali alınıyor');
  await delay(650);
  r1.textContent = 'OK'; r1.className = 'status';
  bootProgress(38);
  const nodeFace = await nodeFaceP;
  if (nodeFace && nodeFace.available) {
    state.faceMode = true;
    const r2 = bootRow('NODE', 'Yüz telemetrisi · FACE NODE');
    await delay(450);
    r2.textContent = 'OK'; r2.className = 'status';
    bootProgress(72);
    const r3 = bootRow('SENSOR', '478 nokta kalibrasyonu');
    await delay(450);
    r3.textContent = 'OK'; r3.className = 'status';
    bootProgress(100);
    el.videoFeed.crossOrigin = 'anonymous';
    el.videoFeed.src = 'http://127.0.0.1:8798/api/feed';
    el.videoFeed.hidden = false;
    el.video.hidden = true;
    el.feedRes.textContent = 'NODE CAM';
    await listCameras('');
    log('FACE NODE LINKED · MEDIAPIPE FACE LANDMARKER');
    await delay(300);
    enterConsole();
    state.starting = false;
    return;
  }
  state.faceMode = false;
  const streamPromise = getFeed(deviceId);
  const r2 = bootRow('SENSOR', '478 nokta kalibrasyonu');
  await delay(700);
  r2.textContent = 'OK'; r2.className = 'status';
  bootProgress(72);
  const r3 = bootRow('NODE', 'Yerel işlem motoru hazır');
  let stream, deviceErr = null;
  try { stream = await streamPromise; } catch (err) { deviceErr = err; }
  await delay(420);
  if (deviceErr) {
    r3.textContent = 'ERR'; r3.className = 'status err';
    bootProgress(100);
    let msg = 'Kamera açılamadı. Cihazın ve tarayıcı izninin hazır olduğundan emin ol.';
    if (deviceErr.name === 'NotAllowedError') msg = 'Kamera izni reddedildi. Tarayıcı adres çubuğundaki kamera simgesinden izni açıp tekrar dene.';
    if (deviceErr.name === 'NotFoundError' || deviceErr.name === 'OverconstrainedError') msg = 'Kullanılabilir kamera bulunamadı. Bir kamera bağlayıp tekrar dene.';
    el.bootErrorMsg.textContent = msg;
    el.bootError.hidden = false;
    log('OPTICAL INPUT FAILED — ' + deviceErr.name);
    state.starting = false;
    return;
  }
  r3.textContent = 'OK'; r3.className = 'status';
  bootProgress(100);
  const currentDevice = await attachFeed(stream);
  await listCameras(currentDevice);
  await delay(380);
  enterConsole();
  state.starting = false;
}

function enterConsole() {
  state.live = true;
  state.uptimeStart = Date.now();
  el.boot.classList.add('is-gone');
  el.boot.setAttribute('aria-hidden', 'true');
  el.app.classList.add('is-live');
  el.app.setAttribute('aria-hidden', 'false');
  el.stage.classList.add('mirror');
  el.statusDot.className = 'status-dot wait';
  el.statusText.textContent = 'SEARCHING';
  el.feedNote.textContent = 'SEARCHING FOR SUBJECT';
  fitCanvas();
  log('OPTICAL INPUT ESTABLISHED · CAM 01');
  log('LOCAL PROCESSING ENGINE ONLINE · 478 POINTS');
  log('AWAITING SUBJECT IN FRAME');
  beep(880, 0.08, 0.04);
  pollNode();
  setInterval(pollNode, 3000);
  if (state.faceMode) { pollFace(); setInterval(pollFace, 150); }
  requestAnimationFrame(frameLoop);
}

const AW = 160, AH = 120;
const actx = document.createElement('canvas');
actx.width = AW; actx.height = AH;
const actxCtx = actx.getContext('2d', { willReadFrequently: true });
let prevGray = null;
const smoothBox = { x0: 0.3, y0: 0.15, x1: 0.7, y1: 0.75 };

function analyze() {
  const t0 = performance.now();
  const v = el.video;
  if (!v.videoWidth) return;
  actxCtx.drawImage(v, 0, 0, AW, AH);
  const data = actxCtx.getImageData(0, 0, AW, AH).data;
  const gray = new Uint8ClampedArray(AW * AH);
  for (let i = 0, p = 0; i < data.length; i += 4, p++) {
    gray[p] = (data[i] * 77 + data[i + 1] * 150 + data[i + 2] * 29) >> 8;
  }
  if (prevGray) {
    let sx = 0, sy = 0, count = 0, total = 0;
    let minX = AW, minY = AH, maxX = 0, maxY = 0;
    for (let y = 0; y < AH; y++) {
      for (let x = 0; x < AW; x++) {
        const p = y * AW + x;
        total++;
        if (Math.abs(gray[p] - prevGray[p]) > 20) {
          sx += x; sy += y; count++;
          if (x < minX) minX = x; if (x > maxX) maxX = x;
          if (y < minY) minY = y; if (y > maxY) maxY = y;
        }
      }
    }
    state.energy = count / total;
    if (count > 60) {
      const cx = sx / count / AW, cy = sy / count / AH;
      let x0 = minX / AW, x1 = maxX / AW, y0 = minY / AH, y1 = maxY / AH;
      const pw = (x1 - x0) * 0.45 + 0.05, ph = (y1 - y0) * 0.35 + 0.06;
      x0 = clamp(x0 - pw, 0, 1); x1 = clamp(x1 + pw, 0, 1);
      y0 = clamp(y0 - ph, 0, 1); y1 = clamp(y1 + ph, 0, 1);
      if (x1 - x0 < 0.16) { const mid = (x0 + x1) / 2; x0 = clamp(mid - 0.08, 0, 1); x1 = clamp(mid + 0.08, 0, 1); }
      if (y1 - y0 < 0.22) { const mid = (y0 + y1) / 2; y0 = clamp(mid - 0.11, 0, 1); y1 = clamp(mid + 0.11, 0, 1); }
      if (!state.box) { smoothBox.x0 = x0; smoothBox.y0 = y0; smoothBox.x1 = x1; smoothBox.y1 = y1; state.box = { ...smoothBox }; }
      const lerp = 0.2;
      smoothBox.x0 += (x0 - smoothBox.x0) * lerp;
      smoothBox.y0 += (y0 - smoothBox.y0) * lerp;
      smoothBox.x1 += (x1 - smoothBox.x1) * lerp;
      smoothBox.y1 += (y1 - smoothBox.y1) * lerp;
      state.box = { ...smoothBox };
      state.velX = state.velX * 0.8 + ((cx - (smoothBox.x0 + smoothBox.x1) / 2)) * 0.2;
      state.velY = state.velY * 0.8 + ((cy - (smoothBox.y0 + smoothBox.y1) / 2)) * 0.2;
      state.lastSeen = performance.now();
    }
  }
  prevGray = gray;
  const ms = performance.now() - t0;
  state.procMs = state.procMs * 0.9 + ms * 0.1;
}

function fitCanvas() {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = el.overlay.clientWidth, h = el.overlay.clientHeight;
  if (!w || !h) return;
  const tw = Math.round(w * dpr), th = Math.round(h * dpr);
  if (el.overlay.width !== tw || el.overlay.height !== th) {
    el.overlay.width = tw; el.overlay.height = th;
  }
}

function srcSize() {
  const src = state.faceMode ? el.videoFeed : el.video;
  return { vw: src.naturalWidth || src.videoWidth || 640, vh: src.naturalHeight || src.videoHeight || 480 };
}

function mapBox(box, cw, ch) {
  const { vw, vh } = srcSize();
  const s = Math.max(cw / vw, ch / vh);
  const ox = (cw - vw * s) / 2, oy = (ch - vh * s) / 2;
  let left = box.x0 * vw * s + ox, right = box.x1 * vw * s + ox;
  const top = box.y0 * vh * s + oy, bottom = box.y1 * vh * s + oy;
  const tmp = left; left = cw - right; right = cw - tmp;
  return { left, right, top, bottom };
}

function cornerBracket(ctx, x, y, w, h, len, flipX, flipY) {
  ctx.beginPath();
  ctx.moveTo(x + (flipX ? -len : len), y); ctx.lineTo(x, y); ctx.lineTo(x, y + (flipY ? -len : len));
  ctx.moveTo(x + w + (flipX ? len : -len), y); ctx.lineTo(x + w, y); ctx.lineTo(x + w, y + (flipY ? -len : len));
  ctx.moveTo(x + (flipX ? -len : len), y + h); ctx.lineTo(x, y + h); ctx.lineTo(x, y + h + (flipY ? len : -len));
  ctx.moveTo(x + w + (flipX ? len : -len), y + h); ctx.lineTo(x + w, y + h); ctx.lineTo(x + w, y + h + (flipY ? len : -len));
  ctx.stroke();
}

function drawMesh(ctx, b, colA) {
  const cols = 14, rows = 17;
  ctx.fillStyle = colA + '.55)';
  const cx = (b.left + b.right) / 2, cy = (b.top + b.bottom) / 2;
  const rx = (b.right - b.left) / 2, ry = (b.bottom - b.top) / 2;
  ctx.beginPath();
  ctx.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2);
  ctx.strokeStyle = colA + '.28)';
  ctx.lineWidth = 1;
  ctx.stroke();
  for (let r = 0; r <= rows; r++) {
    for (let c = 0; c <= cols; c++) {
      if ((r * cols + c) % 3 !== 0) continue;
      const x = b.left + (b.right - b.left) * (c / cols);
      const y = b.top + (b.bottom - b.top) * (r / rows);
      const nx = (x - cx) / (rx || 1), ny = (y - cy) / (ry || 1);
      if (nx * nx + ny * ny > 1) continue;
      ctx.fillRect(x - 1, y - 1, 2, 2);
    }
  }
}

function mapPoint(fx, fy, cw, ch) {
  const { vw, vh } = srcSize();
  const s = Math.max(cw / vw, ch / vh);
  const ox = (cw - vw * s) / 2, oy = (ch - vh * s) / 2;
  return [cw - (fx * vw * s + ox), fy * vh * s + oy];
}

function drawOverlay(now) {
  fitCanvas();
  const ctx = el.overlay.getContext('2d');
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const cw = el.overlay.clientWidth, ch = el.overlay.clientHeight;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cw, ch);
  const faceLive = state.faceMode && state.facePresent && state.faceBox && (performance.now() - state.lastFaceT < 800);
  const locked = faceLive || (!state.faceMode && state.lock > 30 && state.box);
  const srcBox = faceLive ? state.faceBox : state.box;
  ctx.lineWidth = 1.5;
  if (locked) {
    const f0 = faceLive && state.faceData ? (state.faceData.faces[0] || null) : null;
    const kind = f0 ? ((f0.role === 'ADMIN' || performance.now() < (state.adminUntil || 0)) ? 'admin' : 'unknown') : (state.relevantClass ? 'relevant' : 'subject');
    const colA = kind === 'admin' ? 'rgba(255,255,255,' : kind === 'relevant' ? 'rgba(205,205,205,' : kind === 'unknown' ? 'rgba(125,125,125,' : 'rgba(165,165,165,';
    ctx.strokeStyle = colA + '.92)';
    const b = mapBox(srcBox, cw, ch);
    const w = b.right - b.left, h = b.bottom - b.top;
    cornerBracket(ctx, b.left, b.top, w, h, 16, false, false);
    const cx = b.left + w / 2, cy = b.top + h / 2;
    ctx.beginPath();
    ctx.moveTo(cx - 7, cy); ctx.lineTo(cx + 7, cy);
    ctx.moveTo(cx, cy - 7); ctx.lineTo(cx, cy + 7);
    ctx.stroke();
    if (state.mesh) {
      if (faceLive && state.faceData && state.faceData.landmarks && state.faceData.landmarks.length) {
        ctx.fillStyle = colA + '.75)';
        for (const [lx, ly] of state.faceData.landmarks) {
          const [px, py] = mapPoint(lx, ly, cw, ch);
          ctx.fillRect(px - 1, py - 1, 2, 2);
        }
      } else drawMesh(ctx, b, colA);
    }
    const name = (el.subjectName.value || '').trim().toUpperCase() || (f0 ? ((f0.role === 'ADMIN' || performance.now() < (state.adminUntil || 0)) ? 'ADMIN' : 'UNKNOWN') : 'SUBJECT 01');
    ctx.font = '10px "IBM Plex Mono", monospace';
    ctx.fillStyle = colA + '.95)';
    const tag = kind.toUpperCase();
    const lockPct = faceLive ? 97 : Math.round(state.lock);
    const label = `${name} · LOCK ${lockPct}% · ${tag}`;
    const tw = ctx.measureText(label).width;
    ctx.fillText(label, clamp(b.left, 4, cw - tw - 4), Math.max(14, b.top - 8));
  } else {
    const pulse = 60 + Math.sin(now / 500) * 8;
    const cx = cw / 2, cy = ch / 2;
    ctx.strokeStyle = 'rgba(255,255,255,.35)';
    ctx.beginPath();
    ctx.arc(cx, cy, pulse, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(cx - pulse - 14, cy); ctx.lineTo(cx - pulse + 12, cy);
    ctx.moveTo(cx + pulse - 12, cy); ctx.lineTo(cx + pulse + 14, cy);
    ctx.moveTo(cx, cy - pulse - 14); ctx.lineTo(cx, cy - pulse + 12);
    ctx.moveTo(cx, cy + pulse - 12); ctx.lineTo(cx, cy + pulse + 14);
    ctx.stroke();
  }
  el.feedEmpty.hidden = locked;
}

function updateTelemetry(now) {
  if (now - state.teleAt < 150) return;
  state.teleAt = now;
  const faceLive = state.faceMode && state.facePresent && (performance.now() - state.lastFaceT < 800);
  const f = faceLive && state.faceData ? (state.faceData.faces[0] || null) : null;
  const locked = faceLive || (!state.faceMode && state.lock > 45 && state.box);
  if (f) {
    el.headPose.textContent = `Y ${signed(f.yaw)}° / P ${signed(f.pitch)}°`;
    el.ocular.textContent = f.gaze || '—';
    el.expression.textContent = f.expression || '—';
    el.blinkRate.textContent = `${f.blink_rate}/DK`;
  } else {
    el.headPose.textContent = '— / —';
    el.ocular.textContent = '—';
    el.expression.textContent = '—';
    el.blinkRate.textContent = '—';
  }
  const adminHere = state.faceMode ? (performance.now() < (state.adminUntil || 0) && (faceLive || performance.now() - state.lastFaceT < 2500)) : false;
  const gated = state.faceMode && !adminHere;
  el.accessGate.hidden = !gated;
  el.accessGateSub.textContent = (f && f.role === 'UNKNOWN') ? 'UNKNOWN SUBJECT — ADMIN REQUIRED' : (f && f.role === 'ENROLLING') ? 'ADMIN ENROLLMENT IN PROGRESS' : 'ADMIN FACE REQUIRED';
  el.subjectName.disabled = gated;
  el.motionState.textContent = state.energy > 0.012 ? 'MOVEMENT' : 'STABLE';
  const lockVal = faceLive ? 97 : Math.round(state.lock);
  el.lockBar.style.width = lockVal + '%';
  el.lockValue.textContent = lockVal + '%';
  if (locked && el.statusText.textContent === 'SEARCHING') {
    el.statusText.textContent = 'TRACKING';
    el.statusDot.className = 'status-dot ok';
    el.feedNote.textContent = 'TRACKING SUBJECT 01';
    log('SUBJECT LOCK ACQUIRED · 478 POINTS');
    beep(1040, 0.07, 0.04);
  }
}

function updateStats(now) {
  if (!state.statsAt) { state.statsAt = now; state.frames = 0; return; } // ilk karede sahte FPS uretme
  if (now - state.statsAt < 500) return;
  const dt = now - state.statsAt;
  state.statsAt = now;
  if (dt > 0) state.fps = Math.round((state.frames * 1000) / dt);
  state.frames = 0;
  el.feedFps.textContent = state.fps ? `${state.fps} FPS` : '— FPS';
  el.inferValue.textContent = `${state.procMs.toFixed(1)} MS`;
  el.signalValue.textContent = state.fps ? Math.round(clamp(state.fps / 30, 0, 1) * 100) + '%' : '—';
  // Yuz dugumu modunda hareket kutusu (state.box) hic olusmaz; takip edilen
  // yuzu de "SUBJECTS" sayacina yansit.
  const faceLive = state.faceMode && state.facePresent && (performance.now() - state.lastFaceT < 800);
  el.trackCount.textContent = pad(faceLive || (state.lock > 45 && state.box) ? 1 : 0);
}

function applySubjectUI(relevant) {
  if (relevant) {
    el.classChip.textContent = 'RELEVANT';
    el.classChip.classList.add('chip-amber');
    el.numberNote.textContent = 'RELEVANT — THREAT FILE OPEN';
    el.subjectStatus.textContent = 'FLAGGED';
  } else {
    el.classChip.textContent = 'IRRELEVANT';
    el.classChip.classList.remove('chip-amber');
    el.numberNote.textContent = 'IRRELEVANT — NO ACTION REQUIRED';
    el.subjectStatus.textContent = 'UNRESOLVED';
  }
}

function midnightReset() {
  const dayKey = new Date().toDateString();
  if (state.lastResetDay === dayKey) return;
  state.lastResetDay = dayKey;
  state.subject = false;
  state.relevantClass = false;
  state.pendingRelevant = false;
  el.poiNumber.textContent = '—';
  el.poiNumber.dataset.state = 'waiting';
  el.numberNote.textContent = 'AWAITING TRANSMISSION';
  el.classChip.textContent = 'IRRELEVANT';
  el.classChip.classList.remove('chip-amber');
  el.subjectStatus.textContent = 'UNRESOLVED';
  el.firstSeen.textContent = '—';
  el.caseId.textContent = 'CASE —';
  el.subjectCount.textContent = '0 SUBJECTS';
  el.callout.hidden = true;
  log('MIDNIGHT · DAY RESET INITIATED');
  log('IRRELEVANT LIST PURGED · EPHEMERAL MEMORY WIPED');
  log('CORE PROGRAM INTACT · AWAITING NEW SUBJECTS');
  beep(440, 0.15, 0.05);
  setTimeout(() => beep(660, 0.12, 0.04), 160);
  if (state.live) {
    el.statusText.textContent = state.lock > 30 ? 'TRACKING' : 'SEARCHING';
    el.statusDot.className = 'status-dot wait';
    el.feedNote.textContent = 'DAY RESET COMPLETE';
  }
}

let _calloutTimer = 0;
function openCase(relevant, f) {
  state.subject = true;
  state.relevantClass = relevant;
  const d = new Date();
  const trackId = (f && f.track_id) || 'TRK-----';
  el.caseId.textContent = `CASE ${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(Math.floor(Math.random() * 90) + 10)}`;
  if (el.firstSeen.textContent === '—') el.firstSeen.textContent = (f && f.first_seen) ? f.first_seen.slice(11, 19) : nowTime();
  el.subjectCount.textContent = '1 SUBJECT';
  el.poiNumber.textContent = trackId;
  el.poiNumber.dataset.state = 'live';
  el.calloutNumber.textContent = trackId;
  el.calloutTime.textContent = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  el.callout.hidden = false;
  applySubjectUI(relevant);
  log(`CASE OPENED · ${trackId} · ${relevant ? 'RELEVANT' : 'PRESENT'}`);
  if (relevant) log('ANOMALY CORRELATION · FILE FLAGGED');
  beep(relevant ? 1180 : 880, 0.09, 0.045);
  clearTimeout(_calloutTimer); // yeni dosya eskisinin zamanlayicisiyla erken kapanmasin
  _calloutTimer = setTimeout(() => { el.callout.hidden = true; }, 9000);
}

function escalateCase() {
  if (!state.subject || state.relevantClass) return;
  state.relevantClass = true;
  applySubjectUI(true);
  log('CASE ESCALATED · RELEVANT · ANOMALY CORRELATION');
  beepDouble();
}

function onFaceArrive(f) {
  if (f.role === 'ENROLLING') {
    log('ADMIN ENROLLMENT IN PROGRESS · HOLD STILL');
  } else if (f.role === 'ADMIN') {
    if (f.just_enrolled) log('ADMIN ENROLLED · FIRST FACE REGISTERED');
    const relevant = state.god || (Date.now() - state.nodeHighAt < 30000);
    openCase(relevant, f);
  } else {
    log('UNKNOWN FACE DETECTED · ACCESS DENIED');
    beep(220, 0.15, 0.05);
  }
}

let _facePolling = false;
async function pollFace() {
  if (_facePolling) return; // 150 ms aralikta ust uste istek birikmesin
  _facePolling = true;
  try {
    const res = await fetch('http://127.0.0.1:8798/api/face', { cache: 'no-store', signal: AbortSignal.timeout(4000) });
    if (!res.ok) return;
    const d = await res.json();
    state.faceData = d;
    const f = (d.faces && d.faces[0]) || null;
    const now = performance.now();
    if (f) {
      if (f.role === 'ADMIN') state.adminUntil = performance.now() + 5000;
      state.faceBox = { x0: f.x, y0: f.y, x1: f.x + f.w, y1: f.y + f.h };
      state.lastFaceT = now;
      const cx = f.x + f.w / 2, cy = f.y + f.h / 2;
      if (state.facePrevC) {
        state.energy = clamp(Math.hypot(cx - state.facePrevC[0], cy - state.facePrevC[1]) * 10, 0, 1);
      }
      state.facePrevC = [cx, cy];
      if (!state.facePresent) {
        state.facePresent = true;
        onFaceArrive(f);
      }
    } else if (state.facePresent && now - state.lastFaceT > 1200) {
      state.facePresent = false;
      state.facePrevC = null;
      log('SUBJECT LEFT FRAME');
    }
  } catch (e) {
    // node yanit vermiyorsa eski "yuz var" durumunu takili birakma
    if (state.facePresent && performance.now() - state.lastFaceT > 1200) {
      state.facePresent = false;
      state.facePrevC = null;
    }
  } finally {
    _facePolling = false;
  }
}

let _stateCache = { t: 0, p: null };
async function fetchState() {
  // /api/state tek uc nokta: pollNode ve kontrol paneli ayni onbellegi paylasir (2 sn).
  const now = Date.now();
  if (_stateCache.p && now - _stateCache.t < 2000) return _stateCache.p;
  const r = await fetch('http://127.0.0.1:8798/api/state', { cache: 'no-store', signal: AbortSignal.timeout(4000) });
  if (!r.ok) throw new Error('http ' + r.status);
  _stateCache = { t: now, p: await r.json() };
  return _stateCache.p;
}

async function pollNode() {
  let data = null;
  try {
    data = await fetchState();
  } catch (e) { data = null; }
  if (!data || !data.ready) {
    if (state.live && !state.nodeMissLogged) {
      state.nodeMissLogged = true;
      log(state.nodeLinked ? 'NODE LINK LOST · TELEMETRY RETRYING' : 'NODE UNREACHABLE · TELEMETRY RETRYING');
    }
    if (data) state.nodeLinked = false;
    return;
  }
  state.nodeMissLogged = false;
  const s = data.summary || {};
  if (!state.nodeLinked) {
    state.nodeLinked = true;
    log(`NODE LINK ESTABLISHED · ${s.proc_count || '?'} PROC · ${s.listen || '?'} LISTEN · ${s.public_remotes || 0} PUBLIC REMOTE`);
    beep(740, 0.06, 0.035);
  }
  for (const ev of data.events || []) {
    const key = `${ev.t}|${ev.title}`;
    if (state.nodeSeen.has(key)) continue;
    state.nodeSeen.add(key);
    if (state.nodeSeen.size > 400) state.nodeSeen.clear();
    const sev = (ev.severity || 'info').toUpperCase();
    log(`[${sev}] ${ev.title}`);
    if (ev.severity === 'high' || ev.severity === 'critical') {
      state.nodeHighAt = Date.now();
      escalateCase();
    }
  }
}

function frameLoop(now) {
  // Dongu her zaman devam eder: kamera degisimi gibi kisa state.live=false
  // araliklarinda durursa bir daha hic yeniden baslamazdi.
  requestAnimationFrame(frameLoop);
  if (!state.live) return;
  if (!state.faceMode) analyze();
  state.frames++;
  const fresh = now - state.lastSeen < 2600;
  const target = fresh && state.box ? clamp(66 + (1 - state.energy) * 28, 0, 97) : 0;
  state.lock += (target - state.lock) * 0.035;
  if (state.lock < 0.5) state.lock = 0;
  drawOverlay(now);
  updateTelemetry(now);
  updateStats(now);
}

function setSwitch(elm, on) { elm.setAttribute('aria-checked', String(on)); }

el.meshToggle.addEventListener('click', () => {
  state.mesh = !state.mesh;
  setSwitch(el.meshToggle, state.mesh);
  log(state.mesh ? 'MESH OVERLAY ENGAGED · 478 POINTS' : 'MESH OVERLAY DISENGAGED');
  beep(state.mesh ? 990 : 660, 0.06, 0.035);
});
el.scanToggle.addEventListener('click', () => {
  const on = el.scanToggle.getAttribute('aria-checked') !== 'true';
  setSwitch(el.scanToggle, on);
  el.stageScanlines.classList.toggle('is-off', !on);
  log(on ? 'SCANLINES ON' : 'SCANLINES OFF');
});
el.godToggle.addEventListener('click', () => {
  if (state.faceMode) {
    const f0 = state.faceData && state.faceData.faces ? state.faceData.faces[0] : null;
    if (!f0 || f0.role !== 'ADMIN') {
      log('ACCESS DENIED · ADMIN REQUIRED');
      beep(220, 0.12, 0.05);
      return;
    }
  }
  state.god = !state.god;
  setSwitch(el.godToggle, state.god);
  if (state.god) {
    state.godUntil = Date.now() + 24 * 3600 * 1000;
    log('GOD MODE · ADMIN ACCESS GRANTED · 24:00:00');
    beepDouble();
    if (state.subject) applySubjectUI(true);
    else log('GOD MODE · NEXT SUBJECT WILL BE FLAGGED RELEVANT');
  } else {
    state.godUntil = 0;
    log('GOD MODE DISENGAGED · STANDARD PROTOCOL');
    beep(780, 0.09, 0.04);
    if (state.subject) applySubjectUI(state.relevantClass);
  }
});
el.soundBtn.addEventListener('click', () => {
  state.sound = !state.sound;
  el.soundBtn.setAttribute('aria-pressed', String(state.sound));
  el.soundBtn.setAttribute('aria-label', state.sound ? 'Sesi kapat' : 'Sesi aç');
  if (state.sound) beep(990, 0.06, 0.04);
});
el.cameraSelect.addEventListener('change', async () => {
  if (state.faceMode) return;
  const id = el.cameraSelect.value;
  if (!id || !state.live) return;
  log('CAMERA SWITCH REQUESTED');
  try {
    const wasLive = state.live;
    state.live = false;
    const stream = await getFeed(id);
    const cur = await attachFeed(stream);
    await listCameras(cur);
    state.live = wasLive;
    log('CAMERA SWITCH COMPLETE · OPTICAL INPUT RENEWED');
    beep(920, 0.07, 0.04);
  } catch (err) {
    state.live = true;
    log('CAMERA SWITCH FAILED — ' + err.name);
  }
});
el.subjectName.addEventListener('input', () => {
  el.subjectName.value = el.subjectName.value.toUpperCase().slice(0, 26);
});

document.addEventListener('keydown', (e) => {
  if (!state.live) return; // konsol acilmadan kisayollar (ozellikle G) calismasin
  const tag = (e.target.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
  const k = e.key.toLowerCase();
  if (k === 'm') el.meshToggle.click();
  else if (k === 'l') el.scanToggle.click();
  else if (k === 'g') el.godToggle.click();
});

el.startBtn.addEventListener('click', () => { beep(880, 0.06, 0.04); startFeed(); });
el.retryBtn.addEventListener('click', () => { beep(880, 0.06, 0.04); startFeed(el.cameraSelect.value || undefined); });
window.addEventListener('resize', fitCanvas);
window.__machine = { state, midnightReset, openCase };


// ==================== VESPER CONTROL LAYER (v0.2) ====================
(function(){
  const api = 'http://127.0.0.1:8798';
  function isAdminFace(){
    const f0 = state.faceData && state.faceData.faces ? state.faceData.faces[0] : null;
    return !!(f0 && f0.role === 'ADMIN') || (performance.now() < (state.adminUntil||0)) || !!state.god;
  }
  async function jget(path){
    const r = await fetch(api+path,{cache:'no-store', signal:AbortSignal.timeout(4000)});
    return await r.json();
  }
  async function jpost(path, body){
    const r = await fetch(api+path,{method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body||{}), signal:AbortSignal.timeout(6000)});
    return await r.json();
  }
  const clean = (v)=>String(v==null?'':v).replace(/[<>&]/g,''); // innerHTML'e giren node metinleri

  const panel = document.createElement('section');
  panel.id = 'vesper-control';
  panel.className = 'ctl-panel';
  panel.innerHTML = `
    <div class="ctl-head">
      <div class="ctl-title">MACHINE CONTROL // K0</div>
      <div class="ctl-btns">
        <button class="ctl-btn" id="vc-refresh">Yenile</button>
        <button class="ctl-btn warn" id="vc-elev">Admin Yukselt</button>
        <button class="ctl-btn" id="vc-auto">Autostart</button>
        <button class="ctl-btn" id="vc-hide">Gizle</button>
      </div>
    </div>
    <div class="ctl-status" id="vc-status">hazir...</div>
    <div class="ctl-row">
      <label><span>PID</span><input class="ctl-input" id="vc-pid" type="number" min="1"></label>
      <select class="ctl-select" id="vc-act">
        <option value="suspend">suspend</option>
        <option value="resume">resume</option>
        <option value="terminate">terminate</option>
        <option value="kill">kill</option>
        <option value="priority_low">priority_low</option>
        <option value="priority_normal">priority_normal</option>
        <option value="priority_high">priority_high</option>
      </select>
      <button class="ctl-btn danger" id="vc-run">Uygula</button>
    </div>
    <div class="ctl-list" id="vc-procs"></div>
    <div class="ctl-list" id="vc-susp"></div>
    <div class="ctl-audit" id="vc-audit"></div>
  `;
  document.body.appendChild(panel);
  const $ = (id)=>panel.querySelector('#'+id);
  const st = $('vc-status'), procs=$('vc-procs'), audit=$('vc-audit');
  $('vc-hide').onclick = ()=>{ panel.style.display='none'; const b=document.createElement('button'); b.textContent='CTRL'; b.className='ctl-reopen'; b.onclick=()=>{b.remove(); panel.style.display='block';}; document.body.appendChild(b); };
  $('vc-refresh').onclick = ()=>refresh();
  // LOG button
  const logBtn = document.createElement('button');
  logBtn.textContent = 'LOG';
  logBtn.className = 'ctl-btn';
  $('vc-refresh').after(logBtn);
  logBtn.onclick = async ()=>{
    try{
      const r = await jget('/api/log?limit=60');
      const lines = (r.lines||[]).slice(-30);
      audit.innerHTML = lines.length ? lines.map(l=>`<div>${String(l).replace(/[<>&]/g,'')}</div>`).join('') : '<div style="color:#567">log bos</div>';
      log('LOG gosterildi');
    }catch(e){ st.textContent='log hata: '+e.message; }
  };
  $('vc-auto').onclick = async ()=>{
    try{
      const cur = await jget('/api/autostart');
      const next = !cur.enabled;
      if(!confirm(next ? 'TheMachine Windows ile baslasin mi?' : 'TheMachine autostart kapatilsin mi?')) return;
      const r = await jpost('/api/autostart',{enabled: next});
      log('AUTOSTART ' + (r.enabled ? 'ON' : 'OFF'));
      st.textContent = 'autostart=' + (r.enabled ? 'ON' : 'OFF') + ' ' + (r.value||'');
      refresh();
    }catch(e){ st.textContent='autostart hata: '+e.message; }
  };
  $('vc-elev').onclick = async ()=>{
    try{
      const r = await jpost('/api/elevate',{});
      if(r.ok && r.already_admin) { log('ADMIN ALREADY ACTIVE'); st.textContent='zaten admin'; }
      else if(r.ok) { log('ELEVATION REQUESTED - UAC'); st.textContent='UAC istendi'; }
      else { log('ELEVATION ERROR - '+(r.error||'?')); st.textContent='hata: '+(r.error||'?'); }
    }catch(e){ st.textContent='erisim yok: '+e.message; }
  };
  $('vc-run').onclick = async ()=>{
    const pid = parseInt($('vc-pid').value||'0',10);
    const act = $('vc-act').value;
    if(!pid){ st.textContent='PID gerekli'; return; }
    if(!isAdminFace()){ st.textContent='ERISIM REDDI: ADMIN YUZU/GOD MODE GEREKLI'; log('ACTION DENIED - ADMIN REQUIRED'); beep(220,.12,.05); return; }
    if(act==='terminate' || act==='kill'){
      if(!confirm(`PID ${pid} icin ${act} uygulansin mi?`)) return;
    }
    try{
      const r = await jpost('/api/action',{pid, action:act});
      if(r.ok){ log(`ACTION OK ${act} pid=${pid} name=${r.name||''}`); st.textContent=`ok: ${act} ${pid} ${r.name||''}`; }
      else { log(`ACTION ERR ${act} pid=${pid} - ${r.error||'?'}`); st.textContent='hata: '+(r.error||'?'); }
      refresh();
    }catch(e){ st.textContent='erisim yok: '+e.message; }
  };

  function renderSuspended(list){
    const box = $('vc-susp');
    if (!box) return;
    box.innerHTML = (list || []).map(p => `<div class="ctl-proc">
        <span class="pid">${p.pid}</span>
        <span class="pname">${String(p.name || '?').replace(/[<>&]/g, '')}</span>
        <span class="pmetric">${p.t ? String(p.t).slice(11, 19) : ''}</span>
        <button class="ctl-mini" data-resume="${p.pid}">devam</button>
      </div>`).join('') || '<div class="ctl-status">askida surec yok</div>';
    box.querySelectorAll('button[data-resume]').forEach(btn => {
      btn.onclick = async () => {
        const pid = parseInt(btn.getAttribute('data-resume'), 10);
        try {
          const r = await jpost('/api/action', { pid, action: 'resume' });
          log((r.ok ? 'ACTION OK ' : 'ACTION ERR ') + 'resume pid=' + pid + (r.error ? ' ' + r.error : ''));
          refresh();
        } catch (e) { st.textContent = 'erisim yok: ' + e.message; }
      };
    });
  }

  function renderProcs(list){
    const top = (list||[]).slice().sort((a,b)=>(b.cpu||0)-(a.cpu||0)).slice(0,12);
    procs.innerHTML = top.map(p=>{
      const name = String(p.name||'?').replace(/[<>&]/g,'');
      return `<div class="ctl-proc">
        <span class="pid">${p.pid}</span>
        <span class="pname">${name}</span>
        <span class="pmetric">cpu ${(+p.cpu||0).toFixed(1)}</span>
        <span class="pmetric">mem ${((+p.mem_rss||0)/1048576).toFixed(0)}MB</span>
        <button class="ctl-mini" data-pid="${p.pid}" data-act="suspend">duraklat</button>
        <button class="ctl-mini" data-pid="${p.pid}" data-act="resume">sur</button>
        <button class="ctl-mini" data-pid="${p.pid}" data-act="priority_low">dusuk</button>
        <button class="ctl-mini" data-pid="${p.pid}" data-act="terminate">sonlandir</button>
      </div>`;
    }).join('') || '<div class="ctl-status">proses verisi yok</div>';
    procs.querySelectorAll('button[data-pid]').forEach(btn=>{
      btn.onclick = async ()=>{
        if(!isAdminFace()){ log('ACTION DENIED - ADMIN REQUIRED'); st.textContent='ERISIM REDDI: ADMIN YUZU/GOD MODE GEREKLI'; return; }
        const pid = parseInt(btn.getAttribute('data-pid'),10);
        const act = btn.getAttribute('data-act');
        if(act==='terminate' && !confirm(`PID ${pid} sonlandirilsin mi?`)) return;
        try{
          const r = await jpost('/api/action',{pid, action:act});
          log((r.ok?'ACTION OK ':'ACTION ERR ')+act+' pid='+pid+' '+(r.name||r.error||''));
          refresh();
        }catch(e){ st.textContent='erisim yok: '+e.message; }
      };
    });
  }

  async function refresh(){
    try{
      const s = await fetchState();
      const admin = s.admin || {};
      const etw = s.etw || {};
      const an = (s.anomalies || s.events || []).length; // /api/state "anomalies" vermez; events son olaylardir
      const fg = s.foreground || {};
      const fgTxt = fg.name ? `${fg.name} / ${String(fg.title||'').slice(0,28)}` : '-';
      const ver = s.version || '?'; const up = s.uptime_s!=null ? s.uptime_s+'s' : '?'; const rc = s.rules_count!=null ? s.rules_count : '?';
      const etwLast = etw.last_t ? String(etw.last_t).slice(11,19) : '-';
      const etwCount = etw.count!=null ? etw.count : 0;
      const k1 = s.k1 || {};
      const k1Last = k1.last_t ? String(k1.last_t).slice(11,19) : '-';
      const k1Count = k1.count!=null ? k1.count : 0;
      const k1Drop = k1.dropped!=null ? k1.dropped : 0;
      const face = ((await jget('/api/face').catch(() => ({}))).faces || [])[0] || null; // /api/state yuz verisi icermez
      const liveness = face && face.liveness ? (face.liveness.ok?'CANLI':'STATIK') : '-';
      const pose = face && face.match_pose ? face.match_pose : '-';
      const dist = face && face.match_dist!=null ? Number(face.match_dist).toFixed(3) : '-';
      st.textContent = `v=${ver} up=${up} | admin=${admin.is_admin?'EVET':'HAYIR'} | etw=${etw.available?'AKTIF':'KAPALI'} n=${etwCount} son=${etwLast} | k1=${k1.available?'AKTIF':'KAPALI'} n=${k1Count} d=${k1Drop} son=${k1Last} | face=${face?face.role:'YOK'} d=${dist} pose=${pose} live=${liveness} | rules=${rc} | olay=${an} | fg=${fgTxt}`;
      st.style.color = admin.is_admin ? '#7CFF7C' : '#ffdf7c';
      renderProcs(s.processes || []);
      renderSuspended(s.suspended || []);
      try{
        const a = await jget('/api/audit?limit=8');
        const items = (a.actions||[]).map(x=>`<div>${clean(String(x.t||'').slice(11,19))} ${clean(x.result)} ${clean(x.action)} pid=${clean(x.pid)} ${clean(x.name)}</div>`).join('');
        audit.innerHTML = items || '<div style="color:#567">audit bos</div>';
      }catch(_){ }
    }catch(e){
      st.textContent = 'node erisimi yok: '+e.message;
      st.style.color = '#ff9a9a';
    }
  }
  refresh();
  setInterval(refresh, 5000);
})();
