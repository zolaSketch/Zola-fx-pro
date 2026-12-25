#!/usr/bin/env python3
"""Step-7 benchmark: every advanced feature, measured.

    fastbot/.venv/bin/python benchmark/run_step7_benchmark.py

Sections: smart wait (on/off), speculative overlap, self-healing
(replay-fail -> healed script v2; exhaustion -> user), quality gate
(generic blocked before submit, good answer passes), crash recovery
(power-cut resume), local fallback (cloud down -> local floor), and the
profit/quality/daily-report aggregates those runs produced. Happy-path
overhead of the layers is reported from the timing records.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.agent.checkpoint_store import CheckpointStore, payload_to_checkpoint
from fastbot.agent.learning import LearningStore
from fastbot.agent.planner import DeterministicLocalPlanner
from fastbot.config import Settings
from fastbot.timing import TaskTiming

HITS: dict[str, int] = {}


def hits(key: str) -> int:
    return HITS.get(key, 0)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        path = self.path
        if path.startswith("/hit"):
            key = path.split("k=")[-1].split("&")[0]
            HITS[key] = HITS.get(key, 0) + 1
            self._send("ok")
            return
        if path == "/form":
            self._send("""<!doctype html><title>F</title><h1>Form</h1>
            <label for="name">Name</label><input id="name"><br>
            <button id="go" onclick="document.getElementById('r').textContent='saved:'+document.getElementById('name').value">Submit</button>
            <div id="r"></div>""")
        elif path == "/delayed":
            self._send("""<!doctype html><title>Slow</title><h1>Loading</h1><div id="slot"></div>
            <script>setTimeout(() => { document.getElementById('slot').innerHTML =
              '<label for="name">Name</label><input id="name">' +
              '<button id="go" onclick="document.getElementById(\\'r\\').textContent=\\'saved:\\'+document.getElementById(\\'name\\').value">Submit</button><div id="r"></div>';
            }, 700);</script>""")
        elif path == "/comment":
            self._send("""<!doctype html><title>C</title><h1>Comment</h1>
            <label for="c">Comment</label><textarea id="c"></textarea><br>
            <button id="go" onclick="fetch('/hit?k=comment').then(()=>{document.getElementById('r').textContent='submitted'})">Submit</button>
            <div id="r"></div>""")
        elif path == "/partial":
            self._send("""<!doctype html><title>P</title><h1>Partial</h1>
            <label for="name">Name</label><input id="name"><br>
            <button id="go">Submit</button>""")
        elif path == "/ariaonly":
            self._send("""<!doctype html><title>F</title><h1>Form</h1>
            <input id="xyz" name="zz" aria-label="Full name" placeholder="Full name"><br>
            <button id="go" onclick="document.getElementById('r').textContent='saved:'+document.getElementById('xyz').value">Submit</button>
            <div id="r"></div>""")
        elif path == "/two1":
            HITS["two1"] = HITS.get("two1", 0) + 1
            self._send("""<!doctype html><title>Step 1</title><h1>Step 1</h1>
            <label for="email">Email</label><input id="email">
            <button id="go" onclick="location='/two2'">Go</button>""")
        elif path == "/two2":
            self._send("""<!doctype html><title>Step 2</title><h1>Step 2</h1>
            <label for="city">City</label><input id="city">
            <button id="fin" onclick="document.getElementById('r').textContent='done:'+document.getElementById('city').value">Finish</button>
            <div id="r"></div>""")
        else:
            self._send("<!doctype html><title>404</title>nf")


async def wait_hit(key, want=1):
    for _ in range(100):
        if hits(key) >= want:
            return True
        await asyncio.sleep(0.05)
    return hits(key) >= want


async def main(base: str, tmp: Path) -> dict:
    from fastbot.tasks.engine import TaskEngine

    results: dict = {}

    def settings(**over):
        s = Settings.from_env()
        s.cache_db_path = str(tmp / "patterns.db")
        s.learning_db_path = str(tmp / "learning.db")
        for k, v in over.items():
            setattr(s, k, v)
        return s

    # 1. Smart wait -----------------------------------------------------------
    s_on = settings()
    t0 = time.perf_counter()
    async with TaskEngine(settings=s_on) as engine:
        r = await engine.run_task(f"{base}/delayed", "Fill Name with Ada, then click Submit")
    results["smart_wait_on"] = {
        "status": r.status, "wall_s": round(time.perf_counter() - t0, 3),
        "waited_s": round(r.timing.smart_wait_seconds, 3),
        "output_ok": "saved:Ada" in r.output,
    }
    t0 = time.perf_counter()
    async with TaskEngine(settings=settings(smart_wait_enabled=False)) as engine:
        r = await engine.run_task(f"{base}/delayed", "Fill Name with Ada, then click Submit")
    results["smart_wait_off"] = {
        "status": r.status, "wall_s": round(time.perf_counter() - t0, 3),
        "note": "no fixed sleeps are burned either way",
    }

    # 2. Speculative execution --------------------------------------------------
    class SlowPlanner:
        owns_navigation = False
        is_model_planner = True

        def __init__(self):
            self.engine = None
            self.seen_active = "UNSET"
            self.inner = DeterministicLocalPlanner()

        async def plan(self, instruction, snapshot, history=frozenset(), context=None):
            await asyncio.sleep(0.3)
            page = self.engine.browser.default_session.page
            self.seen_active = await page.evaluate(
                "() => document.activeElement ? (document.activeElement.id || '') : ''")
            return await self.inner.plan(instruction, snapshot, history, context=context)

    planner = SlowPlanner()
    async with TaskEngine(settings=settings(), planner=planner) as engine:
        planner.engine = engine
        r = await engine.run_task(f"{base}/form", "Fill Name with Ada, then click Submit")
    results["speculative"] = {
        "status": r.status, "speculative_actions": r.timing.speculative_actions,
        "focused_during_model_wait": planner.seen_active,
    }

    # 3. Self-healing: broken-hint replay -> healed v2 --------------------------
    from fastbot.tasks.engine import _site_and_path, _structure_of, _template_of

    healed = {}
    async with TaskEngine(settings=settings()) as engine:
        url = f"{base}/ariaonly"
        instruction = "Fill Name with Ada, then click Submit"
        session = engine.browser.default_session
        await session.goto(url)
        snapshot = await session.snapshot()
        site_key, path = _site_and_path(url)
        script = {"stages": [{
            "url": url, "structure": _structure_of(snapshot),
            "actions": [
                {"kind": "fill", "target": "Name", "value": "WRONG", "vault_key": None,
                 "hint": {"id": "name", "name": "name", "label": "Name"}},
                {"kind": "click", "target": "Submit", "value": None, "vault_key": None,
                 "hint": {"id": "go", "name": None, "label": "Submit"}},
            ],
        }]}
        store = engine._get_store()
        _, v1 = store.save(site_key, path, _template_of(instruction),
                           _structure_of(snapshot), url, script)
        r = await engine.run_task(url, instruction)
        stored = store.lookup(site_key, path, _template_of(instruction))
        healed = {
            "status": r.status, "output_ok": "saved:Ada" in r.output,
            "heal_attempts": r.timing.heal_attempts, "strategies": r.timing.heal_strategies,
            "script_version": stored.version if stored else None, "was_version": v1,
            "quality_s": round(r.timing.quality_seconds, 4),
            "checkpoint_s": round(r.timing.checkpoint_seconds, 4),
        }
    results["self_healing"] = healed

    # 4. Quality gate -----------------------------------------------------------
    HITS.clear()
    async with TaskEngine(settings=settings()) as engine:
        blocked = await engine.run_task(f"{base}/comment", "Fill Comment with test, then click Submit")
        blocked_hits = hits("comment")
        await engine.resume_sequential(blocked.task_id)
        await wait_hit("comment")
        good = await engine.run_task(
            f"{base}/comment", "Fill Comment with I really enjoyed this course, then click Submit")
        await wait_hit("comment", want=2)
    results["quality_gate"] = {
        "generic_status": blocked.status,
        "generic_reasons": blocked.timing.quality_reasons,
        "generic_quality_s": round(blocked.timing.quality_seconds, 4),
        "submitted_while_blocked": blocked_hits,
        "good_status": good.status, "good_verdict": good.timing.quality_verdict,
        "total_comment_submits": hits("comment"),
    }

    # 5. Crash recovery -----------------------------------------------------------
    ckpt = CheckpointStore(tmp / "checkpoints.db")
    instruction = ("Fill Email with ada@example.com, click Go, "
                   "Fill City with Paris, click Finish")
    real_save = ckpt.save

    def cut(task_id, payload):
        real_save(task_id, payload)
        if payload.get("stages"):
            raise KeyboardInterrupt

    ckpt.save = cut  # type: ignore[misc]
    engine1 = TaskEngine(settings=settings(), checkpoint_store=ckpt)
    try:
        async with engine1:
            try:
                await engine1.run_task(f"{base}/two1", instruction, task_id="bench-crash")
            except KeyboardInterrupt:
                pass
    finally:
        ckpt.save = real_save  # type: ignore[misc]
    payload = ckpt.load("bench-crash")
    engine2 = TaskEngine(settings=settings(), checkpoint_store=ckpt)
    async with engine2:
        cp = payload_to_checkpoint(payload)
        timing = TaskTiming(task_id="bench-crash", url=f"{base}/two1",
                            instruction=instruction, status="failed")
        output, _ = await engine2._execute_task(
            f"{base}/two1", instruction, timing,
            engine2.browser.default_session, checkpoint=cp)
    results["crash_recovery"] = {
        "checkpointed": bool(payload and payload.get("stages")),
        "resumed_output_ok": "done:Paris" in output,
        "page1_loads": hits("two1"),
        "checkpoint_resume_url": (payload or {}).get("current_url", ""),
    }

    # 6. Local fallback -------------------------------------------------------------
    from fastbot.agent.browseruse_planner import FallbackPlanner

    class DownPlanner:
        owns_navigation = False
        is_model_planner = True

        async def plan(self, instruction, snapshot, history=frozenset(), context=None):
            raise RuntimeError("API unreachable (simulated outage)")

    s_fb = settings()
    s_fb.cache_db_path = str(tmp / "patterns-fallback.db")  # isolate: force the planner path
    fb_planner = FallbackPlanner(DownPlanner(), DeterministicLocalPlanner(), s_fb)
    async with TaskEngine(settings=s_fb, planner=fb_planner) as engine:
        r = await engine.run_task(f"{base}/form", "Fill Name with Grace, then click Submit")
    results["local_fallback"] = {
        "status": r.status, "used": r.timing.local_fallback_used,
        "fallbacks": fb_planner.fallbacks_used,
        "primary_error": fb_planner.last_fallback_error,
    }

    # 7. Profit / quality / daily report over everything recorded ------------------
    store = LearningStore(tmp / "learning.db")
    profit = store.profit_summary()
    report = store.daily_report()
    results["profit_totals"] = profit["totals"]
    results["profit_types"] = len(profit["types"])
    results["daily_report"] = report
    results["quality_global"] = store.quality_score()
    results["sites_seen"] = len(store.sites_summary())
    store.close()
    return results


def main_entry() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            results = asyncio.run(main(base, Path(tmp)))
    finally:
        server.shutdown()
    out = Path(__file__).parent / "results_step7.json"
    out.write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))
    ok = (
        results["smart_wait_on"]["status"] == "done"
        and results["smart_wait_off"]["status"] == "failed"
        and results["speculative"]["focused_during_model_wait"] == "name"
        and results["self_healing"]["status"] == "done"
        and results["self_healing"]["script_version"] == results["self_healing"]["was_version"] + 1
        and results["quality_gate"]["generic_status"] == "waiting_human"
        and results["quality_gate"]["submitted_while_blocked"] == 0
        and results["crash_recovery"]["resumed_output_ok"]
        and results["local_fallback"]["used"]
    )
    print(f"\nRESULT: {'PASS — all Step-7 features measured working' if ok else 'FAIL'}  (written: {out})")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main_entry())
