# Tests: live runner end-to-end (synthetic screen + simulated provider + recording executor),
# screenshot baseline, benchmark ratio, stop + speculative voice behaviour.
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zack_pilot.benchmark import run_benchmark
from zack_pilot.capture import SyntheticCapture
from zack_pilot.config import Settings
from zack_pilot.executor import RecordingExecutor
from zack_pilot.live import LiveRunner
from zack_pilot.planner import PlannerActor, transcripts_diverged
from zack_pilot.providers.simulated import SimulatedProvider
from zack_pilot.safety import SafetyGate, StopController


def make_runner(latency_ms=40, confirm=None):
    ex = RecordingExecutor()
    runner = LiveRunner(
        provider=SimulatedProvider(latency_ms=latency_ms),
        capture=SyntheticCapture(320, 200),
        executor=ex,
        gate=SafetyGate(confirm=confirm or (lambda a, r: True)),
        stop=StopController(),
        settings=Settings(fps=30),
    )
    return runner, ex


class TestLiveRunner(unittest.TestCase):
    def test_live_completes_notepad_task_and_types(self):
        runner, ex = make_runner()
        res = runner.run_task("Open Notepad and type hello", mode="live")
        self.assertEqual(res.stopped_reason, "task complete")
        self.assertEqual(ex.opened_apps, ["notepad"])
        self.assertEqual(ex.typed_text, ["hello"])
        self.assertGreater(res.frames_captured, 0)
        self.assertGreaterEqual(res.frames_sent, 1)

    def test_screenshot_mode_completes_same_task(self):
        runner, ex = make_runner()
        res = runner.run_task("Open Notepad and type hello", mode="screenshot")
        self.assertEqual(res.stopped_reason, "task complete")
        self.assertEqual(ex.typed_text, ["hello"])
        self.assertEqual(res.frames_sent, res.steps)  # one frame per round trip

    def test_stop_halts_run(self):
        runner, ex = make_runner(latency_ms=400)
        def stopper():
            time.sleep(0.12)
            runner.stop_now("test stop")
        threading.Thread(target=stopper, daemon=True).start()
        res = runner.run_task("Open Notepad and type hello", mode="live")
        self.assertIn("stopped", res.stopped_reason)

    def test_irreversible_action_blocked_when_declined(self):
        asked = {"n": 0}
        def decline(a, r):
            asked["n"] += 1
            return False
        runner, ex = make_runner(confirm=decline)
        runner.provider._script = None
        from zack_pilot.actions import Action
        runner.provider = SimulatedProvider(
            latency_ms=10,
            script=[Action("type", text="send the message now", irreversible_hint=True),
                    Action("done", text="x")])
        runner.planner = PlannerActor(runner.provider)
        runner.run_task("send it", mode="live")
        self.assertGreaterEqual(asked["n"], 1)          # gate asked
        self.assertEqual(ex.typed_text, [])              # but nothing was typed

    def test_speculative_starts_only_prep(self):
        runner, ex = make_runner()
        runner.latest.put(runner.capture.grab())
        logs = runner.run_speculative("please open notepad and then type hello and send")
        self.assertEqual(ex.opened_apps, ["notepad"])    # prep allowed
        self.assertEqual(ex.typed_text, [])              # typing never speculative
        self.assertTrue(any("speculative" in ln for ln in logs))

    def test_transcript_divergence_detected(self):
        self.assertTrue(transcripts_diverged("open notepad and type", "delete everything now"))
        self.assertFalse(transcripts_diverged("open notepad", "open notepad please"))


class TestBenchmark(unittest.TestCase):
    def test_benchmark_live_faster_than_screenshot_simulated(self):
        report = run_benchmark(task="Open Notepad and type hello",
                               provider_name="simulated", sim_latency_ms=120)
        self.assertTrue(report["simulated"])
        self.assertEqual(report["modes"]["screenshot"]["actions_executed"],
                         report["modes"]["live"]["actions_executed"])
        self.assertGreater(report["speed_ratio"], 1.0)
        self.assertLess(report["live_s"], report["screenshot_loop_s"])


if __name__ == "__main__":
    unittest.main()
