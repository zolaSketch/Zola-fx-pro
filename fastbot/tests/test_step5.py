"""Step-5 tests: encrypted vault, idle lock, screen controller, leak proof.

The leak test is the centrepiece: it captures everything handed to the
planner/model, everything written to logs, the timing records, the vault
file bytes and the pattern-cache DB bytes — and proves no vault value
appears in any of them, while the form still receives the real values.

Run:  fastbot/.venv/bin/python -m unittest discover -s fastbot/tests -v
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.config import Settings  # noqa: E402
from fastbot.vault.vault import Vault, VaultLockedError, VaultUnlockError  # noqa: E402

try:
    from test_step1 import _chromium_available  # noqa: E402
except ImportError:  # pragma: no cover
    _chromium_available = lambda settings: False  # type: ignore

MASTER = "correct horse battery staple"
SECRETS = {
    "full_name": "Ada Lovelace",
    "email_main": "ada.vault@example.com",
    "password_main": "S3cret!VaultPass-7391",
    "dob_main": "1990-01-02",
}
PHOTO_SENTINEL = b"FAKE-ID-PHOTO-BYTES-7391"


class TestVaultCrypto(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "vault.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_unlock_wrong_password_and_no_plaintext_on_disk(self):
        vault = Vault.create(self.path, MASTER)
        vault.set_entry("email_main", "email", value=SECRETS["email_main"])
        vault.set_entry("password_main", "password", value=SECRETS["password_main"])
        vault.set_entry("id_photo", "photo", photo_bytes=PHOTO_SENTINEL, filename="id.jpg")
        vault.lock()
        with self.assertRaises(VaultLockedError):
            vault.get_text("email_main")

        raw = self.path.read_bytes()
        for secret in (SECRETS["email_main"], SECRETS["password_main"]):
            self.assertNotIn(secret.encode(), raw)
        self.assertNotIn(PHOTO_SENTINEL, raw)

        reopened = Vault.open(self.path)
        with self.assertRaises(VaultUnlockError):
            reopened.unlock("definitely wrong")
        reopened.unlock(MASTER)
        self.assertEqual(reopened.get_text("email_main"), SECRETS["email_main"])
        self.assertEqual(reopened.get("id_photo"), PHOTO_SENTINEL)
        self.assertEqual(
            reopened.list_entries(),
            [
                {"key": "email_main", "kind": "email", "filename": None},
                {"key": "id_photo", "kind": "photo", "filename": "id.jpg"},
                {"key": "password_main", "kind": "password", "filename": None},
            ],
        )

    def test_delete_persists_and_password_change(self):
        vault = Vault.create(self.path, MASTER)
        vault.set_entry("dob_main", "dob", value=SECRETS["dob_main"])
        vault.delete("dob_main")
        vault.change_password("new master phrase")
        vault.lock()

        old = Vault.open(self.path)
        with self.assertRaises(VaultUnlockError):
            old.unlock(MASTER)
        new = Vault.open(self.path)
        new.unlock("new master phrase")
        self.assertEqual(new.keys(), [])

    def test_idle_auto_lock(self):
        vault = Vault.create(self.path, MASTER, idle_timeout_s=0.25)
        vault.set_entry("email_main", "email", value=SECRETS["email_main"])
        time.sleep(0.15)
        self.assertEqual(vault.get_text("email_main"), SECRETS["email_main"])  # activity resets clock
        time.sleep(0.15)  # 0.15s since activity < 0.25s: still open
        self.assertFalse(vault.check_idle())
        time.sleep(0.3)  # now past the idle window
        with self.assertRaises(VaultLockedError):
            vault.get_text("email_main")
        self.assertTrue(vault.is_locked)


class TestVaultScreenController(unittest.TestCase):
    def test_add_edit_delete_and_idle_via_controller(self):
        from fastbot.ui.vault_screen import VaultScreenController

        with tempfile.TemporaryDirectory() as tmp:
            photo = Path(tmp) / "id.png"
            photo.write_bytes(PHOTO_SENTINEL)
            controller = VaultScreenController(Path(tmp) / "vault.json", idle_timeout_s=60)
            self.assertFalse(controller.exists)
            controller.unlock(MASTER)  # creates on first run
            controller.save_entry("email_main", "email", value=SECRETS["email_main"])
            controller.save_entry("id_photo", "photo", photo_path=photo)
            metadata = controller.entries_metadata()
            self.assertEqual([m["key"] for m in metadata], ["email_main", "id_photo"])
            self.assertNotIn(SECRETS["email_main"], json.dumps(metadata))  # list shows no values

            # Edit with blank value keeps the stored secret; new value replaces.
            controller.save_entry("email_main", "email", value=None)
            self.assertEqual(controller.vault.get_text("email_main"), SECRETS["email_main"])
            controller.save_entry("email_main", "email", value="new@example.com")
            self.assertEqual(controller.vault.get_text("email_main"), "new@example.com")

            controller.delete_entry("email_main")
            self.assertEqual(controller.vault.keys(), ["id_photo"])

            controller.set_idle_timeout_minutes(0)
            self.assertIsNone(controller.idle_timeout_s)
            controller.set_idle_timeout_minutes(5)
            self.assertEqual(controller.idle_timeout_s, 300.0)


class TestVaultScreenWidget(unittest.TestCase):
    def test_widget_unlock_add_delete_lock(self):
        from fastbot.ui.vault_screen import VaultScreen, VaultScreenController

        if VaultScreen is None:
            self.skipTest("PySide6 widget unavailable in this environment (no Qt/libGL)")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"Qt unavailable: {exc}")
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            controller = VaultScreenController(Path(tmp) / "vault.json")
            screen = VaultScreen(controller)
            screen.password_edit.setText(MASTER)
            screen.unlock_button.click()
            self.assertFalse(controller.is_locked)
            screen.key_edit.setText("email_main")
            screen.kind_combo.setCurrentText("email")
            screen.value_edit.setText(SECRETS["email_main"])
            screen.save_button.click()
            self.assertEqual([m["key"] for m in controller.entries_metadata()], ["email_main"])
            self.assertEqual(screen.entries_list.count(), 1)
            screen.lock_button.click() if hasattr(screen, "lock_button") else screen.lock()
            self.assertTrue(controller.is_locked)


_FORM = """<!doctype html><title>Signup</title><h1>Signup</h1>
<form id="f">
<label for="name">Name</label><input id="name" name="name"><br>
<label for="email">Email</label><input id="email" name="email"><br>
<label for="password">Password</label><input type="password" id="password" name="password"><br>
<label for="dob">Date of birth</label><input id="dob" name="dob"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  const v = id => document.getElementById(id).value;
  document.getElementById('result').textContent =
    'Received: ' + v('name') + ' | ' + v('email') + ' | ' + v('password') + ' | ' + v('dob');
});</script>"""


class _Handler(BaseHTTPRequestHandler):
    pages = {"/form": _FORM}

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


class _CapturePlanner:
    """Deterministic planner that records everything it is handed."""

    def __init__(self):
        from fastbot.agent.planner import DeterministicLocalPlanner

        self._inner = DeterministicLocalPlanner()
        self.owns_navigation = False
        self.requests: list[tuple] = []

    async def plan(self, instruction, snapshot, history=frozenset(), context=None):
        self.requests.append((instruction, snapshot.compact_text, snapshot.text, snapshot.url))
        return await self._inner.plan(instruction, snapshot, history, context)


@unittest.skipUnless(_chromium_available(Settings.from_env()), "no Chromium binary available")
class TestNoLeakFormFill(unittest.TestCase):
    def test_vault_values_never_reach_model_logs_or_disk(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            instruction = (
                "Fill Name with vault:full_name, Fill Email with vault:email_main, "
                "Fill Password with vault:password_main, Fill Date of birth with vault:dob_main, "
                "then click Submit."
            )

            log_records: list[str] = []

            class _Capture(logging.Handler):
                def emit(self, record):
                    log_records.append(self.format(record))

            root = logging.getLogger()
            handler = _Capture()
            handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
            old_level = root.level
            root.setLevel(logging.DEBUG)
            root.addHandler(handler)

            tmp = tempfile.TemporaryDirectory()
            tmp_path = Path(tmp.name)
            try:
                vault = Vault.create(tmp_path / "vault.json", MASTER, idle_timeout_s=300)
                vault.set_entry("full_name", "name", value=SECRETS["full_name"])
                vault.set_entry("email_main", "email", value=SECRETS["email_main"])
                vault.set_entry("password_main", "password", value=SECRETS["password_main"])
                vault.set_entry("dob_main", "dob", value=SECRETS["dob_main"])

                planner = _CapturePlanner()
                settings = Settings.from_env()
                settings.cache_db_path = str(tmp_path / "patterns.db")
                settings.model_provider = "local"
                async with TaskEngine(settings=settings, planner=planner, vault=vault) as engine:
                    r1 = await engine.run_task(f"{base}/form", instruction, task_id="vault1")
                    requests_after_1 = list(planner.requests)
                    timing1_json = json.dumps(r1.timing.to_dict())
                    r2 = await engine.run_task(f"{base}/form", instruction, task_id="vault2")
                    vault.lock()
                    r3 = await engine.run_task(f"{base}/form", instruction, task_id="vault3")
                    pattern_bytes = (tmp_path / "patterns.db").read_bytes()
                    vault_bytes = (tmp_path / "vault.json").read_bytes()
                    return (r1, r2, r3, requests_after_1, planner.requests,
                            timing1_json, list(log_records), pattern_bytes, vault_bytes)
            finally:
                root.removeHandler(handler)
                root.setLevel(old_level)
                server.shutdown()
                tmp.cleanup()

        (r1, r2, r3, req1, req_all, timing_json, logs,
         pattern_db_bytes, vault_file_bytes) = asyncio.run(scenario())

        # The app really filled the real values (app-facing result is in-memory).
        self.assertTrue(r1.ok, r1.error)
        for secret in SECRETS.values():
            self.assertIn(secret, r1.output)

        # 1) Nothing handed to the planner/model contained a vault value...
        model_request_text = "\n".join(str(part) for req in req_all for part in req)
        self.assertIn("vault:email_main", model_request_text)  # key NAMES are fine/expected
        # 2) ...nor any log record...
        log_text = "\n".join(logs)
        # 3) ...nor the timing record (output preview is redacted)...
        # 4) ...nor the pattern-cache DB (scripts store vault keys, not values).
        for secret in SECRETS.values():
            self.assertNotIn(secret, model_request_text)
            self.assertNotIn(secret, log_text)
            self.assertNotIn(secret, timing_json)
            self.assertNotIn(secret.encode(), pattern_db_bytes)
            self.assertNotIn(secret.encode(), vault_file_bytes)
        self.assertIn("***", timing_json)  # preview redaction actually happened

        # Second run: pattern replay — zero planner/model calls, still correct.
        self.assertTrue(r2.ok, r2.error)
        self.assertEqual(r2.timing.model_calls, 0)
        self.assertEqual(r2.cache_outcome, "hit")
        self.assertEqual(len(req_all), len(req1))  # planner not called again

        # Locked vault: fails safely, error/log carry no secret.
        self.assertEqual(r3.status, "failed")
        self.assertIn("vault", (r3.error or "").lower())
        for secret in SECRETS.values():
            self.assertNotIn(secret, r3.error or "")


if __name__ == "__main__":
    unittest.main()
