"""Crash recovery (Step 7): a checkpoint saved after every step.

The engine calls back after each completed stage (and the queue on every
human pause); the payload captures exactly where the task stopped —
URL, instruction, action history, learned stages, pending actions and
acknowledged safety guards. After a closed app or a power cut, the next
start finds the unfinished payloads and resumes the task from its
checkpoint (same page flow, pending actions only) instead of starting
over.

Security rule carried over from Step 5: vault values are NEVER written.
Pending/stage actions store the vault *key* only; resolved values exist
in memory at execution time and are stripped here regardless of source.

Storage: one SQLite file (``data/checkpoints.db``), one row per task,
upserted per step. A write is a single indexed UPDATE (~0.1 ms) — cheap
enough to run after every step, and its cost is measured on the task's
timing record (``checkpoint_seconds``).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from fastbot.config import PROJECT_ROOT, data_dir


def action_to_dict(action) -> dict:
    """Serialize an Action for checkpointing — vault values stripped."""
    return {
        "kind": action.kind,
        "target": action.target,
        # A vault-backed fill must never persist its resolved value.
        "value": None if getattr(action, "vault_key", None) else action.value,
        "vault_key": getattr(action, "vault_key", None),
        "element_id": None,  # stale after restart; rematch by label on resume
    }


def checkpoint_to_payload(task_id: str, url: str, instruction: str, checkpoint,
                          status: str = "", current_step: str = "",
                          pause_reason: str = "", pause_detail: str = "") -> dict:
    # History signatures are (kind, target, value): a vault-backed action's
    # signature would carry the RESOLVED secret as its value. Strip values
    # for every vault-backed (kind, target) before anything hits disk —
    # the same actions are already stored value-free in stages/pending.
    import re as _re

    def _norm(s: str) -> str:
        return _re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()

    vault_backed = set()
    for stage in checkpoint.stages or []:
        for a in stage.get("actions", []):
            if a.get("vault_key"):
                vault_backed.add((a.get("kind", ""), _norm(a.get("target", ""))))
    for a in checkpoint.pending_actions or []:
        if getattr(a, "vault_key", None):
            vault_backed.add((a.kind, _norm(a.target)))
    safe_history = []
    for sig in checkpoint.history:
        kind = str(sig[0]) if len(sig) > 0 else ""
        target = str(sig[1]) if len(sig) > 1 else ""
        value = sig[2] if len(sig) > 2 else None
        safe_history.append([kind, target, None if (kind, target) in vault_backed else value])
    return {
        "task_id": task_id,
        "url": url,
        "instruction": instruction,
        "status": status,
        "current_step": current_step,
        "pause_reason": pause_reason,
        "pause_detail": pause_detail,
        "history": safe_history,
        "stages": checkpoint.stages or [],
        "pending_actions": (
            [action_to_dict(a) for a in checkpoint.pending_actions]
            if checkpoint.pending_actions else None
        ),
        "pending_complete": checkpoint.pending_complete,
        "pending_drop_money_click": checkpoint.pending_drop_money_click,
        "acked_guards": sorted(checkpoint.acked_guards),
        "current_url": getattr(checkpoint, "current_url", "") or "",
        "last_text": checkpoint.last_text or "",
        "updated_at": time.time(),
    }


def payload_to_checkpoint(payload: dict):
    """Rebuild a HumanCheckpoint from a stored payload (engine-local type
    imported lazily to avoid a circular import at module load)."""
    from fastbot.agent.planner import Action
    from fastbot.tasks.engine import HumanCheckpoint

    pending = None
    if payload.get("pending_actions") is not None:
        pending = [
            Action(kind=a.get("kind", ""), target=a.get("target", ""),
                   value=a.get("value"), vault_key=a.get("vault_key"))
            for a in payload["pending_actions"]
        ]
    return HumanCheckpoint(
        url=payload.get("url", ""),
        instruction=payload.get("instruction", ""),
        history={tuple(sig) for sig in payload.get("history", [])},
        stages=payload.get("stages") or [],
        pending_actions=pending,
        pending_complete=payload.get("pending_complete", True),
        pending_drop_money_click=payload.get("pending_drop_money_click", False),
        acked_guards=set(payload.get("acked_guards", [])),
        last_text=payload.get("last_text", ""),
        current_url=payload.get("current_url", ""),
    )


class CheckpointStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else data_dir() / "checkpoints.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS checkpoints "
                "(task_id TEXT PRIMARY KEY, payload TEXT, updated_at REAL)"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def save(self, task_id: str, payload: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO checkpoints (task_id, payload, updated_at) VALUES (?,?,?)",
                (task_id, json.dumps(payload), float(payload.get("updated_at", time.time()))),
            )
            self._conn.commit()

    def load(self, task_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM checkpoints WHERE task_id=?", (task_id,)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def list_unfinished(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload FROM checkpoints ORDER BY updated_at"
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def delete(self, task_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM checkpoints WHERE task_id=?", (task_id,))
            self._conn.commit()
