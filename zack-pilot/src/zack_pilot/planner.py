# planner.py — planner/actor split, layout cache, and speculative early action.
"""A strong (planner) model makes the high-level plan once; a small fast
(actor) model picks each next action from the latest frame. Most steps then
cost one cheap streamed call. Successful element positions per app are cached
locally (names + relative coords only — never screenshots or screen text) so
repeat tasks can skip perception."""
from __future__ import annotations

import difflib
import json
import os
import threading
import time

from .actions import Action
from .frames import Frame
from .providers.base import ActorRequest, BaseProvider
from .safety import is_reversible_prep


class LayoutCache:
    """Per-app element-name -> relative position cache (no images, no text content)."""

    def __init__(self, path: str | None = None):
        self.path = path
        self._data: dict[str, dict] = {}
        self._lock = threading.Lock()
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self._data = json.load(f)
            except Exception:
                self._data = {}

    def remember(self, app: str, elements: list[dict]) -> None:
        if not app or not elements:
            return
        slim = [{"name": e.get("name", "")[:60], "type": e.get("type", "")}
                for e in elements[:40]]
        with self._lock:
            self._data[app.lower()] = {"elements": slim, "at": time.time()}
            self._save()

    def recall(self, app: str) -> list[dict]:
        with self._lock:
            return list((self._data.get((app or "").lower()) or {}).get("elements", []))

    def _save(self) -> None:
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f)
            os.replace(tmp, self.path)
        except Exception:
            pass


class PlannerActor:
    def __init__(self, provider: BaseProvider, cache: LayoutCache | None = None):
        self.provider = provider
        self.cache = cache or LayoutCache()

    def plan(self, task: str, frame: Frame | None = None,
             uia_elements: list[dict] | None = None, app: str = "") -> list[str]:
        try:
            steps = self.provider.plan(task, frame, uia_elements)
        except Exception:
            steps = [task]
        return steps or [task]

    def actor_events(self, req: ActorRequest):
        """Yield (kind, value) streamed events from the actor model."""
        yield from self.provider.stream_actions(req, role="actor")

    def speculative_plan(self, partial_text: str) -> list[Action] | None:
        """From a partial transcript, propose only safe prep actions.

        Returns actions the executor may start immediately (the safety gate
        re-checks each one with speculative=True). Returns None when the
        partial text is too short/ambiguous to act on."""
        text = (partial_text or "").strip()
        if len(text) < 8:
            return None
        low = text.lower()
        actions: list[Action] = []
        known_apps = {
            "notepad": "notepad", "calculator": "calc", "calc": "calc",
            "explorer": "explorer", "file explorer": "explorer",
            "paint": "mspaint", "wordpad": "wordpad", "terminal": "powershell",
            "powershell": "powershell", "command prompt": "cmd", "cmd": "cmd",
            "chrome": "chrome", "firefox": "firefox", "edge": "msedge",
            "outlook": "outlook", "spotify": "spotify",
        }
        for spoken, exe in known_apps.items():
            if spoken in low:
                actions.append(Action("open_app", text=exe, reversible_prep=True))
                break
        if not actions:
            return None
        prep = [a for a in actions if is_reversible_prep(a)]
        return prep or None


def transcripts_diverged(partial: str, final: str, ratio_threshold: float = 0.55) -> bool:
    """True if the final transcript corrected the partial one (cancel speculation)."""
    if not partial or not final:
        return False
    return difflib.SequenceMatcher(None, partial.lower(), final.lower()).ratio() < ratio_threshold


def should_speculate(partial_text: str, stable_ms: int = 350,
                     last_change_at: float | None = None) -> bool:
    """Gate: partial must be long enough and stable briefly (no mid-word jumps)."""
    if len((partial_text or "").strip()) < 8:
        return False
    if last_change_at is None:
        return True
    return (time.monotonic() - last_change_at) * 1000 >= stable_ms
