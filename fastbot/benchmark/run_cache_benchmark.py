#!/usr/bin/env python3
"""FASTBOT Step-3 cache benchmark: same task repeated ten times.

Run:  fastbot/.venv/bin/python fastbot/benchmark/run_cache_benchmark.py

Phases (one persistent browser, fresh SQLite cache at benchmark/cache_bench.db):
  A  same task x10        -> run 1 learns (model), runs 2-10 replay (0 calls)
  B  cold replay          -> navigate away, run again: still 0 model calls
  C  page changed         -> field ids/names changed, label Email -> E-mail:
                             replay fails, planner fallback fixes + saves v2
  D  run again            -> v2 script replays with 0 model calls
"""
from __future__ import annotations

import asyncio
import json
import platform
import statistics
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]  # fastbot/
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.config import Settings  # noqa: E402
from fastbot.tasks.engine import TaskEngine  # noqa: E402

RESULTS_PATH = Path(__file__).resolve().parent / "results_cache.json"
DB_PATH = Path(__file__).resolve().parent / "cache_bench.db"

INSTRUCTION = (
    "Fill Name with Ada Lovelace, Fill Email with ada@example.com, "
    "Fill Message with Hello from cache, then click Submit."
)
EXPECT = "Received: Ada Lovelace | ada@example.com | Hello from cache"

_FORM_V1 = """<!doctype html><title>Signup</title><h1>Signup</h1>
<form id="f">
<label for="name">Name</label><input id="name" name="name"><br>
<label for="email">Email</label><input id="email" name="email"><br>
<label for="message">Message</label><input id="message" name="message"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  const v = id => document.getElementById(id).value;
  document.getElementById('result').textContent =
    'Received: ' + v('name') + ' | ' + v('email') + ' | ' + v('message');
});</script>"""

# Page change: ids/names renamed, "Email" relabelled "E-mail".
_FORM_V2 = """<!doctype html><title>Signup</title><h1>Signup</h1>
<form id="f">
<label for="full_name">Name</label><input id="full_name" name="full_name"><br>
<label for="contact_email">E-mail</label><input id="contact_email" name="contact_email"><br>
<label for="message">Message</label><input id="message" name="message"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  const v = id => document.getElementById(id).value;
  document.getElementById('result').textContent =
    'Received: ' + v('full_name') + ' | ' + v('contact_email') + ' | ' + v('message');
});</script>"""

_READ = "<!doctype html><title>Elsewhere</title><h1>Another page</h1><p> diversion </p>"


class _Handler(BaseHTTPRequestHandler):
    pages = {"/form": _FORM_V1, "/read": _READ}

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

    def log_message(self, *args):
        pass


async def main() -> int:
    for suffix in ("", "-wal", "-shm"):
        try:
            DB_PATH.with_name(DB_PATH.name + suffix).unlink()
        except FileNotFoundError:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    settings = Settings.from_env()
    settings.model_provider = "local"
    settings.cache_db_path = str(DB_PATH)

    runs: list[dict] = []

    async def run_once(label: str, phase: str) -> dict:
        result = await engine.run_task(f"{base}/form", INSTRUCTION, task_id=label)
        row = {
            "run": label,
            "phase": phase,
            "status": result.status,
            "expect_ok": EXPECT in result.output,
            "seconds": round(result.timing.total_seconds, 4),
            "model_calls": result.timing.model_calls,
            "cache_outcome": result.cache_outcome,
            "pattern_version": result.pattern_version,
            "error": result.error,
        }
        runs.append(row)
        print(
            f"{label:<22} {result.status:<6} {result.timing.total_seconds:7.4f}s "
            f"model_calls={result.timing.model_calls} cache={result.cache_outcome:<24} "
            f"v={result.pattern_version} expect={'OK' if row['expect_ok'] else 'MISMATCH'}"
        )
        return row

    print("FASTBOT Step-3 cache benchmark — same task x10, then cold/fallback checks")
    print(f"cache db: {DB_PATH} (fresh)\n")
    try:
        async with TaskEngine(settings=settings) as engine:
            print("Phase A: same task ten times")
            for i in range(1, 11):
                await run_once(f"A{i}", "repeat-x10")

            print("\nPhase B: cold replay (navigate away first, still script-only)")
            await engine.browser.goto(f"{base}/read")
            await run_once("B1-cold-replay", "cold-replay")

            print("\nPhase C: page changed (ids renamed, Email -> E-mail) -> fallback + fix")
            _Handler.pages["/form"] = _FORM_V2
            # Leave the page first: replay must reload to observe the change
            # (sitting on the old DOM, the script would legitimately still work).
            await engine.browser.goto(f"{base}/read")
            await run_once("C1-page-changed", "fallback-fix")

            print("\nPhase D: run again -> fixed v2 script replays")
            await run_once("D1-after-fix", "after-fix")
    finally:
        server.shutdown()

    first = runs[0]["seconds"]
    warm = [r["seconds"] for r in runs[1:10]]
    warm_avg = statistics.fmean(warm)
    cold = next(r for r in runs if r["run"] == "B1-cold-replay")
    changed = next(r for r in runs if r["run"] == "C1-page-changed")
    fixed = next(r for r in runs if r["run"] == "D1-after-fix")

    summary = {
        "first_run_seconds": first,
        "warm_replay_avg_seconds": round(warm_avg, 4),
        "warm_replay_fraction_of_first": round(warm_avg / first, 3) if first else None,
        "warm_replay_speedup": round(first / warm_avg, 1) if warm_avg else None,
        "runs_2_to_10_model_calls": [r["model_calls"] for r in runs[1:10]],
        "cold_replay_seconds": cold["seconds"],
        "cold_replay_model_calls": cold["model_calls"],
        "page_change_outcome": changed["cache_outcome"],
        "page_change_model_calls": changed["model_calls"],
        "fixed_version": fixed["pattern_version"],
        "after_fix_model_calls": fixed["model_calls"],
        "all_verified": all(r["expect_ok"] for r in runs),
    }
    print("\n=== SUMMARY ===")
    for key, value in summary.items():
        print(f"{key}: {value}")

    checks = {
        "all runs verified": summary["all_verified"],
        "runs 2-10 zero model calls": all(c == 0 for c in summary["runs_2_to_10_model_calls"]),
        "warm replay < 50% of first run": (summary["warm_replay_fraction_of_first"] or 1) < 0.5,
        "cold replay zero model calls": cold["model_calls"] == 0,
        "page change fell back to model": changed["cache_outcome"] == "replay_failed_fallback" and changed["model_calls"] >= 1,
        "fixed script saved as v2": fixed["pattern_version"] == 2,
        "after-fix run zero model calls": fixed["model_calls"] == 0,
    }
    print("\n=== CHECKS ===")
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")

    payload = {
        "summary": summary,
        "checks": checks,
        "runs": runs,
        "environment": {
            "python": platform.python_version(),
            "playwright": metadata.version("playwright"),
            "browser_use": metadata.version("browser-use"),
            "cache_db": str(DB_PATH),
            "pages_served_from": "127.0.0.1 (no Internet latency)",
        },
    }
    RESULTS_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"\nwrote {RESULTS_PATH} (cache db kept at {DB_PATH})")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
