# Tests: provider adapters against a fake SSE transport (no network, no keys).
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zack_pilot.frames import solid_frame
from zack_pilot.providers.base import ActorRequest, ProviderError
from zack_pilot.providers.google import live_frame_message, live_setup_message
from zack_pilot.providers.openai_compat import make_ollama, make_openai
from zack_pilot.providers.opencode_bridge import _extract_reply_text
from zack_pilot.providers.simulated import SimulatedProvider


class FakeResp:
    def __init__(self, lines):
        self._lines = lines
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def __iter__(self): return iter(self._lines)
    def read(self): return b"".join(self._lines)


def sse_opener(lines):
    seen = {}
    def opener(req, timeout=None):
        seen["url"] = req.full_url
        seen["headers"] = dict(req.headers)
        return FakeResp(lines)
    opener.seen = seen
    return opener


def frame():
    return solid_frame(64, 64, (120, 120, 120))


class TestOpenAICompat(unittest.TestCase):
    def test_streaming_actions_split_across_tokens(self):
        chunks = [
            'data: {"choices":[{"delta":{"content":"{\\"type\\":\\"open_app\\","}}]}\n\n',
            'data: {"choices":[{"delta":{"content":"\\"text\\":\\"notepad\\"} {\\"type\\":\\"done\\"}"}}]}\n\n',
            'data: [DONE]\n\n',
        ]
        op = sse_opener([c.encode() for c in chunks])
        p = make_openai(api_key="sk-test", opener=op)
        acts = [v for k, v in p.stream_actions(
            ActorRequest(task="open notepad", frame=frame())) if k == "action"]
        self.assertEqual([a.type for a in acts], ["open_app", "done"])
        self.assertEqual(acts[0].text, "notepad")

    def test_missing_key_raises_plain_language(self):
        p = make_openai(api_key="")
        with self.assertRaises(ProviderError):
            list(p.stream_actions(ActorRequest(task="x", frame=frame())))

    def test_ollama_needs_no_key(self):
        lines = [b'data: {"choices":[{"delta":{"content":"{\\"type\\":\\"done\\",\\"text\\":\\"ok\\"}"}}]}\n']
        p = make_ollama(opener=sse_opener(lines))
        p.actor_model = "llava"
        acts = p.act_once(ActorRequest(task="x", frame=frame()))
        self.assertEqual(acts[0].type, "done")


class TestAnthropicShape(unittest.TestCase):
    def test_anthropic_sse_parsing(self):
        from zack_pilot.providers.anthropic import AnthropicProvider
        lines = [
            b'data: {"type":"content_block_delta","delta":{"text":"{\\"type\\":\\"type\\",\\"text\\":\\"hi\\"}"}}\n',
            b'data: {"type":"message_stop"}\n',
        ]
        p = AnthropicProvider(api_key="k", opener=sse_opener(lines))
        acts = [v for k, v in p.stream_actions(ActorRequest(task="say hi", frame=frame()))
                if k == "action"]
        self.assertEqual(acts[0].text, "hi")


class TestGoogle(unittest.TestCase):
    def test_live_messages(self):
        s = live_setup_message("gemini-2.5-flash")
        self.assertIn("gemini-2.5-flash", s["setup"]["model"])
        f = live_frame_message("QUJD")
        self.assertEqual(f["realtimeInput"]["mediaChunks"][0]["data"], "QUJD")

    def test_google_sse_parsing(self):
        from zack_pilot.providers.google import GoogleProvider
        lines = [b'data: {"candidates":[{"content":{"parts":[{"text":"{\\"type\\":\\"done\\",\\"text\\":\\"ok\\"}"}]}}]}\n']
        p = GoogleProvider(api_key="k", opener=sse_opener(lines))
        acts = [v for k, v in p.stream_actions(ActorRequest(task="x", frame=frame()))
                if k == "action"]
        self.assertEqual(acts[0].type, "done")


class TestSimulatedAndBridge(unittest.TestCase):
    def test_simulated_script_notepad(self):
        p = SimulatedProvider(latency_ms=10)
        acts = [v for k, v in p.stream_actions(
            ActorRequest(task="Open Notepad and type hello", frame=frame())) if k == "action"]
        types = [a.type for a in acts]
        self.assertIn("open_app", types)
        self.assertIn("type", types)
        self.assertEqual(types[-1], "done")

    def test_opencode_reply_extraction(self):
        reply = {"parts": [{"type": "text", "text": '{"type":"done","text":"ok"}'}]}
        self.assertIn("done", _extract_reply_text(reply))


if __name__ == "__main__":
    unittest.main()
