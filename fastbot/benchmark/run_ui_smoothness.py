"""Step-6 smoothness proof (headless): five fake tasks run on the fake
engine thread while the UI controller polls snapshots exactly like the
desktop QTimer / web preview do. Prints UI tick + submit costs and the
alert/focus/resume story, and confirms the engine work finishes
unaffected by the polling.

Run:  fastbot/.venv/bin/python benchmark/run_ui_smoothness.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.config import Settings
from fastbot.ui.app_controller import (
    AlertService,
    AppController,
    DesktopNotifier,
    PhoneNotifier,
    SoundPlayer,
)
from fastbot.ui.engine_bridge import DEMO_TASKS, FakeEngineBridge


def main() -> int:
    settings = Settings(max_concurrent=5, cost_per_model_call_usd=0.0012)
    settings.push_provider = "ntfy"
    settings.push_ntfy_server = "https://ntfy.sh"
    settings.ntfy_topic = "fastbot-demo (not sent: opener stubbed in benchmark)"
    sent = []
    phone = PhoneNotifier(lambda: settings,
                          opener=lambda url, body, headers, timeout: sent.append(url) or 200)
    alerts = AlertService(SoundPlayer(play_fn=lambda p: None),
                          DesktopNotifier(sender=lambda t, m: None), phone)
    bridge = FakeEngineBridge(settings, step_seconds=0.35)
    controller = AppController(bridge, alerts)
    print("Submitting 5 fake tasks (one will wait for the user at its captcha)...")
    try:
        ids = [controller.submit_task(u, i) for u, i in DEMO_TASKS]
        waiting_task = ids[2]

        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            snap = controller.poll()
            if any(c.waiting for c in snap.cards):
                break
            time.sleep(0.05)
        snap = controller.poll()
        print(f"\nCards while one task waits (others keep running):")
        for c in snap.cards:
            print(f"  {c.task_id} {c.status:<15} {c.current_step:<28} "
                  f"{c.elapsed_s:>5.1f}s calls={c.model_calls} ${c.cost_usd:.4f}")
        print(f"Alerts fired: {alerts.fired} (sound plays={alerts.sound.play_count}, "
              f"desktop={len(alerts.desktop.sent)}, phone attempts={len(phone.attempts)})")

        print("Pressing big red 'Jump to browser window' + Resume...")
        controller.focus_task(waiting_task)
        controller.resume_task(waiting_task)

        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            snap = controller.poll()
            if all(c.status == "done" for c in snap.cards):
                break
            time.sleep(0.05)

        perf = controller.perf()
        tick, submit = perf["ui_tick"], perf["submit"]
        print("\n--- Smoothness (UI thread vs engine thread) ---")
        print(f"UI polls:            {perf['polls']}")
        print(f"poll() p50/p95/max:  {tick['p50_ms']}ms / {tick['p95_ms']}ms / {tick['max_ms']}ms")
        print(f"submit() max:        {submit['max_ms']}ms (n={submit['n']})")
        print(f"All 5 tasks done:    {all(c.status == 'done' for c in snap.cards)}")
        for c in snap.cards:
            print(f"  {c.task_id} elapsed={c.elapsed_s:.1f}s calls={c.model_calls} "
                  f"cost=${c.cost_usd:.4f} cache={c.cache_outcome or '-'} focuses={c.focus_count}")
        ok = (tick["p95_ms"] < 10.0 and submit["max_ms"] < 50.0
              and all(c.status == "done" for c in snap.cards) and alerts.fired == 1)
        print(f"\nRESULT: {'PASS — interface stayed smooth while 5 tasks ran' if ok else 'FAIL'}")
        return 0 if ok else 1
    finally:
        bridge.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
