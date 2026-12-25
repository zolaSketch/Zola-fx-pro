#!/usr/bin/env python3
"""FASTBOT Step-1 benchmark: 20 simple page tasks through ONE persistent browser.

Run:  fastbot/.venv/bin/python fastbot/benchmark/run_benchmark.py

Pages are generated locally and served on 127.0.0.1 (no Internet latency in
these numbers — stated plainly so the results are not oversold). Each task's
result is verified against an expected string read back from the page.
Diagnostics at the end quantify the classic slowdowns (cold browser launch,
screenshot, networkidle wait, full AX tree) so Step 2+ can remove them.
"""
from __future__ import annotations

import asyncio
import json
import platform
import statistics
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]  # fastbot/
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.config import Settings  # noqa: E402
from fastbot.tasks.engine import TaskEngine  # noqa: E402

RESULTS_PATH = Path(__file__).resolve().parent / "results.json"
BASELINE_PATH = Path(__file__).resolve().parent / "results_step1.json"


def _form_page(title: str, fields: list[str], result_prefix: str) -> str:
    inputs = "".join(
        f'<label for="{f.lower()}">{f}</label>'
        f'<input id="{f.lower()}" name="{f.lower()}"><br>' for f in fields
    )
    reads = "; ".join(
        f"const {f.lower()} = document.getElementById('{f.lower()}').value" for f in fields
    )
    shown = " + ' | ' + ".join(f"{f.lower()}" for f in fields)
    return f"""<!doctype html><title>{title}</title><h1>{title}</h1>
<form id="f">{inputs}<button type="submit">Submit</button></form>
<div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {{
  e.preventDefault(); {reads};
  document.getElementById('result').textContent = '{result_prefix}: ' + {shown};
}});</script>"""


def _select_page() -> str:
    return """<!doctype html><title>Enrol</title><h1>Enrol</h1>
<form id="f">
<label for="name">Name</label><input id="name" name="name"><br>
<label for="course">Course</label>
<select id="course" name="course">
<option value="beginner-python">Beginner Python</option>
<option value="advanced-playwright">Advanced Playwright</option>
<option value="data-basics">Data Basics</option></select><br>
<label for="agree">I agree</label><input type="checkbox" id="agree" name="agree"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  const n = document.getElementById('name').value;
  const c = document.getElementById('course');
  const agreed = document.getElementById('agree').checked ? 'yes' : 'no';
  document.getElementById('result').textContent =
    'Enrolled ' + n + ' in ' + c.options[c.selectedIndex].text + ' agreed=' + agreed;
});</script>"""


def build_pages() -> dict[str, str]:
    pages: dict[str, str] = {}
    for i in range(8):
        fields = ["Name", "Email", "Message"] + (["Company"] if i % 2 else [])
        pages[f"/form/{i}"] = _form_page(f"Form {i}", fields, f"Received{i}")
    for i in range(4):
        pages[f"/select/{i}"] = _select_page()
    for i in range(4):
        token = f"TOKEN-READ-{i}-XYZ"
        pages[f"/read/{i}"] = (
            f"<!doctype html><title>Read {i}</title><h1>Heading {i}</h1>"
            f"<p>Article {i} body text containing {token} for extraction.</p>"
        )
    for i in range(4):
        pages[f"/funnel/{i}"] = (
            f"<!doctype html><title>Funnel {i}</title><h1>Funnel {i}</h1>"
            f'<a href="/funnel/{i}/step2">Continue</a>'
        )
        pages[f"/funnel/{i}/step2"] = _form_page(f"Step2 {i}", ["Code"], f"Accepted{i}")
    return pages


def build_tasks(base_url: str) -> list[dict]:
    tasks: list[dict] = []
    for i in range(8):
        fields = ["Name", "Email", "Message"] + (["Company"] if i % 2 else [])
        values = {
            "Name": f"User {i}",
            "Email": f"user{i}@example.com",
            "Message": f"Hello from task {i}",
            "Company": f"Acme {i}",
        }
        fills = ", ".join(f"Fill {f} with {values[f]}" for f in fields)
        tasks.append({
            "kind": "form",
            "url": f"{base_url}/form/{i}",
            "instruction": f"{fills}, then click Submit.",
            "expect": f"Received{i}: " + " | ".join(values[f] for f in fields),
        })
    for i in range(4):
        tasks.append({
            "kind": "select+checkbox form",
            "url": f"{base_url}/select/{i}",
            "instruction": (
                f"Fill Name with Learner {i}, Select Course with Advanced Playwright, "
                "Check I agree, then click Submit."
            ),
            "expect": f"Enrolled Learner {i} in Advanced Playwright agreed=yes",
        })
    for i in range(4):
        tasks.append({
            "kind": "read page",
            "url": f"{base_url}/read/{i}",
            "instruction": "Read the page heading and main text.",
            "expect": f"TOKEN-READ-{i}-XYZ",
        })
    for i in range(4):
        tasks.append({
            "kind": "click-through form",
            "url": f"{base_url}/funnel/{i}",
            "instruction": f"Click Continue, Fill Code with CODE{i}, then click Submit.",
            "expect": f"Accepted{i}: CODE{i}",
        })
    assert len(tasks) == 20, len(tasks)
    return tasks


class _Handler(BaseHTTPRequestHandler):
    pages: dict[str, str] = {}

    def do_GET(self):
        body = self.pages.get(self.path)
        if body is None:
            self.send_response(404); self.end_headers(); return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # keep benchmark output clean
        pass


async def run_diagnostics(engine: TaskEngine, base_url: str) -> dict:
    from playwright.async_api import async_playwright

    diag: dict = {}
    page = engine.browser.page

    # 1) Cold-start cost the persistent browser avoids on every task.
    settings = engine.settings
    launch_kwargs: dict = {"headless": settings.headless, "args": ["--no-sandbox"]}
    if settings.chromium_path:
        launch_kwargs["executable_path"] = settings.chromium_path
        from fastbot.config import sandbox_library_env

        extra_env = sandbox_library_env(Path(settings.chromium_path))
        if extra_env:
            launch_kwargs["env"] = {**__import__("os").environ, **extra_env}
    t0 = time.perf_counter()
    async with async_playwright() as pw:
        launched = await pw.chromium.launch(**launch_kwargs)
        t_launch = time.perf_counter() - t0
        extra_page = await launched.new_page()
        t1 = time.perf_counter()
        await extra_page.goto(f"{base_url}/read/0", wait_until="load")
        diag["fresh_browser_goto_after_launch_seconds"] = round(time.perf_counter() - t1, 4)
        await launched.close()
    diag["fresh_browser_launch_seconds"] = round(t_launch, 4)

    # 2) New context on the already-running browser.
    t0 = time.perf_counter()
    ctx = await engine.browser.browser.new_context()
    diag["new_context_seconds"] = round(time.perf_counter() - t0, 4)
    await ctx.close()

    # 3) wait_until="load" vs "networkidle" on the same page.
    t0 = time.perf_counter(); await page.goto(f"{base_url}/read/1", wait_until="load")
    diag["goto_load_seconds"] = round(time.perf_counter() - t0, 4)
    t0 = time.perf_counter(); await page.goto(f"{base_url}/read/1", wait_until="networkidle")
    diag["goto_networkidle_seconds"] = round(time.perf_counter() - t0, 4)

    # 4) Page-reading costs: ARIA snapshot vs raw CDP AX tree vs screenshot.
    await page.goto(f"{base_url}/form/0", wait_until="load")
    aria_times = []
    for _ in range(3):
        t0 = time.perf_counter(); await page.locator("body").aria_snapshot()
        aria_times.append(time.perf_counter() - t0)
    diag["aria_snapshot_avg_seconds"] = round(statistics.fmean(aria_times), 4)

    cdp = await engine.browser.context.new_cdp_session(page)
    ax_times = []
    nodes = 0
    for _ in range(3):
        t0 = time.perf_counter()
        tree = await cdp.send("Accessibility.getFullAXTree")
        nodes = len(tree.get("nodes", []))
        ax_times.append(time.perf_counter() - t0)
    diag["ax_tree_cdp_avg_seconds"] = round(statistics.fmean(ax_times), 4)
    diag["ax_tree_nodes"] = nodes
    await cdp.detach()

    t0 = time.perf_counter(); shot = await engine.browser.screenshot()
    diag["screenshot_seconds"] = round(time.perf_counter() - t0, 4)
    diag["screenshot_bytes"] = len(shot)

    # 5) Step-2 compact snapshot: one evaluate, numbered elements only.
    await page.goto(f"{base_url}/form/1", wait_until="load")
    snap = await engine.browser.snapshot()
    diag["compact_snapshot_seconds"] = round(snap.snapshot_seconds, 4)
    diag["compact_snapshot_chars"] = len(snap.compact_text)
    diag["compact_elements_count"] = len(snap.elements)
    diag["compact_snapshot_example"] = snap.compact_text.replace(chr(10), " | ")

    # 6) Resource-blocking predicate (Step 2: images/fonts/ads/trackers).
    from fastbot.browser.manager import should_block

    samples = {
        "image": ("https://example.com/banner.png", "image"),
        "font": ("https://example.com/font.woff2", "font"),
        "tracker_script": ("https://www.google-analytics.com/analytics.js", "script"),
        "ad_script": ("https://ads.example.com/pixel.js", "script"),
        "normal_script": ("https://example.com/app.js", "script"),
        "document": ("https://example.com/page", "document"),
    }
    diag["should_block"] = {k: should_block(url, rt) for k, (url, rt) in samples.items()}
    return diag


def load_baseline() -> dict | None:
    for path in (BASELINE_PATH, RESULTS_PATH):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("summary", {}).get("tasks") == 20:
                return data["summary"]
        except Exception:
            continue
    return None


async def main() -> int:
    baseline = load_baseline()
    pages = build_pages()
    _Handler.pages = pages
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()

    tasks = build_tasks(base_url)
    settings = Settings.from_env()
    settings.model_provider = "local"

    print("FASTBOT Step-1 benchmark — 20 tasks, one persistent browser")
    print(f"model planner: deterministic local (no cloud API key in sandbox)")
    print(f"target: {base_url} (local pages, no Internet latency)\n")

    results: list[dict] = []
    try:
        async with TaskEngine(settings=settings) as engine:
            print(f"browser startup (once): {engine.browser.startup_seconds:.4f}s")
            print(f"persistent page id: {id(engine.browser.page)}\n")
            for idx, task in enumerate(tasks, 1):
                result = await engine.run_task(task["url"], task["instruction"], task_id=f"bench-{idx:02d}")
                expect_ok = task["expect"] in result.output
                row = {
                    "n": idx,
                    "kind": task["kind"],
                    "status": result.status,
                    "expect_ok": expect_ok,
                    "plan_rounds": result.plan_rounds,
                    **result.timing.to_dict(),
                }
                results.append(row)
                print(
                    f"{idx:2d} [{task['kind']:<18}] {result.status:<6} "
                    f"total={result.timing.total_seconds:6.3f}s nav={result.timing.navigation_seconds:6.3f}s "
                    f"model={result.timing.model_seconds:5.3f}s act={result.timing.action_seconds:6.3f}s "
                    f"calls={result.timing.model_calls} rounds={result.plan_rounds} cost=${result.timing.cost_usd:.4f} "
                    f"expect={'OK' if expect_ok else 'MISMATCH'}"
                )
                if not expect_ok:
                    print(f"    expected: {task['expect']!r}\n    got:      {result.output[:200]!r} err={result.error}")
            summary = engine.collector.summary()
            diag = await run_diagnostics(engine, base_url)
    finally:
        server.shutdown()

    ok_count = sum(1 for r in results if r["expect_ok"])
    print("\n=== SUMMARY (20 tasks) ===")
    print(f"verified correct: {ok_count}/20")
    print(f"avg seconds/task:   {summary['avg_total_seconds']}")
    print(f"avg model calls:    {summary['avg_model_calls']}")
    print(f"avg model seconds:  {summary['avg_model_seconds']}")
    print(f"avg navigation sec: {summary['avg_navigation_seconds']}")
    print(f"avg action seconds: {summary['avg_action_seconds']}")
    print(f"avg snapshot sec:   {summary['avg_snapshot_seconds']}")
    print(f"total cost (USD):   {summary['total_cost_usd']}")
    print(f"min/median/max sec: {summary['min_total_seconds']} / {summary['median_total_seconds']} / {summary['max_total_seconds']}")
    print("\n=== DIAGNOSTICS ===")
    for key, value in diag.items():
        print(f"{key}: {value}")

    speedup = None
    if baseline and summary["avg_total_seconds"] > 0:
        speedup = round(baseline["avg_total_seconds"] / summary["avg_total_seconds"], 2)
        print("\n=== BEFORE vs AFTER (Step 1 -> Step 2) ===")
        print(f"avg seconds/task:   {baseline['avg_total_seconds']} -> {summary['avg_total_seconds']}  ({speedup}x)")
        print(f"avg model calls:    {baseline['avg_model_calls']} -> {summary['avg_model_calls']}")
        print(f"avg model seconds:  {baseline['avg_model_seconds']} -> {summary['avg_model_seconds']}")
        print(f"avg snapshot sec:   {baseline['avg_snapshot_seconds']} -> {summary['avg_snapshot_seconds']}")
        print(f"avg action seconds: {baseline['avg_action_seconds']} -> {summary['avg_action_seconds']}")
        met = "MET" if speedup >= 3 else "NOT MET"
        print(f"3x target:          <= {round(baseline['avg_total_seconds'] / 3, 4)}s  target {met} ({speedup}x)")

    payload = {
        "summary": summary,
        "baseline_step1": baseline,
        "speedup_vs_step1": speedup,
        "verified_correct": ok_count,
        "tasks": results,
        "diagnostics": diag,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "playwright": metadata.version("playwright"),
            "browser_use": metadata.version("browser-use"),
            "chromium_path": settings.chromium_path or "(playwright-managed)",
            "model_planner": "deterministic-local ID-based (Step-2 benchmark)",
            "pages_served_from": "127.0.0.1 (no Internet latency)",
        },
    }
    RESULTS_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"\nwrote {RESULTS_PATH}")
    return 0 if ok_count == 20 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
