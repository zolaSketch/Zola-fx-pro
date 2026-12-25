"""Per-task timing: total seconds, model seconds, model calls, cost.

Speed rule 6: measure everything, for every task, and show the numbers.
This module is deliberately dependency-free so the UI (later step) and the
benchmark can both consume the same records.
"""
from __future__ import annotations

import statistics
import threading
from dataclasses import asdict, dataclass, field


def _round(value: float) -> float:
    return round(float(value), 4)


@dataclass
class TaskTiming:
    task_id: str
    url: str
    instruction: str
    status: str  # "queued" | "running" | "waiting_human" | "done" | "failed"
    # Step 6: live phase label for the desktop cards ("Opening page",
    # "Asking model", ...). A plain string the engine sets at phase
    # boundaries — the UI only reads it, never blocks on it.
    current_step: str = ""
    total_seconds: float = 0.0
    navigation_seconds: float = 0.0
    snapshot_seconds: float = 0.0  # reading page text + accessibility/ARIA tree
    model_seconds: float = 0.0  # time spent inside the planner/model only
    action_seconds: float = 0.0  # time spent performing browser actions
    model_calls: int = 0
    cost_usd: float = 0.0
    action_count: int = 0
    error: str | None = None
    output_preview: str = ""
    # Step 3: "hit" (replayed, 0 model calls) | "learned" | "miss" |
    # "replay_failed_fallback" | "disabled" | "skipped"
    cache_outcome: str = ""
    cache_save_seconds: float = 0.0
    # Step 4: time parked on the human wait list (excluded from total_seconds,
    # which therefore measures active processing time).
    paused_seconds: float = 0.0
    # Step 5: vault values resolved for this task — used ONLY to redact
    # output_preview before recording; never serialized (see to_dict).
    vault_secrets_used: list = field(default_factory=list, repr=False)
    # Step 7 measurements (every advanced feature proves its cost here):
    heal_attempts: int = 0            # self-healing retries used
    heal_strategies: list = field(default_factory=list)  # e.g. "resnapshot+replan"
    speculative_actions: int = 0      # prepared actions overlapped with model time
    smart_wait_seconds: float = 0.0   # exact-element/event waiting (never fixed sleeps)
    quality_seconds: float = 0.0      # seconds added by the quality gate
    email_wait_seconds: float = 0.0   # Step 9: time waiting for code/link mail
    email_code_found: bool = False
    email_link_opened: bool = False
    quality_verdict: str = ""         # pass | fail | unsure | skipped
    quality_reasons: list = field(default_factory=list)
    local_fallback_used: bool = False  # local model/deterministic fallback stepped in
    checkpoint_seconds: float = 0.0   # crash-recovery checkpoint writes
    memory_hits: int = 0              # learning-memory hints applied to this task

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("vault_secrets_used", None)  # secrets never leave in-memory records
        for key in (
            "cache_save_seconds",
            "paused_seconds",
            "smart_wait_seconds",
            "quality_seconds",
            "email_wait_seconds",
            "checkpoint_seconds",
            "total_seconds",
            "navigation_seconds",
            "snapshot_seconds",
            "model_seconds",
            "action_seconds",
            "cost_usd",
        ):
            data[key] = _round(data[key])
        return data


@dataclass
class MetricsCollector:
    records: list[TaskTiming] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, timing: TaskTiming) -> None:
        # Redact any vault value the page echoed into the preview text.
        for secret in timing.vault_secrets_used:
            if secret and len(secret) >= 2:
                timing.output_preview = timing.output_preview.replace(str(secret), "***")
        with self._lock:
            self.records.append(timing)

    def summary(self) -> dict:
        with self._lock:
            records = list(self.records)
        if not records:
            return {
                "tasks": 0,
                "succeeded": 0,
                "failed": 0,
                "avg_total_seconds": 0.0,
                "avg_navigation_seconds": 0.0,
                "avg_snapshot_seconds": 0.0,
                "avg_model_seconds": 0.0,
                "avg_action_seconds": 0.0,
                "avg_model_calls": 0.0,
                "total_cost_usd": 0.0,
                "min_total_seconds": 0.0,
                "max_total_seconds": 0.0,
                "median_total_seconds": 0.0,
                "cache_hits": 0,
                "cache_learned": 0,
                "cache_replay_failures": 0,
            }
        totals = [r.total_seconds for r in records]
        return {
            "tasks": len(records),
            "succeeded": sum(1 for r in records if r.status == "done"),
            "failed": sum(1 for r in records if r.status != "done"),
            "avg_total_seconds": _round(statistics.fmean(totals)),
            "avg_navigation_seconds": _round(statistics.fmean(r.navigation_seconds for r in records)),
            "avg_snapshot_seconds": _round(statistics.fmean(r.snapshot_seconds for r in records)),
            "avg_model_seconds": _round(statistics.fmean(r.model_seconds for r in records)),
            "avg_action_seconds": _round(statistics.fmean(r.action_seconds for r in records)),
            "avg_model_calls": _round(statistics.fmean(r.model_calls for r in records)),
            "total_cost_usd": _round(sum(r.cost_usd for r in records)),
            "min_total_seconds": _round(min(totals)),
            "max_total_seconds": _round(max(totals)),
            "median_total_seconds": _round(statistics.median(totals)),
            "cache_hits": sum(1 for r in records if r.cache_outcome == "hit"),
            "cache_learned": sum(1 for r in records if r.cache_outcome in {"learned", "miss"}),
            "cache_replay_failures": sum(
                1 for r in records if r.cache_outcome == "replay_failed_fallback"
            ),
        }
