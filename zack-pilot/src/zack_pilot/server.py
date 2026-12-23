# server.py — local web UI + API: task box, push-to-talk, action overlay, settings, confirmations.
"""Stdlib HTTP server bound to 127.0.0.1 only. The browser page provides:
- a typed task box and a microphone button (Web Speech API partials →
  speculative early action while you are still talking);
- a live action overlay feed and a big STOP button (Esc-Esc also works);
- Settings where you paste a provider key (stored in Credential Manager,
  never echoed back, never written to settings.json);
- confirmation dialogs for irreversible actions (the safety gate blocks the
  worker thread until you approve/deny here);
- the built-in benchmark button (screenshot-loop vs live, measured)."""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .benchmark import run_benchmark
from .capture import default_capture, describe_backends
from .config import Config
from .credentials import CredentialStore
from .executor import UIAutomationLayer, default_executor
from .live import LiveRunner
from .planner import LayoutCache, PlannerActor, should_speculate, transcripts_diverged
from .providers import make_provider
from .safety import SafetyGate, StopController
from .voice import BrowserWebSpeechSource, audio_capability_report

WEB_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "web")


class Confirmations:
    def __init__(self):
        self._lock = threading.Lock()
        self._pending: dict[str, dict] = {}

    def ask(self, action, risk, timeout_s: float = 180.0) -> bool:
        cid = uuid.uuid4().hex[:8]
        entry = {"id": cid, "action": action.describe(), "type": action.type,
                 "reasons": risk.reasons, "created_at": time.time(),
                 "event": threading.Event(), "decision": None}
        with self._lock:
            self._pending[cid] = entry
        entry["event"].wait(timeout_s)
        with self._lock:
            self._pending.pop(cid, None)
        return bool(entry["decision"])

    def list_pending(self) -> list[dict]:
        with self._lock:
            return [{"id": e["id"], "action": e["action"], "type": e["type"],
                     "reasons": e["reasons"]} for e in self._pending.values()]

    def decide(self, cid: str, approved: bool) -> bool:
        with self._lock:
            e = self._pending.get(cid)
        if not e:
            return False
        e["decision"] = approved
        e["event"].set()
        return True


class AppState:
    def __init__(self, config: Config | None = None, creds: CredentialStore | None = None,
                 dry_run: bool = False):
        self.config = config or Config()
        self.creds = creds or CredentialStore()
        self.dry_run = dry_run
        self.stop = StopController()
        self.events: list[dict] = []
        self._events_lock = threading.Lock()
        self.confirmations = Confirmations()
        self.voice = BrowserWebSpeechSource()
        self.runner: LiveRunner | None = None
        self.runner_thread: threading.Thread | None = None
        self.last_result: dict | None = None
        self.uia = UIAutomationLayer()
        self._spec_last_text = ""
        self._spec_last_at = 0.0
        self._spec_applied_for = ""
        self._lock = threading.Lock()

    # ---------- events (overlay feed) ----------
    def push_event(self, ev: dict) -> None:
        ev = {"at": time.time(), **ev}
        with self._events_lock:
            self.events.append(ev)
            del self.events[:-200]

    def events_since(self, idx: int) -> tuple[list[dict], int]:
        with self._events_lock:
            out = self.events[idx:]
            return out, len(self.events)

    # ---------- runner lifecycle ----------
    def start_task(self, task: str, mode: str = "live") -> dict:
        with self._lock:
            if self.runner_thread and self.runner_thread.is_alive():
                return {"ok": False, "error": "a task is already running — press STOP first"}
            settings = self.config.settings
            provider = make_provider(settings, self.creds)
            executor = default_executor(dry_run=self.dry_run,
                                        mouse_speed=settings.mouse_speed)
            gate = SafetyGate(confirm=self._confirm_via_ui,
                              allow_list=settings.allow_apps,
                              deny_list=settings.deny_apps,
                              confirm_high_risk=settings.confirm_high_risk)
            cache_path = os.path.join(self.config.dir, "layout_cache.json")
            planner = PlannerActor(provider, LayoutCache(cache_path))
            self.runner = LiveRunner(
                provider=provider, capture=default_capture(),
                executor=executor, gate=gate, stop=self.stop,
                settings=settings, planner=planner,
                uia_snapshot=(self.uia.snapshot if self.uia.available else None),
                on_event=self.push_event)
            self._task_thread_target = (task, mode)
            self.runner_thread = threading.Thread(target=self._run_thread_main,
                                                  args=(task, mode), daemon=True)
            self.runner_thread.start()
            self.push_event({"kind": "started", "task": task, "mode": mode,
                             "provider": provider.name})
            return {"ok": True, "provider": provider.name, "mode": mode}

    def _run_thread_main(self, task: str, mode: str) -> None:
        runner = self.runner
        assert runner is not None
        try:
            result = runner.run_task(task, mode=mode)
            self.last_result = {
                "mode": result.mode, "task": result.task,
                "wall_s": round(result.wall_s, 2), "steps": result.steps,
                "actions_executed": result.actions_executed,
                "actions_blocked": result.actions_blocked,
                "frames_sent": result.frames_sent,
                "stopped_reason": result.stopped_reason,
                "log": result.log,
            }
            self.push_event({"kind": "finished", **self.last_result})
        except Exception as e:  # noqa: BLE001
            self.push_event({"kind": "error", "reason": f"task crashed: {e}"})

    def stop_task(self) -> dict:
        self.stop.request_stop("Stop pressed in Zack Pilot UI")
        self.push_event({"kind": "stopped", "reason": "Stop pressed"})
        return {"ok": True}

    def _confirm_via_ui(self, action, risk) -> bool:
        self.push_event({"kind": "confirm_needed", "action": action.describe(),
                         "reasons": risk.reasons})
        return self.confirmations.ask(action, risk)

    # ---------- voice speculative ----------
    def on_voice_partial(self, text: str, is_final: bool) -> dict:
        self.voice.push(text, is_final)
        now = time.monotonic()
        changed = text != self._spec_last_text
        if changed:
            self._spec_last_text = text
            self._spec_last_at = now
        if is_final:
            diverged = (self._spec_applied_for
                        and transcripts_diverged(self._spec_applied_for, text))
            self.push_event({"kind": "voice_final", "text": text,
                             "speculation_corrected": bool(diverged)})
            self._spec_applied_for = ""
            return {"ok": True, "final": True, "cancelled_speculation": bool(diverged)}
        # debounce handled by checker thread; also try immediately if stable
        return {"ok": True, "final": False}

    def speculative_checker(self) -> None:
        """Background: when a partial has been stable 350 ms, run reversible prep."""
        while True:
            time.sleep(0.2)
            if not self.config.settings.speculative_voice:
                continue
            text = self._spec_last_text
            if not text or text == self._spec_applied_for:
                continue
            if self.runner is None or not (self.runner_thread and self.runner_thread.is_alive()):
                # speculation needs a live session to act in; if no task is
                # running, still surface the planner's proposal as an event.
                if should_speculate(text, last_change_at=self._spec_last_at):
                    self.push_event({"kind": "voice_partial", "text": text})
                    self._spec_applied_for = text
                continue
            if should_speculate(text, last_change_at=self._spec_last_at):
                lines = self.runner.run_speculative(text)
                for ln in lines:
                    self.push_event({"kind": "speculative", "line": ln})
                if lines:
                    self._spec_applied_for = text

    # ---------- state ----------
    def public_state(self) -> dict:
        s = self.config.settings
        return {
            "settings": s.to_dict(),
            "keys_present": self.creds.present_providers(),
            "key_backend": self.creds.backend,
            "running": bool(self.runner_thread and self.runner_thread.is_alive()),
            "last_result": self.last_result,
            "audio": audio_capability_report(),
            "providers": ["anthropic", "openai", "google", "openrouter",
                          "ollama", "lmstudio", "opencode", "simulated"],
        }

    def doctor(self) -> dict:
        try:
            provider = make_provider(self.config.settings, self.creds)
            health = provider.health()
        except Exception as e:  # noqa: BLE001
            health = {"ok": False, "detail": str(e)}
        return {"capture_backends": describe_backends(), "provider_health": health,
                "audio": audio_capability_report(), "uia_available": self.uia.available,
                "key_backend": self.creds.backend,
                "platform_executor": default_executor(dry_run=self.dry_run).name}


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # quiet; no screen content ever logged
            pass

        # ---- helpers ----
        def _send_json(self, obj, code=200):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, data: bytes, ctype: str, code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode("utf-8", "ignore") or "{}")
            except Exception:
                return {}

        # ---- GET ----
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                return self._file("index.html", "text/html; charset=utf-8")
            if path == "/overlay":
                return self._file("overlay.html", "text/html; charset=utf-8")
            if path.startswith("/static/"):
                name = os.path.basename(path)
                ctype = ("text/css" if name.endswith(".css") else
                         "application/javascript" if name.endswith(".js") else
                         "text/html; charset=utf-8")
                return self._file(name, ctype)
            if path == "/api/state":
                return self._send_json(state.public_state())
            if path == "/api/doctor":
                return self._send_json(state.doctor())
            if path == "/api/events":
                idx = int((qs.get("since") or ["0"])[0])
                evs, total = state.events_since(idx)
                return self._send_json({"events": evs, "total": total})
            if path == "/api/confirmations":
                return self._send_json({"pending": state.confirmations.list_pending()})
            if path == "/api/frame.png":
                return self._frame_png()
            return self._send_json({"error": "not found"}, 404)

        def _file(self, name: str, ctype: str):
            p = os.path.join(WEB_DIR, name)
            if not os.path.isfile(p):
                return self._send_json({"error": f"web asset missing: {name}"}, 404)
            with open(p, "rb") as f:
                return self._send_bytes(f.read(), ctype)

        def _frame_png(self):
            runner = state.runner
            frame = runner.latest.get() if runner else None
            if frame is None:
                return self._send_json({"error": "no live frame yet (start a task)"}, 404)
            small = frame.downscale(640, 10000)
            return self._send_bytes(small.to_png(), "image/png")

        # ---- POST ----
        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            body = self._read_json()
            try:
                if path == "/api/task":
                    task = (body.get("task") or "").strip()
                    if not task:
                        return self._send_json({"ok": False, "error": "type a task first"}, 400)
                    return self._send_json(state.start_task(task, body.get("mode") or "live"))
                if path == "/api/stop":
                    return self._send_json(state.stop_task())
                if path == "/api/settings":
                    s = state.config.settings
                    for k in ("provider", "planner_model", "actor_model", "base_url",
                              "fps", "max_frame_width", "mouse_speed", "allow_apps",
                              "deny_apps", "confirm_high_risk", "speculative_voice",
                              "custom_instructions", "change_threshold"):
                        if k in body:
                            setattr(s, k, body[k])
                    state.config.save(s)
                    return self._send_json({"ok": True, "settings": s.to_dict()})
                if path == "/api/key":
                    provider = (body.get("provider") or "").lower()
                    key = (body.get("key") or "").strip()
                    if not provider or not key:
                        return self._send_json({"ok": False, "error": "provider and key required"}, 400)
                    state.creds.set(provider, key)
                    return self._send_json({"ok": True, "provider": provider,
                                            "stored_in": state.creds.backend})
                if path == "/api/key/delete":
                    provider = (body.get("provider") or "").lower()
                    return self._send_json({"ok": True, "deleted": state.creds.delete(provider)})
                if path == "/api/voice/partial":
                    return self._send_json(state.on_voice_partial(
                        body.get("text") or "", bool(body.get("is_final"))))
                if path.startswith("/api/confirmations/"):
                    cid = path.rsplit("/", 1)[-1]
                    ok = state.confirmations.decide(cid, bool(body.get("approved")))
                    return self._send_json({"ok": ok})
                if path == "/api/benchmark":
                    report = run_benchmark(
                        task=body.get("task") or "Open Notepad and type hello",
                        provider_name=body.get("provider"),
                        sim_latency_ms=int(body.get("latency_ms") or 900),
                        settings=state.config.settings, creds=state.creds)
                    return self._send_json({"ok": True, "report": report,
                                            "text": _format(report)})
                return self._send_json({"error": "not found"}, 404)
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(e)}, 500)

    return Handler


def _format(report: dict) -> str:
    from .benchmark import format_report
    return format_report(report)


def serve(host: str = "127.0.0.1", port: int = 8765, dry_run: bool = False,
          open_browser: bool = True) -> None:
    state = AppState(dry_run=dry_run)
    checker = threading.Thread(target=state.speculative_checker, daemon=True)
    checker.start()
    server = ThreadingHTTPServer((host, port), make_handler(state))
    url = f"http://{host}:{port}/"
    print(f"Zack Pilot is running at {url}  (Stop with Ctrl+C)")
    print(f"Keys backend: {state.creds.backend} | provider: {state.config.settings.provider}")
    if open_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nZack Pilot stopped.")
    finally:
        server.shutdown()
