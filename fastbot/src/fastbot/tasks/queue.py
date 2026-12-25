"""Smart task queue (Step 4): parallel slots + human wait list.

- Up to ``max_concurrent`` tasks run at once (a setting), each in its own
  isolated browser context/session. Sessions are PRE-CREATED and pooled:
  a fresh context per task measured 0.0385s each (Step-4 diagnostics), so
  workers recycle pooled sessions with a cheap reset between tasks. A
  fixed worker pool pulls the next task the instant a slot frees.
- **Human wait list**: when a task pauses (captcha / human check /
  deposit / withdrawal), its worker registers it, RETAINS its browser
  context (the user needs that exact page), frees the slot immediately,
  and moves on. Other tasks never block behind it. ``resume_human()``
  acknowledges the guard and puts the task back at the front of the queue;
  it resumes from its checkpoint — same page, same pending actions.
- Paused time is tracked separately (``timing.paused_seconds``) and
  excluded from active ``total_seconds``.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

from fastbot.tasks.engine import HumanCheckpoint, HumanPause, TaskEngine, TaskResult
from fastbot.timing import TaskTiming


@dataclass
class TaskHandle:
    task_id: str
    url: str
    instruction: str
    timing: TaskTiming
    status: str = "queued"  # queued | running | waiting_human | done | failed
    result: TaskResult | None = None
    session: object | None = None  # PageSession, retained while waiting_human
    checkpoint: HumanCheckpoint | None = None
    pause_key: str = ""
    pause_reason: str = ""
    pause_detail: str = ""
    pause_started_at: float | None = None
    started_at: float | None = None  # first pickup (perf_counter)
    # Step 9: client-message summary + prepared draft (user edits/sends).
    email_summary: str = ""
    draft_reply: str = ""
    done_event: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def ok(self) -> bool:
        return self.status == "done"


class TaskQueue:
    def __init__(self, engine: TaskEngine, max_concurrent: int | None = None) -> None:
        self.engine = engine
        self.max_concurrent = max(1, int(max_concurrent or engine.settings.max_concurrent))
        self.handles: dict[str, TaskHandle] = {}
        self.wait_list: dict[str, TaskHandle] = {}
        self._pending: deque[TaskHandle] = deque()
        self._cond = asyncio.Condition()
        self._workers: list[asyncio.Task] = []
        self._stopping = False
        self._active = 0
        self.peak_concurrent = 0
        self._started = False
        self._idle_sessions: deque = deque()
        self._all_sessions: set = set()
        self.submitted = 0
        self.completed = 0
        self.failed = 0
        self.paused = 0
        self.resumed = 0

    # -- submission / lifecycle ----------------------------------------------

    def _mailbox(self):
        return getattr(self.engine, "mailbox", None)

    def _wire_mailbox(self, handle: TaskHandle) -> None:
        """Step 9: attach the client-message callback + register task
        meta (site host/time) so incoming mail can be routed. Best
        effort — never let mail wiring break task submission."""
        mailbox = self._mailbox()
        if mailbox is None:
            return
        try:
            mailbox.on_client_message = self._on_client_message
            from urllib.parse import urlparse
            mailbox.register_task(handle.task_id, urlparse(handle.url).hostname or "",
                                  set(), since_ts=time.time())
        except Exception:
            pass

    def _on_client_message(self, task_id: str, summary: str, draft: str) -> None:
        handle = self.handles.get(task_id)
        if handle is not None:
            handle.email_summary = summary
            handle.draft_reply = draft

    def _mailbox_clear(self, task_id: str) -> None:
        mailbox = self._mailbox()
        if mailbox is not None:
            try:
                mailbox.clear_task(task_id)
            except Exception:
                pass

    def submit(self, url: str, instruction: str, task_id: str | None = None,
               checkpoint: HumanCheckpoint | None = None) -> TaskHandle:
        """Enqueue a task; ``checkpoint`` (Step 7 crash recovery) resumes
        it exactly where a previous run stopped."""
        loop = asyncio.get_running_loop()
        task_id = task_id or uuid.uuid4().hex[:8]
        timing = TaskTiming(task_id=task_id, url=url, instruction=instruction,
                             status="queued", current_step="Queued")
        handle = TaskHandle(task_id=task_id, url=url, instruction=instruction,
                            timing=timing, checkpoint=checkpoint)
        self.handles[task_id] = handle
        self._wire_mailbox(handle)
        self.submitted += 1
        self._pending.append(handle)
        if not self._started:
            loop.create_task(self.start())
        loop.create_task(self._changed())
        return handle

    async def start(self) -> None:
        """Create workers and pre-warm the session pool (once)."""
        if self._started:
            return
        self._started = True
        self._stopping = False
        self._ensure_workers()
        if not self._all_sessions:
            sessions = await asyncio.gather(
                *[self.engine.browser.new_session() for _ in range(self.max_concurrent)]
            )
            for session in sessions:
                self._all_sessions.add(session)
                if len(self._idle_sessions) < self.max_concurrent:
                    self._idle_sessions.append(session)
                else:  # workers raced ahead with overflow sessions; don't hoard
                    await session.close()
                    self._all_sessions.discard(session)
        await self._changed()

    async def _acquire_session(self):
        if self._idle_sessions:
            return self._idle_sessions.popleft()
        # Pool empty (e.g. human-paused tasks retain theirs): fresh overflow
        # session so a paused task never blocks a free slot.
        session = await self.engine.browser.new_session()
        self._all_sessions.add(session)
        return session

    async def _release_session(self, session) -> None:
        try:
            await session.reset()
        except Exception:
            await session.close()
            self._all_sessions.discard(session)
            return
        if len(self._idle_sessions) < self.max_concurrent:
            self._idle_sessions.append(session)
        else:
            await session.close()
            self._all_sessions.discard(session)

    def _ensure_workers(self) -> None:
        if self._workers:
            return
        self._stopping = False
        for i in range(self.max_concurrent):
            self._workers.append(asyncio.create_task(self._worker(i)))

    async def _changed(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    def _is_idle(self, include_human: bool) -> bool:
        busy = {"queued", "running"} | ({"waiting_human"} if include_human else set())
        return all(h.status not in busy for h in self.handles.values())

    async def wait_all(self, include_human: bool = False) -> list[TaskResult]:
        """Wait until no task is queued/running (waiting_human excluded
        unless include_human=True). Returns terminal results so far."""
        async with self._cond:
            await self._cond.wait_for(lambda: self._is_idle(include_human))
        return [h.result for h in self.handles.values() if h.result is not None]

    async def shutdown(self) -> None:
        self._stopping = True
        await self._changed()
        for worker in self._workers:
            worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
            self._workers = []
        for session in list(self._all_sessions):
            await session.close()
        self._all_sessions.clear()
        self._idle_sessions.clear()
        self._started = False
        for handle in self.handles.values():
            handle.session = None
        self.wait_list.clear()

    # -- human wait list ------------------------------------------------------

    def human_wait_list(self) -> list[dict]:
        now = time.perf_counter()
        return [
            {
                "task_id": h.task_id,
                "url": h.url,
                "instruction": h.instruction,
                "reason": h.pause_reason,
                "detail": h.pause_detail,
                "guard_key": h.pause_key,
                "waiting_seconds": round(now - h.pause_started_at, 3) if h.pause_started_at else 0.0,
                "email_summary": h.email_summary,
                "draft_reply": h.draft_reply,
            }
            for h in self.wait_list.values()
        ]

    async def focus(self, task_id: str) -> bool:
        """Bring this task's browser window to the front (headed desktop).

        Fire-and-forget from the UI's point of view: scheduled on the
        engine loop, never awaited by the interface thread.
        """
        handle = self.handles.get(task_id)
        if handle is None or handle.session is None:
            return False
        try:
            await handle.session.page.bring_to_front()
            return True
        except Exception:
            return False

    async def resume_human(self, task_id: str) -> TaskHandle:
        """User finished the check: ack the guard, resume from checkpoint."""
        try:
            handle = self.wait_list.pop(task_id)
        except KeyError:
            raise KeyError(f"task {task_id!r} is not on the human wait list") from None
        if handle.checkpoint is not None and handle.pause_key:
            handle.checkpoint.acked_guards.add(handle.pause_key)
        handle.status = "queued"
        handle.timing.status = "queued"
        self.resumed += 1
        self._pending.appendleft(handle)  # resumed work goes first
        await self._changed()
        return handle

    def stats(self) -> dict:
        return {
            "submitted": self.submitted,
            "completed": self.completed,
            "failed": self.failed,
            "paused": self.paused,
            "resumed": self.resumed,
            "peak_concurrent": self.peak_concurrent,
            "max_concurrent": self.max_concurrent,
            "active": self._active,
            "queued": sum(1 for h in self.handles.values() if h.status == "queued"),
            "waiting_human": len(self.wait_list),
            "pooled_idle_sessions": len(self._idle_sessions),
            "browser_sessions_created": getattr(self.engine.browser, "sessions_created", 0),
            "learning_records": (
                self.engine.learning.task_record_count() if self.engine.learning else 0
            ),
            "heal_attempts": sum(h.timing.heal_attempts for h in self.handles.values()),
            "local_fallback_tasks": sum(1 for h in self.handles.values() if h.timing.local_fallback_used),
        }

    # -- workers ---------------------------------------------------------------

    async def _worker(self, index: int) -> None:
        while True:
            async with self._cond:
                await self._cond.wait_for(lambda: bool(self._pending) or self._stopping)
                if self._stopping and not self._pending:
                    return
                handle = self._pending.popleft()
            await self._run_handle(handle)

    def _finish_timing(self, handle: TaskHandle) -> None:
        if handle.started_at is not None:
            handle.timing.total_seconds = (
                time.perf_counter() - handle.started_at - handle.timing.paused_seconds
            )

    async def _release_handle_session(self, handle: TaskHandle) -> None:
        if handle.session is not None:
            session = handle.session
            handle.session = None
            await self._release_session(session)

    async def _run_handle(self, handle: TaskHandle) -> None:
        timing = handle.timing
        if handle.started_at is None:
            handle.started_at = time.perf_counter()
        if handle.pause_started_at is not None:
            timing.paused_seconds += time.perf_counter() - handle.pause_started_at
            handle.pause_started_at = None

        if handle.session is None:
            try:
                handle.session = await self._acquire_session()
            except Exception as exc:
                timing.status = "failed"
                timing.error = f"{type(exc).__name__}: {exc}"
                handle.status = "failed"
                handle.result = self.engine._result(handle.task_id, handle.url, handle.instruction, "", timing, None)
                self.failed += 1
                self.engine._finalize_record(timing)
                handle.done_event.set()
                await self._changed()
                return

        self._active += 1
        self.peak_concurrent = max(self.peak_concurrent, self._active)
        handle.status = "running"
        timing.status = "running"
        timing.current_step = "Opening page"
        version: int | None = None
        try:
            output, version = await self.engine._execute_task(
                handle.url, handle.instruction, timing, handle.session,
                checkpoint=handle.checkpoint,
            )
            timing.status = "done"
            self._finish_timing(handle)
            timing.output_preview = " ".join(output.split())[:200]
            timing.current_step = "Done"
            self.engine.collector.record(timing)
            self.engine._finalize_record(timing)
            handle.result = self.engine._result(
                handle.task_id, handle.url, handle.instruction, output, timing, version
            )
            handle.status = "done"
            handle.checkpoint = None
            self._mailbox_clear(handle.task_id)
            self.completed += 1
            await self._release_handle_session(handle)
        except HumanPause as pause:
            # Park the task: session/context retained, slot freed NOW.
            handle.checkpoint = pause.checkpoint
            handle.pause_key = pause.guard_key
            handle.pause_reason = pause.reason
            handle.pause_detail = pause.detail
            handle.draft_reply = getattr(pause, "draft_reply", "") or handle.draft_reply
            handle.email_summary = getattr(pause, "email_summary", "") or handle.email_summary
            handle.pause_started_at = time.perf_counter()
            handle.status = "waiting_human"
            timing.status = "waiting_human"
            timing.current_step = "Waiting for you"
            timing.error = f"{pause.reason}: {pause.detail}"
            self._finish_timing(handle)
            self.wait_list[handle.task_id] = handle
            self.paused += 1
            # Step 7: checkpoint the exact stopping point + record the episode.
            self.engine._record_pause(timing, pause)
        except Exception as exc:
            timing.status = "failed"
            timing.current_step = "Failed"
            timing.error = f"{type(exc).__name__}: {exc}"
            self._mailbox_clear(handle.task_id)
            self._finish_timing(handle)
            self.engine.collector.record(timing)
            self.engine._finalize_record(timing)
            handle.result = self.engine._result(
                handle.task_id, handle.url, handle.instruction, "", timing, version
            )
            handle.status = "failed"
            self.failed += 1
            await self._release_handle_session(handle)
        finally:
            self._active -= 1
            if handle.status in {"done", "failed"}:
                handle.done_event.set()
            await self._changed()
