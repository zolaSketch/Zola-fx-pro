"""Step-3 tests: SQLite pattern store versioning + engine cache flow.

Run:  fastbot/.venv/bin/python -m unittest discover -s fastbot/tests -v
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.agent.pattern_cache import PatternStore, structure_hash  # noqa: E402
from fastbot.config import Settings  # noqa: E402

try:
    from test_step1 import _chromium_available  # noqa: E402
except ImportError:  # pragma: no cover
    _chromium_available = lambda settings: False  # type: ignore


class TestPatternStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PatternStore(Path(self.tmp.name) / "cache.db")
        self.template = [["fill", "name"], ["click", "submit"]]
        self.script_v1 = {"stages": [{"url": "http://x/form", "structure": [],
                                      "actions": [{"kind": "fill", "target": "Name", "value": "A", "hint": {"id": "name"}}]}]}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_save_lookup_and_versioning(self):
        saved, version = self.store.save("http://x", "/form", self.template, [["text-input", "name"]], "http://x/form", self.script_v1)
        self.assertTrue(saved)
        self.assertEqual(version, 1)

        # Identical script -> no new version.
        saved2, version2 = self.store.save("http://x", "/form", self.template, [["text-input", "name"]], "http://x/form", dict(self.script_v1))
        self.assertFalse(saved2)
        self.assertEqual(version2, 1)

        # Changed script -> version 2 becomes the lookup result.
        script_v2 = {"stages": [{"url": "http://x/form", "structure": [["text-input", "full name"]],
                                 "actions": [{"kind": "fill", "target": "Full Name", "value": "A", "hint": {"id": "full_name"}}]}]}
        saved3, version3 = self.store.save("http://x", "/form", self.template, [["text-input", "full name"]], "http://x/form", script_v2)
        self.assertTrue(saved3)
        self.assertEqual(version3, 2)

        found = self.store.lookup("http://x", "/form", self.template)
        self.assertEqual(found.version, 2)
        self.assertEqual(found.script, script_v2)
        self.assertEqual(found.structure_hash, structure_hash([["text-input", "full name"]]))

        self.store.record_hit(found.row_id)
        self.store.record_failure(found.row_id)
        again = self.store.lookup("http://x", "/form", self.template)
        self.assertEqual((again.hits, again.failures), (1, 1))
        self.assertIsNone(self.store.lookup("http://x", "/other", self.template))


_FORM_V1 = """<!doctype html><title>S</title><h1>Signup</h1>
<form id="f"><label for="name">Name</label><input id="name" name="name"><br>
<label for="email">Email</label><input id="email" name="email"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  document.getElementById('result').textContent =
    'Received: ' + document.getElementById('name').value + ' | ' + document.getElementById('email').value;
});</script>"""

_FORM_V2 = """<!doctype html><title>S</title><h1>Signup</h1>
<form id="f"><label for="full_name">Name</label><input id="full_name" name="full_name"><br>
<label for="contact_email">E-mail</label><input id="contact_email" name="contact_email"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  document.getElementById('result').textContent =
    'Received: ' + document.getElementById('full_name').value + ' | ' + document.getElementById('contact_email').value;
});</script>"""

_READ = "<!doctype html><title>R</title><h1>Elsewhere</h1>"


class _Handler(BaseHTTPRequestHandler):
    pages = {"/form": _FORM_V1, "/read": _READ}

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
class TestEngineCacheFlow(unittest.TestCase):
    def test_learn_hit_cold_hit_fallback_and_fix(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            _Handler.pages["/form"] = _FORM_V1
            server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            instruction = "Fill Name with Ada, Fill Email with ada@example.com, then click Submit."
            settings = Settings.from_env()
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    settings.cache_db_path = str(Path(tmp) / "cache.db")
                    async with TaskEngine(settings=settings) as engine:
                        r1 = await engine.run_task(f"{base}/form", instruction)
                        r2 = await engine.run_task(f"{base}/form", instruction)
                        await engine.browser.goto(f"{base}/read")
                        r3 = await engine.run_task(f"{base}/form", instruction)  # cold replay
                        _Handler.pages["/form"] = _FORM_V2
                        await engine.browser.goto(f"{base}/read")
                        r4 = await engine.run_task(f"{base}/form", instruction)  # fallback + fix
                        r5 = await engine.run_task(f"{base}/form", instruction)  # v2 hit
                    return r1, r2, r3, r4, r5
            finally:
                server.shutdown()

        r1, r2, r3, r4, r5 = asyncio.run(scenario())
        self.assertTrue(r1.ok, r1.error)
        self.assertEqual(r1.cache_outcome, "learned")
        self.assertGreaterEqual(r1.timing.model_calls, 1)

        self.assertTrue(r2.ok, r2.error)
        self.assertEqual(r2.cache_outcome, "hit")
        self.assertEqual(r2.timing.model_calls, 0)  # zero model calls on repeat
        self.assertLess(r2.timing.total_seconds, r1.timing.total_seconds)

        self.assertTrue(r3.ok, r3.error)
        self.assertEqual(r3.timing.model_calls, 0)  # cold replay still script-only

        self.assertTrue(r4.ok, r4.error)
        self.assertEqual(r4.cache_outcome, "replay_failed_fallback")
        self.assertGreaterEqual(r4.timing.model_calls, 1)
        self.assertEqual(r4.pattern_version, 2)  # fixed script saved as v2

        self.assertTrue(r5.ok, r5.error)
        self.assertEqual(r5.cache_outcome, "hit")
        self.assertEqual(r5.timing.model_calls, 0)
        self.assertEqual(r5.pattern_version, 2)
        for result in (r1, r2, r3, r4, r5):
            self.assertIn("Received: Ada | ada@example.com", result.output)


if __name__ == "__main__":
    unittest.main()
