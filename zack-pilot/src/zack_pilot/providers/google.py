# providers/google.py — Google Gemini: native Live (continuous video) + rolling REST fallback.
"""supports_native_live=True: `open_live_session` opens a Gemini Live
WebSocket (via the `websockets` package when installed) and streams JPEG
frames into it continuously with realtimeInput media chunks — the model sees
the screen while actions run, exactly like Skydive. Without `websockets`, or
if Live is unavailable for the key/model, the live runner automatically uses
the rolling streamed REST feed (`streamGenerateContent?alt=sse`) instead."""
from __future__ import annotations

import contextlib
import json
import queue
import threading
import time
from collections.abc import Iterator

from .base import (
    ActorRequest,
    BaseProvider,
    Event,
    ProviderError,
    StreamingActionParser,
    build_task_prompt,
)


class GoogleProvider(BaseProvider):
    name = "google"
    supports_native_live = True
    default_planner_model = "gemini-2.5-flash"
    default_actor_model = "gemini-2.5-flash-lite"

    def _headers(self) -> dict[str, str]:
        return {"Content-Type": "application/json", "x-goog-api-key": self.api_key}

    def _url(self, model: str, stream: bool) -> str:
        base = self.base_url or "https://generativelanguage.googleapis.com/v1beta"
        if stream:
            return f"{base}/models/{model}:streamGenerateContent?alt=sse"
        return f"{base}/models/{model}:generateContent"

    def _parts(self, req: ActorRequest) -> list[dict]:
        parts: list[dict] = [{"text": build_task_prompt(req)}]
        if req.frame is not None:
            mime, b64 = req.frame.to_b64()
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})
        return parts

    def stream_actions(self, req: ActorRequest, role: str = "actor") -> Iterator[Event]:
        self.require_key()
        model = self.planner_model if role == "planner" else self.actor_model
        payload = {"contents": [{"role": "user", "parts": self._parts(req)}],
                   "generationConfig": {"temperature": 0.2}}
        parser = StreamingActionParser()
        for data in self.post_sse(self._url(model, True), payload, headers=self._headers()):
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except Exception:
                continue
            cands = chunk.get("candidates") or []
            if not cands:
                continue
            for part in ((cands[0].get("content") or {}).get("parts") or []):
                text = part.get("text") or ""
                if text:
                    for a in parser.feed(text):
                        yield ("action", a)
                    yield ("text", text)
        for a in parser.finish():
            yield ("action", a)
        yield ("done", "")

    def open_live_session(self, req: ActorRequest):
        return GoogleLiveSession(self, req)

    def health(self) -> dict:
        if not self.api_key:
            return {"ok": False, "provider": self.name, "detail": "no API key saved yet — add one in Settings"}
        return {"ok": True, "provider": self.name,
                "detail": f"key present; planner={self.planner_model} actor={self.actor_model}; native Live video supported"}


def live_setup_message(model: str) -> dict:
    """Gemini Live setup payload (pure function — unit-tested)."""
    return {"setup": {
        "model": f"models/{model}" if not model.startswith("models/") else model,
        "generationConfig": {"responseModalities": ["TEXT"], "temperature": 0.2},
    }}


def live_frame_message(frame_jpeg_b64: str) -> dict:
    """One realtimeInput video chunk (pure function — unit-tested)."""
    return {"realtimeInput": {"mediaChunks": [
        {"mimeType": "image/jpeg", "data": frame_jpeg_b64}]}}


class GoogleLiveSession:
    """Continuous video → Gemini Live over WebSocket; actions stream back.

    Requires the optional `websockets` package. Raises ProviderError with a
    plain-language fix when unavailable (the runner then falls back to the
    rolling REST feed, so the agent still works)."""

    def __init__(self, provider: GoogleProvider, req: ActorRequest):
        self.provider = provider
        self.req = req
        self._out: queue.Queue = queue.Queue(maxsize=200)
        self._err: Exception | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ws = None
        self.native = True
        self._actions: queue.Queue = queue.Queue(maxsize=500)

    def start(self) -> None:
        try:
            import websockets  # noqa: F401
            from websockets.sync.client import connect
        except Exception as e:  # noqa: BLE001
            raise ProviderError(
                "Gemini Live needs the optional 'websockets' package "
                "(pip install websockets). Without it Zack Pilot uses the rolling "
                "streamed feed instead — still continuous, still fast.") from e
        self._thread = threading.Thread(target=self._run, args=(connect,), daemon=True)
        self._thread.start()
        time.sleep(0.05)
        if self._err is not None:
            raise ProviderError(f"Gemini Live connection failed: {self._err}. "
                                "Falling back would need a fresh request — check key/model.")

    def _run(self, connect) -> None:  # pragma: no cover - needs network/live key
        p = self.provider
        model = p.actor_model
        url = ("wss://generativelanguage.googleapis.com/ws/"
               "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
        try:
            with connect(url, additional_headers={"x-goog-api-key": p.api_key},
                         open_timeout=15) as ws:
                self._ws = ws
                ws.send(json.dumps(live_setup_message(model)))
                # initial turn: task text so the model knows the goal
                ws.send(json.dumps({"clientContent": {"turns": [
                    {"role": "user", "parts": [{"text": build_task_prompt(self.req)}]}],
                    "turnComplete": True}}))
                parser = StreamingActionParser()

                def sender():
                    while not self._stop.is_set():
                        try:
                            item = self._out.get(timeout=0.2)
                        except queue.Empty:
                            continue
                        if item is None:
                            break
                        try:
                            ws.send(json.dumps(live_frame_message(item)))
                        except Exception:
                            break

                t = threading.Thread(target=sender, daemon=True)
                t.start()
                while not self._stop.is_set():
                    try:
                        raw = ws.recv(timeout=0.5)
                    except TimeoutError:
                        continue
                    except Exception:
                        break
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    sc = msg.get("serverContent") or {}
                    for part in (((sc.get("modelTurn") or {}).get("parts")) or []):
                        text = part.get("text") or ""
                        if text:
                            for a in parser.feed(text):
                                self._actions.put(("action", a))
                            self._actions.put(("text", text))
        except Exception as e:  # noqa: BLE001
            self._err = e
        finally:
            with contextlib.suppress(Exception):
                self._actions.put(("done", ""))

    def send_frame(self, b64_jpeg: str) -> None:
        try:
            self._out.put_nowait(b64_jpeg)
        except queue.Full:
            try:
                self._out.get_nowait()
                self._out.put_nowait(b64_jpeg)
            except Exception:
                pass

    def events(self) -> Iterator[Event]:
        while True:
            kind, val = self._actions.get()
            yield kind, val
            if kind == "done":
                break

    def close(self) -> None:
        self._stop.set()
        with contextlib.suppress(Exception):
            self._out.put_nowait(None)
