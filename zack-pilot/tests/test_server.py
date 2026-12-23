# Tests: web server API (state/settings/keys/task/events/stop/benchmark) on an ephemeral port.
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zack_pilot.config import Config
from zack_pilot.credentials import CredentialStore
from zack_pilot.server import AppState, make_handler


class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cfg = Config(config_dir=cls.tmp.name)
        cfg.settings.provider = "simulated"
        cfg.settings.sim_latency_ms = 30
        cfg.save()
        cls.creds = CredentialStore(fallback_dir=cls.tmp.name)
        if cls.creds.backend != "windows-credential-manager":
            cls.creds.backend = "dev-fallback-file"
        cls.state = AppState(config=cfg, creds=cls.creds, dry_run=True)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        # speculative checker mirrors serve()
        threading.Thread(target=cls.state.speculative_checker, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                     method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())

    def test_state_and_settings_roundtrip(self):
        st = self.call("GET", "/api/state")
        self.assertEqual(st["settings"]["provider"], "simulated")
        r = self.call("POST", "/api/settings", {"fps": 15, "actor_model": "x-model"})
        self.assertEqual(r["settings"]["fps"], 15)
        raw = Path(self.state.config.path).read_text()
        self.assertNotIn("sk-", raw)

    def test_key_saved_not_echoed(self):
        r = self.call("POST", "/api/key", {"provider": "openai", "key": "sk-secret-999"})
        self.assertTrue(r["ok"])
        self.assertNotIn("sk-secret-999", json.dumps(r))
        st = self.call("GET", "/api/state")
        self.assertIn("openai", st["keys_present"])
        self.call("POST", "/api/key/delete", {"provider": "openai"})

    def test_task_runs_and_events_flow(self):
        r = self.call("POST", "/api/task",
                      {"task": "Open Notepad and type hello", "mode": "live"})
        self.assertTrue(r["ok"], r)
        import time
        for _ in range(50):
            time.sleep(0.1)
            st = self.call("GET", "/api/state")
            if not st["running"] and st["last_result"]:
                break
        result = st["last_result"]
        self.assertEqual(result["stopped_reason"], "task complete")
        self.assertGreaterEqual(result["actions_executed"], 4)
        ev = self.call("GET", "/api/events?since=0")
        kinds = [e["kind"] for e in ev["events"]]
        self.assertIn("started", kinds)
        self.assertIn("action", kinds)
        self.assertIn("finished", kinds)

    def test_stop_endpoint(self):
        r = self.call("POST", "/api/stop", {})
        self.assertTrue(r["ok"])

    def test_benchmark_endpoint_small_latency(self):
        r = self.call("POST", "/api/benchmark",
                      {"task": "Open Notepad and type hello", "provider": "simulated",
                       "latency_ms": 40})
        self.assertTrue(r["ok"], r)
        self.assertIn("MEASURED SPEED RATIO", r["text"])
        self.assertTrue(r["report"]["simulated"])


if __name__ == "__main__":
    unittest.main()
