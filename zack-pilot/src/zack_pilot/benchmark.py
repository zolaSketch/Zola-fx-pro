# benchmark.py — built-in, honest benchmark: screenshot-loop vs live mode, same task.
"""Runs the SAME scripted task through both runners and prints measured wall
times, frames sent, bytes sent and the speed ratio. Nothing is invented:

- With a real provider key (Settings), both runs hit the real API and the
  ratio is a real end-to-end measurement on your machine/network.
- Without a key (or with --simulated), a SimulatedProvider with a stated
  per-request latency models network+model time; the loop overheads on top
  of that are real and measured, and the output is labelled SIMULATED.
OpenAI reports 17x (Default) / 26x (Fastest) for Skydive vs its older loop —
vendor figures for a different stack. Zack Pilot prints whatever it measures."""
from __future__ import annotations

import json

from .capture import SyntheticCapture
from .config import Settings
from .credentials import CredentialStore
from .executor import RecordingExecutor
from .live import LiveRunner, RunResult
from .providers import make_provider
from .providers.simulated import SimulatedProvider
from .safety import SafetyGate, StopController


def _make_runner(provider, settings: Settings) -> LiveRunner:
    # Fresh capture/detector per mode so both start from the same state.
    return LiveRunner(
        provider=provider,
        capture=SyntheticCapture(),
        executor=RecordingExecutor(),
        gate=SafetyGate(confirm=lambda a, r: True),
        stop=StopController(),
        settings=settings,
        max_steps=12,
    )


def run_benchmark(task: str = "Open Notepad and type hello",
                  provider_name: str | None = None,
                  sim_latency_ms: int = 900,
                  settings: Settings | None = None,
                  creds: CredentialStore | None = None) -> dict:
    settings = settings or Settings()
    settings.fps = min(settings.fps, 30)
    # Default: simulated offline, unless there is a real key saved for the
    # configured provider (then measure the real thing) or one is requested.
    if provider_name is None or provider_name == "current":
        has_key = bool(creds and creds.get(settings.provider))
        simulated = not (settings.provider != "simulated" and has_key)
        if provider_name == "current" and settings.provider != "simulated":
            simulated = False
    elif provider_name == "simulated":
        simulated = True
    else:
        simulated = False
        settings.provider = provider_name
    if simulated:
        settings.provider = "simulated"
        provider: SimulatedProvider = SimulatedProvider(latency_ms=sim_latency_ms)
    else:
        provider = make_provider(settings, creds)  # type: ignore[assignment]

    rows: list[RunResult] = []
    details: dict[str, dict] = {}
    for mode in ("screenshot", "live"):
        reset = getattr(provider, "reset_script", None)
        if callable(reset):
            reset()
        runner = _make_runner(provider, settings)
        res = runner.run_task(task, mode=mode)
        rows.append(res)
        details[mode] = {
            "wall_s": round(res.wall_s, 3), "steps": res.steps,
            "actions_executed": res.actions_executed,
            "frames_captured": res.frames_captured, "frames_sent": res.frames_sent,
            "bytes_sent_est": res.bytes_sent_est, "keyframes": res.keyframes,
            "native_live": res.native_live, "stopped_reason": res.stopped_reason,
            "log": res.log,
        }

    shot, live = rows[0], rows[1]
    ratio = (shot.wall_s / live.wall_s) if live.wall_s > 0 else float("inf")
    return {
        "task": task,
        "provider": provider.name,
        "simulated": simulated,
        "sim_latency_ms": sim_latency_ms if simulated else None,
        "screenshot_loop_s": round(shot.wall_s, 3),
        "live_s": round(live.wall_s, 3),
        "speed_ratio": round(ratio, 2),
        "target_ratio_skydive_default": 17,
        "note": ("SIMULATED provider latencies — loop overheads measured on this machine; "
                 "screenshot-loop mode takes one action per round trip (the classic loop), "
                 "live mode streams and batches. Pass --latency-ms to model your real "
                 "network/model latency, or use a real key for a real measurement."
                 if simulated else
                 "Measured end-to-end with your real provider key (includes network + model time)."),
        "modes": details,
    }


def format_report(report: dict) -> str:
    m = report["modes"]
    s, live_m = m["screenshot"], m["live"]
    lines = [
        "=" * 64,
        "ZACK PILOT BENCHMARK — screenshot-loop vs live stream (same task)",
        "=" * 64,
        f"Task:        {report['task']}",
        f"Provider:    {report['provider']}" + ("  [SIMULATED — see note]" if report["simulated"] else ""),
    ]
    if report["simulated"]:
        lines.append(f"Sim latency:    {report['sim_latency_ms']} ms per model request")
    lines += [
        "-" * 64,
        f"{'':16} {'screenshot-loop':>16} {'live':>16}",
        f"{'wall time':16} {s['wall_s']:>15.2f}s {live_m['wall_s']:>15.2f}s",
        f"{'steps':16} {s['steps']:>16} {live_m['steps']:>16}",
        f"{'actions done':16} {s['actions_executed']:>16} {live_m['actions_executed']:>16}",
        f"{'frames captured':16} {s['frames_captured']:>16} {live_m['frames_captured']:>16}",
        f"{'frames sent':16} {s['frames_sent']:>16} {live_m['frames_sent']:>16}",
        f"{'keyframes sent':16} {s['keyframes']:>16} {live_m['keyframes']:>16}",
        f"{'est. bytes sent':16} {s['bytes_sent_est']:>16,} {live_m['bytes_sent_est']:>16,}",
        "-" * 64,
        f"MEASURED SPEED RATIO (screenshot / live):  {report['speed_ratio']}x",
        "Skydive reference (OpenAI vendor figure, Default tier): 17x — target, not a promise.",
        f"Note: {report['note']}",
        "=" * 64,
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="zack-pilot-benchmark")
    p.add_argument("--task", default="Open Notepad and type hello")
    p.add_argument("--provider", default=None,
                   help="simulated (default offline) or a Settings provider name")
    p.add_argument("--latency-ms", type=int, default=900)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    from .credentials import CredentialStore
    report = run_benchmark(task=args.task, provider_name=args.provider,
                           sim_latency_ms=args.latency_ms, creds=CredentialStore())
    print(json.dumps(report, indent=2) if args.json else format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
