# Tests: credential storage (dev fallback in a temp dir) and settings never containing keys.
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zack_pilot.config import Config, Settings
from zack_pilot.credentials import CredentialStore


class TestCredentials(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = CredentialStore(fallback_dir=self.tmp.name)
        # Force the file fallback so the test is hermetic on every OS.
        if self.store.backend != "windows-credential-manager":
            self.store.backend = "dev-fallback-file"

    def tearDown(self):
        self.tmp.cleanup()

    @unittest.skipIf(sys.platform == "win32", "fallback backend not used on Windows")
    def test_set_get_delete_roundtrip(self):
        self.store.set("openai", "sk-test-123")
        self.assertEqual(self.store.get("openai"), "sk-test-123")
        self.assertIn("openai", self.store.present_providers())
        self.assertTrue(self.store.delete("openai"))
        self.assertIsNone(self.store.get("openai"))

    def test_env_var_takes_precedence(self):
        os.environ["ZACKPILOT_OPENAI_API_KEY"] = "env-key"
        try:
            self.assertEqual(self.store.get("openai"), "env-key")
        finally:
            del os.environ["ZACKPILOT_OPENAI_API_KEY"]

    def test_empty_key_rejected(self):
        with self.assertRaises(ValueError):
            self.store.set("openai", "   ")


class TestConfig(unittest.TestCase):
    def test_settings_file_never_contains_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(config_dir=tmp)
            cfg.settings.provider = "anthropic"
            cfg.settings.actor_model = "claude-haiku-4-5"
            cfg.save()
            raw = Path(cfg.path).read_text(encoding="utf-8")
            data = json.loads(raw)
            self.assertNotIn("api_key", json.dumps(data).lower().replace("actor_model", ""))
            self.assertEqual(data["provider"], "anthropic")
            reloaded = Config(config_dir=tmp).settings
            self.assertEqual(reloaded.actor_model, "claude-haiku-4-5")
            self.assertEqual(reloaded.fps, Settings().fps)


if __name__ == "__main__":
    unittest.main()
