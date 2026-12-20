// THE MACHINE - terminal arayüzü
// Tek veri kaynağı yerel node API'si (127.0.0.1:8798). Her alan gerçek bir uçtan
// okunur; okunamayan alan "–" gösterir. Uydurma değer yok.

const API = 'http://127.0.0.1:8798';
const $ = (id) => document.getElementById(id);

const el = {};
['boot','bootVersion','bootSteps','bootError','bootErrorMsg','startBtn','app','brandHost',
 'themeBtn','kernelFilter','hVersion','adminBox','adminLabel','sVoice','sEtw','sK1',
 'sideHost','sideReady','sideVersion','sideUp','mCpu','mRam','sideProc','sideConn','mUp',
 'paneTitle','sumLine','viewEvents','eventList','viewProcs','actForm','actPid','actKind',
 'actStatus','confirmRow','confirmText','confirmYes','confirmNo','suspRow','procBody',
 'procTag','viewLog','logBody','chat','sayForm','sayInput','sayBtn',
 'timelineTicks','timelineRange','initiativeLine','fRules','fLast','fK1','clockTime','clockDate']
  .forEach((id) => { el[id] = $(id); });

const state = {
  live: false,
  tts: false,
  seen: new Set(),
  startedAt: '',
  pending: null,
};

const pad = (n, l = 2) => String(Math.trunc(Math.abs(n))).padStart(l, '0');

// ------------------------------------------------------------------ API
async function api(path, body, timeoutMs = 6000) {
  const opts = { cache: 'no-store', signal: AbortSignal.timeout(timeoutMs) };
  if (body !== undefined) {
    opts.method = 'POST';
    opts.headers = { 'Content-Type': 'application/json' };
    opts.body = JSON.stringify(body || {});
  }
  const r = await fetch(API + path, opts);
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

// ------------------------------------------------------------------ tema
let lightMode = document.documentElement.getAttribute('data-theme') === 'light';
function applyTheme(light) {
  if (light) document.documentElement.setAttribute('data-theme', 'light');
  else document.documentElement.removeAttribute('data-theme');
  el.themeBtn.textContent = light ? 'KOYU' : 'AÇIK';
}
applyTheme(lightMode);
el.themeBtn.addEventListener('click', () => {
  lightMode = !lightMode;
  applyTheme(lightMode);
  try { localStorage.setItem('machine-theme', lightMode ? 'light' : 'dark'); } catch (e) {}
});

// ------------------------------------------------------------------ görünümler (dosya ağacı)
const VIEW_TITLES = { events: 'olay-akisi.log', procs: 'surecler.db', log: 'machine.log' };
function showView(name) {
  for (const item of document.querySelectorAll('.titem')) {
    item.classList.toggle('active', item.dataset.view === name);
  }
  el.viewEvents.hidden = name !== 'events';
  el.viewProcs.hidden = name !== 'procs';
  el.viewLog.hidden = name !== 'log';
  el.paneTitle.textContent = VIEW_TITLES[name] || name;
}
document.querySelectorAll('.titem').forEach((item) => {
  item.addEventListener('click', (e) => { e.preventDefault(); showView(item.dataset.view); });
});

// ------------------------------------------------------------------ açılış
function bootRow(tag, text) {
  const row = document.createElement('div');
  row.className = 'bstep';
  const st = document.createElement('span'); st.className = 'st'; st.textContent = '…';
  const tx = document.createElement('span'); tx.className = 'tx'; tx.textContent = text;
  row.append(st, tx);
  el.bootSteps.appendChild(row);
  return {
    ok() { st.textContent = 'OK'; row.classList.add('ok'); },
    err(msg) { st.textContent = 'ERR'; row.classList.add('err'); tx.textContent = msg; },
  };
}

async function bootChecks() {
  el.bootSteps.innerHTML = '';
  el.bootError.hidden = true;
  el.startBtn.disabled = true;

  const rNode = bootRow('NODE', 'Node API 127.0.0.1:8798');
  try {
    const h = await api('/api/health');
    el.bootVersion.textContent = 'v' + (h.version || '?');
    el.hVersion.textContent = 'v' + (h.version || '?');
    el.sideVersion.textContent = 'v' + (h.version || '?');
    rNode.ok();
  } catch (e) {
    rNode.err('node çalışmıyor (' + e.message + ')');
    el.bootErrorMsg.textContent = 'NODE ERİŞİLEMİYOR // serve.cmd ile başlat';
    el.bootError.hidden = false;
    el.startBtn.disabled = false;
    return false;
  }

  const rVoice = bootRow('SES', 'Ses motoru (Caramel-2)');
  try {
    const s = await api('/api/speak');
    state.tts = !!s.available;
    if (s.available) rVoice.ok();
    else rVoice.err('kurulu değil');
  } catch (e) { rVoice.err(e.message); }

  el.startBtn.disabled = false;
  return true;
}

async function start() {
  if (!(await bootChecks())) return;
  state.live = true;
  const d = new Date();
  state.startedAt = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  el.boot.classList.add('is-gone');
  el.app.setAttribute('aria-hidden', 'false');
  setChip(el.sVoice, state.tts);
  addChat('info', 'console');
  pollState();
  pollLog();
  setInterval(pollState, 2000);
  setInterval(pollLog, 5000);
}

// ------------------------------------------------------------------ rozetler
function setChip(chip, on, warn = false) {
  if (!chip) return;
  chip.classList.toggle('on', !!on && !warn);
  chip.classList.toggle('warn', !!warn);
}

// ------------------------------------------------------------------ olaylar
function eventKind(kind) {
  const k = String(kind || '');
  if (k.startsWith('k1_')) return 'k1';
  if (k.startsWith('rule_')) return 'rule';
  return 'proc';
}

function addEvent(severity, title, kind = '') {
  const row = document.createElement('div');
  row.className = 'ev';
  row.dataset.kind = kind;
  const t = new Date();
  row.innerHTML = `<span class="t">${pad(t.getHours())}:${pad(t.getMinutes())}:${pad(t.getSeconds())}</span>` +
    `<span class="sev ${escapeHtml(severity)}">${escapeHtml(String(severity).toUpperCase())}</span><span class="m"></span>`;
  row.querySelector('.m').textContent = title;
  row.title = title;
  row.addEventListener('click', () => selectEvent(row));
  el.eventList.prepend(row);
  while (el.eventList.children.length > 80) el.eventList.lastChild.remove();
  applyFilter(row);
  timelineTick(severity);
  if (severity === 'critical') flashAlert();
}

function escapeHtml(s) { return String(s ?? '').replace(/[<>&]/g, ''); }

function selectEvent(row) {
  document.querySelectorAll('#eventList .ev.sel').forEach((r) => r.classList.remove('sel'));
  row.classList.add('sel');
}

// Menü öğeleri: görünüm/geçiş eylemleri
const MENU_ACTIONS = {
  events: () => showView('events'),
  log: () => showView('log'),
  procs: () => showView('procs'),
  cycle: () => {
    const order = ['events', 'procs', 'log'];
    const cur = document.querySelector('.titem.active')?.dataset.view || 'events';
    showView(order[(order.indexOf(cur) + 1) % order.length]);
  },
  focus: () => el.sayInput.focus(),
  theme: () => el.themeBtn.click(),
  status: () => addChat('info', 'bağlantı: 127.0.0.1:8798'),
  export: () => {
    const blob = new Blob([[...document.querySelectorAll('#eventList .ev')].map((r) => r.textContent.trim()).join('\n')], { type: 'text/plain' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'olay-akisi.txt';
    a.click();
    URL.revokeObjectURL(a.href);
  },
};
document.querySelectorAll('[data-menu]').forEach((item) => {
  item.addEventListener('click', () => { MENU_ACTIONS[item.dataset.menu]?.(); });
});

function applyFilter(row) {
  const f = el.kernelFilter.value;
  row.style.display = (!f || row.dataset.kind === f) ? '' : 'none';
}
el.kernelFilter.addEventListener('change', () => {
  for (const row of el.eventList.children) applyFilter(row);
});

function timelineTick(severity) {
  const i = document.createElement('i');
  i.style.height = ({ critical: 13, high: 10, medium: 7 }[severity] || 4) + 'px';
  el.timelineTicks.appendChild(i);
  while (el.timelineTicks.children.length > 110) el.timelineTicks.firstChild.remove();
}

function flashAlert() {
  document.body.classList.add('alert');
  setTimeout(() => document.body.classList.remove('alert'), 2200);
}

// ------------------------------------------------------------------ /api/state
async function pollState() {
  let data;
  try { data = await api('/api/state'); } catch (e) { return; }
  const s = data.summary || {};
  const up = data.uptime_s || 0;
  const uptxt = `${pad(up / 3600)}:${pad((up / 60) % 60)}`;

  el.brandHost.textContent = (data.version ? 'v' + data.version : '') + (s.host ? ' · ' + s.host : '');
  el.sideHost.textContent = s.host || '–';
  el.sideReady.textContent = data.ready ? 'hazır' : 'bekliyor';
  el.sideUp.textContent = uptxt;
  el.mUp.textContent = uptxt;
  el.mCpu.textContent = s.cpu_pct != null ? '%' + Number(s.cpu_pct).toFixed(1) : '–';
  el.mRam.textContent = s.ram_pct != null ? '%' + Number(s.ram_pct).toFixed(1) : '–';
  el.sideProc.textContent = data.proc_count ?? '–';
  el.sideConn.textContent = s.conn_count ?? '–';
  el.sumLine.textContent =
    `CPU %${Number(s.cpu_pct ?? 0).toFixed(1)} · RAM %${Number(s.ram_pct ?? 0).toFixed(1)} · ` +
    `${data.proc_count ?? '?'} süreç · ${s.listen ?? '?'} dinleyici · ${s.public_remotes ?? 0} dış bağlantı`;

  const adm = data.admin || {};
  el.adminLabel.textContent = adm.is_admin ? 'ADMIN' : 'USER';
  el.adminBox.classList.toggle('user', !adm.is_admin);

  const etw = data.etw || {};
  const k1 = data.k1 || {};
  setChip(el.sEtw, etw.available);
  setChip(el.sK1, k1.available);
  el.fK1.textContent = 'K1: ' + (k1.available ? 'aktif' : (k1.reason || 'kapalı')).slice(0, 70);

  const d = new Date();
  el.timelineRange.textContent = `${state.startedAt} → ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  el.fRules.textContent = data.rules_count ?? '–';
  const lastInit = (data.initiatives || []).slice(-1)[0];
  if (el.initiativeLine) el.initiativeLine.textContent = lastInit ? String(lastInit.text || '').slice(0, 60) : '–';

  renderProcs(data.processes || data.top || []);
  renderSuspended(data.suspended || []);

  for (const ev of data.events || []) {
    const key = `${ev.t}|${ev.title}`;
    if (state.seen.has(key)) continue;
    state.seen.add(key);
    if (state.seen.size > 500) state.seen.clear();
    addEvent(ev.severity || 'info', ev.title || '', eventKind(ev.kind));
  }
}

function renderProcs(list) {
  el.procTag.textContent = `${list.length} satır`;
  el.procBody.innerHTML = '';
  for (const p of list.slice(0, 40)) {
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
    const r = await api('/api/log?limit=60');
    const lines = (r.lines || []).slice(-20);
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
    const h = await api('/api/health');
    const la = h.last_action || {};
    el.fLast.textContent = la.action ? `${la.action} · pid ${la.pid ?? '?'}` : 'yok';
  } catch (e) { /* geçici hata */ }
}

// ------------------------------------------------------------------ süreç aksiyonu
async function runAction(pid, kind) {
  try {
    const r = await api('/api/action', { pid: Number(pid), action: kind }, 30000);
    showStatus(r.ok ? `ok: ${kind} ${pid} ${r.name || ''}` : 'hata: ' + (r.error || '?'), !!r.ok);
    pollState();
  } catch (e) { showStatus('erişim yok: ' + e.message, false); }
}

function showStatus(msg, ok) {
  el.actStatus.hidden = false;
  el.actStatus.textContent = msg;
  el.actStatus.className = 'notice ' + (ok ? 'ok' : 'err');
}

el.actForm.addEventListener('submit', (e) => {
  e.preventDefault();
  const pid = parseInt(el.actPid.value || '0', 10);
  if (!pid) { showStatus('PID gerekli', false); return; }
  const kind = el.actKind.value;
  if (kind === 'terminate' || kind === 'kill') {
    state.pending = { pid, kind };
    el.confirmText.textContent = `${kind} pid ${pid}?`;
    el.confirmRow.hidden = false;
    return;
  }
  runAction(pid, kind);
});
el.confirmYes.addEventListener('click', () => {
  el.confirmRow.hidden = true;
  if (state.pending) runAction(state.pending.pid, state.pending.kind);
  state.pending = null;
});
el.confirmNo.addEventListener('click', () => {
  el.confirmRow.hidden = true;
  state.pending = null;
});

// ------------------------------------------------------------------ komut / sohbet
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
    // Önce komut olarak dene (eller gerçekten uygular); eşleşmezse sohbet.
    const c = await api('/api/command', { text }, 60000);
    if (c.ok && c.matched) {
      const h = c.hands || {};
      const ok = h.ok !== false && !c.hands_error;
      const detail = c.hands_error || h.detail || (ok ? 'uygulandı' : 'başarısız');
      addChat('MACHINE', `${c.command}${c.arg ? ' · ' + c.arg : ''} → ${detail}`, ok ? 'tts' : 'err');
      if (c.hands_error) addChat('ELLER', 'hands çalışmıyor: TheMachine-Hands-Baslat.cmd', 'err');
      return;
    }
    await chatStream(text);
  } catch (err) { addChat('MACHINE', 'node yanıt vermiyor: ' + err.message, 'err'); }
});

// ------------------------------------------------------------------ başlat
el.startBtn.addEventListener('click', start);
