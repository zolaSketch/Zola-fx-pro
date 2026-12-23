# voice.py — voice input with partial transcripts and early (speculative) action.
"""Three input paths, cheapest first:
1. Browser Web Speech API (the Zack Pilot web UI) — gives partial + final
   transcripts with zero installs; partials are POSTed to the core server,
   which may start reversible prep steps while you are still talking.
2. Local Whisper (`faster-whisper` / `whisper`) streaming mic capture when
   installed — fully offline.
3. `speech_recognition` recognizers when installed.
Providers with native audio (Gemini Live) can also receive raw audio via
`audio_chunks()`; the rolling path always works from transcripts."""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol


@dataclass
class PartialTranscript:
    text: str
    is_final: bool
    at: float = 0.0

    def __post_init__(self):
        if not self.at:
            self.at = time.monotonic()


class VoiceSource(Protocol):
    name: str

    def partials(self) -> Iterator[PartialTranscript]: ...
    def close(self) -> None: ...


class BrowserWebSpeechSource:
    """Receiver for partials pushed by the web UI's Web Speech API.

    The web UI calls POST /api/voice/partial; the server feeds this queue and
    the live runner consumes it — that is how the agent starts acting while
    the user is still speaking, with no Python audio stack required."""

    name = "browser-web-speech"

    def __init__(self):
        self._q: queue.Queue[PartialTranscript] = queue.Queue()
        self._stop = threading.Event()
        self.latest_partial = ""
        self._latest_at = 0.0

    def push(self, text: str, is_final: bool) -> None:
        self.latest_partial = text
        self._latest_at = time.monotonic()
        self._q.put(PartialTranscript(text=text, is_final=is_final))

    @property
    def latest_change_at(self) -> float:
        return self._latest_at

    def partials(self) -> Iterator[PartialTranscript]:
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.25)
            except queue.Empty:
                continue
            yield item

    def close(self) -> None:
        self._stop.set()


class WhisperMicSource:
    """Streaming microphone → local Whisper partials (optional `faster-whisper`).

    Records short windows and transcribes each with `vad`-style spacing;
    labelled partial until the window ends. Requires: pip install
    faster-whisper sounddevice (all optional)."""

    name = "whisper-mic"

    def __init__(self, model: str = "base", window_s: float = 3.0):
        try:
            import faster_whisper  # noqa: F401
            import sounddevice  # noqa: F401
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(
                "Whisper mic needs optional packages: pip install faster-whisper sounddevice "
                f"({e})") from e
        self.model_name = model
        self.window_s = window_s
        self._stop = threading.Event()

    def partials(self) -> Iterator[PartialTranscript]:
        import sounddevice as sd
        from faster_whisper import WhisperModel

        model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        sr = 16000
        # Blocking record per window (still yields partials
        # every window while the user talks — early action uses them).
        while not self._stop.is_set():
            audio = sd.rec(int(sr * self.window_s), samplerate=sr, channels=1,
                           dtype="float32", blocking=True)
            sd.wait()
            if self._stop.is_set():
                break
            segments, _info = model.transcribe(audio[:, 0], beam_size=1)
            text = " ".join(s.text for s in segments).strip()
            if text:
                yield PartialTranscript(text=text, is_final=False)
                yield PartialTranscript(text=text, is_final=True)

    def close(self) -> None:
        self._stop.set()


class TextSource:
    """Typed tasks (the always-available path). Same queue shape as voice."""

    name = "text"

    def __init__(self):
        self._src = BrowserWebSpeechSource()

    def push(self, text: str) -> None:
        self._src.push(text, is_final=True)

    def partials(self) -> Iterator[PartialTranscript]:
        return self._src.partials()

    def close(self) -> None:
        self._src.close()


def audio_capability_report() -> dict:
    report = {"browser_web_speech": True}
    for pkg in ("faster_whisper", "sounddevice", "speech_recognition", "pyaudio"):
        try:
            __import__(pkg)
            report[pkg] = True
        except Exception:
            report[pkg] = False
    return report
