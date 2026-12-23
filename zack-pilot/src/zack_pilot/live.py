# live.py — the live runner: continuous capture thread + rolling streamed feed (NOT a screenshot loop).
"""Architecture (see RESEARCH.md):
- A capture thread ALWAYS runs at `fps`, feeding a change detector. Unchanged
  screens send nothing; small changes send one cropped packet; keyframes are
  full frames. The model therefore keeps seeing the screen while actions run.
- LIVE mode: each actor reply is *streamed* — every action executes the
  moment it arrives. The next request already carries the newest frame.
  Providers with a native live channel (Gemini Live) instead receive frames
  continuously over one open WebSocket (`open_live_session`).
- SCREENSHOT mode (benchmark baseline): capture → full request → wait for the
  complete reply → execute → repeat. This is the old loop, kept only so the
  built-in benchmark can measure the real difference.
Safety gate, Esc-Esc stop and mouse-move override apply in both modes."""
from __future__ import annotations

import contextlib
import queue
import threading
import time
from dataclasses import dataclass, field

from .actions import Action
from .capture import CaptureBackend
from .change_detector import ChangeDetector, FramePacket
from .config import Settings
from .executor import Executor
from .frames import Frame
from .planner import PlannerActor
from .providers.base import ActorRequest, BaseProvider, ProviderError
from .safety import SafetyGate, StopController


@dataclass
class RunResult:
    mode: str
    task: str
    wall_s: float = 0.0
    steps: int = 0
    actions_executed: int = 0
    actions_blocked: int = 0
    frames_captured: int = 0
    frames_sent: int = 0
    bytes_sent_est: int = 0
    keyframes: int = 0
    stopped_reason: str = ""
    native_live: bool = False
    log: list[str] = field(default_factory=list)


class LatestFrame:
    """Thread-safe latest raw frame (server preview + screen size)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._frame: Frame | None = None

    def put(self, frame: Frame) -> None:
        with self._lock:
            self._frame = frame

    def get(self) -> Frame | None:
        with self._lock:
            return self._frame


class CaptureThread(threading.Thread):
    def __init__(self, capture: CaptureBackend, detector: ChangeDetector,
                 fps: int, latest: LatestFrame, packet_queue: queue.Queue):
        super().__init__(daemon=True, name="zack-capture")
        self.capture = capture
        self.detector = detector
        self.interval = 1.0 / max(1, fps)
        self.latest = latest
        self.packets = packet_queue
        self.stop_flag = threading.Event()
        self.error: str = ""

    def run(self) -> None:
        while not self.stop_flag.is_set():
            t0 = time.monotonic()
            try:
                frame = self.capture.grab()
            except Exception as e:  # noqa: BLE001
                self.error = f"capture failed: {e}"
                break
            self.latest.put(frame)
            packet = self.detector.consider(frame)
            if packet is not None:
                # bounded queue, drop-oldest: the feed must stay live, not back up
                while True:
                    try:
                        self.packets.put_nowait(packet)
                        break
                    except queue.Full:
                        try:
                            self.packets.get_nowait()
                        except queue.Empty:
                            break
            dt = time.monotonic() - t0
            self.stop_flag.wait(max(0.0, self.interval - dt))

    def halt(self) -> None:
        self.stop_flag.set()


class EscapeWatcher(threading.Thread):
    """Windows: poll Escape via GetAsyncKeyState and feed the StopController
    (double-Esc within 1 s stops, like Skydive). No-op elsewhere; the web UI
    Stop button and Ctrl+C path always work."""

    def __init__(self, stop: StopController):
        super().__init__(daemon=True, name="zack-esc")
        self.stop_ctrl = stop
        self._halt = threading.Event()

    def run(self) -> None:
        import sys
        if sys.platform != "win32":
            return
        import ctypes
        u = ctypes.windll.user32  # type: ignore[attr-defined]
        was_down = False
        while not self._halt.is_set() and not self.stop_ctrl.stopped:
            down = bool(u.GetAsyncKeyState(0x1B) & 0x8000)
            if down and not was_down:
                self.stop_ctrl.feed_escape()
            was_down = down
            self._halt.wait(0.03)

    def halt(self) -> None:
        self._halt.set()


class LiveRunner:
    def __init__(self, provider: BaseProvider, capture: CaptureBackend,
                 executor: Executor, gate: SafetyGate, stop: StopController,
                 settings: Settings, planner: PlannerActor | None = None,
                 uia_snapshot=None, on_event=None, max_steps: int = 12):
        self.provider = provider
        self.capture = capture
        self.executor = executor
        self.gate = gate
        self.stop = stop
        self.settings = settings
        self.planner = planner or PlannerActor(provider)
        self.uia_snapshot = uia_snapshot  # callable() -> list[dict]
        self.on_event = on_event or (lambda ev: None)
        self.max_steps = max_steps
        self.latest = LatestFrame()
        self.detector = ChangeDetector(cell_threshold=settings.change_threshold)
        self._result: RunResult | None = None

    # ---------- helpers ----------
    def _emit(self, kind: str, **kw) -> None:
        with contextlib.suppress(Exception):
            self.on_event({"kind": kind, **kw})

    def _uia(self) -> list[dict]:
        if self.uia_snapshot is None:
            return []
        try:
            return self.uia_snapshot() or []
        except Exception:
            return []

    def _screen_size(self, frame: Frame | None) -> tuple[int, int]:
        try:
            return self.executor.screen_size()
        except Exception:
            return (frame.width, frame.height) if frame else (1920, 1080)

    def _execute_gated(self, action: Action, task: str, frame: Frame | None,
                       result: RunResult, speculative: bool = False) -> bool:
        """Returns True when the task is finished (done/ask_user)."""
        gate = SafetyGate(confirm=self.gate.confirm, allow_list=self.gate.allow_list,
                          deny_list=self.gate.deny_list,
                          confirm_high_risk=self.gate.confirm_high_risk,
                          speculative=speculative)
        # share audit log with the caller's gate
        gate.audit = self.gate.audit
        decision = gate.check(action, task)
        if not decision.allowed:
            result.actions_blocked += 1
            result.log.append(f"BLOCKED {action.describe()} — {decision.reason}")
            self._emit("blocked", action=action.describe(), reason=decision.reason)
            return False
        if self.stop.stopped:
            result.log.append(f"stopped before {action.describe()}")
            return action.type == "done"
        frame_size = (frame.width, frame.height) if frame else (1000, 1000)
        region = frame.region if frame else None
        try:
            detail = self.executor.execute(action, frame_size=frame_size,
                                           screen_size=self._screen_size(frame),
                                           region=region)
        except Exception as e:  # noqa: BLE001 - surface, don't crash the run
            result.log.append(f"ERROR {action.describe()} — {e}")
            self._emit("error", action=action.describe(), reason=str(e))
            return False
        result.actions_executed += 1
        result.log.append(f"did {action.describe()} -> {detail}")
        self._emit("action", action=action.describe(), detail=str(detail))
        return action.type in ("done", "ask_user")

    def _human_override_pause(self) -> bool:
        """If the human grabbed the mouse, pause until it is stable again."""
        check = getattr(self.executor, "human_moved_mouse", None)
        if check is None:
            return False
        try:
            if not check():
                return False
        except Exception:
            return False
        self._emit("paused", reason="you moved the mouse — Zack Pilot is paused")
        stable_since = time.monotonic()
        last = self.executor.cursor_pos()
        while not self.stop.stopped:
            time.sleep(0.15)
            pos = self.executor.cursor_pos()
            if pos != last:
                last = pos
                stable_since = time.monotonic()
            elif time.monotonic() - stable_since > 1.0:
                self._emit("resumed", reason="resuming after your input")
                return True
        return False

    # ---------- modes ----------
    def run_task(self, task: str, mode: str = "live") -> RunResult:
        self.stop.reset()
        result = RunResult(mode=mode, task=task)
        self._result = result
        t0 = time.monotonic()
        packets: queue.Queue[FramePacket] = queue.Queue(maxsize=8)
        capture_thread = CaptureThread(self.capture, self.detector,
                                      self.settings.fps, self.latest, packets)
        self._capture_thread = capture_thread
        watcher = EscapeWatcher(self.stop)
        capture_thread.start()
        watcher.start()
        try:
            if mode == "live":
                self._run_live(task, packets, result)
            else:
                self._run_screenshot(task, result)
        except ProviderError as e:
            result.stopped_reason = f"provider error: {e}"
            result.log.append(result.stopped_reason)
            self._emit("error", reason=result.stopped_reason)
        finally:
            capture_thread.halt()
            watcher.halt()
            capture_thread.join(timeout=2)
            result.wall_s = time.monotonic() - t0
            result.frames_captured = self.detector.stats["frames_seen"]
            # frames_sent / bytes_sent_est / keyframes are counted at the
            # moment each packet is actually handed to the provider
            # (per request above, in both modes).
            if self.stop.stopped and not result.stopped_reason:
                result.stopped_reason = f"stopped: {self.stop.reason}"
            if capture_thread.error and not result.stopped_reason:
                result.stopped_reason = capture_thread.error
        return result

    def _next_packet(self, packets: queue.Queue, timeout_s: float = 3.0) -> FramePacket | None:
        """Newest packet, dropping any backlog (freshness beats completeness)."""
        deadline = time.monotonic() + timeout_s
        latest_pkt = None
        while time.monotonic() < deadline and not self.stop.stopped:
            ct = getattr(self, "_capture_thread", None)
            if ct is not None and ct.error:
                break
            try:
                latest_pkt = packets.get(timeout=0.2)
            except queue.Empty:
                if latest_pkt is not None:
                    break
                continue
            # drain anything newer already queued
            while True:
                try:
                    latest_pkt = packets.get_nowait()
                except queue.Empty:
                    break
            break
        return latest_pkt

    def _run_live(self, task: str, packets: queue.Queue, result: RunResult) -> None:
        # Try a native continuous-video session first (Gemini Live).
        session = None
        first_frame = self.latest.get()
        if getattr(self.provider, "supports_native_live", False):
            try:
                req0 = ActorRequest(task=task, frame=first_frame, uia_elements=self._uia())
                session = self.provider.open_live_session(req0)
                if session is not None:
                    session.start()
                    result.native_live = True
                    self._emit("native_live", reason="native live video session open")
            except Exception as e:  # noqa: BLE001 - rolling feed is the fallback
                self._emit("rolling", reason=f"native live unavailable ({e}); using rolling streamed feed")
                session = None
        if session is not None:
            self._run_native_live(task, session, packets, result)
            return
        # Rolling streamed feed: capture never stops; actions execute as they stream.
        history: list[str] = []
        for step in range(1, self.max_steps + 1):
            if self.stop.stopped:
                result.stopped_reason = f"stopped: {self.stop.reason}"
                return
            ct = getattr(self, "_capture_thread", None)
            if ct is not None and ct.error:
                result.stopped_reason = ct.error
                return
            self._human_override_pause()
            packet = self._next_packet(packets)
            if packet is None:
                if self.stop.stopped:
                    result.stopped_reason = f"stopped: {self.stop.reason}"
                    return
                packet_frame = self.latest.get()
                if packet_frame is None:
                    continue
                is_key = True
            else:
                packet_frame = packet.frame
                is_key = packet.is_keyframe
            result.steps = step
            frame_small = packet_frame.downscale(self.settings.max_frame_width, 10_000)
            result.frames_sent += 1
            result.bytes_sent_est += max(1, frame_small.size // 6)
            if is_key:
                result.keyframes += 1
            req = ActorRequest(task=task, frame=frame_small, uia_elements=self._uia(),
                               history=history, is_keyframe=is_key,
                               pixel_size=self._screen_size(packet_frame))
            finished = False
            for kind, val in self.provider.stream_actions(req, role="actor"):
                if self.stop.stopped:
                    result.stopped_reason = f"stopped: {self.stop.reason}"
                    return
                if kind == "action":
                    history.append(val.describe())
                    if self._execute_gated(val, task, packet_frame, result):
                        finished = True
                        # keep draining text events cheaply by breaking only on done
                        if val.type == "done":
                            break
                elif kind == "done" and finished:
                    break
            if finished:
                result.stopped_reason = "task complete"
                return
            if not history and step >= 2:
                result.stopped_reason = "model returned no actions"
                return
        result.stopped_reason = "reached max steps"

    def _run_native_live(self, task, session, packets, result) -> None:  # pragma: no cover - needs live key

        # feeder: newest packet -> session, continuously
        stop_feed = threading.Event()

        def feed():
            while not stop_feed.is_set() and not self.stop.stopped:
                pkt = self._next_packet(packets, timeout_s=1.0)
                if pkt is None:
                    continue
                f = pkt.frame.downscale(self.settings.max_frame_width, 10_000)
                _mime, b64 = f.to_b64()
                result.frames_sent += 1
                result.bytes_sent_est += max(1, f.size // 6)
                if pkt.is_keyframe:
                    result.keyframes += 1
                session.send_frame(b64)

        t = threading.Thread(target=feed, daemon=True)
        t.start()
        try:
            steps = 0
            for kind, val in session.events():
                if self.stop.stopped:
                    result.stopped_reason = f"stopped: {self.stop.reason}"
                    return
                if kind == "action":
                    steps += 1
                    result.steps = steps
                    frame = self.latest.get()
                    if self._execute_gated(val, task, frame, result) and val.type == "done":
                        result.stopped_reason = "task complete"
                        return
                    if steps >= self.max_steps * 4:
                        result.stopped_reason = "reached max steps"
                        return
        finally:
            stop_feed.set()
            session.close()

    def _run_screenshot(self, task: str, result: RunResult) -> None:
        """Old loop baseline: full reply first, then execute. Used by benchmark."""
        history: list[str] = []
        for step in range(1, self.max_steps + 1):
            if self.stop.stopped:
                result.stopped_reason = f"stopped: {self.stop.reason}"
                return
            frame = self.latest.get()
            # wait briefly for first capture
            tries = 0
            while frame is None and tries < 20 and not self.stop.stopped:
                time.sleep(0.05)
                frame = self.latest.get()
                tries += 1
            if frame is None:
                result.stopped_reason = "no frame captured"
                return
            result.steps = step
            frame_small = frame.downscale(self.settings.max_frame_width, 10_000)
            req = ActorRequest(task=task, frame=frame_small, uia_elements=self._uia(),
                               history=history, is_keyframe=True,
                               pixel_size=self._screen_size(frame))
            # one full (downscaled) frame is uploaded per round trip
            result.frames_sent = getattr(result, "frames_sent", 0) + 1
            result.bytes_sent_est += max(1, frame_small.size // 6)
            special = getattr(self.provider, "act_once_screenshot_loop", None)
            actions = special(req) if special is not None else self.provider.act_once(req)
            # Classic screenshot loop: execute ONE action, then capture again.
            # (Live mode executes the whole streamed batch as it arrives.)
            actions = actions[:1]
            finished = False
            for a in actions:
                history.append(a.describe())
                if self._execute_gated(a, task, frame, result):
                    finished = True
                    if a.type == "done":
                        break
            if finished:
                result.stopped_reason = "task complete"
                return
            if not actions:
                result.stopped_reason = "model returned no actions"
                return
            time.sleep(0.05)
        result.stopped_reason = "reached max steps"

    # ---------- speculative (voice partial) ----------
    def run_speculative(self, partial_text: str) -> list[str]:
        """Start reversible prep steps from a partial transcript. Returns log lines."""
        actions = self.planner.speculative_plan(partial_text)
        if not actions:
            return []
        frame = self.latest.get()
        out: list[str] = []
        for a in actions:
            gate = SafetyGate(confirm=self.gate.confirm, allow_list=self.gate.allow_list,
                              deny_list=self.gate.deny_list,
                              confirm_high_risk=self.gate.confirm_high_risk,
                              speculative=True)
            gate.audit = self.gate.audit
            d = gate.check(a, partial_text)
            if not d.allowed:
                out.append(f"speculative blocked: {a.describe()} — {d.reason}")
                continue
            try:
                detail = self.executor.execute(
                    a, frame_size=(frame.width, frame.height) if frame else (1000, 1000),
                    screen_size=self._screen_size(frame),
                    region=frame.region if frame else None)
                out.append(f"speculative start: {a.describe()} -> {detail}")
                self._emit("speculative", action=a.describe(), detail=str(detail))
            except Exception as e:  # noqa: BLE001
                out.append(f"speculative error: {e}")
        return out

    def stop_now(self, reason: str = "user pressed Stop") -> None:
        self.stop.request_stop(reason)
