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


def _page(body: str) -> str:
    return f"<!doctype html><html><head><title>T</title></head><body>{body}</body></html>"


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
        parts = [p for p in self.path.split("/") if p]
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

    for i in range(10):
        add("form2", f"Fill Name with User{i}, Fill Email with user{i}@example.com, then click Submit",
            f"saved:User{i}|user{i}@example.com")
    for i in range(8):
        add("form3", f"Fill Name with Person{i}, Fill Email with p{i}@example.com, Fill City with City{i}, then click Submit",
            f"saved:Person{i}|p{i}@example.com|City{i}")
    courses = ["Beginner Python", "Advanced Playwright", "Data Basics"]
    for i in range(6):
        add("select", f"Fill Name with Student{i}, Select Course with {courses[i % 3]}, then click Submit",
            f"saved:Student{i}|{courses[i % 3]}")
    for i in range(6):
        add("check", f"Fill Name with User{i}, Check I agree, then click Submit",
            f"saved:User{i}|agreed")
    for i in range(8):
        add("read", "Read the page text", f"READTOKEN{22 + i}")
    # read pages are indexed by task position; fix expectations to the path index
    for t in tasks:
        if t["kind"] == "read":
            idx = t["url"].rsplit("/", 1)[-1]
            t["expect"] = f"READTOKEN{idx}"
    for i in range(6):
        add("funnel", f"Click Continue, Fill Code with CODE{i}, then click Submit", f"code:CODE{i}")
    for i in range(3):
        add("delayed", f"Fill Name with Slow{i}, then click Submit", f"saved:Slow{i}")
    for i in range(3):
        add("comment", f"Fill Comment with I really enjoyed this lesson {i}, then click Submit",
            f"comment:I really enjoyed this lesson {i}")
    assert len(tasks) == 50, len(tasks)
    return tasks


def _settings(tmp: Path, concurrent: int) -> Settings:
    s = Settings.from_env()
    s.cache_db_path = str(tmp / "patterns.db")
    s.learning_db_path = str(tmp / "learning.db")
    s.max_concurrent = concurrent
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
)


def slowest_operations(records) -> list[dict]:
    rows = []
    for label, attr in PHASES:
        total = sum(getattr(r, attr, 0.0) for r in records)
        rows.append({"operation": label, "total_s": round(total, 3),
                     "avg_ms_per_task": round(total / max(1, len(records)) * 1000, 2)})
    rows.sort(key=lambda r: r["total_s"], reverse=True)
    return rows


async def run_sequential(tasks, tmp: Path):
    async with TaskEngine(settings=_settings(tmp, 1)) as engine:
        started = time.perf_counter()
        results = []
        for t in tasks:
            results.append(await engine.run_task(t["url"], t["instruction"], task_id=t["id"]))
        wall = time.perf_counter() - started
        return wall, results, list(engine.collector.records)


async def run_parallel(tasks, tmp: Path, concurrent: int = 5):
    settings = _settings(tmp, concurrent)
    async with TaskEngine(settings=settings) as engine:
        queue = TaskQueue(engine, concurrent)
        try:
            started = time.perf_counter()
            for t in tasks:
                queue.submit(t["url"], t["instruction"], task_id=t["id"])
            await queue.wait_all()
            wall = time.perf_counter() - started
            handles = list(queue.handles.values())
            results = [h.result for h in handles]
            return wall, results, list(engine.collector.records), queue.stats()
        finally:
            await queue.shutdown()


def summarize(label, tasks, wall, results, records):
    verified = sum(
        1 for t, r in zip(tasks, results)
        if r is not None and r.status == "done" and t["expect"] in (r.output or "")
    )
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
    }


async def main() -> dict:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        tasks = build_tasks(base)
        with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
            seq_wall, seq_results, seq_records = await run_sequential(tasks, Path(tmp_a))
            par_wall, par_results, par_records, par_stats = await run_parallel(tasks, Path(tmp_b), 5)

            slow_tasks = build_tasks(base, slow=True)
            with tempfile.TemporaryDirectory() as tmp_c, tempfile.TemporaryDirectory() as tmp_d:
                slow_seq_wall, slow_seq_results, slow_seq_records = await run_sequential(slow_tasks, Path(tmp_c))
                slow_par_wall, slow_par_results, slow_par_records, _ = await run_parallel(slow_tasks, Path(tmp_d), 5)

        seq = summarize("final sequential x1", tasks, seq_wall, seq_results, seq_records)
        par = summarize("final parallel x5", tasks, par_wall, par_results, par_records)
        slow_seq = summarize("latency sequential x1", slow_tasks, slow_seq_wall, slow_seq_results, slow_seq_records)
        slow_par = summarize("latency parallel x5", slow_tasks, slow_par_wall, slow_par_results, slow_par_records)
        ops = slowest_operations(par_records + seq_records)
        return {
            "step1": json.loads(STEP1_PATH.read_text())["summary"] if STEP1_PATH.exists() else {},
            "sequential": seq, "parallel": par,
            "parallel_stats": par_stats,
            "latency_sequential": slow_seq, "latency_parallel": slow_par,
            "latency_parallel_ratio": round(slow_seq["wall_s"] / slow_par["wall_s"], 2) if slow_par["wall_s"] else 0,
            "slowest_operations": ops,
            "records_parallel": [r.to_dict() for r in par_records],
        }
    finally:
        server.shutdown()


def fmt_table(data: dict) -> str:
    s1 = data["step1"]
    s1_avg = s1.get("avg_total_seconds", 0.1309)
    rows = [
        ("Step 1 baseline (20 tasks, sequential)",
         s1_avg, 60.0 / s1_avg if s1_avg else 0,
         s1.get("avg_model_calls", 1.0), s1.get("total_cost_usd", 0.0) / max(1, s1.get("tasks", 20))),
        ("Step 8 final sequential (50 varied tasks)",
         data["sequential"]["avg_s_per_task_wall"], data["sequential"]["tasks_per_minute"],
         data["sequential"]["avg_model_calls"], data["sequential"]["avg_cost_usd"]),
        ("Step 8 final parallel x5 (50 varied tasks)",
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
    lines.append(f"throughput vs Step 1: sequential x{rows[1][2]/rows[0][2]:.2f} · parallel x{rows[2][2]/rows[0][2]:.2f}")
    lines.append(f"latency-bound diagnostic (300ms/page): sequential {data['latency_sequential']['tasks_per_minute']}/min vs "
                 f"parallel {data['latency_parallel']['tasks_per_minute']}/min (x{data['latency_parallel_ratio']})")
    lines.append("")
    lines.append("slowest operations (total seconds over 100 measured tasks):")
    for i, op in enumerate(data["slowest_operations"], 1):
        lines.append(f"  {i}. {op['operation']:<22} {op['total_s']:>8.3f}s total · {op['avg_ms_per_task']:>7.2f} ms/task")
    return "\n".join(lines)


if __name__ == "__main__":
    data = asyncio.run(main())
    RESULTS_PATH.write_text(json.dumps(data, indent=2))
    print("FASTBOT Step-8 final audit — 50 varied tasks (unique paths, cold cache, localhost)\n")
    print(fmt_table(data))
    print(f"\nwrote {RESULTS_PATH}")
