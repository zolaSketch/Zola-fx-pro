"""Step-1 tests: planner parser, timing math, persistent-engine integration.

Run:  fastbot/.venv/bin/python -m unittest discover -s fastbot/tests -v
Integration tests skip automatically when no Chromium binary is available.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.agent.planner import DeterministicLocalPlanner  # noqa: E402
from fastbot.config import Settings, _discover_sandbox_chromium  # noqa: E402
from fastbot.timing import MetricsCollector, TaskTiming  # noqa: E402


class TestPlannerParser(unittest.TestCase):
    def test_fill_and_submit(self):
        actions = DeterministicLocalPlanner.parse(
            "Fill Name with Ada Lovelace, Fill Email with ada@example.com, then click Submit."
        )
        self.assertEqual([a.kind for a in actions], ["fill", "fill", "click"])
        self.assertEqual(actions[0].value, "Ada Lovelace")
        self.assertEqual(actions[1].target, "Email")

    def test_select_and_check(self):
        actions = DeterministicLocalPlanner.parse(
            "Fill Name with Bo, Select Course with Advanced Playwright, Check I agree, then click Submit."
        )
        self.assertEqual([a.kind for a in actions], ["fill", "select", "check", "click"])
        self.assertEqual(actions[1].value, "Advanced Playwright")

    def test_read_only_becomes_extract(self):
        actions = DeterministicLocalPlanner.parse("Read the page heading and main text.")
        self.assertEqual(actions, [actions[0]])
        self.assertEqual(actions[0].kind, "extract")


class TestTimingSummary(unittest.TestCase):
    def test_summary_math(self):
        collector = MetricsCollector()
        collector.record(TaskTiming("t1", "http://x", "i", "done", total_seconds=1.0,
                                    model_seconds=0.2, model_calls=2, cost_usd=0.01))
        collector.record(TaskTiming("t2", "http://x", "i", "failed", total_seconds=3.0,
                                    model_seconds=0.4, model_calls=4, cost_usd=0.03))
        summary = collector.summary()
        self.assertEqual(summary["tasks"], 2)
        self.assertEqual(summary["avg_total_seconds"], 2.0)
        self.assertEqual(summary["avg_model_calls"], 3.0)
        self.assertAlmostEqual(summary["total_cost_usd"], 0.04)


_FORM = """<!doctype html><title>T</title><h1>Form</h1>
<form id="f"><label for="name">Name</label><input id="name" name="name"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  document.getElementById('result').textContent =
    'Thanks ' + document.getElementById('name').value;
});</script>"""

_READ = "<!doctype html><title>R</title><h1>Head</h1><p>Body TOKEN42</p>"


class _Handler(BaseHTTPRequestHandler):
    pages = {"/form": _FORM, "/read": _READ}

    def do_GET(self):
        body = self.pages.get(self.path)
        if body is None:
            self.send_response(404); self.end_headers(); return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def _chromium_available(settings: Settings) -> bool:
    if settings.chromium_path:
        return Path(settings.chromium_path).is_file()
    cache = Path.home() / ".cache" / "ms-playwright"
    return cache.is_dir() and any(cache.rglob("chrome-headless-shell"))


@unittest.skipUnless(_chromium_available(Settings.from_env()), "no Chromium binary available")
class TestEngineIntegration(unittest.TestCase):
    def test_persistent_browser_runs_tasks_and_times_them(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            try:
                async with TaskEngine() as engine:
                    page_id = id(engine.browser.page)
                    r1 = await engine.run_task(
                        f"{base}/form", "Fill Name with Ada Lovelace, then click Submit."
                    )
                    r2 = await engine.run_task(f"{base}/read", "Read the page.")
                    # Same page object across tasks == browser/process reused.
                    self.assertEqual(id(engine.browser.page), page_id)
                    self.assertGreater(engine.browser.startup_seconds, 0)
                    return engine.collector, r1, r2
            finally:
                server.shutdown()

        collector, r1, r2 = asyncio.run(scenario())
        self.assertTrue(r1.ok, r1.error)
        self.assertIn("Thanks Ada Lovelace", r1.output)
        self.assertTrue(r2.ok, r2.error)
        self.assertIn("TOKEN42", r2.output)
        for result in (r1, r2):
            self.assertGreater(result.timing.total_seconds, 0)
            self.assertEqual(result.timing.model_calls, 1)  # one batched call
            self.assertEqual(result.timing.cost_usd, 0.0)  # local planner
        self.assertEqual(collector.summary()["tasks"], 2)
        self.assertEqual(collector.summary()["succeeded"], 2)


if __name__ == "__main__":
    unittest.main()
