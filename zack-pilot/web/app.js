// Zack Pilot web UI: task box, push-to-talk (Web Speech partials -> server),
// live overlay feed, STOP, confirmations, settings, key entry, benchmark.
const $ = (id) => document.getElementById(id);
let since = 0, currentConfirm = null, recognition = null, listening = false;

async function jget(url) { const r = await fetch(url); return r.json(); }
async function jpost(url, body) {
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
                              body: JSON.stringify(body||{})});
  return r.json();
}

function addFeed(ev) {
  const feed = $('feed');
  const div = document.createElement('div');
  div.className = 'ev ' + (ev.kind || '');
  const label = ev.action || ev.line || ev.reason || ev.kind ||
    ('finished: ' + (ev.stopped_reason || ''));
  div.textContent = label;
  feed.prepend(div);
  while (feed.children.length > 80) feed.lastChild.remove();
  if (ev.kind === 'confirm_needed') showConfirm(ev);
}

async function pollEvents() {
  try {
    const d = await jget('/api/events?since=' + since);
    since = d.total;
    for (const ev of d.events) addFeed(ev);
    const st = await jget('/api/state');
    $('runStatus').textContent = st.running ? '● running' : 'idle';
    $('runStatus').className = 'pill ' + (st.running ? 'running' : 'idle');
    if (st.running) {
      $('liveFrame').hidden = false;
      $('liveFrame').src = '/api/frame.png?t=' + Date.now();
    }
    const pend = await jget('/api/confirmations');
    if (pend.pending && pend.pending.length && !currentConfirm) {
      showConfirm(pend.pending[0], true);
    }
  } catch (e) { /* server momentarily busy */ }
  setTimeout(pollEvents, 900);
}

function showConfirm(ev, fromPending) {
  currentConfirm = ev;
  $('confirmAction').textContent = ev.action || 'irreversible action';
  $('confirmReasons').textContent = 'Why: ' + ((ev.reasons || []).join('; ') || 'needs confirmation');
  $('confirmModal').hidden = false;
}
async function decide(v) {
  if (currentConfirm && currentConfirm.id) {
    await jpost('/api/confirmations/' + currentConfirm.id, {approved: v});
  }
  currentConfirm = null;
  $('confirmModal').hidden = true;
}
$('confirmYes').onclick = () => decide(true);
$('confirmNo').onclick = () => decide(false);

// ---- run / stop ----
$('runBtn').onclick = async () => {
  const task = $('taskInput').value.trim();
  if (!task) { alert('Type a task first, e.g. Open Notepad and type hello'); return; }
  const mode = $('screenshotMode').checked ? 'screenshot' : 'live';
  const r = await jpost('/api/task', {task, mode});
  if (!r.ok) alert(r.error || 'could not start');
};
$('stopBtn').onclick = async () => { await jpost('/api/stop', {}); };
$('taskInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('runBtn').click(); });

// ---- push-to-talk: partial transcripts stream to the core while speaking ----
$('micBtn').onclick = () => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { alert('This browser has no speech recognition. Use Chrome/Edge, or type your task.'); return; }
  if (listening) { recognition.stop(); return; }
  recognition = new SR();
  recognition.continuous = true; recognition.interimResults = true;
  recognition.onresult = async (e) => {
    let interim = '', finalText = '';
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const t = e.results[i][0].transcript;
      if (e.results[i].isFinal) finalText += t; else interim += t;
    }
    if (interim) {
      $('partialLine').textContent = '🗣 ' + interim + ' …';
      $('taskInput').value = interim;
      await jpost('/api/voice/partial', {text: interim, is_final: false});
    }
    if (finalText.trim()) {
      $('partialLine').textContent = '';
      $('taskInput').value = finalText;
      await jpost('/api/voice/partial', {text: finalText, is_final: true});
    }
  };
  recognition.onend = () => { listening = false; $('micBtn').classList.remove('listening'); $('micBtn').textContent = '🎤 Talk'; };
  recognition.onerror = () => { recognition.onend && recognition.onend(); };
  recognition.start();
  listening = true;
  $('micBtn').classList.add('listening');
  $('micBtn').textContent = '■ Listening…';
};

// ---- settings + key ----
function splitList(v) { return v.split(',').map(s => s.trim()).filter(Boolean); }
async function loadState() {
  const st = await jget('/api/state');
  $('backend').textContent = 'key store: ' + st.key_backend;
  $('keysPresent').textContent = st.keys_present.length ? st.keys_present.join(', ') : 'none yet';
  const s = st.settings;
  $('providerSel').value = s.provider;
  $('actorModel').value = s.actor_model || '';
  $('plannerModel').value = s.planner_model || '';
  $('baseUrl').value = s.base_url || '';
  $('fps').value = s.fps;
  $('mouseSpeed').value = s.mouse_speed;
  $('denyApps').value = (s.deny_apps || []).join(', ');
  $('allowApps').value = (s.allow_apps || []).join(', ');
  $('confirmHigh').checked = !!s.confirm_high_risk;
  $('speculative').checked = !!s.speculative_voice;
}
$('saveSettings').onclick = async () => {
  const r = await jpost('/api/settings', {
    provider: $('providerSel').value,
    actor_model: $('actorModel').value.trim(),
    planner_model: $('plannerModel').value.trim(),
    base_url: $('baseUrl').value.trim(),
    fps: parseInt($('fps').value || '20', 10),
    mouse_speed: parseFloat($('mouseSpeed').value || '1'),
    deny_apps: splitList($('denyApps').value),
    allow_apps: splitList($('allowApps').value),
    confirm_high_risk: $('confirmHigh').checked,
    speculative_voice: $('speculative').checked,
  });
  $('savedMsg').textContent = r.ok ? 'Saved ✓' : ('Failed: ' + (r.error || ''));
  loadState();
};
$('saveKey').onclick = async () => {
  const key = $('keyInput').value.trim();
  if (!key) { $('keyMsg').textContent = 'Paste a key first.'; return; }
  const r = await jpost('/api/key', {provider: $('providerSel').value, key});
  $('keyInput').value = '';
  $('keyMsg').textContent = r.ok ? ('Saved in ' + r.stored_in + ' ✓') : ('Failed: ' + (r.error || ''));
  loadState();
};
$('deleteKey').onclick = async () => {
  const r = await jpost('/api/key/delete', {provider: $('providerSel').value});
  $('keyMsg').textContent = r.deleted ? 'Key forgotten.' : 'No key was stored for that provider.';
  loadState();
};
$('doctorBtn').onclick = async () => {
  $('doctorOut').textContent = 'Checking…';
  const d = await jget('/api/doctor');
  $('doctorOut').textContent = JSON.stringify(d, null, 2);
};

// ---- benchmark ----
$('benchBtn').onclick = async () => {
  $('benchOut').textContent = 'Running benchmark (same task, screenshot-loop vs live)…';
  const provider = $('benchProvider').value === 'current' ? 'current' : 'simulated';
  const r = await jpost('/api/benchmark', {
    task: $('benchTask').value.trim() || 'Open Notepad and type hello',
    provider: provider === 'current' ? undefined : provider,
    latency_ms: parseInt($('benchLatency').value || '900', 10),
  });
  $('benchOut').textContent = r.ok ? r.text : ('Benchmark failed: ' + (r.error || ''));
};

loadState();
pollEvents();
