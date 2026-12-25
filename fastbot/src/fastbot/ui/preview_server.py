"""Web preview of the FASTBOT desktop app (Step 6).

This serves the SAME ``AppController``/bridge stack as the PySide6
window — identical snapshots, settings, vault and alert logic — over
HTTP, so the app can be reviewed in a browser (e.g. sandboxes without
Qt/OpenGL where the desktop window cannot render). The engine still
runs on its own thread; every endpoint is a non-blocking hand-off or a
read-only snapshot, exactly like the desktop ``QTimer`` tick.

    python -m fastbot.ui.preview_server --demo --port 8765   # fake tasks
    python -m fastbot.ui.preview_server --mode real          # real engine

Endpoints: GET / (page), GET /api/state, POST /api/tasks, /api/demo,
/api/focus, /api/resume, /api/settings, /api/vault/unlock, /api/vault/lock,
/api/perf (client-side fps/frame report).
"""
from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastbot.config import PROJECT_ROOT, data_dir
from fastbot.ui.app_controller import (
    AlertService,
    AppController,
    DesktopNotifier,
    PhoneNotifier,
    SettingsStore,
    SoundPlayer,
    apply_settings_view,
    settings_to_view,
)
from fastbot.ui.engine_bridge import EngineBridge, FakeEngineBridge
from fastbot.ui.vault_screen import VaultScreenController

HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FASTBOT</title>
<style>
:root{--bg:#101319;--panel:#171b24;--line:#2a3140;--txt:#e6e9f0;--dim:#9aa3b2;--blue:#4f7cff;--green:#3f8a47;--red:#ff3355}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px system-ui,sans-serif}
header{display:flex;align-items:center;gap:16px;padding:10px 18px;border-bottom:1px solid var(--line)}
header h1{font-size:20px;margin:0}.spacer{flex:1}.dim{color:var(--dim)}
nav{display:flex;gap:6px}nav button{background:#171b24;color:var(--dim);border:1px solid var(--line);border-radius:8px;padding:8px 16px;cursor:pointer}
nav button.on{color:#fff;border-bottom:2px solid var(--blue)}
main{padding:16px 18px;max-width:1180px;margin:0 auto}
input,select{background:var(--panel);border:1px solid var(--line);border-radius:8px;color:var(--txt);padding:9px 10px}
button{background:#27324a;color:#fff;border:1px solid #35456a;border-radius:8px;padding:9px 14px;cursor:pointer}
button:hover{background:#314064}.start{background:#2e6b34;border-color:var(--green);font-weight:700}
.row{display:flex;gap:10px;flex-wrap:wrap}.row input{flex:1;min-width:180px}
#waiting{display:none;background:#2a0d14;border:2px solid var(--red);border-radius:12px;padding:12px 14px;margin:14px 0}
#waiting h2{color:#ff6680;margin:0 0 8px;font-size:16px}
.waitrow{display:flex;gap:12px;align-items:center;padding:8px 0;border-top:1px solid #4a1622}
.focusbtn{background:#b3122e;border-color:var(--red);font-size:16px;font-weight:700;padding:14px 22px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px;margin-top:14px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.card.done{border-color:var(--green)}.card.waiting_human{border:2px solid var(--red);background:#221218}
.card .url{font-weight:700;word-break:break-all}.card .ins{color:var(--dim);word-break:break-word}
.card .step{color:#8fb3ff;font-weight:700;margin-top:6px}.card .meta{color:var(--dim);margin-top:2px}
.card .err{color:#ffb3c0}.pill{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:1px 8px;font-size:12px;color:var(--dim)}
label{display:block;color:var(--dim);margin:10px 0 4px}label input,label select{width:100%}
section{display:none}section.on{display:block}
#vaultEntries li{margin:4px 0}.ok{color:#7dd87d}.warn{color:#ffb3c0}
</style></head><body>
<header><h1>⚡ FASTBOT</h1>
<nav>
<button data-tab="tasks" class="on" id="navTasks">Tasks</button>
<button data-tab="vault">Vault</button>
<button data-tab="settings">Settings</button>
</nav><div class="spacer"></div><span id="perf" class="dim">starting…</span></header>
<main>
<section id="tasks" class="on">
  <div class="row">
    <input id="url" placeholder="Paste task link… https://example.com/form">
    <input id="ins" placeholder="Instruction… Fill Email with vault:email_main, then click Submit">
    <button class="start" id="startBtn">▶ Start task</button>
    <button id="demoBtn" title="Five simulated tasks">▶ Demo: 5 fake tasks</button>
  </div>
  <div id="waiting"><h2>🔴 Needs you — other tasks keep running</h2><div id="waitingRows"></div></div>
  <div id="recovered" style="display:none;background:#14202e;border:2px solid #4f7cff;border-radius:12px;padding:12px 14px;margin:14px 0">
    <h2 style="margin:0 0 8px;font-size:16px;color:#8fb3ff">♻️ Recovered after interruption</h2><div id="recoveredRows"></div></div>
  <div id="panels" class="row" style="margin-top:14px;align-items:flex-start"></div>
  <div class="grid" id="cards"></div>
</section>
<section id="vault">
  <h2>🔐 Encrypted vault</h2>
  <p class="dim">Unlock once with the master password. Values are never displayed; only metadata is listed.</p>
  <div class="row"><input id="vaultPw" type="password" placeholder="Master password">
  <button id="vaultUnlock">Unlock / create</button><button id="vaultLock">Lock now</button></div>
  <p id="vaultStatus" class="dim"></p><ul id="vaultEntries"></ul>
</section>
<section id="settings">
  <h2>⚙️ Settings</h2>
  <label>AI provider (local / browseruse / local_model)<select id="s_provider">
    <option>local</option><option>browseruse</option><option>local_model</option></select></label>
  <label>Model name<input id="s_model"></label>
  <label>Local model path<input id="s_localpath" placeholder="/home/me/models/model.gguf"></label>
  <label>API keys — stored ONLY in the encrypted vault<input id="s_apikeys" type="password" placeholder="blank = keep saved key"></label>
  <label>Cheap/fast model<input id="s_cheap"></label>
  <label>Smart model<input id="s_smart"></label>
  <label>Parallel tasks (1–10)<input id="s_parallel" type="number" min="1" max="10"></label>
  <label>Speed mode<select id="s_speed"><option>turbo</option><option>balanced</option><option>quality</option></select></label>
  <label>Est. cost per model call (USD)<input id="s_cost" type="number" step="0.0005" min="0"></label>
  <label>Phone notifications — free service<select id="s_push"><option>none</option><option>ntfy</option><option>telegram</option></select></label>
  <label>ntfy server<input id="s_ntfyserver"></label>
  <label>ntfy topic — vault only<input id="s_ntfytopic" type="password" placeholder="blank = keep saved topic"></label>
  <label>Telegram chat id<input id="s_chat"></label>
  <label>Telegram bot token — vault only<input id="s_token" type="password" placeholder="blank = keep saved token"></label>
  <label>Default pay per task (USD)<input id="s_pay" type="number" step="0.001" min="0"></label>
  <label>Quality layer<select id="s_quality"><option value="on">on (recommended)</option><option value="off">off</option></select></label>
  <label>Pause task type if rejection rate above (0–1)<input id="s_reject" type="number" step="0.05" min="0" max="1"></label>
  <label>Quality check max added seconds<input id="s_qsecs" type="number" step="0.5" min="0.5"></label>
  <label>Self-healing<select id="s_healing"><option value="on">on</option><option value="off">off</option></select></label>
  <label>Learning memory<select id="s_learning"><option value="on">on</option><option value="off">off</option></select></label>
  <label>Speculative execution<select id="s_spec"><option value="on">on</option><option value="off">off</option></select></label>
  <label>Smart wait<select id="s_smartwait"><option value="on">on</option><option value="off">off</option></select></label>
  <label>Local model fallback<select id="s_fallback"><option value="on">on</option><option value="off">off</option></select></label>
  <label>Crash recovery<select id="s_crash"><option value="on">on</option><option value="off">off</option></select></label>
  <label>Gmail (read-only) — codes, confirmation links, client drafts</label>
  <div class="meta" id="gmailStatus">…</div>
  <div><button id="gmailConnect" type="button">Connect Gmail</button>
  <button id="gmailDisconnect" type="button">Disconnect</button></div>
  <label>Max wait for code/link email (seconds)<input id="s_gmailwait" type="number" step="5" min="5"></label>
  <label>Pub/Sub push topic (optional)<input id="s_gmailtopic" placeholder="projects/<proj>/topics/<topic>"></label>
  <button class="start" id="saveSettings">Save settings</button>
  <p id="settingsStatus"></p>
</section>
</main>
<script>
const $=id=>document.getElementById(id);
const cardEls=new Map(); let clientPerf={fps:0,frame_worst_ms:0};
let lastT=performance.now(),frames=0,worstFrame=0;
(function raf(t){const d=t-lastT;lastT=t;if(d>0&&d<5000){worstFrame=Math.max(worstFrame,d);frames++}
  clientPerf.worst_frame_ms=Math.round(worstFrame*10)/10;
  requestAnimationFrame(raf)})(performance.now());
setInterval(()=>{clientPerf.fps=frames*4;frames=0;worstFrame=0;
  fetch('/api/perf',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(clientPerf)}).catch(()=>{})},1000);
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});return r.json()}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{
  document.querySelectorAll('nav button').forEach(x=>x.classList.toggle('on',x===b));
  document.querySelectorAll('section').forEach(s=>s.classList.toggle('on',s.id===b.dataset.tab));});
$('startBtn').onclick=async()=>{const r=await post('/api/tasks',{url:$('url').value,instruction:$('ins').value});
  if(r.error){alert(r.error)}else{$('ins').value='';tick()}};
$('demoBtn').onclick=async()=>{await post('/api/demo',{});tick()};
$('gmailConnect').onclick=async()=>{const r=await post('/api/gmail/connect',{});$('gmailStatus').textContent=r.started?'Connecting… approve in your browser.':'Unlock the vault first.';tick()};
$('gmailDisconnect').onclick=async()=>{await post('/api/gmail/disconnect',{});tick()};
$('vaultUnlock').onclick=async()=>{const r=await post('/api/vault/unlock',{password:$('vaultPw').value});$('vaultPw').value='';$('vaultStatus').textContent=r.message||'';tick()};
$('vaultLock').onclick=async()=>{await post('/api/vault/lock',{});tick()};
$('saveSettings').onclick=async()=>{const r=await post('/api/settings',{
  view:{model_provider:$('s_provider').value,model_name:$('s_model').value,local_model_path:$('s_localpath').value,
  cheap_model:$('s_cheap').value,smart_model:$('s_smart').value,max_concurrent:+$('s_parallel').value,
  speed_mode:$('s_speed').value,cost_per_model_call_usd:+$('s_cost').value,
  push_provider:$('s_push').value,push_ntfy_server:$('s_ntfyserver').value,push_telegram_chat_id:$('s_chat').value,
  default_pay_per_task_usd:+$('s_pay').value,quality_enabled:$('s_quality').value==='on',
  quality_max_rejection_rate:+$('s_reject').value,quality_max_seconds:+$('s_qsecs').value,
  self_healing_enabled:$('s_healing').value==='on',learning_memory_enabled:$('s_learning').value==='on',
  speculative_execution_enabled:$('s_spec').value==='on',smart_wait_enabled:$('s_smartwait').value==='on',
  local_fallback_enabled:$('s_fallback').value==='on',crash_recovery_enabled:$('s_crash').value==='on',
  gmail_enabled:true,gmail_code_wait_timeout_s:+$('s_gmailwait').value||90,gmail_push_topic:$('s_gmailtopic').value||null},
  secrets:{api_keys:$('s_apikeys').value||null,ntfy_topic:$('s_ntfytopic').value||null,telegram_bot_token:$('s_token').value||null}});
  $('settingsStatus').textContent=(r.warnings||[]).join(' ')||'Saved. Secrets live in the vault only.';$('settingsStatus').className='ok';tick()};
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function renderCard(c){
  let el=cardEls.get(c.task_id);
  if(!el){el=document.createElement('div');el.className='card';$('cards').appendChild(el);cardEls.set(c.task_id,el)}
  el.className='card '+c.status;
  const step=c.status==='waiting_human'?`🔴 Waiting for you (${Math.round(c.waiting_s)}s) — ${esc(c.pause_reason)}`:`${esc(c.status)} · ${esc(c.current_step)}`;
  el.innerHTML=`<div class="url">${esc(c.url)}</div><div class="ins">${esc(c.instruction)}</div>
  <div class="step">${step}</div>
  <div class="meta">⏱ ${c.elapsed_s.toFixed(1)}s · model calls: ${c.model_calls} · cost: $${c.cost_usd.toFixed(4)}${c.cache_outcome?' · cache: '+esc(c.cache_outcome):''}${c.quality_verdict?' · quality: '+esc(c.quality_verdict):''}${c.pay_usd?' · pay $'+c.pay_usd.toFixed(4):''}</div>
  ${c.status==='done'?`<div style="margin-top:6px"><button onclick="outcome('${c.task_id}',true)">✓ Accept</button> <button onclick="outcome('${c.task_id}',false)">✗ Reject</button></div>`:''}
  ${c.error?`<div class="err">⚠️ ${esc(c.error)}</div>`:''}
  ${c.draft_reply?`<div class="meta" style="margin-top:6px">✉️ <b>Draft reply (edit + send it yourself — FASTBOT never sends):</b><br>${esc(c.draft_reply)}</div>`:''}
  <span class="pill">${esc(c.status)}</span>`;}
async function tick(){
  const t0=performance.now();
  const r=await fetch('/api/state');const s=await r.json();const pollMs=Math.round((performance.now()-t0)*10)/10;
  const seen=new Set();
  for(const c of s.cards){seen.add(c.task_id);renderCard(c)}
  for(const [id,el] of cardEls){if(!seen.has(id)){el.remove();cardEls.delete(id)}}
  const waiting=s.cards.filter(c=>c.status==='waiting_human');
  $('waiting').style.display=waiting.length?'block':'none';
  $('navTasks').textContent=waiting.length?`Tasks (${waiting.length} need you)`:'Tasks';
  $('waitingRows').innerHTML=waiting.map(c=>`<div class="waitrow">
    <div style="flex:1"><b>${esc(c.pause_reason)}</b>: ${esc(c.pause_detail)}<br><span class="dim">${esc(c.url)} · waiting ${Math.round(c.waiting_s)}s</span></div>
    <button class="focusbtn" onclick="focusTask('${c.task_id}')">🎯 Jump to browser window</button>
    <button onclick="resumeTask('${c.task_id}')">✓ I've finished — resume</button></div>`).join('');
  // Step 7 panels: profit meter (accepted work only), quality, daily report, recovery
  const st7=s.stats||{}; const profit=st7.profit||{}; const report=st7.daily_report||{};
  const typeRows=(profit.types||[]).map(r=>`<tr><td>${esc(r.task_type)}</td><td>$${r.avg_pay_usd}</td><td>${r.avg_seconds}s</td><td>$${r.ai_cost_usd}</td><td>$${r.profit_per_hour_usd}/h</td><td>${r.quality_score==null?'–':Math.round(r.quality_score*100)+'%'}</td><td>${r.paused?'⛔ paused':(r.losing?'⚠️ losing':'ok')}</td><td><button onclick="profitType('${esc(r.task_type)}',${r.paused?'false':'true'})">${r.paused?'▶ Resume type':'⛔ Stop type'}</button></td></tr>`).join('');
  const phases=report.slowest_steps_avg_s||{};
  $('panels').innerHTML=`
   <div class="card" style="flex:2;min-width:340px"><b>💰 Profit meter</b> <span class="dim">(profit/hour counts accepted work only)</span>
     <div class="meta">profit/hour $${(profit.totals||{}).profit_per_hour_usd||0} · revenue $${(profit.totals||{}).revenue||0} · AI $${(profit.totals||{}).ai_cost||0} · accepted ${(profit.totals||{}).accepted||0} / rejected ${(profit.totals||{}).rejected||0}</div>
     ${typeRows?`<table style="width:100%;font-size:12px;margin-top:6px"><tr><th align="left">type</th><th>pay</th><th>sec</th><th>AI</th><th>$/h</th><th>quality</th><th></th><th></th></tr>${typeRows}</table>`:'<div class="meta">No finished tasks yet.</div>'}</div>
   <div class="card" style="flex:1;min-width:280px"><b>📅 Daily report</b>
     <div class="meta">finished ${report.finished||0} · failed ${report.failed||0} · waiting ${report.waiting_for_user||0}<br>
     avg speed ${report.avg_speed_s||0}s · AI spend $${report.ai_spend_usd||0} · model calls ${report.model_calls||0}<br>
     slowest steps avg: ${Object.entries(phases).map(([k,v])=>k.replace('_s','')+' '+v+'s').join(' · ')}</div></div>`;
  const recovered=st7.recovered||[];
  $('recovered').style.display=recovered.length?'block':'none';
  $('recoveredRows').innerHTML=recovered.map(r=>`<div class="waitrow"><div style="flex:1"><b>${esc(r.url)}</b><br><span class="dim">${esc(r.instruction)} · stopped at ${esc(r.current_step||'')}</span></div><button onclick="resumeRecovered('${r.task_id}')">♻️ Resume where it stopped</button></div>`).join('');
  const p=s.perf,tick=p.ui_tick;
  $('perf').textContent=`engine: ${s.stats.engine} · UI ${clientPerf.fps||'–'} fps · worst frame ${clientPerf.worst_frame_ms||0}ms · state poll ${pollMs}ms · server tick p95 ${tick.p95_ms}ms · alerts: ${p.alerts_fired} (sound ${p.sound_plays})`;
  const v=s.vault;
  $('vaultStatus').textContent=v.locked?(v.exists?'Locked':'No vault yet — set a master password to create one'):'Unlocked';
  $('vaultEntries').innerHTML=(v.entries||[]).map(e=>`<li>🔑 <b>${esc(e.key)}</b> — ${esc(e.kind)}${e.filename?' ('+esc(e.filename)+')':''}</li>`).join('');
  const st=s.settings;
  if(document.activeElement.tagName!=='INPUT'&&document.activeElement.tagName!=='SELECT'){
    $('s_provider').value=st.model_provider;$('s_model').value=st.model_name;$('s_localpath').value=st.local_model_path;
    $('s_cheap').value=st.cheap_model;$('s_smart').value=st.smart_model;$('s_parallel').value=st.max_concurrent;
    $('s_speed').value=st.speed_mode;$('s_cost').value=st.cost_per_model_call_usd;$('s_push').value=st.push_provider;
    $('s_ntfyserver').value=st.push_ntfy_server;$('s_chat').value=st.push_telegram_chat_id;
    $('s_apikeys').placeholder=st.api_key_set?'Saved in vault ✓':'API keys';
    $('s_ntfytopic').placeholder=st.ntfy_topic_set?'Saved in vault ✓':'Secret ntfy topic';
    $('s_token').placeholder=st.telegram_token_set?'Saved in vault ✓':'Telegram bot token';
    $('s_pay').value=st.default_pay_per_task_usd;$('s_quality').value=st.quality_enabled?'on':'off';
    $('s_reject').value=st.quality_max_rejection_rate;$('s_qsecs').value=st.quality_max_seconds;
    $('s_healing').value=st.self_healing_enabled?'on':'off';$('s_learning').value=st.learning_memory_enabled?'on':'off';
    $('s_spec').value=st.speculative_execution_enabled?'on':'off';$('s_smartwait').value=st.smart_wait_enabled?'on':'off';
    $('s_fallback').value=st.local_fallback_enabled?'on':'off';$('s_crash').value=st.crash_recovery_enabled?'on':'off';
    $('s_gmailwait').value=st.gmail_code_wait_timeout_s||90;$('s_gmailtopic').value=st.gmail_push_topic||''}
  const gm=(s.stats||{}).gmail||{};
  $('gmailStatus').textContent=gm.connected?('Connected'+(gm.email?' as '+gm.email:'')+' (read-only)'):gm.error?('Error: '+gm.error):'Not connected';
}
window.outcome=async(id,accepted)=>{await post('/api/quality/outcome',{task_id:id,accepted});tick()};
window.profitType=async(type,paused)=>{await post('/api/profit/type',{task_type:type,paused});tick()};
window.resumeRecovered=async id=>{await post('/api/recovered/resume',{task_id:id});tick()};
window.focusTask=async id=>{await post('/api/focus',{task_id:id});tick()};
window.resumeTask=async id=>{await post('/api/resume',{task_id:id});tick()};
setInterval(tick,250);tick();
</script></body></html>"""


class PreviewApp:
    """Controller + vault + settings wired for the web preview."""

    def __init__(self, mode: str = "fake") -> None:
        self.mode = mode
        self.store = SettingsStore()
        self.settings = self.store.load()
        self.bridge = FakeEngineBridge(self.settings) if mode == "fake" else EngineBridge(self.settings).start()
        self.alerts = AlertService(
            sound=SoundPlayer(),
            desktop=DesktopNotifier(),
            phone=PhoneNotifier(lambda: self.settings),
        )
        if mode == "real":
            learning = getattr(self.bridge._engine, "learning", None) if self.bridge._engine else None
        else:
            from fastbot.agent.learning import LearningStore

            learning = LearningStore(self.settings.learning_db_path)
        self.learning = learning
        self.controller = AppController(
            self.bridge, self.alerts, learning_store=learning,
            settings=self.settings, settings_store=self.store,
        )
        vault_path = self.settings.vault_path or str(data_dir() / "vault.json")
        self.vault_controller = VaultScreenController(
            vault_path, idle_timeout_s=self.settings.vault_idle_lock_seconds
        )
        self.client_perf: dict = {}
        self._lock = threading.Lock()

    def state(self) -> dict:
        snapshot = self.controller.poll()
        data = snapshot.to_dict()
        data["mode"] = self.mode
        data["settings"] = settings_to_view(self.settings)
        data["client_perf"] = self.client_perf
        vc = self.vault_controller
        entries = [] if vc.is_locked else vc.entries_metadata()
        data["vault"] = {"exists": vc.exists, "locked": vc.is_locked, "entries": entries}
        return data

    def unlock_vault(self, password: str) -> dict:
        try:
            self.vault_controller.unlock(password or "")
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        # Reload persisted secrets now that the vault is open, then hand
        # the vault to the engine so form filling can resolve values.
        fresh = self.store.load(vault=self.vault_controller.vault)
        for name in ("api_keys", "telegram_bot_token", "ntfy_topic"):
            setattr(self.settings, name, getattr(fresh, name))
        self.bridge.set_vault(self.vault_controller.vault)
        return {"ok": True, "message": "Unlocked"}

    def shutdown(self) -> None:
        self.controller.shutdown()


def make_handler(app: PreviewApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep stdout clean
            pass

        def _send(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json_body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                return json.loads(self.rfile.read(length))
            except ValueError:
                return {}

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/":
                body = HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/state":
                self._send(app.state())
            elif self.path == "/api/report":
                self._send(app.controller.daily_report())
            elif self.path == "/api/gmail":
                self._send(app.controller.gmail_status())
            else:
                self._send({"error": "not found"}, 404)

        def do_POST(self) -> None:  # noqa: N802
            body = self._json_body()
            route = self.path
            if route == "/api/tasks":
                try:
                    task_id = app.controller.submit_task(body.get("url", ""), body.get("instruction", ""))
                    self._send({"ok": True, "task_id": task_id})
                except ValueError as exc:
                    self._send({"ok": False, "error": str(exc)}, 400)
            elif route == "/api/demo":
                from fastbot.ui.engine_bridge import DEMO_TASKS
                ids = [app.controller.submit_task(u, i) for u, i in DEMO_TASKS]
                self._send({"ok": True, "task_ids": ids})
            elif route == "/api/focus":
                self._send({"ok": True, "focused": app.controller.focus_task(body.get("task_id", ""))})
            elif route == "/api/resume":
                self._send({"ok": True, "resumed": app.controller.resume_task(body.get("task_id", ""))})
            elif route == "/api/gmail/connect":
                self._send({"ok": True, "started": app.controller.connect_gmail()})
            elif route == "/api/gmail/disconnect":
                self._send({"ok": True, "done": app.controller.disconnect_gmail()})
            elif route == "/api/settings":
                secrets = body.get("secrets") or {}
                apply_settings_view(app.settings, body.get("view") or {}, secrets)
                vault = None if app.vault_controller.is_locked else app.vault_controller.vault
                warnings = app.store.save(app.settings, secrets, vault=vault)
                app.bridge.apply_settings(app.settings)
                self._send({"ok": True, "warnings": warnings})
            elif route == "/api/vault/unlock":
                result = app.unlock_vault(body.get("password", ""))
                self._send(result, 200 if result.get("ok") else 400)
            elif route == "/api/vault/lock":
                app.vault_controller.lock()
                self._send({"ok": True})
            elif route == "/api/quality/outcome":
                result = app.controller.record_quality_outcome(
                    body.get("task_id", ""), bool(body.get("accepted", True)))
                self._send({"ok": True, "result": result})
            elif route == "/api/profit/type":
                task_type = body.get("task_type", "")
                if body.get("paused", True):
                    app.controller.stop_task_type(task_type, body.get("reason", "stopped by user"))
                else:
                    app.controller.resume_task_type(task_type)
                self._send({"ok": True})
            elif route == "/api/recovered/resume":
                self._send({"ok": True, "resumed": app.controller.resume_recovered(body.get("task_id", ""))})
            elif route == "/api/report":
                self._send(app.controller.daily_report())
            elif route == "/api/perf":
                with app._lock:
                    app.client_perf = {k: body.get(k) for k in ("fps", "worst_frame_ms")}
                self._send({"ok": True})
            else:
                self._send({"error": "not found"}, 404)

    return Handler


def make_server(app: PreviewApp, host: str = "0.0.0.0", port: int = 8765) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(app))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fastbot-preview", description="FASTBOT web preview")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--mode", choices=["fake", "real"], default="fake")
    parser.add_argument("--demo", action="store_true", help="submit the five fake demo tasks on startup")
    args = parser.parse_args(argv)

    app = PreviewApp(mode=args.mode)
    if args.demo:
        from fastbot.ui.engine_bridge import DEMO_TASKS
        for url, ins in DEMO_TASKS:
            app.controller.submit_task(url, ins)
    server = make_server(app, port=args.port)
    print(f"FASTBOT preview ({args.mode}) on http://0.0.0.0:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        app.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
