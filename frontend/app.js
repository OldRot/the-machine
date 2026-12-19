// THE MACHINE - operatör konsolu
// Tüm veriler yerel node API'sinden (127.0.0.1:8798) gelir. Uydurma yok:
// her alan bir uçtan okunur, okunamayan alan "–" gösterir.

const API = 'http://127.0.0.1:8798';
const $ = (id) => document.getElementById(id);

const el = {};
['boot','bootVersion','bootSteps','bootError','bootErrorMsg','startBtn','app','brandHost',
 'clockTime','clockDate','hVersion','mUp','mCpu','mRam','sVoice','sEtw','sK1',
 'sideHost','sideReady','sideVersion','sideUp','sideProc','sideConn',
 'sumLine','sayForm','sayInput','sayBtn','chat','kernelFilter','adminBox','adminLabel',
 'timelineTicks','timelineRange','eventList','actForm','actPid','actKind','actStatus','suspRow',
 'confirmRow','confirmText','confirmYes','confirmNo',
 'procTag','procBody','logBody','fRules','fLast','fK1']
  .forEach((id) => { el[id] = $(id); });

const state = { live: false, seenEvents: new Set(), tts: false, startedAt: '' };

const pad = (n, l = 2) => String(Math.trunc(Math.abs(n))).padStart(l, '0');
const esc = (s) => String(s ?? '').replace(/[<>&]/g, '');

// ------------------------------------------------------------------ http
async function jget(path) {
  const r = await fetch(API + path, { cache: 'no-store', signal: AbortSignal.timeout(4000) });
  if (!r.ok) throw new Error('http ' + r.status);
  return r.json();
}
async function jpost(path, body, timeoutMs = 6000) {
  const r = await fetch(API + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}), signal: AbortSignal.timeout(timeoutMs),
  });
  return r.json();
}

// ------------------------------------------------------------------ saat
function tickClock() {
  const d = new Date();
  el.clockTime.textContent = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  el.clockDate.textContent = d.toLocaleDateString('tr-TR', { day: '2-digit', month: 'short', year: 'numeric' });
}
setInterval(tickClock, 1000);
tickClock();

// ------------------------------------------------------------------ tema (açık / koyu)
const themeBtn = $('themeBtn');
let darkMode = document.documentElement.getAttribute('data-theme') === 'dark';
function applyTheme(dark) {
  if (dark) document.documentElement.setAttribute('data-theme', 'dark');
  else document.documentElement.removeAttribute('data-theme');
  if (themeBtn) themeBtn.textContent = dark ? 'AÇIK' : 'KOYU';
}
applyTheme(darkMode);
if (themeBtn) themeBtn.addEventListener('click', () => {
  darkMode = !darkMode;
  applyTheme(darkMode);
  try { localStorage.setItem('machine-theme', darkMode ? 'dark' : 'light'); } catch (e) {}
});

// ------------------------------------------------------------------ görünür olunca açılan bölümler
(function setupReveal() {
  const els = document.querySelectorAll('.sec, .scp-side-block, .scp-doc-title, .scp-notice');
  if (!('IntersectionObserver' in window)) { els.forEach((e) => e.classList.add('in')); return; }
  const io = new IntersectionObserver((entries) => {
    for (const en of entries) {
      if (en.isIntersecting) { en.target.classList.add('in'); io.unobserve(en.target); }
    }
  }, { threshold: 0.08 });
  els.forEach((e) => { e.classList.add('reveal'); io.observe(e); });
})();

// ------------------------------------------------------------------ boot
function bootRow(tag, text) {
  const row = document.createElement('div');
  row.className = 'bstep';
  row.innerHTML = `<span class="st">…</span><span class="tx"></span>`;
  row.querySelector('.tx').textContent = text;
  el.bootSteps.appendChild(row);
  const st = row.querySelector('.st');
  return {
    ok() { st.textContent = 'OK'; row.classList.add('ok'); },
    err(msg) { st.textContent = 'ERR'; row.classList.add('err'); row.querySelector('.tx').textContent = msg; },
  };
}

async function bootChecks() {
  el.bootSteps.innerHTML = '';
  el.bootError.hidden = true;
  el.startBtn.disabled = true;

  const rNode = bootRow('NODE', 'Node API 127.0.0.1:8798');
  try {
    const h = await jget('/health');
    el.bootVersion.textContent = 'v' + (h.version || '?');
    el.hVersion.textContent = 'v' + (h.version || '?');
    el.sideVersion.textContent = 'v' + (h.version || '?');
    rNode.ok();
  } catch (e) {
    rNode.err('node çalışmıyor (' + e.message + ') - serve.cmd ile başlat');
    el.bootErrorMsg.textContent = 'Node API erişilemiyor. Önce `serve.cmd` ya da `python machine_node.py serve` çalıştır.';
    el.bootError.hidden = false;
    el.startBtn.disabled = false;
    return false;
  }

  const rVoice = bootRow('SES', 'Ses motoru');
  try {
    const s = await jget('/api/speak');
    state.tts = !!s.available;
    if (s.available) rVoice.ok();
    else rVoice.err('kurulu değil');
  } catch (e) { rVoice.err(e.message); }

  el.startBtn.disabled = false;
  return true;
}

async function startConsole() {
  if (!(await bootChecks())) return;
  state.live = true;
  state.startedAt = `${pad(new Date().getHours())}:${pad(new Date().getMinutes())}`;
  el.boot.classList.add('is-gone');
  el.app.setAttribute('aria-hidden', 'false');
  setSensor(el.sVoice, state.tts);
  pollState();
  pollLog();
  setInterval(pollState, 2000);
  setInterval(pollLog, 5000);
}

// ------------------------------------------------------------------ rozetler
function setSensor(elm, on, warn = false) {
  if (!elm) return;
  elm.classList.toggle('on', !!on && !warn);
  elm.classList.toggle('warn', !!warn);
}

// ------------------------------------------------------------------ olaylar
function logEventLine(severity, title, kind = '') {
  const row = document.createElement('div');
  row.className = 'ev';
  row.dataset.kind = kind;
  const t = new Date();
  row.innerHTML = `<span class="t">${pad(t.getHours())}:${pad(t.getMinutes())}:${pad(t.getSeconds())}</span>` +
    `<span class="sev ${esc(severity)}">${esc(String(severity).toUpperCase())}</span><span class="m"></span>`;
  row.querySelector('.m').textContent = title;
  el.eventList.prepend(row);
  while (el.eventList.children.length > 60) el.eventList.lastChild.remove();
  applyFilter(row);
  timelineTick(severity);
  if (severity === 'critical') flashAlert();
}

function applyFilter(row) {
  const f = el.kernelFilter ? el.kernelFilter.value : '';
  row.style.display = (!f || row.dataset.kind === f) ? '' : 'none';
}

if (el.kernelFilter) el.kernelFilter.addEventListener('change', () => {
  for (const row of el.eventList.children) applyFilter(row);
});

function timelineTick(severity) {
  if (!el.timelineTicks) return;
  const i = document.createElement('i');
  i.style.height = ({ critical: 14, high: 11, medium: 8 }[severity] || 5) + 'px';
  el.timelineTicks.appendChild(i);
  while (el.timelineTicks.children.length > 120) el.timelineTicks.firstChild.remove();
}

function flashAlert() {
  document.body.classList.add('alert');
  setTimeout(() => document.body.classList.remove('alert'), 2200);
}

// ------------------------------------------------------------------ /api/state
async function pollState() {
  let data;
  try { data = await jget('/api/state'); }
  catch (e) { return; }
  const s = data.summary || {};
  const up = data.uptime_s || 0;
  const uptxt = `${pad(up / 3600)}:${pad((up / 60) % 60)}`;
  el.mCpu.textContent = s.cpu_pct != null ? '%' + Number(s.cpu_pct).toFixed(1) : '–';
  el.mRam.textContent = s.ram_pct != null ? '%' + Number(s.ram_pct).toFixed(1) : '–';
  el.mUp.textContent = uptxt;
  el.sideUp.textContent = uptxt;
  el.sideHost.textContent = s.host || '–';
  el.sideReady.textContent = data.ready ? 'hazır' : 'bekliyor';
  el.sideProc.textContent = data.proc_count ?? '–';
  el.sideConn.textContent = s.conn_count ?? '–';
  el.brandHost.textContent = (data.version ? 'v' + data.version : '') + (s.host ? ' · ' + s.host : '');
  if (data.version) { el.sideVersion.textContent = 'v' + data.version; el.hVersion.textContent = 'v' + data.version; }
  const adm = data.admin || {};
  if (el.adminLabel) {
    el.adminLabel.textContent = adm.is_admin ? 'ADMIN' : 'USER';
    el.adminBox.classList.toggle('user', !adm.is_admin);
  }
  if (el.timelineRange) {
    const d = new Date();
    el.timelineRange.textContent = `${state.startedAt || ''} → ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  el.sumLine.textContent =
    `CPU %${Number(s.cpu_pct ?? 0).toFixed(1)} · RAM %${Number(s.ram_pct ?? 0).toFixed(1)} · ` +
    `${data.proc_count ?? '?'} süreç · ${s.listen ?? '?'} dinleyici · ${s.public_remotes ?? 0} dış bağlantı`;

  const etw = data.etw || {};
  const k1 = data.k1 || {};
  setSensor(el.sEtw, etw.available);
  setSensor(el.sK1, k1.available);
  el.fK1.textContent = 'K1: ' + (k1.available ? 'aktif' : (k1.reason || 'kapalı')).slice(0, 70);
  el.fRules.textContent = data.rules_count ?? '–';
  el.procTag.textContent = (data.proc_count ?? '–') + ' süreç';
  renderProcs(data.processes || data.top || []);
  renderSuspended(data.suspended || []);
  for (const ev of data.events || []) {
    const key = `${ev.t}|${ev.title}`;
    if (state.seenEvents.has(key)) continue;
    state.seenEvents.add(key);
    if (state.seenEvents.size > 400) state.seenEvents.clear();
    const k = String(ev.kind || '');
    const kind = k.startsWith('k1_') ? 'k1' : k.startsWith('rule_') ? 'rule' : 'proc';
    logEventLine(ev.severity || 'info', ev.title || '', kind);
  }
}

function renderProcs(list) {
  el.procBody.innerHTML = '';
  for (const p of list.slice(0, 30)) {
    const tr = document.createElement('tr');
    const cpu = typeof p.cpu === 'number' ? p.cpu.toFixed(1) : (p.cpu ?? '–');
    tr.innerHTML = `<td>${p.pid}</td><td class="n"></td><td class="num">${cpu}</td><td class="num">${p.mem_mb ?? '–'} MB</td>`;
    tr.children[1].textContent = p.name || '?';
    tr.title = (p.exe || '') + (p.username ? ' · ' + p.username : '');
    tr.addEventListener('click', () => { el.actPid.value = p.pid; });
    el.procBody.appendChild(tr);
  }
}

function renderSuspended(list) {
  el.suspRow.innerHTML = '';
  if (!list.length) { el.suspRow.textContent = 'askıda süreç yok'; return; }
  for (const p of list) {
    const row = document.createElement('span');
    row.className = 'srow';
    const b = document.createElement('b'); b.textContent = p.pid;
    const n = document.createElement('span'); n.textContent = (p.name || '?') + ' · ' + String(p.t || '').slice(11, 19);
    const btn = document.createElement('button');
    btn.className = 'btn ghost'; btn.type = 'button'; btn.textContent = 'devam';
    btn.addEventListener('click', () => runAction(p.pid, 'resume'));
    row.append(b, n, btn);
    el.suspRow.appendChild(row);
  }
}

// ------------------------------------------------------------------ /api/log + /api/health
async function pollLog() {
  try {
    const r = await jget('/api/log?limit=60');
    const lines = (r.lines || []).slice(-16);
    el.logBody.innerHTML = '';
    for (const line of lines) {
      const div = document.createElement('div');
      div.className = 'logline';
      div.textContent = line;
      el.logBody.appendChild(div);
    }
    if (!lines.length) el.logBody.innerHTML = '<div class="logline">günlük boş</div>';
  } catch (e) { /* geçici hata */ }
  try {
    const h = await jget('/api/health');
    const la = h.last_action || {};
    el.fLast.textContent = la.action ? `${la.action} · pid ${la.pid ?? '?'}` : 'yok';
  } catch (e) { /* geçici hata */ }
}

// ------------------------------------------------------------------ aksiyon
async function runAction(pid, kind) {
  try {
    const r = await jpost('/api/action', { pid: Number(pid), action: kind });
    if (r.ok) showActStatus(`ok: ${kind} ${pid} ${r.name || ''}`, true);
    else showActStatus('hata: ' + (r.error || '?'), false);
    pollState();
  } catch (e) { showActStatus('erişim yok: ' + e.message, false); }
}

function showActStatus(msg, ok) {
  el.actStatus.hidden = false;
  el.actStatus.textContent = msg;
  el.actStatus.className = 'act-status ' + (ok ? 'ok' : 'err');
}

el.actForm.addEventListener('submit', (e) => {
  e.preventDefault();
  const pid = parseInt(el.actPid.value || '0', 10);
  if (!pid) { showActStatus('PID gerekli', false); return; }
  if (el.actKind.value === 'terminate' || el.actKind.value === 'kill') {
    // Dizi arayüzü gibi terminal içinde YES/NO onayı
    pendingAction = { pid, kind: el.actKind.value };
    el.confirmText.textContent = `${el.actKind.value} pid ${pid}?`;
    el.confirmRow.hidden = false;
    return;
  }
  runAction(pid, el.actKind.value);
});

let pendingAction = null;
el.confirmYes.addEventListener('click', () => {
  el.confirmRow.hidden = true;
  if (pendingAction) runAction(pendingAction.pid, pendingAction.kind);
  pendingAction = null;
});
el.confirmNo.addEventListener('click', () => {
  el.confirmRow.hidden = true;
  pendingAction = null;
});

// ------------------------------------------------------------------ ses / komut / sohbet
function addChat(who, text, cls = '') {
  const line = document.createElement('div');
  line.className = 'line';
  const w = document.createElement('span'); w.className = 'who'; w.textContent = who;
  const t = document.createElement('span'); t.className = 'what ' + cls; t.textContent = text;
  line.append(w, t);
  el.chat.appendChild(line);
  while (el.chat.children.length > 40) el.chat.firstChild.remove();
  el.chat.scrollTop = el.chat.scrollHeight;
  return t;
}

async function chatStream(text) {
  const r = await fetch(API + '/api/chat', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, stream: true, speak: true }),
    signal: AbortSignal.timeout(300000),
  });
  if (!r.ok || !r.body) throw new Error('http ' + r.status);
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  const lineEl = addChat('MACHINE', '');
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const raw = buf.slice(0, i); buf = buf.slice(i + 1);
      if (!raw.trim()) continue;
      let j;
      try { j = JSON.parse(raw); } catch { continue; }
      if (j.chunk) { lineEl.textContent += j.chunk; el.chat.scrollTop = el.chat.scrollHeight; }
      if (j.error) addChat('MACHINE', j.error, 'err');
      if (j.done) {
        if (j.spoken) addChat('SES', j.spoken, 'tts');
        else if (!state.tts) addChat('SES', 'TTS kurulu değil', 'sys');
      }
    }
  }
  if (!lineEl.textContent) lineEl.textContent = '…';
}

el.sayForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  const text = el.sayInput.value.trim();
  if (!text) return;
  el.sayInput.value = '';
  addChat('SEN', text);
  try {
    // Önce komut olarak dene (eller gerçekten uygular); eşleşmezse sohbete düş.
    const c = await jpost('/api/command', { text }, 60000);
    if (c.ok && c.matched) {
      const h = c.hands || {};
      const ok = h.ok !== false && !c.hands_error;
      const detail = c.hands_error || h.detail || (ok ? 'uygulandı' : 'başarısız');
      addChat('MACHINE', `${c.command}${c.arg ? ' · ' + c.arg : ''} → ${detail}`, ok ? 'tts' : 'err');
      if (c.hands_error) addChat('ELLER', 'hands çalışmıyor: TheMachine-Hands-Baslat.cmd ile başlat', 'err');
      return;
    }
    await chatStream(text);
  } catch (err) { addChat('MACHINE', 'node yanıt vermiyor: ' + err.message, 'err'); }
});

// ------------------------------------------------------------------ başlat
el.startBtn.addEventListener('click', startConsole);
