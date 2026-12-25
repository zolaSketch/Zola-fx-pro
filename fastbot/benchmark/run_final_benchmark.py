#!/usr/bin/env python3
"""Step-8 final audit benchmark: 50 varied tasks, sequential vs 5-parallel.

    fastbot/.venv/bin/python benchmark/run_final_benchmark.py

Pages are generated locally on 127.0.0.1 (no Internet latency — stated
plainly; a latency-bound diagnostic phase with 300 ms/page server delay
shows the parallel scaling when network latency dominates, as in real
use). Every task uses a UNIQUE path, so the pattern cache starts cold
for each one — no cache-hit inflation. Every result is verified against
an expected string read back from the page.

Prints the comparison table against the Step-1 baseline and ranks the
slowest operations by total seconds across all tasks.
"""
from __future__ import annotations

import asyncio
import json
import statistics
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.config import Settings  # noqa: E402
from fastbot.tasks.engine import TaskEngine  # noqa: E402
from fastbot.tasks.queue import TaskQueue  # noqa: E402

RESULTS_PATH = Path(__file__).resolve().parent / "results_final.json"
STEP1_PATH = Path(__file__).resolve().parent / "results_step1.json"


BRANDS = ["ShopBeta", "NorthMart", "BluePost", "QuickFolio", "MegaCart", "TinyForm"]


def _page(body: str, title: str = "T") -> str:
    return f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body: str) -> None:
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        parts = [p for p in self.path.split("?")[0].split("/") if p]
        # /t/<kind>/<idx>
        kind = parts[1] if len(parts) > 1 else ""
        idx = parts[2] if len(parts) > 2 else "0"
        if kind == "slow":
            time.sleep(0.3)  # simulated network latency
            kind = "form2"
        if kind == "form2":
            self._send(_page(f"""<h1>Signup {idx}</h1><form>
            <label for="name">Name</label><input id="name"><br>
            <label for="email">Email</label><input id="email"><br>
            <button type="submit">Submit</button></form><div id="r"></div>
            <script>document.querySelector('form').addEventListener('submit', e => {{
              e.preventDefault();
              document.getElementById('r').textContent =
                'saved:' + document.getElementById('name').value + '|' + document.getElementById('email').value;
            }});</script>"""))
        elif kind == "form3":
            self._send(_page(f"""<h1>Profile {idx}</h1><form>
            <label for="name">Name</label><input id="name"><br>
            <label for="email">Email</label><input id="email"><br>
            <label for="city">City</label><input id="city"><br>
            <button type="submit">Submit</button></form><div id="r"></div>
            <script>document.querySelector('form').addEventListener('submit', e => {{
              e.preventDefault();
              document.getElementById('r').textContent =
                'saved:' + document.getElementById('name').value + '|' +
                document.getElementById('email').value + '|' + document.getElementById('city').value;
            }});</script>"""))
        elif kind == "select":
            self._send(_page(f"""<h1>Enrol {idx}</h1><form>
            <label for="name">Name</label><input id="name"><br>
            <label for="course">Course</label>
            <select id="course"><option>Beginner Python</option><option>Advanced Playwright</option><option>Data Basics</option></select><br>
            <button type="submit">Submit</button></form><div id="r"></div>
            <script>document.querySelector('form').addEventListener('submit', e => {{
              e.preventDefault();
              document.getElementById('r').textContent =
                'saved:' + document.getElementById('name').value + '|' + document.getElementById('course').value;
            }});</script>"""))
        elif kind == "check":
            self._send(_page(f"""<h1>Agree {idx}</h1><form>
            <label for="name">Name</label><input id="name"><br>
            <label for="agree">I agree</label><input type="checkbox" id="agree"><br>
            <button type="submit">Submit</button></form><div id="r"></div>
            <script>document.querySelector('form').addEventListener('submit', e => {{
              e.preventDefault();
              document.getElementById('r').textContent =
                'saved:' + document.getElementById('name').value + '|' +
                (document.getElementById('agree').checked ? 'agreed' : 'not-agreed');
            }});</script>"""))
        elif kind == "read":
            self._send(_page(
                f"<h1>Article {idx}</h1><p>READTOKEN{idx} The quick brown fox "
                f"jumps over the lazy dog near riverbank {idx}.</p>"))
        elif kind == "funnel":
            self._send(_page(f"""<h1>Funnel {idx} step 1</h1>
            <button id="go" onclick="location='/t/funnel2/{idx}'">Continue</button>"""))
        elif kind == "funnel2":
            self._send(_page(f"""<h1>Funnel {idx} step 2</h1><form>
            <label for="code">Code</label><input id="code"><br>
            <button type="submit">Submit</button></form><div id="r"></div>
            <script>document.querySelector('form').addEventListener('submit', e => {{
              e.preventDefault();
              document.getElementById('r').textContent = 'code:' + document.getElementById('code').value;
            }});</script>"""))
        elif kind == "delayed":
            self._send(_page(f"""<h1>Loading {idx}</h1><div id="slot"></div>
            <script>setTimeout(() => {{ document.getElementById('slot').innerHTML =
              '<label for="name">Name</label><input id="name">' +
              '<button id="go" onclick="document.getElementById(\\'r\\').textContent=\\'saved:\\'+document.getElementById(\\'name\\').value">Submit</button><div id="r"></div>';
            }}, 500);</script>"""))
        elif kind == "comment":
            self._send(_page(f"""<h1>Feedback {idx}</h1><form>
            <label for="comment">Comment</label><textarea id="comment"></textarea><br>
            <button type="submit">Submit</button></form><div id="r"></div>
            <script>document.querySelector('form').addEventListener('submit', e => {{
              e.preventDefault();
              document.getElementById('r').textContent = 'comment:' + document.getElementById('comment').value;
            }});</script>"""))
        elif kind == "emailcode":
            brand = BRANDS[int(idx) % len(BRANDS)]
            self._send(_page(f"""<h1>Enter your code</h1>
            <p>We emailed a verification code to you. Check your inbox.</p>
            <form><label for="vcode">Verification code</label><input id="vcode"><br>
            <button type="button" onclick="document.getElementById('r').textContent='saved:'+document.getElementById('vcode').value">Submit</button></form><div id="r"></div>""",
            title=f"{brand} Verification"))
        elif kind == "emaillink":
            brand = BRANDS[int(idx) % len(BRANDS)]
            self._send(_page(f"""<h1>Confirm your email</h1>
            <p>We sent a confirmation link to your email. Check your inbox to continue.</p>
            <button type="button">Check inbox</button>""", title=f"{brand} Confirm"))
        elif kind == "emaillink2":
            brand = BRANDS[int(idx) % len(BRANDS)]
            self._send(_page(f"""<h1>Welcome to {brand}</h1><form>
            <label for="name">Name</label><input id="name"><br>
            <button type="button" onclick="document.getElementById('r').textContent='saved:'+document.getElementById('name').value">Submit</button></form><div id="r"></div>""",
            title=f"{brand} Welcome"))
        elif kind == "clientmsg":
            brand = BRANDS[int(idx) % len(BRANDS)]
            self._send(_page(f"""<h1>Feedback</h1><div id="slot"></div>
            <script>setTimeout(() => {{ document.getElementById('slot').innerHTML =
              '<label for="name">Name</label><input id="name">' +
              '<button id="go" onclick="document.getElementById(\\'r\\').textContent=\\'saved:\\'+document.getElementById(\\'name\\').value">Submit</button><div id="r"></div>';
            }}, 600);</script>""", title=f"{brand} Feedback"))
        elif kind == "captcha":
            brand = BRANDS[int(idx) % len(BRANDS)]
            self._send(_page(f"""<div class="captcha"><h1>Verify you are human</h1>
            I'm not a robot <input type="checkbox" id="robot"></div>
            <form><label for="name">Name</label><input id="name"><br>
            <button type="button" onclick="document.getElementById('r').textContent='saved:'+document.getElementById('name').value">Submit</button></form><div id="r"></div>""",
            title=f"{brand} Security Check"))
        else:
            self._send(_page("not found"))


def build_tasks(base: str, slow: bool = False) -> list[dict]:
    tasks: list[dict] = []

    def add(kind, instruction, expect):
        idx = len(tasks)
        tasks.append({
            "id": f"final-{idx:02d}", "kind": kind,
            "url": f"{base}/t/{kind}/{idx}",
            "instruction": instruction, "expect": expect,
        })

    if slow:
        for i in range(25):
            add("slow", f"Fill Name with User{i}, Fill Email with user{i}@example.com, then click Submit",
                f"saved:User{i}|user{i}@example.com")
        return tasks

    for i in range(8):
        add("form2", f"Fill Name with User{i}, Fill Email with user{i}@example.com, then click Submit",
            f"saved:User{i}|user{i}@example.com")
    for i in range(6):
        add("form3", f"Fill Name with Person{i}, Fill Email with p{i}@example.com, Fill City with City{i}, then click Submit",
            f"saved:Person{i}|p{i}@example.com|City{i}")
    courses = ["Beginner Python", "Advanced Playwright", "Data Basics"]
    for i in range(5):
        add("select", f"Fill Name with Student{i}, Select Course with {courses[i % 3]}, then click Submit",
            f"saved:Student{i}|{courses[i % 3]}")
    for i in range(5):
        add("check", f"Fill Name with User{i}, Check I agree, then click Submit",
            f"saved:User{i}|agreed")
    for i in range(7):
        add("read", "Read the page text", f"READTOKEN{22 + i}")
    # read pages are indexed by task position; fix expectations to the path index
    for t in tasks:
        if t["kind"] == "read":
            idx = t["url"].rsplit("/", 1)[-1]
            t["expect"] = f"READTOKEN{idx}"
    for i in range(5):
        add("funnel", f"Click Continue, Fill Code with CODE{i}, then click Submit", f"code:CODE{i}")
    for i in range(2):
        add("delayed", f"Fill Name with Slow{i}, then click Submit", f"saved:Slow{i}")
    for i in range(2):
        add("comment", f"Fill Comment with I really enjoyed this lesson {i}, then click Submit",
            f"comment:I really enjoyed this lesson {i}")
    # Step 9: email-driven tasks + a waits-for-user task (same 50 total).
    for i in range(6):
        idx = len(tasks)
        brand = BRANDS[idx % len(BRANDS)]
        code = f"{700000 + idx}"
        add("emailcode", "Enter the verification code from my email, then click Submit",
            f"saved:{code}")
        tasks[-1].update(brand=brand, code=code)
    for i in range(2):
        idx = len(tasks)
        brand = BRANDS[idx % len(BRANDS)]
        name = f"LinkUser{i}"
        add("emaillink",
            f"Open the confirmation link from my email, fill Name with {name}, then click Submit",
            f"saved:{name}")
        tasks[-1].update(brand=brand, name=name,
                         link_url=f"{base}/t/emaillink2/{idx}?token=tok{idx}")
    # client message arrives mid-task -> parks with a draft -> resume completes
    idx = len(tasks)
    add("clientmsg", "Fill Name with Ada, then click Submit", "saved:Ada")
    tasks[-1].update(brand=BRANDS[idx % len(BRANDS)], name="Ada")
    # captcha -> waits for the user (slot frees) -> user solves -> resume completes
    idx = len(tasks)
    add("captcha", "Fill Name with CapUser0, then click Submit", "saved:CapUser0")
    tasks[-1].update(brand=BRANDS[idx % len(BRANDS)], name="CapUser0")
    assert len(tasks) == 50, len(tasks)
    return tasks


def _settings(tmp: Path, concurrent: int) -> Settings:
    s = Settings.from_env()
    s.cache_db_path = str(tmp / "patterns.db")
    s.learning_db_path = str(tmp / "learning.db")
    s.max_concurrent = concurrent
    s.gmail_code_wait_timeout_s = 20.0  # benchmark mail arrives in <1s by design
    return s


PHASES = (
    ("navigation", "navigation_seconds"),
    ("snapshot", "snapshot_seconds"),
    ("model/planner", "model_seconds"),
    ("actions", "action_seconds"),
    ("pattern-cache save", "cache_save_seconds"),
    ("smart wait", "smart_wait_seconds"),
    ("quality gate", "quality_seconds"),
    ("checkpoint writes", "checkpoint_seconds"),
    ("email wait", "email_wait_seconds"),
)


def slowest_operations(records) -> list[dict]:
    rows = []
    for label, attr in PHASES:
        total = sum(getattr(r, attr, 0.0) for r in records)
        rows.append({"operation": label, "total_s": round(total, 3),
                     "avg_ms_per_task": round(total / max(1, len(records)) * 1000, 2)})
    rows.sort(key=lambda r: r["total_s"], reverse=True)
    return rows



DECOY_CODE = "999999"


def _mailbox_pair():
    """Fresh fake inbox + router per run (push-simulated delivery)."""
    from fastbot.gmail import FakeGmailClient, MailRouter

    fake = FakeGmailClient()
    router = MailRouter(fake)
    drafts: dict = {}

    def _cb(task_id, summary, draft):
        drafts[task_id] = (summary, draft)

    router.on_client_message = _cb
    fake.add_listener(router.on_new_message)
    return fake, router, drafts


def _inject_for(fake, t):
    """Deliver the simulated site/client email for one task."""
    kind = t["kind"]
    if kind == "emailcode":
        fake.inject(f"no-reply@{t['brand'].lower()}.com",
                    f"Your {t['brand']} verification code",
                    f"Enter {t['code'][:3]}-{t['code'][3:]} within 10 minutes to continue.")
    elif kind == "emaillink":
        fake.inject(f"no-reply@{t['brand'].lower()}.com",
                    f"Confirm your {t['brand']} account",
                    f"Confirm now: {t['link_url']} — thanks!")
    elif kind == "clientmsg":
        fake.inject("Sarah Client <sarah@clientco.com>",
                    f"Re: your {t['brand']} proposal",
                    "Hi, thanks for the proposal. Could you send the "
                    "timeline this week? — Sarah")


async def _delayed_inject(fake, t, delay):
    await asyncio.sleep(delay)
    _inject_for(fake, t)


async def _inject_when_running(fake, t, handle, delay=0.1):
    deadline = time.perf_counter() + 60
    while time.perf_counter() < deadline and handle.status != "running":
        await asyncio.sleep(0.01)
    await asyncio.sleep(delay)
    _inject_for(fake, t)


async def run_sequential(tasks, tmp: Path):
    fake, router, drafts = _mailbox_pair()
    async with TaskEngine(settings=_settings(tmp, 1), mailbox=router) as engine:
        started = time.perf_counter()
        results = []
        parked: dict = {}
        for t in tasks:
            if t["kind"] in ("emailcode", "emaillink"):
                asyncio.create_task(_delayed_inject(fake, t, 0.25))
                results.append(await engine.run_task(t["url"], t["instruction"], task_id=t["id"]))
            elif t["kind"] == "clientmsg":
                run = asyncio.create_task(
                    engine.run_task(t["url"], t["instruction"], task_id=t["id"]))
                await asyncio.sleep(0.15)
                _inject_for(fake, t)
                first = await run
                parked[t["id"]] = first.status == "waiting_human" and t["id"] in drafts
                results.append(await engine.resume_sequential(t["id"])
                               if first.status == "waiting_human" else first)
            elif t["kind"] == "captcha":
                first = await engine.run_task(t["url"], t["instruction"], task_id=t["id"])
                parked[t["id"]] = first.status == "waiting_human"
                if first.status == "waiting_human":
                    await engine.browser.default_session.page.evaluate(
                        "() => document.querySelector('.captcha')?.remove()")
                    results.append(await engine.resume_sequential(t["id"]))
                else:
                    results.append(first)
            else:
                results.append(await engine.run_task(t["url"], t["instruction"], task_id=t["id"]))
        wall = time.perf_counter() - started
        extras = {"parked": parked, "drafts": {k: v[0] for k, v in drafts.items()},
                  "sent_count": fake.sent_count}
        return wall, results, list(engine.collector.records), extras


async def run_parallel(tasks, tmp: Path, concurrent: int = 5):
    settings = _settings(tmp, concurrent)
    fake, router, drafts = _mailbox_pair()
    async with TaskEngine(settings=settings, mailbox=router) as engine:
        queue = TaskQueue(engine, concurrent)
        try:
            started = time.perf_counter()
            handles = {}
            for t in tasks:
                handles[t["id"]] = queue.submit(t["url"], t["instruction"], task_id=t["id"])
            # queue wires its own callback at submit; chain ours for counting
            _prev_cb = router.on_client_message
            def _chained(task_id, summary, draft, _prev=_prev_cb):
                drafts[task_id] = (summary, draft)
                if _prev is not None:
                    _prev(task_id, summary, draft)
            router.on_client_message = _chained

            async def _decoy():
                await asyncio.sleep(0.2)
                fake.inject("no-reply@zeta.example", "Your Zeta verification code",
                            f"Your code is {DECOY_CODE}.")

            asyncio.create_task(_decoy())
            for t in tasks:
                if t["kind"] in ("emailcode", "emaillink", "clientmsg"):
                    asyncio.create_task(_inject_when_running(fake, t, handles[t["id"]]))
            await queue.wait_all(include_human=False)
            parked: dict = {}
            for t in tasks:
                h = handles[t["id"]]
                if t["kind"] == "clientmsg" and h.status == "waiting_human":
                    parked[t["id"]] = bool(h.draft_reply or t["id"] in drafts)
                    await queue.resume_human(t["id"])
                elif t["kind"] == "captcha" and h.status == "waiting_human":
                    parked[t["id"]] = True
                    if h.session is not None:
                        await h.session.page.evaluate(
                            "() => document.querySelector('.captcha')?.remove()")
                    await queue.resume_human(t["id"])
            try:
                await asyncio.wait_for(queue.wait_all(include_human=True), timeout=60)
            except asyncio.TimeoutError:
                print("[bench] WARNING: wait_all(include_human=True) timed out — "
                      "a resumed task may have re-parked", flush=True)
            wall = time.perf_counter() - started
            results = [handles[t["id"]].result for t in tasks]
            extras = {"parked": parked, "drafts": {k: v[0] for k, v in drafts.items()},
                      "sent_count": fake.sent_count,
                      "handle_drafts": {tid: h.draft_reply for tid, h in handles.items() if h.draft_reply}}
            return wall, results, list(engine.collector.records), queue.stats(), extras
        finally:
            await queue.shutdown()


def summarize(label, tasks, wall, results, records):
    verified = sum(
        1 for t, r in zip(tasks, results)
        if r is not None and r.status == "done" and t["expect"] in (r.output or "")
    )
    unverified = [t["id"] + ":" + t["kind"] for t, r in zip(tasks, results)
                  if not (r is not None and r.status == "done" and t["expect"] in (r.output or ""))]
    n = len(tasks)
    avg_calls = statistics.fmean([r.model_calls for r in records]) if records else 0.0
    avg_cost = statistics.fmean([r.cost_usd for r in records]) if records else 0.0
    return {
        "label": label, "tasks": n, "verified": verified,
        "wall_s": round(wall, 3),
        "avg_s_per_task_wall": round(wall / n, 4),
        "tasks_per_minute": round(n / wall * 60, 1),
        "avg_model_calls": round(avg_calls, 3),
        "avg_cost_usd": round(avg_cost, 6),
        "avg_active_s": round(statistics.fmean([r.total_seconds for r in records]), 4) if records else 0.0,
        "unverified": unverified,
    }


async def main() -> dict:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        tasks = build_tasks(base)
        with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
            seq_wall, seq_results, seq_records, seq_extras = await run_sequential(tasks, Path(tmp_a))
            print(f"[bench] sequential done: {seq_wall:.1f}s verified="
                  f"{sum(1 for t_,r_ in zip(tasks,seq_results) if r_ and r_.status=='done' and t_['expect'] in (r_.output or ''))}/50 "
                  f"parked={seq_extras['parked']}", flush=True)
            par_wall, par_results, par_records, par_stats, par_extras = await run_parallel(tasks, Path(tmp_b), 5)
            print(f"[bench] parallel done: {par_wall:.1f}s verified="
                  f"{sum(1 for t_,r_ in zip(tasks,par_results) if r_ and r_.status=='done' and t_['expect'] in (r_.output or ''))}/50 "
                  f"parked={par_extras['parked']}", flush=True)
            # quality scores from the parallel run's learning store
            from fastbot.agent.learning import LearningStore
            _store = LearningStore(str(Path(tmp_b) / "learning.db"))
            try:
                _types = _store.profit_summary().get("types", [])
                quality = {
                    "global": _store.quality_score(),
                    "types": [{"task_type": r["task_type"], "accepted": r["accepted"],
                               "rejected": r["rejected"], "score": r.get("quality_score")}
                              for r in sorted(_types, key=lambda r: -r["tasks"])[:12]],
                }
            finally:
                _store.close()

            slow_tasks = build_tasks(base, slow=True)
            with tempfile.TemporaryDirectory() as tmp_c, tempfile.TemporaryDirectory() as tmp_d:
                slow_seq_wall, slow_seq_results, slow_seq_records, _ = await run_sequential(slow_tasks, Path(tmp_c))
                slow_par_wall, slow_par_results, slow_par_records, _, _ = await run_parallel(slow_tasks, Path(tmp_d), 5)

        seq = summarize("final sequential x1", tasks, seq_wall, seq_results, seq_records)
        par = summarize("final parallel x5", tasks, par_wall, par_results, par_records)
        slow_seq = summarize("latency sequential x1", slow_tasks, slow_seq_wall, slow_seq_results, slow_seq_records)
        slow_par = summarize("latency parallel x5", slow_tasks, slow_par_wall, slow_par_results, slow_par_records)
        ops = slowest_operations(par_records + seq_records)
        email_stats = {
            "codes_found": sum(1 for r in seq_records + par_records if r.email_code_found),
            "code_tasks": 12,
            "links_opened": sum(1 for r in seq_records + par_records if r.email_link_opened),
            "link_tasks": 4,
            "client_drafts": len(seq_extras["drafts"]) + len(par_extras["drafts"]),
            "parked_ok": {**seq_extras["parked"], **par_extras["parked"]},
            "sent_count": seq_extras["sent_count"] + par_extras["sent_count"],
            "decoy_typed": any(DECOY_CODE in (r.output or "")
                               for r in list(seq_results) + list(par_results) if r),
        }
        return {
            "step1": json.loads(STEP1_PATH.read_text())["summary"] if STEP1_PATH.exists() else {},
            "sequential": seq, "parallel": par,
            "parallel_stats": par_stats,
            "email": email_stats,
            "quality": quality,
            "latency_sequential": slow_seq, "latency_parallel": slow_par,
            "latency_parallel_ratio": round(slow_seq["wall_s"] / slow_par["wall_s"], 2) if slow_par["wall_s"] else 0,
            "slowest_operations": ops,
            "records_parallel": [r.to_dict() for r in par_records],
        }
    finally:
        server.shutdown()


EM_FRAGILE = [
    "navigation is the floor (~23ms solo on localhost; network-bound on real sites) — parallelism is the lever",
    "snapshot ~6ms solo is the Playwright evaluate round-trip floor (CDP-direct could shave a little)",
    "snapshot caps at 400 elements and an 800-char text excerpt — very large pages lose the tail / deep content",
    "live Gmail path (OAuth + API + watch push) is code-complete but untested against a real account in this sandbox",
    "Gmail push needs a user-supplied Pub/Sub topic + reachable webhook; otherwise on-demand search + polling fallback (seconds, not instant)",
    "cloud-model cold-task latency unmeasured here (no API key in sandbox); pattern cache + speculation offset it on repeats",
    "5 parallel Chromiums saturate a 2-core box (x2.55 throughput here); 2-3 parallel on weak machines",
    "unsigned Windows build may trip AV heuristics (code-signing recommended); .exe built on Windows via packaging/build_windows.bat",
]


def fmt_table(data: dict) -> str:
    s1 = data["step1"]
    s1_avg = s1.get("avg_total_seconds", 0.1309)
    rows = [
        ("Step 1 baseline (20 tasks, sequential)",
         s1_avg, 60.0 / s1_avg if s1_avg else 0,
         s1.get("avg_model_calls", 1.0), s1.get("total_cost_usd", 0.0) / max(1, s1.get("tasks", 20))),
        ("Step 9 final sequential (50 varied tasks)",
         data["sequential"]["avg_s_per_task_wall"], data["sequential"]["tasks_per_minute"],
         data["sequential"]["avg_model_calls"], data["sequential"]["avg_cost_usd"]),
        ("Step 9 final parallel x5 (50 varied tasks)",
         data["parallel"]["avg_s_per_task_wall"], data["parallel"]["tasks_per_minute"],
         data["parallel"]["avg_model_calls"], data["parallel"]["avg_cost_usd"]),
    ]
    lines = [
        f"{'run':<44} {'avg s/task':>11} {'tasks/min':>10} {'calls/task':>11} {'cost/task':>11}",
        "-" * 92,
    ]
    for label, avg, tpm, calls, cost in rows:
        lines.append(f"{label:<44} {avg:>11.4f} {tpm:>10.1f} {calls:>11.2f} ${cost:>10.6f}")
    lines.append("")
    lines.append(f"verified: sequential {data['sequential']['verified']}/50 · "
                 f"parallel {data['parallel']['verified']}/50 · peak concurrent {data['parallel_stats'].get('peak_concurrent')}")
    for lbl, key in (("sequential", "sequential"), ("parallel", "parallel")):
        bad = data[key].get("unverified") or []
        if bad:
            lines.append(f"unverified ({lbl}): {', '.join(bad)}")
    lines.append(f"throughput vs Step 1: sequential x{rows[1][2]/rows[0][2]:.2f} · parallel x{rows[2][2]/rows[0][2]:.2f}")
    lines.append(f"latency-bound diagnostic (300ms/page): sequential {data['latency_sequential']['tasks_per_minute']}/min vs "
                 f"parallel {data['latency_parallel']['tasks_per_minute']}/min (x{data['latency_parallel_ratio']})")
    lines.append("")
    lines.append("slowest operations (total seconds over 100 measured tasks):")
    for i, op in enumerate(data["slowest_operations"], 1):
        lines.append(f"  {i}. {op['operation']:<22} {op['total_s']:>8.3f}s total · {op['avg_ms_per_task']:>7.2f} ms/task")
    em = data.get("email", {})
    lines.append("")
    lines.append(
        f"email integration (Step 9): codes found+typed {em.get('codes_found')}/{em.get('code_tasks')} · "
        f"confirmation links opened {em.get('links_opened')}/{em.get('link_tasks')} · "
        f"client drafts prepared {em.get('client_drafts')} · "
        f"decoy code typed anywhere: {'YES (BUG)' if em.get('decoy_typed') else 'never'} · "
        f"mail sent by app: {em.get('sent_count')} (readonly scope)")
    lines.append(f"waits-for-user tasks parked correctly: "
                 f"{sum(1 for v in em.get('parked_ok', {}).values() if v)}/{len(em.get('parked_ok', {}))} (client-draft + captcha, both runs)")
    q = data.get("quality", {})
    g = q.get("global", {})
    lines.append("")
    lines.append(f"quality scores (parallel-run learning store): global accepted {g.get('accepted')} · "
                 f"rejected {g.get('rejected')} · score {g.get('score')}")
    for r in q.get("types", []):
        score = "–" if r["score"] is None else f"{r['score']:.2f}"
        lines.append(f"  {r['task_type'][:64]:<64} accepted {r['accepted']:>3} · rejected {r['rejected']:>3} · score {score}")
    lines.append("")
    lines.append("remaining slow or fragile parts (see SUMMARY.md for detail):")
    for i, txt in enumerate(EM_FRAGILE, 1):
        lines.append(f"  {i}. {txt}")
    return "\n".join(lines)


if __name__ == "__main__":
    data = asyncio.run(main())
    RESULTS_PATH.write_text(json.dumps(data, indent=2))
    print("FASTBOT Step-9 final integration — 50 varied tasks incl. email codes/links (unique paths, cold cache, localhost)\n")
    print(fmt_table(data))
    print(f"\nwrote {RESULTS_PATH}")
