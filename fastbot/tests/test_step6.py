"""Step-6 tests: desktop-app controller/bridges, alerts, settings/vault
secrets, phone push payloads, preview-server API, and the smoothness
guarantee (UI ticks stay cheap while five tasks run on the engine thread).

Run:  fastbot/.venv/bin/python -m unittest discover -s fastbot/tests -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.config import Settings  # noqa: E402
from fastbot.ui.app_controller import (  # noqa: E402
    AlertService,
    AppController,
    DesktopNotifier,
    PhoneNotifier,
    SettingsStore,
    SoundPlayer,
    apply_settings_view,
    settings_to_view,
)
from fastbot.ui.engine_bridge import EngineBridge, FakeEngineBridge  # noqa: E402
from fastbot.ui.main_window import DARK_QSS, MainWindow  # noqa: E402
from fastbot.vault.vault import Vault  # noqa: E402

try:
    from test_step1 import _chromium_available  # noqa: E402
except ImportError:  # pragma: no cover
    _chromium_available = lambda settings: False  # type: ignore

MASTER = "step6 master phrase"


def _wait_for(predicate, timeout_s: float = 10.0, interval_s: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return predicate()


class TestControllerAlertsAndSmoothness(unittest.TestCase):
    def test_five_fake_tasks_alert_once_and_stay_smooth(self):
        sound = SoundPlayer(play_fn=lambda path: None)
        desktop = DesktopNotifier(sender=lambda title, msg: None)
        settings = Settings(max_concurrent=5, cost_per_model_call_usd=0.002)
        phone_calls: list[dict] = []

        def fake_opener(url, body, headers, timeout):
            phone_calls.append({"url": url, "body": body, "headers": headers})
            return 200

        settings.push_provider = "ntfy"
        settings.push_ntfy_server = "https://ntfy.sh"
        settings.ntfy_topic = "fastbot-test-topic"
        phone = PhoneNotifier(lambda: settings, opener=fake_opener)
        bridge = FakeEngineBridge(settings, step_seconds=0.06)
        controller = AppController(bridge, AlertService(sound, desktop, phone))
        try:
            from fastbot.ui.engine_bridge import DEMO_TASKS
            ids = [controller.submit_task(url, ins) for url, ins in DEMO_TASKS]
            self.assertEqual(len(ids), 5)

            waiting_seen = None

            def one_waiting():
                nonlocal waiting_seen
                snap = controller.poll()
                if snap.waiting_cards:
                    waiting_seen = snap.waiting_cards[0]
                    return True
                return False

            self.assertTrue(_wait_for(one_waiting, timeout_s=5.0), "captcha task never waited")
            self.assertEqual(waiting_seen.pause_reason, "captcha_or_human_check")

            # Alerts fired exactly once for this pause episode, on all channels.
            self.assertTrue(_wait_for(lambda: len(phone_calls) == 1, timeout_s=2.0))
            self.assertEqual(controller.alerts.fired, 1)
            self.assertEqual(sound.play_count, 1)
            self.assertEqual(len(desktop.sent), 1)
            self.assertIn("fastbot-test-topic", phone_calls[0]["url"])

            # Keep polling: no repeat alerts while it stays parked...
            for _ in range(10):
                controller.poll()
            self.assertEqual(controller.alerts.fired, 1)

            # ...and the other four tasks finish while it waits (slot freed).
            self.assertTrue(_wait_for(
                lambda: all(c.status == "done" for c in controller.poll().cards
                            if c.task_id != waiting_seen.task_id),
                timeout_s=5.0))

            # Big red button: focus is a recorded, non-blocking hand-off.
            self.assertTrue(controller.focus_task(waiting_seen.task_id))
            card = [c for c in controller.poll().cards if c.task_id == waiting_seen.task_id][0]
            self.assertEqual(card.focus_count, 1)

            # Resume finishes it; model calls/cost stayed visible throughout.
            self.assertTrue(controller.resume_task(waiting_seen.task_id))
            self.assertTrue(_wait_for(
                lambda: [c for c in controller.poll().cards
                         if c.task_id == waiting_seen.task_id][0].status == "done",
                timeout_s=5.0))
            done = {c.task_id: c for c in controller.poll().cards}
            self.assertTrue(all(c.status == "done" for c in done.values()))
            # Cache-hit demo task (date of birth) spent zero model calls.
            cache_task = [c for c in done.values() if "Date of birth" in c.instruction][0]
            self.assertEqual(cache_task.model_calls, 0)
            self.assertEqual(cache_task.cache_outcome, "hit")
            others = [c for c in done.values() if c.model_calls]
            self.assertTrue(all(c.model_calls == 1 for c in others))
            self.assertTrue(all(abs(c.cost_usd - 0.002) < 1e-9 for c in others))

            # Smoothness: tick + submit costs recorded and tiny, while the
            # fake engine thread was doing all the work.
            perf = controller.perf()
            self.assertGreater(perf["ui_tick"]["n"], 20)
            self.assertLess(perf["ui_tick"]["p95_ms"], 10.0)
            self.assertLess(perf["submit"]["max_ms"], 50.0)
        finally:
            bridge.shutdown()

    def test_submit_validation(self):
        bridge = FakeEngineBridge(Settings(), step_seconds=0.05)
        controller = AppController(bridge)
        try:
            with self.assertRaises(ValueError):
                controller.submit_task("", "do thing")
            with self.assertRaises(ValueError):
                controller.submit_task("https://example.com", "  ")
        finally:
            bridge.shutdown()


class TestPhoneNotifier(unittest.TestCase):
    def test_ntfy_and_telegram_payloads(self):
        sent: list[dict] = []

        def opener(url, body, headers, timeout):
            sent.append({"url": url, "body": body, "headers": headers, "timeout": timeout})
            return 200

        settings = Settings(push_provider="ntfy", push_ntfy_server="https://ntfy.example.com/",
                            ntfy_topic="mytopic")
        phone = PhoneNotifier(lambda: settings, opener=opener)
        phone.notify("FASTBOT needs you", "captcha: detail")
        self.assertTrue(_wait_for(lambda: len(sent) == 1))
        self.assertEqual(sent[0]["url"], "https://ntfy.example.com/mytopic")
        self.assertEqual(sent[0]["headers"]["Title"], "FASTBOT needs you")
        self.assertEqual(sent[0]["body"], b"captcha: detail")

        settings.push_provider = "telegram"
        settings.telegram_bot_token = "123:ABC"
        settings.push_telegram_chat_id = "42"
        phone.notify("FASTBOT needs you", "captcha: detail")
        self.assertTrue(_wait_for(lambda: len(sent) == 2))
        self.assertEqual(sent[1]["url"], "https://api.telegram.org/bot123:ABC/sendMessage")
        payload = json.loads(sent[1]["body"])
        self.assertEqual(payload["chat_id"], "42")
        self.assertIn("captcha: detail", payload["text"])

        settings.push_provider = "none"
        phone.notify("x", "y")
        time.sleep(0.15)
        self.assertEqual(len(sent), 2)  # disabled: nothing sent

    def test_push_failure_never_raises(self):
        def bad_opener(url, body, headers, timeout):
            raise OSError("network down")

        settings = Settings(push_provider="ntfy", ntfy_topic="t")
        phone = PhoneNotifier(lambda: settings, opener=bad_opener)
        phone.notify("t", "m")  # returns immediately, error recorded on the thread
        self.assertTrue(_wait_for(lambda: phone.last_error is not None, timeout_s=2.0))
        self.assertIn("network down", phone.last_error)


class TestSettingsStoreSecrets(unittest.TestCase):
    def test_secrets_only_in_vault_never_in_settings_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = SettingsStore(path=tmp_path / "settings.json")
            vault = Vault.create(tmp_path / "vault.json", MASTER)
            settings = Settings(
                model_provider="browseruse", model_name="gpt-test",
                max_concurrent=3, speed_mode="turbo",
                push_provider="telegram", push_telegram_chat_id="7",
                api_keys=("sk-secret-1", "sk-secret-2"),
            )
            secrets = {
                "api_keys": "sk-secret-1,sk-secret-2",
                "telegram_bot_token": "999:TOKEN-SECRET",
                "ntfy_topic": "topic-secret-9",
            }
            warnings = store.save(settings, secrets, vault=vault)
            self.assertEqual(warnings, [])
            raw = (tmp_path / "settings.json").read_bytes()
            for secret in ("sk-secret-1", "999:TOKEN-SECRET", "topic-secret-9"):
                self.assertNotIn(secret.encode(), raw)
            self.assertEqual(json.loads(raw)["max_concurrent"], 3)

            loaded = store.load(vault=vault)
            self.assertEqual(loaded.api_keys, ("sk-secret-1", "sk-secret-2"))
            self.assertEqual(loaded.telegram_bot_token, "999:TOKEN-SECRET")
            self.assertEqual(loaded.ntfy_topic, "topic-secret-9")
            self.assertEqual(loaded.max_concurrent, 3)

            locked_view = settings_to_view(loaded)
            self.assertTrue(locked_view["api_key_set"])  # boolean only, no value
            self.assertNotIn("sk-secret-1", json.dumps(locked_view))

            # Without an unlocked vault, loading yields no secrets.
            bare = store.load()
            self.assertEqual(bare.api_keys, ())
            self.assertIsNone(bare.telegram_bot_token)

    def test_speed_modes_and_apply_view(self):
        settings = Settings(model_name="m1")
        settings.apply_speed_mode("turbo")
        self.assertTrue(settings.block_heavy_resources)
        self.assertTrue(settings.cache_enabled)
        settings.apply_speed_mode("quality")
        self.assertFalse(settings.block_heavy_resources)

        apply_settings_view(settings, {
            "model_provider": "local_model", "local_model_path": "/models/x.gguf",
            "max_concurrent": 4, "speed_mode": "balanced",
        }, secrets={"api_keys": "k1,k2"})
        self.assertEqual(settings.model_provider, "browseruse")
        self.assertEqual(settings.model_name, "/models/x.gguf")
        self.assertEqual(settings.max_concurrent, 4)
        self.assertEqual(settings.api_keys, ("k1", "k2"))

        # Blank secret input keeps the existing value (vault-screen rule).
        apply_settings_view(settings, {}, secrets={"api_keys": ""})
        self.assertEqual(settings.api_keys, ("k1", "k2"))


class TestPreviewServer(unittest.TestCase):
    def test_http_preview_with_five_fake_tasks(self):
        from fastbot.ui.preview_server import PreviewApp, make_server

        app = PreviewApp(mode="fake")
        # Point the store at a temp file so the test leaves no settings behind.
        with tempfile.TemporaryDirectory() as tmp:
            app.store = SettingsStore(path=Path(tmp) / "settings.json")
            server = make_server(app, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                def get(path):
                    with urllib.request.urlopen(base + path, timeout=5) as resp:
                        return resp.read().decode()

                def post(path, payload):
                    req = urllib.request.Request(
                        base + path, data=json.dumps(payload).encode(),
                        headers={"Content-Type": "application/json"}, method="POST")
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return json.loads(resp.read())

                page = get("/")
                self.assertIn("FASTBOT", page)
                self.assertIn("Jump to browser window", page)

                result = post("/api/demo", {})
                self.assertEqual(len(result["task_ids"]), 5)

                def state():
                    return json.loads(get("/api/state"))

                self.assertTrue(_wait_for(
                    lambda: any(c["status"] == "waiting_human" for c in state()["cards"]),
                    timeout_s=8.0))
                snap = state()
                waiting = [c for c in snap["cards"] if c["status"] == "waiting_human"][0]
                self.assertGreaterEqual(snap["perf"]["alerts_fired"], 1)

                focused = post("/api/focus", {"task_id": waiting["task_id"]})
                self.assertTrue(focused["focused"])
                resumed = post("/api/resume", {"task_id": waiting["task_id"]})
                self.assertTrue(resumed["resumed"])
                self.assertTrue(_wait_for(
                    lambda: all(c["status"] == "done" for c in state()["cards"]),
                    timeout_s=8.0))
                # Settings round-trip through the API (no secrets leak in state).
                saved = post("/api/settings", {
                    "view": {"model_provider": "local", "max_concurrent": 2,
                             "speed_mode": "turbo", "push_provider": "none"},
                    "secrets": {"api_keys": "sk-http-secret"},
                })
                self.assertTrue(saved["ok"])
                self.assertNotIn("sk-http-secret", get("/api/state"))
                self.assertEqual(state()["settings"]["max_concurrent"], 2)
            finally:
                server.shutdown()
                app.shutdown()


class TestRealBridgeSmoke(unittest.TestCase):
    """Real EngineBridge (own thread) against a localhost captcha page."""

    def test_real_bridge_cards_focus_resume(self):
        settings = Settings.from_env()
        if not _chromium_available(settings):
            self.skipTest("Chromium unavailable in this environment")
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):  # noqa: N802
                body = b"""<!doctype html><title>Check</title><h1>Verify</h1>
                <div class="g-recaptcha" data-sitekey="x"></div>
                <button id="go" onclick="document.getElementById('r').textContent='passed'">Continue</button>
                <div id="r"></div>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        bridge = EngineBridge(Settings(
            chromium_path=settings.chromium_path, no_sandbox=True,
            cache_db_path=":memory:", max_concurrent=2,
        ))
        controller = AppController(bridge)
        try:
            bridge.start(timeout_s=30)
            task_id = controller.submit_task(
                f"http://127.0.0.1:{port}/check", "Click Continue")
            self.assertTrue(_wait_for(
                lambda: any(c.waiting for c in controller.poll().cards),
                timeout_s=30.0), "real captcha task never reached the wait list")
            self.assertTrue(controller.focus_task(task_id))
            self.assertTrue(controller.resume_task(task_id))
            def _done_or_rewaiting() -> bool:
                card = [c for c in controller.poll().cards if c.task_id == task_id][0]
                if card.waiting:  # a second guard signal fired: user "solves" again
                    controller.resume_task(task_id)
                    return False
                return card.status == "done"
            self.assertTrue(_wait_for(_done_or_rewaiting, timeout_s=30.0))
        finally:
            bridge.shutdown()
            server.shutdown()


class TestDesktopWidget(unittest.TestCase):
    def test_widget_builds_when_qt_available(self):
        if MainWindow is None:
            self.skipTest("PySide6 widget unavailable in this environment (no Qt/libGL)")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        del app
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(path=Path(tmp) / "settings.json")
            settings = Settings(max_concurrent=2)
            bridge = FakeEngineBridge(settings, step_seconds=0.05)
            controller = AppController(bridge)
            try:
                window = MainWindow(controller, store, settings)
                self.assertEqual(window.tabs.count(), 3)
                bridge.submit_demo_tasks()
                _wait_for(lambda: len(window._cards) == 5, timeout_s=5.0)
                window._refresh()
                self.assertEqual(len(window._cards), 5)
                self.assertIn("#101319", DARK_QSS)  # dark theme
            finally:
                bridge.shutdown()


if __name__ == "__main__":
    unittest.main()
