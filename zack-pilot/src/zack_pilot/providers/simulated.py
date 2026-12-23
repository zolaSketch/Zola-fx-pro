# providers/simulated.py — deterministic SIMULATED provider for benchmarks/tests (never real AI).
"""Every output of this provider is labelled simulated. The benchmark uses it
to measure *loop overhead* (capture, change detection, streaming execution)
on your machine with a configurable per-request latency — it never invents a
speedup number: pass `--latency-ms` to model your real network/model latency,
or run the benchmark with a real provider key for a real measurement."""
from __future__ import annotations

import time
from collections.abc import Iterator

from ..actions import Action
from .base import ActorRequest, BaseProvider, Event


def default_script(task: str) -> list[Action]:
    """A plausible script for 'open Notepad and type hello' style tasks."""
    low = task.lower()
    if "notepad" in low and ("hello" in low or "type" in low):
        word = "hello" if "hello" in low else "hello"
        return [
            Action("open_app", text="notepad", reversible_prep=True),
            Action("wait", ms=400),
            Action("click", x=500, y=500),
            Action("type", text=word),
            Action("done", text="typed the requested text (simulated)"),
        ]
    return [
        Action("wait", ms=200),
        Action("done", text=f"simulated completion of: {task[:60]}"),
    ]


class SimulatedProvider(BaseProvider):
    name = "simulated"
    needs_key = False

    def __init__(self, latency_ms: int = 900, script: list[Action] | None = None, **kw):
        super().__init__(api_key="", **kw)
        self.latency_ms = latency_ms
        self._script = script
        self.calls = 0
        self.frames_received = 0
        self._pending: list[Action] = []

    def reset_script(self) -> None:
        """Restart the scripted task (benchmark calls this before each mode)."""
        self._pending = []

    def plan(self, task: str, frame=None, uia_elements=None) -> list[str]:
        script = self._script or default_script(task)
        return [a.describe() for a in script]

    def stream_actions(self, req: ActorRequest, role: str = "actor") -> Iterator[Event]:
        """Streamed mode: actions trickle out across the latency window, so a
        live runner can execute each one while the reply is still arriving."""
        self.calls += 1
        if req.frame is not None:
            self.frames_received += 1
        script = self._script or default_script(req.task)
        total = max(self.latency_ms, 1) / 1000.0
        n = max(len(script), 1)
        start = time.monotonic()
        for i, a in enumerate(script):
            # first action streams in at ~15% of the latency, the rest spread
            # evenly so the reply completes at ~100% (streaming behaviour).
            target = start + total * (0.15 + 0.85 * (i + 1) / (n + 1))
            remaining = target - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            yield ("action", a)
            yield ("text", a.describe())
        yield ("done", "")

    def act_once_screenshot_loop(self, req: ActorRequest) -> list[Action]:
        """Screenshot-loop mode: full latency paid BEFORE anything returns, and
        the classic loop takes ONE action per round trip (spec §3), so this
        returns the next single scripted action each call."""
        self.calls += 1
        if req.frame is not None:
            self.frames_received += 1
        if not self._pending:
            self._pending = list(self._script or default_script(req.task))
        time.sleep(self.latency_ms / 1000.0)
        return [self._pending.pop(0)] if self._pending else [Action("done", text="simulated end")]

    def health(self) -> dict:
        return {"ok": True, "provider": self.name,
                "detail": f"SIMULATED provider, latency={self.latency_ms}ms per request "
                          "(benchmarks/tests only — no real AI calls)"}
