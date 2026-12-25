"""Engine bridges (Step 6): the seam between the fast engine and the UI.

The interface must never slow the engine, so:

- The real engine runs its asyncio loop on its OWN background thread.
  ``submit``/``focus``/``resume`` only schedule a coroutine with
  ``run_coroutine_threadsafe`` and return immediately (microseconds).
- ``cards()`` is a pull-based read of the queue's handle fields — plain
  attribute reads under the GIL, no awaits, no locks shared with workers.
  The UI polls it on a timer; nothing ever waits on the UI.
- ``FakeEngineBridge`` implements the same interface with simulated
  tasks on a worker thread — used for the demo and the smoothness tests,
  so UI behaviour is provable without a browser or a model.

Both bridges expose: submit / focus / resume / cards / stats /
apply_settings / set_vault / shutdown.
"""
from __future__ import annotations

import asyncio
import threading
import time
import uuid
from dataclasses import dataclass, field

from fastbot.config import Settings
from fastbot.ui.app_controller import TaskCardState


class _BridgeBase:
    """Shared interface helpers."""

    def submit_demo_tasks(self) -> list[str]:
        return [self.submit(url, ins) for url, ins in DEMO_TASKS]


DEMO_TASKS: list[tuple[str, str]] = [
    ("https://example.com/jobs/apply-1", "Fill Name with vault:full_name, Fill Email with vault:email_main, then click Submit"),
    ("https://example.com/jobs/apply-2", "Fill Email with vault:email_main, then click Continue"),
    ("https://example.com/signup", "Complete the signup and solve the captcha check"),  # pauses for the user
    ("https://example.com/profile", "Fill Date of birth with vault:dob_main, then click Save"),
    ("https://example.com/verify/id", "Upload my ID photo from the vault and click Verify"),
]


# ---------------------------------------------------------------------------
# Real bridge: TaskEngine + TaskQueue on a background thread
# ---------------------------------------------------------------------------


class EngineBridge(_BridgeBase):
    records_outcomes = True  # the real queue/engine record into learning store

    def __init__(self, settings: Settings, vault=None) -> None:
        self.settings = settings
        self._vault = vault
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._engine = None
        self._queue = None
        self._startup_error: str | None = None
        self._focus_counts: dict[str, int] = {}
        self._type_cache: dict[str, str] = {}
        self._lock = threading.Lock()
        # Step 9 Gmail state.
        self._watcher = None
        self._gmail_error: str = ""
        self._gmail_email: str = ""
        self._gmail_status_cache: tuple[float, dict] = (0.0, {})

    def _task_type(self, url: str, instruction: str) -> str:
        from fastbot.agent.learning import task_type_of

        return task_type_of(url, instruction)

    # -- lifecycle (all on the bridge thread) ---------------------------------

    def start(self, timeout_s: float = 30.0) -> "EngineBridge":
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="fastbot-engine"
        )
        self._thread.start()
        if not self._ready.wait(timeout_s):
            raise TimeoutError("engine thread did not start in time")
        if self._startup_error:
            raise RuntimeError(self._startup_error)
        return self

    def _run_loop(self) -> None:
        async def _main() -> None:
            try:
                from fastbot.tasks.engine import TaskEngine
                from fastbot.tasks.queue import TaskQueue

                self._engine = TaskEngine(settings=self.settings, vault=self._vault)
                await self._engine.start()
                self._queue = TaskQueue(self._engine, self.settings.max_concurrent)
            except Exception as exc:  # surfaced via start()
                self._startup_error = f"{type(exc).__name__}: {exc}"
            finally:
                self._ready.set()
            # Park the loop; shutdown cancels this future.
            await asyncio.Event().wait()

        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(_main())
        except RuntimeError:
            pass  # loop.stop() during shutdown interrupts the park — expected
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    def _schedule(self, coro) -> None:
        """Hand a coroutine to the engine loop without waiting for it."""
        if self._loop is None or self._engine is None:
            coro.close()
            return
        asyncio.run_coroutine_threadsafe(coro, self._loop)

    # -- interface -------------------------------------------------------------

    def submit(self, url: str, instruction: str, task_id: str | None = None) -> str:
        task_id = task_id or uuid.uuid4().hex[:8]
        queue = self._queue

        async def _submit() -> None:
            if self._queue is not None:
                self._queue.submit(url, instruction, task_id=task_id)

        if queue is None:  # engine still starting: schedule a waiter
            async def _wait_submit() -> None:
                for _ in range(600):  # up to ~30 s of startup grace
                    if self._queue is not None:
                        break
                    await asyncio.sleep(0.05)
                if self._queue is not None:
                    self._queue.submit(url, instruction, task_id=task_id)
            self._schedule(_wait_submit())
        else:
            self._schedule(_submit())
        return task_id

    def focus(self, task_id: str) -> bool:
        with self._lock:
            self._focus_counts[task_id] = self._focus_counts.get(task_id, 0) + 1

        async def _focus() -> None:
            if self._queue is not None:
                await self._queue.focus(task_id)

        self._schedule(_focus())
        return True

    def resume(self, task_id: str) -> bool:
        async def _resume() -> None:
            if self._queue is not None:
                try:
                    await self._queue.resume_human(task_id)
                except KeyError:
                    pass  # already resumed/finished — UI is just catching up

        self._schedule(_resume())
        return True

    def cards(self) -> list[TaskCardState]:
        """Read-only snapshot. Plain attribute reads; no awaits, no locks."""
        queue = self._queue
        if queue is None:
            return []
        now = time.perf_counter()
        out: list[TaskCardState] = []
        for handle in list(queue.handles.values()):
            timing = handle.timing
            if handle.started_at is not None:
                elapsed = now - handle.started_at - timing.paused_seconds
                if handle.status == "waiting_human" and handle.pause_started_at:
                    elapsed -= now - handle.pause_started_at
            else:
                elapsed = 0.0
            waiting_s = (
                now - handle.pause_started_at
                if handle.status == "waiting_human" and handle.pause_started_at
                else 0.0
            )
            with self._lock:
                focuses = self._focus_counts.get(handle.task_id, 0)
            from fastbot.agent.learning import pay_for

            task_type = self._type_cache.get(handle.task_id)
            if task_type is None:
                task_type = self._task_type(handle.url, handle.instruction)
                if len(self._type_cache) < 500:
                    self._type_cache[handle.task_id] = task_type
            out.append(TaskCardState(
                task_id=handle.task_id,
                url=handle.url,
                instruction=handle.instruction,
                status=handle.status,
                current_step=timing.current_step or handle.status,
                elapsed_s=max(0.0, elapsed),
                model_calls=timing.model_calls,
                cost_usd=timing.cost_usd,
                cache_outcome=timing.cache_outcome,
                error=timing.error,
                waiting_s=waiting_s,
                pause_reason=handle.pause_reason,
                pause_detail=handle.pause_detail,
                focus_count=focuses,
                task_type=task_type,
                pay_usd=pay_for(self.settings, task_type),
                quality_verdict=timing.quality_verdict or "",
                heal_attempts=timing.heal_attempts,
                local_fallback=timing.local_fallback_used,
                email_summary=getattr(handle, "email_summary", ""),
                draft_reply=getattr(handle, "draft_reply", ""),
            ))
        return out

    def stats(self) -> dict:
        queue = self._queue
        if queue is None:
            return {"engine": "starting", "cards": 0}
        stats = queue.stats()
        stats["engine"] = "running"
        stats["cards"] = len(queue.handles)
        return stats

    def recovered_tasks(self) -> list[dict]:
        """Unfinished checkpoints left by a previous run (crash recovery)."""
        engine = self._engine
        if engine is None or getattr(engine, "checkpoints", None) is None:
            return []
        try:
            payloads = engine.checkpoints.list_unfinished()
        except Exception:
            return []
        live_ids = set()
        if self._queue is not None:
            live_ids = set(self._queue.handles)
        return [
            {
                "task_id": pl.get("task_id", ""), "url": pl.get("url", ""),
                "instruction": pl.get("instruction", ""), "status": pl.get("status", ""),
                "current_step": pl.get("current_step", ""),
                "pause_reason": pl.get("pause_reason", ""),
                "updated_at": pl.get("updated_at", 0),
            }
            for pl in payloads if pl.get("task_id") not in live_ids
        ]

    def resume_recovered(self, task_id: str) -> bool:
        """Re-submit an interrupted task from its saved checkpoint."""
        engine = self._engine
        if engine is None or getattr(engine, "checkpoints", None) is None:
            return False
        try:
            payload = engine.checkpoints.load(task_id)
        except Exception:
            return False
        if not payload:
            return False
        from fastbot.agent.checkpoint_store import payload_to_checkpoint

        checkpoint = payload_to_checkpoint(payload)
        url = payload.get("url") or checkpoint.url
        instruction = payload.get("instruction") or checkpoint.instruction

        async def _resume() -> None:
            if self._queue is not None:
                self._queue.submit(url, instruction, task_id=task_id, checkpoint=checkpoint)

        self._schedule(_resume())
        return True

    def apply_settings(self, settings: Settings) -> None:
        """Apply new settings on the engine thread. Changing the parallel
        count rebuilds the queue (browser stays warm); other fields are
        read live by the engine/planner from the shared Settings object."""

        async def _apply() -> None:
            from fastbot.tasks.queue import TaskQueue

            if self._engine is None:
                return
            concurrency_changed = (
                self._queue is not None
                and self._queue.max_concurrent != settings.max_concurrent
            )
            self.settings = settings
            self._engine.settings = settings
            if hasattr(self._engine.planner, "settings"):
                self._engine.planner.settings = settings
            if concurrency_changed:
                await self._queue.shutdown()
                self._queue = TaskQueue(self._engine, settings.max_concurrent)

        self._schedule(_apply())

    def set_vault(self, vault) -> None:
        async def _set() -> None:
            if self._engine is not None:
                self._engine.vault = vault
                planner = self._engine.planner
                if hasattr(planner, "vault"):
                    planner.vault = vault
                # Step 9: tokens become readable at unlock -> attach Gmail;
                # on lock/detach, stop reading mail (slot stays clean).
                from fastbot.gmail.auth import vault_unlocked
                if self.settings.gmail_enabled and vault_unlocked(vault):
                    await self._attach_gmail()
                else:
                    await self._detach_gmail()

        self._vault = vault
        self._schedule(_set())

    # -- Step 9 Gmail ----------------------------------------------------------

    def gmail_status(self) -> dict:
        now = time.monotonic()
        ts, cached = self._gmail_status_cache
        if cached and now - ts < 2.0:
            return dict(cached)
        status = {"enabled": bool(self.settings.gmail_enabled), "connected": False,
                  "email": self._gmail_email or "", "push_topic": self.settings.gmail_push_topic or "",
                  "error": self._gmail_error}
        vault = self._vault
        if vault is not None:
            try:
                from fastbot.gmail.auth import vault_unlocked
                if vault_unlocked(vault):
                    from fastbot.gmail.auth import load_tokens
                    toks = load_tokens(vault)
                    if toks:
                        status["connected"] = True
                        status["email"] = toks.get("email") or self._gmail_email or ""
            except Exception:
                pass
        if self._engine is not None and getattr(self._engine, "mailbox", None) is not None:
            status["connected"] = True
        self._gmail_status_cache = (now, dict(status))
        return status

    def connect_gmail(self) -> bool:
        """Start the OAuth connect flow on a side thread (it opens the
        user's browser and blocks until consent). Returns False when no
        unlocked vault is available yet."""
        from fastbot.gmail.auth import vault_unlocked
        vault = self._vault
        if not vault_unlocked(vault):
            self._gmail_error = "unlock the vault first, then connect Gmail"
            return False
        threading.Thread(target=self._connect_worker, daemon=True,
                         name="gmail-connect").start()
        return True

    def _connect_worker(self) -> None:
        from fastbot.config import data_dir
        from fastbot.gmail import auth as gmail_auth

        self._gmail_error = ""
        secrets = (self.settings.gmail_client_secrets_path
                   or str(data_dir() / "gmail_credentials.json"))
        try:
            email = gmail_auth.run_oauth_flow(secrets, self._vault)
            self._gmail_email = email or ""
            self._gmail_status_cache = (0.0, {})
            self._schedule(self._attach_gmail())
        except Exception as exc:
            self._gmail_error = str(exc)

    def disconnect_gmail(self) -> bool:
        from fastbot.gmail.auth import vault_unlocked
        vault = self._vault
        if vault_unlocked(vault):
            from fastbot.gmail.auth import clear_tokens
            clear_tokens(vault)
        self._gmail_email = ""
        self._gmail_status_cache = (0.0, {})
        self._schedule(self._detach_gmail())
        return True

    async def _attach_gmail(self) -> None:
        if self._engine is None or self._vault is None:
            return
        try:
            from fastbot.gmail import auth as gmail_auth
            from fastbot.gmail.mailbox import GmailWatcher, MailRouter

            client = gmail_auth.build_client_from_vault(self._vault)
            if client is None:
                return
            llm = getattr(self._engine.planner, "cheap_check", None)
            router = MailRouter(client, llm=llm if callable(llm) else None)
            watcher = GmailWatcher(
                router,
                active_interval_s=self.settings.gmail_poll_active_s,
                idle_interval_s=self.settings.gmail_poll_idle_s)
            from fastbot.gmail.auth import vault_unlocked as _vu
            watcher.available = lambda: _vu(self._vault)
            await self._detach_gmail()
            self._engine.mailbox = router
            self._watcher = watcher
            if self.settings.gmail_push_topic:
                try:
                    url = watcher.start_push_receiver()
                    await asyncio.to_thread(client.watch, self.settings.gmail_push_topic, url)
                except Exception:
                    pass  # push is best-effort; polling fallback stays on
            await watcher.start()
        except Exception:
            # Never break the engine over mail wiring.
            self._gmail_error = "gmail attach failed (see log)"

    async def _detach_gmail(self) -> None:
        if self._watcher is not None:
            try:
                await self._watcher.stop()
            except Exception:
                pass
            self._watcher = None
        if self._engine is not None:
            self._engine.mailbox = None

    def shutdown(self) -> None:
        async def _close() -> None:
            if self._queue is not None:
                await self._queue.shutdown()
            if self._engine is not None:
                await self._engine.close()

        if self._loop is not None and self._engine is not None:
            try:
                fut = asyncio.run_coroutine_threadsafe(_close(), self._loop)
                fut.result(timeout=10)
            except Exception:
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None
            self._loop = None
            self._engine = None
            self._queue = None


# ---------------------------------------------------------------------------
# Fake bridge: simulated tasks for demos/tests (same interface, no browser)
# ---------------------------------------------------------------------------


@dataclass
class _FakeTask:
    task_id: str
    url: str
    instruction: str
    status: str = "queued"
    step_index: int = 0
    steps: list = field(default_factory=list)
    elapsed_s: float = 0.0
    model_calls: int = 0
    cost_usd: float = 0.0
    cache_outcome: str = ""
    error: str | None = None
    waiting_s: float = 0.0
    pause_reason: str = ""
    pause_detail: str = ""
    pause_at_step: int | None = None  # step index where it waits for the user
    focus_count: int = 0
    task_type: str = ""
    step_seconds: float = 0.4
    _step_elapsed: float = 0.0
    _model_charged: bool = False

    @property
    def current_step(self) -> str:
        if self.status == "waiting_human":
            return "Waiting for you"
        if not self.steps:
            return self.status
        return self.steps[min(self.step_index, len(self.steps) - 1)]


class FakeEngineBridge(_BridgeBase):
    records_outcomes = False  # controller files fake outcomes (demos/tests)
    """Simulates the engine on a worker thread with the same semantics:
    max_concurrent slots, per-step progress, model-call/cost accrual at
    the planning step, and a human pause for captcha-like instructions
    that frees its slot and resumes on ``resume()``."""

    def __init__(self, settings: Settings | None = None, step_seconds: float = 0.45) -> None:
        self.settings = settings or Settings.from_env()
        self._step_seconds = step_seconds
        self._tasks: dict[str, _FakeTask] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._worker, daemon=True, name="fastbot-fake-engine")
        self._thread.start()

    # -- interface -------------------------------------------------------------

    def submit(self, url: str, instruction: str, task_id: str | None = None) -> str:
        task_id = task_id or uuid.uuid4().hex[:8]
        lowered = instruction.lower()
        cache_hit = "date of birth" in lowered  # demo: repeats replay from cache
        if cache_hit:
            steps = ["Replaying saved script", "Running actions", "Reading result", "Done"]
            pause_at = None
        else:
            steps = ["Opening page", "Reading page", "Asking model",
                     "Running actions", "Reading result", "Done"]
            pause_at = 3 if ("captcha" in lowered or "human check" in lowered) else None
        task = _FakeTask(
            task_id=task_id, url=url, instruction=instruction, steps=steps,
            pause_at_step=pause_at, step_seconds=self._step_seconds,
            cache_outcome="hit" if cache_hit else "",
        )
        with self._lock:
            self._tasks[task_id] = task
        return task_id

    def focus(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False
            task.focus_count += 1
            return True

    def resume(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.status != "waiting_human":
                return False
            task.status = "queued"
            task.waiting_s = 0.0
            task.pause_reason = ""
            task.pause_detail = ""
            return True

    def cards(self) -> list[TaskCardState]:
        from fastbot.agent.learning import pay_for, task_type_of

        with self._lock:
            tasks = list(self._tasks.values())
        out = []
        for t in tasks:
            if not t.task_type:
                t.task_type = task_type_of(t.url, t.instruction)
            out.append(TaskCardState(
                task_id=t.task_id, url=t.url, instruction=t.instruction,
                status=t.status, current_step=t.current_step,
                elapsed_s=t.elapsed_s, model_calls=t.model_calls,
                cost_usd=t.cost_usd, cache_outcome=t.cache_outcome,
                error=t.error, waiting_s=t.waiting_s,
                pause_reason=t.pause_reason, pause_detail=t.pause_detail,
                focus_count=t.focus_count,
                task_type=t.task_type,
                pay_usd=pay_for(self.settings, t.task_type),
                quality_verdict=("pass" if t.status == "done" else ""),
                heal_attempts=0, local_fallback=False,
            ))
        return out

    def recovered_tasks(self) -> list[dict]:
        return []

    def resume_recovered(self, task_id: str) -> bool:
        return False

    def stats(self) -> dict:
        with self._lock:
            cards = list(self._tasks.values())
        return {
            "engine": "fake",
            "cards": len(cards),
            "active": sum(1 for t in cards if t.status == "running"),
            "queued": sum(1 for t in cards if t.status == "queued"),
            "waiting_human": sum(1 for t in cards if t.status == "waiting_human"),
            "max_concurrent": self.settings.max_concurrent,
            "peak_concurrent": self.settings.max_concurrent,  # reached in demo/tests
        }

    def apply_settings(self, settings: Settings) -> None:
        self.settings = settings

    def set_vault(self, vault) -> None:
        self._vault = vault  # fake tasks don't resolve values; recorded for parity

    # Step 9 demo surface: preview shows a connected demo mailbox.
    _demo_gmail_connected = True

    def gmail_status(self) -> dict:
        return {"enabled": True, "connected": self._demo_gmail_connected,
                "email": "demo.user@example.com" if self._demo_gmail_connected else "",
                "push_topic": "", "error": "", "demo": True}

    def connect_gmail(self) -> bool:
        self._demo_gmail_connected = True
        return True

    def disconnect_gmail(self) -> bool:
        self._demo_gmail_connected = False
        return True

    def shutdown(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    # -- simulation loop ---------------------------------------------------------

    def _worker(self) -> None:
        tick = 0.05
        while not self._stop.wait(tick):
            with self._lock:
                running = [t for t in self._tasks.values() if t.status == "running"]
                free = max(0, self.settings.max_concurrent - len(running))
                for task in self._tasks.values():
                    if task.status == "waiting_human":
                        task.waiting_s += tick
                    if task.status == "queued" and free > 0:
                        task.status = "running"
                        free -= 1
                        running.append(task)
                for task in running:
                    if task.status != "running":
                        continue
                    task.elapsed_s += tick
                    task._step_elapsed += tick
                    step = task.current_step
                    if step == "Asking model" and not task._model_charged:
                        task._model_charged = True
                        task.model_calls += 1
                        task.cost_usd += self.settings.cost_per_model_call_usd or 0.0012
                    if task._step_elapsed >= task.step_seconds:
                        task._step_elapsed = 0.0
                        task.step_index += 1
                        if (
                            task.pause_at_step is not None
                            and task.step_index >= task.pause_at_step
                            and task.status == "running"
                        ):
                            task.status = "waiting_human"
                            task.pause_reason = "captcha_or_human_check"
                            task.pause_detail = "Human check detected — solve it in the browser window, then press Resume"
                            task.pause_at_step = None  # pause once per episode
                        elif task.step_index >= len(task.steps) - 1:
                            task.status = "done"
                            task.step_index = len(task.steps) - 1
