"""Step-2 tests: compact element snapshot, ID planner matching, blocking.

Run:  fastbot/.venv/bin/python -m unittest discover -s fastbot/tests -v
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

from fastbot.agent.planner import DeterministicLocalPlanner, signature  # noqa: E402
from fastbot.browser.manager import should_block  # noqa: E402
from fastbot.browser.page_reader import CompactElement, PageSnapshot  # noqa: E402
from fastbot.config import Settings  # noqa: E402
try:  # unittest discover puts the tests dir on sys.path
    from test_step1 import _chromium_available  # noqa: E402
except ImportError:  # pragma: no cover
    from fastbot.tests.test_step1 import _chromium_available  # noqa: E402


def _snapshot(elements, url="http://x/page"):
    return PageSnapshot(url=url, title="T", text="body text", elements=elements,
                        compact_text="compact")


class TestPlannerIdMatching(unittest.TestCase):
    def setUp(self):
        self.planner = DeterministicLocalPlanner()

    def test_matches_elements_by_numbered_id(self):
        snap = _snapshot([
            CompactElement("1", "text-input", "Name"),
            CompactElement("2", "select", "Course"),
            CompactElement("3", "checkbox", "I agree"),
            CompactElement("4", "button", "Submit"),
        ])
        plan = asyncio.run(self.planner.plan(
            "Fill Name with Ada, Select Course with Advanced Playwright, "
            "Check I agree, then click Submit.", snap))
        self.assertTrue(plan.complete)
        self.assertEqual([a.element_id for a in plan.actions], ["1", "2", "3", "4"])
        self.assertEqual([a.kind for a in plan.actions],
                         ["fill", "select", "check", "click"])

    def test_incomplete_when_clauses_live_on_next_page(self):
        # Funnel page 1: only the Continue link exists yet.
        snap1 = _snapshot([CompactElement("1", "link", "Continue")], url="http://x/step1")
        plan1 = asyncio.run(self.planner.plan(
            "Click Continue, Fill Code with CODE9, then click Submit.", snap1))
        self.assertFalse(plan1.complete)
        self.assertEqual([(a.kind, a.element_id) for a in plan1.actions], [("click", "1")])

        # Page 2 + history of the executed click -> complete with the rest.
        snap2 = _snapshot([
            CompactElement("1", "text-input", "Code"),
            CompactElement("2", "button", "Submit"),
        ], url="http://x/step2")
        history = frozenset({signature("click", "Continue")})
        plan2 = asyncio.run(self.planner.plan(
            "Click Continue, Fill Code with CODE9, then click Submit.", snap2, history))
        self.assertTrue(plan2.complete)
        self.assertEqual([(a.kind, a.element_id) for a in plan2.actions],
                         [("fill", "1"), ("click", "2")])

    def test_batch_capped_at_five_actions(self):
        elements = [CompactElement(str(i), "text-input", f"Field{i}") for i in range(1, 8)]
        snap = _snapshot(elements)
        instruction = ", ".join(f"Fill Field{i} with v{i}" for i in range(1, 8))
        plan = asyncio.run(self.planner.plan(instruction, snap))
        self.assertEqual(len(plan.actions), 5)  # up to five per model call
        self.assertFalse(plan.complete)  # remainder needs a second round


class TestResourceBlocking(unittest.TestCase):
    def test_blocks_heavy_and_tracker_only(self):
        self.assertTrue(should_block("https://x/banner.png", "image"))
        self.assertTrue(should_block("https://x/font.woff2", "font"))
        self.assertTrue(should_block("https://x/movie.mp4", "media"))
        self.assertTrue(should_block("https://www.google-analytics.com/analytics.js", "script"))
        self.assertTrue(should_block("https://ads.example.com/pixel.js", "script"))
        self.assertFalse(should_block("https://example.com/app.js", "script"))
        self.assertFalse(should_block("https://example.com/page", "document"))
        self.assertFalse(should_block("https://example.com/api/data", "fetch"))


_FORM = """<!doctype html><title>F</title><h1>Form</h1>
<form id="f"><label for="code">Code</label><input id="code" name="code"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  document.getElementById('result').textContent =
    'Accepted ' + document.getElementById('code').value;
});</script>"""

_FUNNEL = '<!doctype html><title>S1</title><h1>Start</h1><a href="/step2">Continue</a>'
_READ = "<!doctype html><title>R</title><h1>Head</h1><p>Body TOKEN42 paragraph text.</p>"


class _Handler(BaseHTTPRequestHandler):
    pages = {"/form": _FORM, "/funnel": _FUNNEL, "/step2": _FORM, "/read": _READ}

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


@unittest.skipUnless(_chromium_available(Settings.from_env()), "no Chromium binary available")
class TestEngineStep2Integration(unittest.TestCase):
    def test_compact_snapshot_and_funnel_two_rounds(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            try:
                async with TaskEngine() as engine:
                    await engine.browser.goto(f"{base}/read")
                    snap = await engine.browser.snapshot()
                    # Compact list carries elements only — not the article body.
                    self.assertNotIn("TOKEN42", snap.compact_text)
                    self.assertIn("TOKEN42", snap.text)
                    self.assertLess(snap.snapshot_seconds, 0.05)

                    funnel = await engine.run_task(
                        f"{base}/funnel",
                        "Click Continue, Fill Code with CODE9, then click Submit.",
                    )
                    form = await engine.run_task(
                        f"{base}/form", "Fill Code with CODE7, then click Submit."
                    )
                    return snap, funnel, form
            finally:
                server.shutdown()

        snap, funnel, form = asyncio.run(scenario())
        self.assertEqual(snap.elements, [])  # read page has no interactive elements
        self.assertTrue(funnel.ok, funnel.error)
        self.assertIn("Accepted CODE9", funnel.output)
        # Page changed mid-task -> exactly one re-plan; single-page task -> one.
        self.assertEqual(funnel.plan_rounds, 2)
        self.assertEqual(funnel.timing.model_calls, 2)
        self.assertTrue(form.ok, form.error)
        self.assertIn("Accepted CODE7", form.output)
        self.assertEqual(form.plan_rounds, 1)


if __name__ == "__main__":
    unittest.main()
