"""Real-world task run: 10 tasks on live, automation-friendly TEST sites.

Run this on YOUR machine (needs internet + your own AI API key):

    # Windows PowerShell:
    $env:FASTBOT_MODEL_PROVIDER="browseruse"
    $env:FASTBOT_MODEL="openai/gpt-4o-mini"
    $env:OPENAI_API_KEY="sk-..."        # your key — only on your machine
    python benchmark/run_real_tasks.py

    # macOS/Linux: use `export NAME=value` instead of `$env:NAME="value"`.
    # Anthropic instead of OpenAI:
    #   $env:FASTBOT_MODEL="anthropic/claude-haiku-4-5"   (check exact name)
    #   $env:ANTHROPIC_API_KEY="sk-ant-..."

Prints per task: success?, wall seconds (real clock), model seconds,
model calls (Browser Use internal steps, counted honestly), cost USD.
Saves benchmark/results_real.json and compares with the Step-9
localhost benchmark (benchmark/results_final.json) when present.

    python benchmark/run_real_tasks.py --dry-run   # print plan, run nothing
    python benchmark/run_real_tasks.py --limit 3   # first 3 tasks only

Safety: every site below is a public TEST site built for automation
practice, using only the demo credentials those sites publish.
Only automate sites that allow it, and only with your own accounts.
Never commit results files that contain secrets (this runner's output
does not include keys).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

INTERNET = "https://the-internet.herokuapp.com"

# (name, url, instruction, expected substring in final page text)
TASKS = [
    ("login-demo", f"{INTERNET}/login",
     "Fill Username with tomsmith, fill Password with SuperSecretPassword!, "
     "then click the Login button", "You logged in successfully"),
    ("forgot-password", f"{INTERNET}/forgot_password",
     "Fill Email with test@example.com, then click the Retrieve password button",
     "Your e-mail's been sent!"),
    ("add-elements-x3", f"{INTERNET}/add_remove_elements/",
     "Click the Add Element button three times", "Delete"),
    ("dynamic-loading", f"{INTERNET}/dynamic_loading/1",
     "Click the Start button, wait for the loading to finish, then tell me "
     "the finished text", "Hello World!"),
    ("keypress", f"{INTERNET}/keypresses",
     "Click on the input area and type the letter A", "You entered: A"),
    ("dropdown", f"{INTERNET}/dropdown",
     "Select Option 1 in the dropdown, then tell me which option you selected",
     "Option 1"),
    ("saucedemo-login", "https://www.saucedemo.com/",
     "Fill Username with standard_user, fill Password with secret_sauce, "
     "then click the Login button", "Products"),
    ("tables-read", f"{INTERNET}/tables",
     "Read the table on this page and report the first person's last name",
     "Smith"),
    ("status-200-read", f"{INTERNET}/status_codes/200",
     "Read this page and tell me what status code it describes", "200"),
    ("typos-read", f"{INTERNET}/typos",
     "Read this page and tell me what the page says is wrong somewhere in it",
     "typo"),
]

REQUIRED_ENV = (
    "On your machine set (PowerShell: $env:NAME=\"value\" / bash: export NAME=value):",
    "  FASTBOT_MODEL_PROVIDER=browseruse",
    "  FASTBOT_MODEL=openai/gpt-4o-mini        (or anthropic/<model>, google/<model>)",
    "  OPENAI_API_KEY=<your key>               (or ANTHROPIC_API_KEY / GOOGLE_API_KEY)",
    "Optional: FASTBOT_COST_PER_CALL_USD=0.0002  (so $ cost prints real estimates)",
)


def print_plan(limit: int | None) -> None:
    print("10 real tasks (live test sites, sequential, cold pattern cache):\n")
    for i, (name, url, instruction, expect) in enumerate(TASKS[:limit], 1):
        print(f"{i:2d}. {name:<17} {url}")
        print(f"    do: {instruction}")
        print(f"    success = page shows: {expect!r}")
    print()
    for line in REQUIRED_ENV:
        print(line)


async def run_one(engine, name: str, url: str, instruction: str, expect: str) -> dict:
    started = time.perf_counter()
    status, output, note = "failed", "", ""
    try:
        result = await asyncio.wait_for(
            engine.run_task(url, instruction, task_id=f"real-{name}"), timeout=240)
        status = result.status
        output = result.output or ""
        timing = result.timing
    except asyncio.TimeoutError:
        timing = None
        note = "timeout after 240s"
    except Exception as exc:  # keep going: one bad site must not kill the run
        timing = None
        note = f"{type(exc).__name__}: {exc}"[:160]
    wall = time.perf_counter() - started
    ok = bool(timing is not None and status == "done"
              and expect.lower() in output.lower())
    row = {
        "task": name, "url": url, "instruction": instruction, "expect": expect,
        "success": ok, "status": status,
        "wall_s": round(wall, 3),
        "model_s": round(timing.model_seconds, 3) if timing else 0.0,
        "model_calls": timing.model_calls if timing else 0,
        "cost_usd": round(timing.cost_usd, 6) if timing else 0.0,
        "cache_outcome": timing.cache_outcome if timing else "",
        "note": note or ("" if ok else f"expected {expect!r} in output"),
        "output_preview": output[:200].replace("\n", " | "),
    }
    mark = "PASS" if ok else "FAIL"
    print(f"{mark} {name:<17} wall {row['wall_s']:6.2f}s  model {row['model_s']:6.2f}s  "
          f"calls {row['model_calls']:2d}  cost ${row['cost_usd']:.6f}  "
          f"[{row['cache_outcome'] or '-'}] {row['note']}", flush=True)
    return row


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None, help="run only the first N tasks")
    parser.add_argument("--dry-run", action="store_true", help="print the plan and exit")
    args = parser.parse_args()
    tasks = TASKS[: args.limit]
    if args.dry_run:
        print_plan(args.limit)
        return 0

    from fastbot.config import Settings
    from fastbot.tasks.engine import TaskEngine

    settings = Settings.from_env()
    settings.apply_speed_mode(settings.speed_mode or "balanced")
    # Cold, honest numbers: fresh pattern cache + learning DB for this run.
    tmp = Path(tempfile.mkdtemp(prefix="fastbot-real-"))
    settings.cache_db_path = str(tmp / "patterns.db")
    settings.learning_db_path = str(tmp / "learning.db")

    print(f"provider={settings.model_provider} model={settings.model_name or settings.cheap_model} "
          f"smart={settings.smart_model} cache=cold({tmp.name})")
    if settings.model_provider != "browseruse":
        print("WARNING: FASTBOT_MODEL_PROVIDER is not 'browseruse' — the local "
              "planner cannot do real pages. Set it (see --dry-run).", flush=True)
    if not settings.cost_per_model_call_usd:
        print("NOTE: FASTBOT_COST_PER_CALL_USD unset — cost column will show $0. "
              "Set it (e.g. 0.0002) for per-call estimates.", flush=True)
    print()

    rows = []
    async with TaskEngine(settings=settings) as engine:
        for name, url, instruction, expect in tasks:
            rows.append(await run_one(engine, name, url, instruction, expect))

    ok = sum(1 for r in rows if r["success"])
    summary = {
        "tasks": len(rows), "succeeded": ok,
        "success_rate": round(ok / len(rows), 3) if rows else 0.0,
        "avg_wall_s": round(statistics.fmean([r["wall_s"] for r in rows]), 3) if rows else 0.0,
        "avg_model_s": round(statistics.fmean([r["model_s"] for r in rows]), 3) if rows else 0.0,
        "avg_model_calls": round(statistics.fmean([r["model_calls"] for r in rows]), 3) if rows else 0.0,
        "total_cost_usd": round(sum(r["cost_usd"] for r in rows), 6),
        "provider": settings.model_provider,
        "model": settings.model_name or settings.cheap_model,
        "results": rows,
    }
    out_path = Path(__file__).with_name("results_real.json")
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"\nREAL RUN: {ok}/{len(rows)} succeeded ({summary['success_rate']:.0%}) · "
          f"avg wall {summary['avg_wall_s']}s · avg model {summary['avg_model_s']}s · "
          f"avg calls {summary['avg_model_calls']} · total cost ${summary['total_cost_usd']:.6f}")
    bench_path = Path(__file__).with_name("results_final.json")
    if bench_path.exists():
        bench = json.loads(bench_path.read_text(encoding="utf-8"))
        seq = bench.get("sequential", {})
        print(f"Step-9 localhost benchmark (fake pages, local planner): "
              f"seq avg {seq.get('avg_s_per_task_wall')}s/task, "
              f"{seq.get('tasks_per_minute')} tasks/min, verified {seq.get('verified')}/50")
        print("Real sites are slower (network + real model latency) — that gap "
              "is exactly what results_real.json measures. Send that file back "
              "for comparison and fixes based on real numbers.")
    print(f"wrote {out_path}")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
