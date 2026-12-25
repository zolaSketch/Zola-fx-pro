"""Core engine: one persistent browser, ``run_task(url, instruction)``.

    async with TaskEngine() as engine:          # browser starts once
        result = await engine.run_task(url, "Fill Name with Ada, click Submit")

Step-2 loop: snapshot (compact element list) -> ONE planner call returning
up to five ID-based actions -> execute the batch without re-reading the
page -> only if the plan was incomplete (more clauses live on the next
page) or execution hit something unexpected, re-read and re-plan.

Step-3 pattern cache: after a successful run the executed action sequence
is saved (SQLite) as a reusable script keyed by site + path + task
template, with each stage's page structure recorded. A repeat task replays
the script by selector hints with **zero model calls**; if the replay
fails (page changed), the planner path runs, fixes, and saves a new
version.

Step-4 parallelism + human waits: every task can run on its own
``PageSession`` (isolated context). A captcha / human check / money
movement raises :class:`HumanPause` carrying a checkpoint (history,
learned stages, pending actions, acknowledged guards); the task parks on
the human wait list with its context retained, its slot freed, and resumes
exactly there after the user finishes and the guard is acknowledged.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urlparse

from fastbot.agent.checkpoint_store import (
    CheckpointStore,
    checkpoint_to_payload,
    payload_to_checkpoint,
)
from fastbot.agent.executor import ActionExecutor
from fastbot.agent.guardrails import is_money_text, money_click_guard, snapshot_guard
from fastbot.gmail.mailbox import (
    Expectation,
    detect_email_need,
    extract_brands,
    extract_codes,
    extract_links,
    find_code_field,
    instruction_needs_email,
)
from fastbot.agent.learning import LearningStore, site_of, task_type_of, timing_to_record
from fastbot.agent.pattern_cache import PatternStore, StoredPattern
from fastbot.agent.quality import QualityChecker, QualityVerdict, candidate_answer, is_submit_click
from fastbot.agent.planner import (
    Action,
    ActionSignature,
    DeterministicLocalPlanner,
    Plan,
    Planner,
    _find_element,
    signature,
)
from fastbot.browser.manager import PageSession, PageSnapshot, PersistentBrowser
from fastbot.config import PROJECT_ROOT, Settings, data_dir
from fastbot.timing import MetricsCollector, TaskTiming
from fastbot.vault.vault import Vault, VaultLockedError

MAX_PLAN_ROUNDS = 4  # per execution segment; a human resume starts a new segment


class _ReplayFailed(Exception):
    """A cached script could not be replayed (page changed) -> model path."""


@dataclass
class HumanCheckpoint:
    """Exact resume state of a paused task (session/page retained by caller)."""
    url: str
    instruction: str
    history: set = field(default_factory=set)
    stages: list = field(default_factory=list)
    pending_actions: list | None = None  # semantic actions not yet executed
    pending_complete: bool = True
    pending_drop_money_click: bool = False  # user performs that click manually
    acked_guards: set = field(default_factory=set)
    last_text: str = ""
    # Step 7 crash recovery: the page the session was actually on when the
    # checkpoint was saved (after a click, this is the NEW page — the
    # pre-click snapshot's URL would send a resumed task backwards).
    current_url: str = ""


class HumanPause(Exception):
    """Raised when a task must wait for a human (captcha / money / check)."""

    def __init__(self, guard_key: str, reason: str, detail: str, checkpoint: HumanCheckpoint,
                 draft_reply: str = "", email_summary: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.guard_key = guard_key
        self.reason = reason
        self.detail = detail
        self.checkpoint = checkpoint
        # Step 9: client-message draft parked for the user (never sent).
        self.draft_reply = draft_reply
        self.email_summary = email_summary


@dataclass
class TaskResult:
    task_id: str
    url: str
    instruction: str
    status: str  # "done" | "failed" | "waiting_human"
    output: str  # final visible page text (or planner's direct result)
    timing: TaskTiming
    error: str | None = None
    # Step-2 visibility: planner calls made (0 on a cache hit / pure resume).
    plan_rounds: int = 1
    # Step-3 visibility: cache outcome + pattern version used/learned.
    cache_outcome: str = ""
    pattern_version: int | None = None

    @property
    def ok(self) -> bool:
        return self.status == "done"


def _norm_target(target: str) -> str:
    return signature("", target)[1]


def _site_and_path(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}", (parsed.path or "/")


def _structure_of(snapshot: PageSnapshot) -> list[list[str]]:
    return [[el.kind, _norm_target(el.label)] for el in snapshot.elements]


def _hint_for(snapshot: PageSnapshot, action: Action) -> dict:
    if action.element_id:
        for el in snapshot.elements:
            if el.element_id == action.element_id:
                return {"id": el.html_id, "name": el.name, "label": el.label}
    return {"id": None, "name": None, "label": action.target}


def _stage_record(snapshot: PageSnapshot, actions: list[Action]) -> dict:
    return {
        "url": snapshot.url,
        "structure": _structure_of(snapshot),
        "actions": [
            {
                "kind": a.kind,
                "target": a.target,
                # Vault values are NEVER persisted into pattern scripts —
                # only the vault key reference is stored.
                "value": None if a.vault_key else a.value,
                "vault_key": a.vault_key,
                "hint": _hint_for(snapshot, a),
            }
            for a in actions
        ],
    }


def _template_of(instruction: str) -> list[list[str]]:
    desired = DeterministicLocalPlanner.parse(instruction)
    return [[a.kind, _norm_target(a.target)] for a in desired]


class TaskEngine:
    def __init__(
        self,
        settings: Settings | None = None,
        planner: Planner | None = None,
        collector: MetricsCollector | None = None,
        vault: Vault | None = None,
        learning_store: LearningStore | None = None,
        checkpoint_store: CheckpointStore | None = None,
        mailbox=None,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self.collector = collector or MetricsCollector()
        self.browser = PersistentBrowser(self.settings)
        self.executor = ActionExecutor(self.settings.action_timeout_ms)
        self.vault = vault
        self.planner: Planner = planner or self._default_planner()
        self.store: PatternStore | None = None  # lazy: DB only if cache used
        # Sequential-API human waits: task_id -> (checkpoint, guard_key, reason)
        self.sequential_waits: dict[str, tuple[HumanCheckpoint, str, str]] = {}
        # Step 7: learning/profit/report store + crash-recovery checkpoints.
        # Created lazily-by-defaults only when the related features are on;
        # failures to open them never break the engine (recording is best-effort).
        s = self.settings
        self.learning: LearningStore | None = learning_store
        if self.learning is None and (s.learning_memory_enabled or s.profit_enabled
                                      or s.daily_report_enabled):
            try:
                self.learning = LearningStore(s.learning_db_path)
            except Exception:
                self.learning = None
        self.checkpoints: CheckpointStore | None = checkpoint_store
        if self.checkpoints is None and s.crash_recovery_enabled:
            try:
                self.checkpoints = CheckpointStore()
            except Exception:
                self.checkpoints = None
        self.quality_checker = QualityChecker()
        # Step 9: Gmail router (codes/links/client drafts) or None.
        self.mailbox = mailbox

    def _default_planner(self) -> Planner:
        if self.settings.model_provider == "browseruse":
            from fastbot.agent.browseruse_planner import (
                BrowserUsePlanner,
                FallbackPlanner,
            )

            primary = BrowserUsePlanner(self.settings, vault=self.vault)
            if self.settings.local_fallback_enabled:
                # Step 7: cloud/API failure -> local floor for simple steps.
                return FallbackPlanner(primary, DeterministicLocalPlanner(), self.settings)
            return primary
        return DeterministicLocalPlanner()

    # -- Step 7: checkpoints, learning records, quality gate --------------------

    def _save_checkpoint(self, timing: TaskTiming, checkpoint: HumanCheckpoint,
                         status: str = "", pause_reason: str = "", pause_detail: str = "") -> None:
        """Persist the exact stopping point (best-effort, timed). Vault
        values are stripped by the payload serializer."""
        if self.checkpoints is None:
            return
        started = time.perf_counter()
        try:
            payload = checkpoint_to_payload(
                timing.task_id, checkpoint.url or timing.url,
                checkpoint.instruction or timing.instruction, checkpoint,
                status=status or timing.status, current_step=timing.current_step,
                pause_reason=pause_reason, pause_detail=pause_detail,
            )
            self.checkpoints.save(timing.task_id, payload)
        except Exception:
            pass  # checkpointing must never fail the task itself
        timing.checkpoint_seconds += time.perf_counter() - started

    def _finalize_record(self, timing: TaskTiming) -> None:
        """Record the outcome into learning memory / profit / daily report
        (and checkpoint-delete on terminal states). Best-effort: recording
        problems never fail a task."""
        if timing.status in {"done", "failed"} and self.mailbox is not None:
            # Step 9: a finished task must stop attracting client mail.
            try:
                self.mailbox.clear_task(timing.task_id)
            except Exception:
                pass
        if self.checkpoints is not None and timing.status in {"done", "failed"}:
            try:
                self.checkpoints.delete(timing.task_id)
            except Exception:
                pass
        if self.learning is None:
            return
        try:
            store = self.learning
            task_type = task_type_of(timing.url, timing.instruction)
            registered = (
                timing.status == "done"
                and store.first_success_on_site(site_of(timing.url))
            )
            rec = timing_to_record(timing, self.settings, registered=registered)
            # Step-8 audit: one commit for the whole finish (was 3-4).
            with store.batch():
                store.record_task(rec)
                if timing.status == "waiting_human":
                    store.record_mistake(site_of(timing.url), task_type,
                                         timing.error or "waiting_human", timing.current_step)
                elif timing.status == "failed":
                    kind = ("element_not_found"
                            if "matched" in (timing.error or "") or "missing element" in (timing.error or "")
                            else "step_failed")
                    store.record_mistake(site_of(timing.url), task_type, kind, (timing.error or "")[:120])
                elif timing.status == "done" and timing.quality_verdict == "pass":
                    # Provisional acceptance; the user can reject it later in the UI.
                    store.record_quality_outcome(
                        timing.task_id, task_type, site_of(timing.url), True, source="auto",
                        max_rejection_rate=self.settings.quality_max_rejection_rate,
                        min_samples=self.settings.quality_min_samples,
                    )
        except Exception:
            pass

    def _record_pause(self, timing: TaskTiming, pause: HumanPause) -> None:
        """Queue/sequential human-pause hook: checkpoint + episode record."""
        timing.status = "waiting_human"
        self._save_checkpoint(timing, pause.checkpoint, status="waiting_human",
                              pause_reason=pause.reason, pause_detail=pause.detail)
        self._finalize_record(timing)

    def _type_paused(self, url: str, instruction: str) -> bool:
        task_type = task_type_of(url, instruction)
        if task_type in set(self.settings.paused_task_types or ()):
            return True
        return bool(self.learning and self.learning.is_paused(task_type))

    async def _run_quality_gate(self, instruction: str, actions: list[Action],
                                completed: list[Action], snapshot: PageSnapshot,
                                timing: TaskTiming, extracted_text: str = "",
                                is_extract: bool = False) -> QualityVerdict:
        filled, checked = candidate_answer(actions, completed)
        # The cheap-model second pass only engages when a cheap model is
        # really configured (quality_cheap_model) or the planner carries a
        # provider pool (Browser Use). With the deterministic local planner
        # the heuristic pass IS the cheap pass — no fake "unsure" votes.
        cheap_check = None
        if self.settings.quality_cheap_model or getattr(self.planner, "pool", None) is not None:
            candidate = getattr(self.planner, "cheap_check", None)
            if callable(candidate):
                cheap_check = candidate
        verdict = await self.quality_checker.check(
            instruction, filled, checked=checked, extracted_text=extracted_text,
            is_extract_task=is_extract, page_title=getattr(snapshot, "title", ""),
            cheap_check=cheap_check, max_seconds=self.settings.quality_max_seconds,
        )
        timing.quality_seconds += verdict.seconds
        timing.quality_verdict = verdict.verdict
        timing.quality_reasons = list(verdict.reasons)
        return verdict

    def _stage_actions(self, stages: list[dict]) -> list[Action]:
        out: list[Action] = []
        for stage in stages:
            for a in stage.get("actions", []):
                out.append(Action(kind=a.get("kind", ""), target=a.get("target", ""),
                                  value=a.get("value"), vault_key=a.get("vault_key")))
        return out

    def _get_store(self) -> PatternStore:
        if self.store is None:
            path = self.settings.cache_db_path or str(data_dir() / "patterns.db")
            self.store = PatternStore(path)
        return self.store

    def _vault_value(self, key: str, timing: TaskTiming) -> str:
        """Resolve one vault value locally (never logged, never modelled)."""
        if self.vault is None:
            raise VaultLockedError(f"vault entry {key!r} requires an unlocked vault")
        value = self.vault.get_text(key)  # idle-lock enforced inside Vault
        timing.vault_secrets_used.append(value)
        return value

    def _resolve_vault_actions(self, actions: list[Action], timing: TaskTiming) -> list[Action]:
        if not any(a.vault_key for a in actions):
            return actions
        resolved: list[Action] = []
        for action in actions:
            if action.vault_key:
                resolved.append(
                    Action(
                        kind=action.kind, target=action.target,
                        value=self._vault_value(action.vault_key, timing),
                        element_id=action.element_id, vault_key=action.vault_key,
                    )
                )
            else:
                resolved.append(action)
        return resolved

    def _cache_usable(self) -> bool:
        return self.settings.cache_enabled and not getattr(self.planner, "owns_navigation", False)

    async def start(self) -> "TaskEngine":
        await self.browser.start()
        return self

    async def close(self) -> None:
        await self.browser.close()
        if self.store is not None:
            self.store.close()
            self.store = None
        self.sequential_waits.clear()

    async def __aenter__(self) -> "TaskEngine":
        return await self.start()

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # -- public sequential API ------------------------------------------------

    async def run_task(self, url: str, instruction: str, task_id: str | None = None) -> TaskResult:
        task_id = task_id or uuid.uuid4().hex[:8]
        timing = TaskTiming(task_id=task_id, url=url, instruction=instruction, status="failed")
        started = time.perf_counter()
        output = ""
        pattern_version: int | None = None
        try:
            output, pattern_version = await self._execute_task(
                url, instruction, timing, self.browser.default_session
            )
            timing.status = "done"
        except HumanPause as pause:
            timing.status = "waiting_human"
            timing.error = f"{pause.reason}: {pause.detail}"
            self.sequential_waits[task_id] = (pause.checkpoint, pause.guard_key, pause.reason)
            output = pause.checkpoint.last_text
            self._save_checkpoint(timing, pause.checkpoint, status="waiting_human",
                                  pause_reason=pause.reason, pause_detail=pause.detail)
        except Exception as exc:  # every task gets a timing record, pass or fail
            timing.status = "failed"
            timing.error = f"{type(exc).__name__}: {exc}"
        timing.total_seconds = time.perf_counter() - started - timing.paused_seconds
        timing.output_preview = " ".join(output.split())[:200]
        self.collector.record(timing)
        self._finalize_record(timing)
        return self._result(task_id, url, instruction, output, timing, pattern_version)

    async def resume_sequential(self, task_id: str) -> TaskResult:
        """Resume a sequentially-paused task after the user finished the check."""
        checkpoint, guard_key, _reason = self.sequential_waits.pop(task_id)
        checkpoint.acked_guards.add(guard_key)
        timing = TaskTiming(
            task_id=task_id, url=checkpoint.url, instruction=checkpoint.instruction, status="failed"
        )
        started = time.perf_counter()
        output = ""
        pattern_version: int | None = None
        try:
            output, pattern_version = await self._execute_task(
                checkpoint.url, checkpoint.instruction, timing,
                self.browser.default_session, checkpoint=checkpoint,
            )
            timing.status = "done"
        except HumanPause as pause:
            timing.status = "waiting_human"
            timing.error = f"{pause.reason}: {pause.detail}"
            self.sequential_waits[task_id] = (pause.checkpoint, pause.guard_key, pause.reason)
            output = pause.checkpoint.last_text
            self._save_checkpoint(timing, pause.checkpoint, status="waiting_human",
                                  pause_reason=pause.reason, pause_detail=pause.detail)
        except Exception as exc:
            timing.status = "failed"
            timing.error = f"{type(exc).__name__}: {exc}"
        timing.total_seconds = time.perf_counter() - started - timing.paused_seconds
        timing.output_preview = " ".join(output.split())[:200]
        self.collector.record(timing)
        self._finalize_record(timing)
        return self._result(task_id, checkpoint.url, checkpoint.instruction, output, timing, pattern_version)

    def _result(self, task_id, url, instruction, output, timing, pattern_version) -> TaskResult:
        return TaskResult(
            task_id=task_id,
            url=url,
            instruction=instruction,
            status=timing.status,
            output=output,
            timing=timing,
            error=timing.error,
            plan_rounds=timing.model_calls,  # 0 on a cache hit / pure resume
            cache_outcome=timing.cache_outcome,
            pattern_version=pattern_version,
        )

    # -- execution dispatch (used by sequential API and the queue) ------------

    async def _execute_task(
        self,
        url: str,
        instruction: str,
        timing: TaskTiming,
        session: PageSession,
        checkpoint: HumanCheckpoint | None = None,
    ) -> tuple[str, int | None]:
        if checkpoint is None and self._type_paused(url, instruction):
            raise RuntimeError(
                f"task type paused (profit/quality guard or user): {task_type_of(url, instruction)}"
            )
        needs_email = instruction_needs_email(instruction)
        if needs_email and timing.cache_outcome in {"", "skipped"}:
            timing.cache_outcome = "skipped_email_task"
        if self._cache_usable() and checkpoint is None and not needs_email:
            return await self._run_with_cache(url, instruction, timing, session)
        if not self.settings.cache_enabled:
            timing.cache_outcome = "disabled"
        elif getattr(self.planner, "owns_navigation", False):
            timing.cache_outcome = "skipped"
        output, stages = await self._run_task_inner(url, instruction, timing, session, checkpoint)
        version: int | None = None
        if checkpoint is not None and self._cache_usable() and stages and not needs_email:
            # A resumed task that now succeeds still teaches/updates patterns.
            site_key, path = _site_and_path(url)
            _, version = self._get_store().save(
                site_key, path, _template_of(instruction), stages[0]["structure"], url,
                {"stages": stages},
            )
            if timing.cache_outcome in {"", "skipped"}:
                timing.cache_outcome = "learned"
        return output, version

    async def _run_with_cache(
        self, url: str, instruction: str, timing: TaskTiming, session: PageSession
    ) -> tuple[str, int | None]:
        # Parsing the instruction into value-free intent is deterministic
        # input handling, not a model call; plan() (page decisions) is.
        desired = DeterministicLocalPlanner.parse(instruction)
        template = [[a.kind, _norm_target(a.target)] for a in desired]
        site_key, path = _site_and_path(url)
        store = self._get_store()
        stored = store.lookup(site_key, path, template)
        replay_failed = False

        if stored is not None:
            if self.settings.quality_enabled:
                filled, checked = candidate_answer(desired)
                q_start = time.perf_counter()
                q_verdict = await self.quality_checker.check(
                    instruction, filled, checked=checked,
                    max_seconds=self.settings.quality_max_seconds,
                )
                timing.quality_seconds += time.perf_counter() - q_start
                timing.quality_verdict = q_verdict.verdict
                timing.quality_reasons = list(q_verdict.reasons)
                if not q_verdict.ok_to_submit:
                    raise HumanPause(
                        f"quality:{q_verdict.verdict}", "quality_review",
                        "; ".join(q_verdict.reasons)[:200],
                        HumanCheckpoint(url=stored.initial_url, instruction=instruction,
                                        pending_actions=list(desired), pending_complete=True),
                    )
            try:
                output = await self._replay(stored, desired, timing, session)
                store.record_hit(stored.row_id)
                timing.cache_outcome = "hit"
                return output, stored.version
            except _ReplayFailed as exc:
                store.record_failure(stored.row_id)
                if not self.settings.self_healing_enabled:
                    raise RuntimeError(f"cached script failed and self-healing is off: {exc}") from exc
                # Self-healing: fall through to the planner, which fixes the
                # script and saves a new version before the user is ever called.
                timing.heal_attempts += 1
                timing.heal_strategies.append("replay_failed→replan+update_script")
                replay_failed = True
                timing.cache_outcome = "replay_failed_fallback"
                # fall through to the planner path, which fixes the script

        output, stages = await self._run_task_inner(url, instruction, timing, session)
        version: int | None = stored.version if stored else None
        if stages:
            save_started = time.perf_counter()
            saved, new_version = store.save(
                site_key, path, template, stages[0]["structure"], url, {"stages": stages}
            )
            timing.cache_save_seconds = time.perf_counter() - save_started
            version = new_version
            if not replay_failed:
                timing.cache_outcome = "learned" if saved else "miss"
        elif not replay_failed:
            timing.cache_outcome = "miss"
        return output, version

    async def _replay(
        self, stored: StoredPattern, desired: list[Action], timing: TaskTiming, session: PageSession
    ) -> str:
        """Execute a stored script with zero planner/model calls."""
        timing.current_step = "Replaying saved script"
        stages = stored.script.get("stages", [])
        if not stages:
            raise _ReplayFailed("empty script")
        # Fresh values from the new instruction, queued by (kind, target).
        value_queues: dict[tuple[str, str], deque] = {}
        vault_queues: dict[tuple[str, str], deque] = {}
        for want in desired:
            if want.kind in {"fill", "select"} and want.vault_key:
                vault_queues.setdefault((want.kind, _norm_target(want.target)), deque()).append(want.vault_key)
            elif want.kind in {"fill", "select"}:
                value_queues.setdefault((want.kind, _norm_target(want.target)), deque()).append(want.value)

        target_url = stored.initial_url
        if session.page.url != target_url:
            timing.navigation_seconds += await session.goto(target_url)
        # else: already on the script's page (persistent browser) — the
        # batch JS re-finds every element by hint and fails loudly if the
        # page changed underneath us, which triggers the model fallback.

        def _to_actions(raw_actions: list[dict]) -> list[Action]:
            return [
                Action(kind=r.get("kind", ""), target=r.get("target", ""), value=r.get("value"), vault_key=r.get("vault_key"))
                for r in raw_actions
            ]

        output = ""
        for index, stage in enumerate(stages):
            commands: list[dict] = []
            for raw in stage.get("actions", []):
                value = raw.get("value")
                key = (raw.get("kind", ""), _norm_target(raw.get("target", "")))
                vault_key = raw.get("vault_key")
                if raw.get("kind") in {"fill", "select"}:
                    if vault_queues.get(key):
                        vault_key = vault_queues[key].popleft()
                        value = None
                    elif value_queues.get(key):
                        value = value_queues[key].popleft()
                if vault_key:
                    value = self._vault_value(vault_key, timing)
                commands.append(
                    {
                        "kind": raw.get("kind", ""),
                        "target": raw.get("target", ""),
                        "value": value,
                        "vault_key": vault_key,
                        "hint": raw.get("hint") or {},
                    }
                )
            if not commands:
                continue
            if all(c["kind"] == "extract" for c in commands):
                output = await session.read_text()
                continue

            url_before = session.page.url
            exec_result = await self.executor.execute_by_hints(session.page, commands)
            timing.action_seconds += exec_result.seconds
            timing.action_count += len(exec_result.completed)
            if not exec_result.ok:
                error_text = exec_result.error or "replay execution failed"
                if error_text.startswith("HUMAN_PAUSE:"):
                    parts = error_text.split(":", 3)
                    reason = parts[1] if len(parts) > 1 else "captcha_or_human_check"
                    guard_key = parts[2] if len(parts) > 2 else "signal:captcha"
                    done = len(exec_result.completed)
                    pending = _to_actions(
                        [dict(c, target=c["target"]) for c in commands[done:]]
                        + [raw for later in stages[index + 1:] for raw in later.get("actions", [])]
                    )
                    raise HumanPause(
                        guard_key, reason, f"replay paused: {guard_key}",
                        HumanCheckpoint(
                            url=stored.initial_url, instruction="", pending_actions=pending,
                            pending_complete=True,
                            pending_drop_money_click=(reason == "money_movement"),
                        ),
                    )
                raise _ReplayFailed(error_text)

            is_last = index == len(stages) - 1
            if exec_result.clicked and not is_last:
                timing.navigation_seconds += await session.wait_for_navigation(url_before)
                continue
            if exec_result.clicked and is_last:
                return exec_result.page_text_after_click or await session.read_text()
            if is_last:
                output = await session.read_text()
        return output

    # -- Step 2 planner loop (also records stages for learning) -------------

    def _rematch_pending(
        self, pending: list[Action], snapshot: PageSnapshot, drop_money_click: bool
    ) -> list[Action]:
        matched: list[Action] = []
        for i, action in enumerate(pending):
            if i == 0 and drop_money_click and action.kind == "click" and is_money_text(action.target):
                continue  # the user performs the money click manually
            if action.kind == "extract":
                matched.append(action)
                continue
            element = _find_element(action, snapshot.elements)
            if element is not None:
                matched.append(
                    Action(kind=action.kind, target=action.target, value=action.value,
                           element_id=element.element_id, vault_key=action.vault_key)
                )
        return matched

    # -- Step 9: email codes/links ---------------------------------------------
    async def _email_step(self, session, instruction, snapshot, timing, acked,
                          done_kinds: set, make_checkpoint):
        """Fetch a verification code or open a confirmation link when the
        task needs one. Returns ('code', code) / ('link', url) / None.
        Raises HumanPause on timeout (slot freed by the queue; the user
        can finish manually and resume). Email content is untrusted:
        only the extracted code/link strings are ever used."""
        need = detect_email_need(instruction, snapshot.text, snapshot.elements)
        if not need:
            return None
        from urllib.parse import urlparse as _urlparse
        host = _urlparse(snapshot.url or "").hostname or _urlparse(timing.url).hostname or ""
        brands = extract_brands(snapshot.title, snapshot.text, host)
        timeout = self.settings.gmail_code_wait_timeout_s
        kinds = ("code", "link") if need == "both" else (need,)
        for kind in kinds:
            if kind in done_kinds:
                continue
            guard = f"email:{kind}"
            if guard in acked:  # resumed after a timeout park: user owns it now
                done_kinds.add(kind)
                continue
            if kind == "code" and find_code_field(snapshot.elements) is None:
                continue  # code field may appear in a later round
            exp = Expectation(task_id=timing.task_id, kind=kind, site_host=host,
                              brands=brands, since_ts=time.time())
            timing.current_step = ("Waiting for email code" if kind == "code"
                                   else "Waiting for confirmation email")
            started = time.perf_counter()
            msg = await self.mailbox.wait_for_match(exp, timeout)
            timing.email_wait_seconds += time.perf_counter() - started
            if msg is None:
                raise HumanPause(
                    guard,
                    "email_code_timeout" if kind == "code" else "email_link_timeout",
                    f"no matching {'code' if kind == 'code' else 'confirmation link'} "
                    f"email within {timeout:g}s",
                    make_checkpoint(snapshot.text))
            if kind == "code":
                codes = extract_codes(msg.subject, msg.body_text)
                if not codes:
                    continue
                timing.email_code_found = True
                done_kinds.add("code")
                return ("code", codes[0])
            links = extract_links(msg.body_text, host, msg.sender_domain)
            if not links:
                raise HumanPause(
                    guard, "email_link_timeout",
                    "the matching email contained no usable link",
                    make_checkpoint(snapshot.text))
            timing.current_step = "Opening confirmation link"
            timing.navigation_seconds += await session.goto(links[0])
            timing.email_link_opened = True
            done_kinds.add("link")
            return ("link", links[0])
        return None

    @staticmethod
    def _apply_fetched_code(actions, snapshot, code: str):
        """Engine-side code injection: point any fill targeting the code
        field at the fetched code (the model never sees the value), or
        insert the fill right before a submit click if the plan missed it."""
        field_el = find_code_field(snapshot.elements)
        if field_el is None:
            return actions
        label_norm = _norm_target(field_el.label)
        out: list = []
        injected = False
        for a in actions:
            if a.kind == "fill" and _norm_target(a.target) == label_norm:
                a = Action(kind=a.kind, target=a.target, value=code,
                           element_id=a.element_id or field_el.element_id)
                injected = True
            out.append(a)
        if not injected:
            submit_idx = next((i for i, a in enumerate(out) if is_submit_click(a)), None)
            if submit_idx is not None and (field_el.value or "").strip() != code:
                out.insert(submit_idx, Action(
                    kind="fill", target=field_el.label, value=code,
                    element_id=field_el.element_id))
        return out

    async def _run_task_inner(
        self,
        url: str,
        instruction: str,
        timing: TaskTiming,
        session: PageSession,
        checkpoint: HumanCheckpoint | None = None,
    ) -> tuple[str, list[dict]]:
        owns_navigation = getattr(self.planner, "owns_navigation", False)
        history: set[ActionSignature] = set(checkpoint.history) if checkpoint else set()
        stages: list[dict] = list(checkpoint.stages) if checkpoint else []
        acked: set[str] = set(checkpoint.acked_guards) if checkpoint else set()
        pending: list[Action] | None = (
            list(checkpoint.pending_actions) if checkpoint and checkpoint.pending_actions else None
        )
        pending_complete = checkpoint.pending_complete if checkpoint else True
        pending_drop_money = checkpoint.pending_drop_money_click if checkpoint else False

        memory_hints: dict = {}
        task_type = task_type_of(url, instruction)
        if self.learning is not None and self.settings.learning_memory_enabled:
            try:
                memory_hints = self.learning.hints(_site_and_path(url)[0], task_type)
                if (memory_hints.get("known_site") or memory_hints.get("task_type_seen")
                        or memory_hints.get("label_aliases")):
                    timing.memory_hits += 1
            except Exception:
                memory_hints = {}

        def _checkpoint(last_text: str = "") -> HumanCheckpoint:
            return HumanCheckpoint(
                url=url, instruction=instruction, history=set(history), stages=list(stages),
                pending_actions=list(pending) if pending else None,
                pending_complete=pending_complete,
                pending_drop_money_click=pending_drop_money,
                acked_guards=set(acked), last_text=last_text,
                current_url=session.page.url,
            )

        if not owns_navigation and checkpoint is None:
            timing.current_step = "Opening page"
            timing.navigation_seconds += await session.goto(url)
        elif not owns_navigation and checkpoint is not None:
            # Crash recovery across a restart: the new browser session is
            # not on the checkpoint's page yet — go straight to where the
            # task stopped (last completed stage's page), not back to start.
            expected_url = (checkpoint.current_url
                            or (checkpoint.stages[-1]["url"] if checkpoint.stages else url))
            if session.page.url != expected_url:
                timing.current_step = "Opening page"
                timing.navigation_seconds += await session.goto(expected_url)

        previous_failed = False
        last_error: Exception | None = None
        snapshot: PageSnapshot | None = None
        # Step 9 email state: fetched code applied to plans engine-side
        # (the model never sees it); link openings may extend the loop.
        fetched_code: str | None = None
        email_done: set[str] = set()
        email_extra_rounds = 0
        meta_registered = False

        round_idx = -1
        while round_idx < MAX_PLAN_ROUNDS + email_extra_rounds:
            round_idx += 1
            timing.current_step = "Reading page"
            snapshot = await session.snapshot()
            timing.snapshot_seconds += snapshot.snapshot_seconds

            if self.mailbox is not None and self.settings.gmail_enabled and not meta_registered:
                meta_registered = True
                try:
                    from urllib.parse import urlparse as _urlparse
                    _host0 = _urlparse(url).hostname or ""
                    self.mailbox.register_task(
                        timing.task_id, _host0,
                        extract_brands(snapshot.title, snapshot.text, _host0))
                except Exception:
                    pass

            if (self.settings.smart_wait_enabled and round_idx == 0
                    and checkpoint is None):
                _parsed0 = DeterministicLocalPlanner.parse(instruction)
                if any(a.kind != "extract" for a in _parsed0):
                    # Form-wait only when the FIRST step needs a field, the
                    # page shows elements but no field yet, and this is not
                    # an email-driven task (those get their page from the
                    # mailbox step below — waiting here would just burn
                    # seconds on funnel/landing pages whose form is on the
                    # NEXT page).
                    _first_kind0 = _parsed0[0].kind if _parsed0 else ""
                    _needs_form0 = (_first_kind0 in ("fill", "select", "check", "uncheck")
                                    and "email" not in instruction.lower())
                    _has_form0 = any(
                        el.kind in ("text-input", "textarea", "select", "checkbox", "radio")
                        for el in snapshot.elements)
                    if not snapshot.elements or (_needs_form0 and not _has_form0):
                        # Smart wait: the page may still be rendering its
                        # form — wait for the exact element event, never a
                        # sleep. Pages already showing a field cost
                        # nothing; JS-rendered forms (header present, form
                        # late) no longer waste a whole model round.
                        if snapshot.elements and _needs_form0 and not _has_form0:
                            waited = await session.wait_for_form_control(timeout_ms=2000)
                        else:
                            waited = await session.wait_for_first_interactive()
                        timing.smart_wait_seconds += waited
                        if waited:
                            snapshot = await session.snapshot()
                            timing.snapshot_seconds += snapshot.snapshot_seconds

            guard = snapshot_guard(snapshot, acked)
            if guard:
                key, reason, detail = guard
                raise HumanPause(key, reason, detail, _checkpoint(snapshot.text))
            if is_money_text(instruction) and "money:instruction" not in acked:
                raise HumanPause(
                    "money:instruction", "money_movement", instruction,
                    _checkpoint(snapshot.text),
                )

            if self.mailbox is not None and self.settings.gmail_enabled:
                _pending_mail = self.mailbox.pop_client_message(timing.task_id)
                if _pending_mail and "client_message" not in acked:
                    _summary, _draft = _pending_mail
                    raise HumanPause(
                        "client_message", "client_reply_draft", _summary[:200],
                        _checkpoint(snapshot.text),
                        draft_reply=_draft, email_summary=_summary)
                _outcome = await self._email_step(
                    session, instruction, snapshot, timing, acked,
                    email_done, _checkpoint)
                if _outcome is not None:
                    _kind, _value = _outcome
                    if _kind == "code":
                        fetched_code = _value
                    else:  # link opened in this session: fresh snapshot next round
                        email_extra_rounds += 1
                        continue

            was_pending = pending is not None
            if was_pending:
                actions = self._rematch_pending(pending, snapshot, pending_drop_money)
                plan = Plan(actions=actions, complete=pending_complete, model_calls=0)
                pending = None
                pending_drop_money = False
            else:
                context = {"round": round_idx, "previous_failed": previous_failed,
                           "memory_hints": memory_hints, "task_type": task_type}
                timing.current_step = "Asking model"
                # Speculative execution: while the model decides, pre-stage
                # the most likely next action (focus first empty field) in
                # parallel — overlapped, so it costs ~0 added seconds.
                spec_task = None
                if (self.settings.speculative_execution_enabled
                        and getattr(self.planner, "is_model_planner", False)):
                    spec_task = asyncio.ensure_future(session.focus_first_empty_field())
                model_started = time.perf_counter()
                try:
                    plan = await self.planner.plan(
                        instruction, snapshot, frozenset(history), context=context
                    )
                finally:
                    if spec_task is not None:
                        try:
                            spec_label = await asyncio.wait_for(
                                asyncio.shield(spec_task), timeout=1.0)
                        except Exception:
                            spec_label = None
                            spec_task.cancel()
                        if spec_label:
                            timing.speculative_actions += 1
                timing.model_seconds += time.perf_counter() - model_started
                if getattr(plan, "local_fallback", False):
                    timing.local_fallback_used = True
                    timing.current_step = "Local model fallback"
                timing.model_calls += plan.model_calls
                timing.cost_usd += (
                    plan.cost_usd
                    if plan.cost_usd is not None
                    else self.settings.cost_per_model_call_usd * plan.model_calls
                )

            if plan.direct_result is not None:
                if self.settings.quality_enabled:
                    if not any(k.startswith("quality:") for k in acked):
                        q_verdict = await self._run_quality_gate(
                            instruction, [], self._stage_actions(stages), snapshot,
                            timing, extracted_text=plan.direct_result, is_extract=True)
                        if not q_verdict.ok_to_submit:
                            raise HumanPause(
                                f"quality:{q_verdict.verdict}", "quality_review",
                                "; ".join(q_verdict.reasons)[:200],
                                _checkpoint(snapshot.text))
                    else:
                        timing.quality_verdict = "pass"
                self._save_checkpoint(timing, _checkpoint(snapshot.text), status="running")
                return plan.direct_result, stages

            if not plan.actions:
                if plan.complete or was_pending:
                    self._save_checkpoint(timing, _checkpoint(snapshot.text), status="running")
                    return snapshot.text, stages
                last_error = LookupError("no instruction actions matched the page elements")
                if checkpoint is not None and not was_pending:
                    # Crash-window recovery: the checkpoint was saved after a
                    # click executed but before its navigation committed, so
                    # we resumed on the click's own page. Re-click it once.
                    reclick = next(
                        (a for a in DeterministicLocalPlanner.parse(instruction)
                         if a.kind == "click" and a.sig in history
                         and _find_element(a, snapshot.elements) is not None),
                        None,
                    )
                    if reclick is not None:
                        history.discard(reclick.sig)
                        timing.heal_attempts += 1
                        timing.heal_strategies.append("resume_reclick")
                        previous_failed = True
                        continue
                if self.settings.self_healing_enabled and round_idx < MAX_PLAN_ROUNDS - 1:
                    timing.heal_attempts += 1
                    timing.heal_strategies.append("smart_wait+replan")
                    if self.settings.smart_wait_enabled:
                        timing.smart_wait_seconds += await session.wait_for_first_interactive(timeout_ms=1000)
                    previous_failed = True
                    continue
                break

            if all(a.kind == "extract" for a in plan.actions):
                timing.current_step = "Reading result"
                if self.settings.quality_enabled:
                    if not any(k.startswith("quality:") for k in acked):
                        q_verdict = await self._run_quality_gate(
                            instruction, plan.actions, self._stage_actions(stages),
                            snapshot, timing, extracted_text=snapshot.text, is_extract=True)
                        if not q_verdict.ok_to_submit:
                            pending = list(plan.actions)
                            pending_complete = True
                            raise HumanPause(
                                f"quality:{q_verdict.verdict}", "quality_review",
                                "; ".join(q_verdict.reasons)[:200],
                                _checkpoint(snapshot.text))
                    else:
                        timing.quality_verdict = "pass"
                stages.append(_stage_record(snapshot, plan.actions))
                self._save_checkpoint(timing, _checkpoint(snapshot.text), status="running")
                return snapshot.text, stages

            if fetched_code:
                plan.actions = self._apply_fetched_code(
                    plan.actions, snapshot, fetched_code)

            # Money-movement clicks are never executed by the app: pause
            # before that click (after any benign prefix actions).
            money_guard = money_click_guard(plan.actions, acked)
            if money_guard:
                key, idx, _action = money_guard
                if idx > 0:
                    timing.action_count += idx
                    timing.current_step = "Running actions"
                    prefix = await self.executor.execute(
                        session.page, self._resolve_vault_actions(plan.actions[:idx], timing)
                    )
                    timing.action_seconds += prefix.seconds
                    for done_action in prefix.completed:
                        history.add(done_action.sig)
                    if prefix.completed:
                        stages.append(_stage_record(snapshot, prefix.completed))
                        self._save_checkpoint(timing, _checkpoint(snapshot.text), status="running")
                    if not prefix.ok:
                        last_error = RuntimeError(prefix.error or "action execution failed")
                        previous_failed = True
                        continue
                pending = plan.actions[idx:]
                pending_complete = plan.complete
                pending_drop_money = True
                raise HumanPause(
                    key, "money_movement", f"click: {_action.target}", _checkpoint(snapshot.text)
                )

            if self.settings.quality_enabled and plan.actions:
                submit_idx = next(
                    (i for i, a in enumerate(plan.actions) if is_submit_click(a)), None)
                if submit_idx is not None and plan.complete:
                    if not any(k.startswith("quality:") for k in acked):
                        q_verdict = await self._run_quality_gate(
                            instruction, plan.actions, self._stage_actions(stages),
                            snapshot, timing)
                        if not q_verdict.ok_to_submit:
                            # Fill the benign prefix (that IS the answer under
                            # review), then park BEFORE the submit click.
                            if submit_idx > 0:
                                timing.action_count += submit_idx
                                timing.current_step = "Running actions"
                                q_prefix = await self.executor.execute(
                                    session.page,
                                    self._resolve_vault_actions(plan.actions[:submit_idx], timing))
                                timing.action_seconds += q_prefix.seconds
                                for done_action in q_prefix.completed:
                                    history.add(done_action.sig)
                                if q_prefix.completed:
                                    stages.append(_stage_record(snapshot, q_prefix.completed))
                                    self._save_checkpoint(timing, _checkpoint(snapshot.text), status="running")
                                if not q_prefix.ok:
                                    last_error = RuntimeError(q_prefix.error or "action execution failed")
                                    previous_failed = True
                                    continue
                            pending = plan.actions[submit_idx:]
                            pending_complete = plan.complete
                            pending_drop_money = False
                            raise HumanPause(
                                f"quality:{q_verdict.verdict}", "quality_review",
                                "; ".join(q_verdict.reasons)[:200],
                                _checkpoint(snapshot.text))
                    else:
                        timing.quality_verdict = "pass"  # user reviewed it; proceed

            if self.mailbox is not None and self.settings.gmail_enabled:
                _pending_mail = self.mailbox.pop_client_message(timing.task_id)
                if _pending_mail:
                    _summary, _draft = _pending_mail
                    raise HumanPause(
                        "client_message", "client_reply_draft", _summary[:200],
                        _checkpoint(snapshot.text),
                        draft_reply=_draft, email_summary=_summary)

            timing.action_count += len(plan.actions)
            timing.current_step = "Running actions"
            url_before_click = session.page.url
            exec_result = await self.executor.execute(
                session.page, self._resolve_vault_actions(plan.actions, timing)
            )
            timing.action_seconds += exec_result.seconds
            for done_action in exec_result.completed:
                history.add(done_action.sig)
            if exec_result.completed:
                # Learning memory: remember when a field lives under a
                # different label than the instruction used, so the next
                # task on this site matches it directly.
                if self.learning is not None and self.settings.learning_memory_enabled:
                    try:
                        by_id = {el.element_id: el for el in snapshot.elements}
                        for done_action in exec_result.completed:
                            el = by_id.get(done_action.element_id or "")
                            if (el is not None and el.label
                                    and _norm_target(el.label) != _norm_target(done_action.target)):
                                self.learning.record_label_alias(
                                    _site_and_path(url)[0], done_action.target, el.label)
                    except Exception:
                        pass
                stages.append(_stage_record(snapshot, exec_result.completed))
                # One checkpoint per step: when this batch clicked into an
                # incomplete plan, the post-navigation save below covers it.
                if not (exec_result.clicked and not plan.complete):
                    self._save_checkpoint(timing, _checkpoint(snapshot.text), status="running")

            if not exec_result.ok:
                # Self-healing: re-read and retry a different way (smart-wait
                # for the element, then rematch/replan) before failing.
                last_error = RuntimeError(exec_result.error or "action execution failed")
                if not self.settings.self_healing_enabled:
                    break
                timing.heal_attempts += 1
                timing.heal_strategies.append("resnapshot+replan")
                if self.settings.smart_wait_enabled:
                    waited = await session.wait_for_first_interactive(timeout_ms=1000)
                    timing.smart_wait_seconds += waited
                    if waited:
                        timing.heal_strategies.append("smart_wait+rematch")
                previous_failed = True
                continue

            previous_failed = False
            if plan.complete:
                if exec_result.page_text_after_click:
                    return exec_result.page_text_after_click, stages
                return await session.read_text(), stages

            # Incomplete plan: remaining clauses live on the next page.
            if exec_result.clicked:
                timing.navigation_seconds += await session.wait_for_navigation(url_before_click)
                # Re-checkpoint AFTER the navigation committed so a crash
                # here resumes on the new page, not the pre-click one.
                self._save_checkpoint(timing, _checkpoint(snapshot.text), status="running")
            continue

        if last_error is not None:
            if self.settings.self_healing_enabled and stages:
                # Every healing strategy failed: only NOW call the user,
                # parked at the exact step with progress retained.
                pending = [a for a in DeterministicLocalPlanner.parse(instruction)
                           if a.sig not in history]
                pending_complete = False
                raise HumanPause(
                    "step_failed:exhausted", "step_failed", str(last_error)[:200],
                    _checkpoint(snapshot.text if snapshot else ""))
            raise last_error
        return (snapshot.text if snapshot else ""), stages


def run_task_sync(url: str, instruction: str, settings: Settings | None = None) -> TaskResult:
    """One-shot convenience wrapper.

    NOTE: this starts and stops the browser for a single task, paying the
    cold-start cost the persistent engine exists to avoid. For real batch
    work use ``async with TaskEngine()`` and call ``run_task`` repeatedly.
    """

    async def _once() -> TaskResult:
        async with TaskEngine(settings=settings) as engine:
            return await engine.run_task(url, instruction)

    return asyncio.run(_once())
