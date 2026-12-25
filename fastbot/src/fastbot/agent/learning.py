"""Learning memory + profit meter + quality scores + daily report (Step 7).

One small SQLite store (``data/learning.db``) behind the engine and the
desktop UI:

- **Learning memory** — every site the user has worked on, successes,
  failures by kind ("common mistakes"), and label aliases learned when a
  healed rematch found a field under a different name ("E-mail address"
  for "Email"). The engine injects these hints into each plan, so repeat
  task types get faster instead of re-discovering the same page.
- **Task records** — one row per finished/paused task with the full
  phase breakdown (navigation/snapshot/model/actions/paused/smart-wait/
  quality/checkpoint seconds, model calls, AI cost, pay). The daily
  report and the profit meter are pure aggregations over these rows.
- **Quality outcomes** — accepted/rejected per task (auto-provisional
  from the quality gate, corrected by the user). Scores per task type
  and per site; auto-pause when a type's rejection rate exceeds the
  user's limit. Revenue/profit-per-hour count **accepted work only**.
- **Paused task types** — stopped by the user, by the profit guard
  (losing money), or by the quality guard (too many rejections).

Everything here is optional (``Settings.learning_memory_enabled`` /
``profit_enabled`` / ``daily_report_enabled``): turning a feature off
stops its writes; reads return empty summaries.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from fastbot.agent.planner import DeterministicLocalPlanner, signature
from fastbot.config import PROJECT_ROOT, data_dir
from fastbot.timing import TaskTiming

_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    task_id TEXT NOT NULL,
    site TEXT NOT NULL,
    task_type TEXT NOT NULL,
    url TEXT NOT NULL,
    instruction TEXT NOT NULL,
    status TEXT NOT NULL,
    total_s REAL DEFAULT 0, nav_s REAL DEFAULT 0, snap_s REAL DEFAULT 0,
    model_s REAL DEFAULT 0, action_s REAL DEFAULT 0, paused_s REAL DEFAULT 0,
    smart_wait_s REAL DEFAULT 0, quality_s REAL DEFAULT 0, checkpoint_s REAL DEFAULT 0,
    model_calls INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0, pay_usd REAL DEFAULT 0,
    quality_verdict TEXT DEFAULT '', cache_outcome TEXT DEFAULT '',
    heal_attempts INTEGER DEFAULT 0, local_fallback INTEGER DEFAULT 0,
    error TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_records_ts ON task_records(ts);
CREATE INDEX IF NOT EXISTS idx_records_type ON task_records(task_type);
CREATE TABLE IF NOT EXISTS sites (
    host TEXT PRIMARY KEY, first_seen REAL, last_seen REAL,
    tasks INTEGER DEFAULT 0, successes INTEGER DEFAULT 0,
    failures INTEGER DEFAULT 0, registered INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mistakes (
    host TEXT, task_type TEXT, kind TEXT, detail TEXT,
    count INTEGER DEFAULT 0, last_ts REAL,
    PRIMARY KEY (host, task_type, kind, detail)
);
CREATE TABLE IF NOT EXISTS label_aliases (
    host TEXT, wanted_norm TEXT, actual_label TEXT,
    PRIMARY KEY (host, wanted_norm)
);
CREATE TABLE IF NOT EXISTS quality_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
    task_id TEXT, task_type TEXT, site TEXT, accepted INTEGER, source TEXT
);
CREATE INDEX IF NOT EXISTS idx_outcomes_type ON quality_outcomes(task_type);
CREATE INDEX IF NOT EXISTS idx_outcomes_task ON quality_outcomes(task_id);
CREATE TABLE IF NOT EXISTS paused_types (
    task_type TEXT PRIMARY KEY, reason TEXT, ts REAL
);
"""

_TERMINAL = {"done", "failed"}


def site_of(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else url


def task_type_of(url: str, instruction: str) -> str:
    """Stable type key: site + the shape of the work (action kinds and
    field/button names — never values, never vault contents)."""
    try:
        desired = DeterministicLocalPlanner.parse(instruction or "")
    except Exception:
        desired = []
    if desired:
        shape = "+".join(
            f"{a.kind}:{signature(a.kind, a.target)[1]}" for a in desired
        )
    else:
        words = " ".join((instruction or "").lower().split())[:48]
        shape = f"text:{words}"
    return f"{site_of(url)}|{shape[:110]}"


def pay_for(settings, task_type: str) -> float:
    table = getattr(settings, "pay_by_task_type", {}) or {}
    return float(table.get(task_type, getattr(settings, "default_pay_per_task_usd", 0.0)) or 0.0)


def timing_to_record(timing: TaskTiming, settings, status: str | None = None,
                     registered: bool = False) -> dict:
    """Build a task_records row from a TaskTiming (vault secrets never
    included: error/output are not stored here at all)."""
    task_type = task_type_of(timing.url, timing.instruction)
    return {
        "ts": time.time(), "task_id": timing.task_id, "site": site_of(timing.url),
        "task_type": task_type, "url": timing.url, "instruction": timing.instruction,
        "status": status or timing.status,
        "total_s": timing.total_seconds, "nav_s": timing.navigation_seconds,
        "snap_s": timing.snapshot_seconds, "model_s": timing.model_seconds,
        "action_s": timing.action_seconds, "paused_s": timing.paused_seconds,
        "smart_wait_s": timing.smart_wait_seconds, "quality_s": timing.quality_seconds,
        "checkpoint_s": timing.checkpoint_seconds,
        "model_calls": timing.model_calls, "cost_usd": timing.cost_usd,
        "pay_usd": pay_for(settings, task_type),
        "quality_verdict": timing.quality_verdict or "",
        "cache_outcome": timing.cache_outcome or "",
        "heal_attempts": timing.heal_attempts,
        "local_fallback": 1 if timing.local_fallback_used else 0,
        "error": (timing.error or "")[:200],
        "registered": registered,
    }


class LearningStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else data_dir() / "learning.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        # WAL + NORMAL: survives app/process crashes (the recovery case we
        # care about) without an fsync per checkpoint/record write.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._batch_depth = 0
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def _commit(self) -> None:
        if self._batch_depth == 0:
            self._conn.commit()

    from contextlib import contextmanager as _ctxmanager

    @_ctxmanager
    def batch(self):
        """One commit for a group of writes (Step-8 audit: a task finish
        used to commit 3-4 times; now it commits once)."""
        self._batch_depth += 1
        try:
            yield self
        finally:
            self._batch_depth -= 1
            if self._batch_depth == 0:
                self._conn.commit()

    def first_success_on_site(self, site: str) -> bool:
        """True if no successful registration is recorded for this site yet
        (one indexed SELECT — replaces a full hints() call on the finish path)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT registered FROM sites WHERE host=?", (site,)).fetchone()
        return row is None or not row["registered"]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- task records ---------------------------------------------------------

    def record_task(self, rec: dict) -> bool:
        """Insert a task record. Terminal rows are deduplicated by
        (task_id, status) so the engine, queue and UI poller can all
        report the same finish without double-counting. Returns True if
        a row was actually written."""
        with self._lock:
            if rec["status"] in _TERMINAL:
                exists = self._conn.execute(
                    "SELECT 1 FROM task_records WHERE task_id=? AND status IN ('done','failed')",
                    (rec["task_id"],),
                ).fetchone()
                if exists:
                    return False
            cols = ("ts", "task_id", "site", "task_type", "url", "instruction", "status",
                    "total_s", "nav_s", "snap_s", "model_s", "action_s", "paused_s",
                    "smart_wait_s", "quality_s", "checkpoint_s", "model_calls",
                    "cost_usd", "pay_usd", "quality_verdict", "cache_outcome",
                    "heal_attempts", "local_fallback", "error")
            self._conn.execute(
                f"INSERT INTO task_records ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                tuple(rec.get(c, 0 if c.endswith("_s") or c in ("model_calls", "heal_attempts", "local_fallback") else "") for c in cols),
            )
            now = rec.get("ts", time.time())
            self._conn.execute(
                """INSERT INTO sites (host, first_seen, last_seen, tasks, successes, failures, registered)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(host) DO UPDATE SET last_seen=excluded.last_seen,
                       tasks=tasks+1,
                       successes=successes+excluded.successes,
                       failures=failures+excluded.failures,
                       registered=registered+excluded.registered""",
                (
                    rec["site"], now, now, 1,
                    1 if rec["status"] == "done" else 0,
                    1 if rec["status"] == "failed" else 0,
                    1 if rec.get("registered") else 0,
                ),
            )
            self._commit()
            return True

    def task_identity(self, task_id: str) -> tuple[str, str] | None:
        """(task_type, site) for a recorded task — used by the UI to file
        quality outcomes against the right type/site."""
        with self._lock:
            row = self._conn.execute(
                "SELECT task_type, site FROM task_records WHERE task_id=? ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        return (row["task_type"], row["site"]) if row else None

    def task_record_count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM task_records").fetchone()[0])

    # -- learning memory ---------------------------------------------------------

    def record_mistake(self, host: str, task_type: str, kind: str, detail: str) -> None:
        detail = (detail or "")[:120]
        with self._lock:
            self._conn.execute(
                """INSERT INTO mistakes (host, task_type, kind, detail, count, last_ts)
                   VALUES (?,?,?,?,1,?)
                   ON CONFLICT(host, task_type, kind, detail)
                   DO UPDATE SET count=count+1, last_ts=excluded.last_ts""",
                (host, task_type, kind, detail, time.time()),
            )
            self._commit()

    def record_label_alias(self, host: str, wanted_label: str, actual_label: str) -> None:
        wanted = signature("", wanted_label)[1]
        if not wanted or not actual_label:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO label_aliases (host, wanted_norm, actual_label) VALUES (?,?,?)",
                (host, wanted, actual_label),
            )
            self._commit()

    def hints(self, site: str, task_type: str) -> dict:
        """Everything the engine should remember before planning this task."""
        with self._lock:
            site_row = self._conn.execute(
                "SELECT tasks, successes, failures, registered FROM sites WHERE host=?",
                (site,),
            ).fetchone()
            aliases = {
                row["wanted_norm"]: row["actual_label"]
                for row in self._conn.execute(
                    "SELECT wanted_norm, actual_label FROM label_aliases WHERE host=?", (site,)
                )
            }
            mistake = self._conn.execute(
                """SELECT kind, detail, count FROM mistakes
                   WHERE host=? ORDER BY count DESC LIMIT 1""", (site,),
            ).fetchone()
        tasks = int(site_row["tasks"]) if site_row else 0
        successes = int(site_row["successes"]) if site_row else 0
        return {
            "known_site": site_row is not None,
            "site_tasks": tasks,
            "site_success_rate": round(successes / tasks, 4) if tasks else None,
            "registered_on_site": bool(site_row and site_row["registered"]),
            "label_aliases": aliases,
            "common_mistake": (
                {"kind": mistake["kind"], "detail": mistake["detail"], "count": int(mistake["count"])}
                if mistake else None
            ),
            "task_type_seen": self._type_seen(task_type),
        }

    def _type_seen(self, task_type: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM task_records WHERE task_type=? AND status='done' LIMIT 1",
                (task_type,),
            ).fetchone() is not None

    def sites_summary(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT host, tasks, successes, failures, registered FROM sites ORDER BY tasks DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def mistakes_summary(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT host, task_type, kind, detail, count FROM mistakes ORDER BY count DESC LIMIT 20"
            ).fetchall()
        return [dict(r) for r in rows]

    # -- quality outcomes & scores -------------------------------------------------

    def record_quality_outcome(self, task_id: str, task_type: str, site: str,
                               accepted: bool, source: str = "user",
                               max_rejection_rate: float = 0.30,
                               min_samples: int = 5) -> dict:
        """Record accepted/rejected (latest per task wins). Auto-pauses the
        task type when its rejection rate exceeds the user's limit."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO quality_outcomes (ts, task_id, task_type, site, accepted, source) VALUES (?,?,?,?,?,?)",
                (time.time(), task_id, task_type, site, 1 if accepted else 0, source),
            )
            self._commit()
        score = self.quality_score(task_type=task_type)
        paused = False
        total = score["accepted"] + score["rejected"]
        if total >= max(1, min_samples) and score["score"] is not None:
            rejection_rate = score["rejected"] / total
            if rejection_rate > max_rejection_rate:
                self.set_paused(task_type, f"rejection rate {rejection_rate:.0%} exceeds limit")
                paused = True
        return {"score": score, "auto_paused": paused}

    def quality_score(self, task_type: str | None = None, site: str | None = None) -> dict:
        clauses, params = [], []
        if task_type:
            clauses.append("task_type=?"); params.append(task_type)
        if site:
            clauses.append("site=?"); params.append(site)
        where = "latest_per_task"  # placeholder replaced below
        query = """
            SELECT accepted, COUNT(*) AS n FROM quality_outcomes
            WHERE id IN (SELECT MAX(id) FROM quality_outcomes GROUP BY task_id)
        """
        if clauses:
            query += " AND " + " AND ".join(clauses)
        query += " GROUP BY accepted"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        accepted = rejected = 0
        for row in rows:
            if row["accepted"]:
                accepted += int(row["n"])
            else:
                rejected += int(row["n"])
        total = accepted + rejected
        return {
            "accepted": accepted, "rejected": rejected,
            "score": round(accepted / total, 4) if total else None,
        }

    # -- paused task types -----------------------------------------------------------

    def set_paused(self, task_type: str, reason: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO paused_types (task_type, reason, ts) VALUES (?,?,?)",
                (task_type, reason, time.time()),
            )
            self._commit()

    def resume_type(self, task_type: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM paused_types WHERE task_type=?", (task_type,))
            self._commit()

    def is_paused(self, task_type: str, extra_paused=()) -> bool:
        if task_type in set(extra_paused or ()):
            return True
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM paused_types WHERE task_type=?", (task_type,)
            ).fetchone() is not None

    def paused_types(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT task_type, reason FROM paused_types").fetchall()
        return [dict(r) for r in rows]

    # -- profit meter (accepted work only earns revenue) --------------------------------

    def profit_summary(self, warn_min_accepted: int = 3) -> dict:
        query = """
            SELECT r.task_type, r.site,
                   COUNT(*) AS tasks,
                   SUM(r.cost_usd) AS ai_cost_total,
                   SUM(CASE WHEN o.accepted=1 THEN 1 ELSE 0 END) AS accepted,
                   SUM(CASE WHEN o.accepted=0 THEN 1 ELSE 0 END) AS rejected,
                   SUM(CASE WHEN o.accepted=1 THEN r.pay_usd ELSE 0 END) AS revenue,
                   SUM(CASE WHEN o.accepted=1 THEN r.cost_usd ELSE 0 END) AS ai_cost_accepted,
                   SUM(CASE WHEN o.accepted=1 THEN r.total_s ELSE 0 END) AS seconds_accepted,
                   SUM(CASE WHEN o.accepted=1 THEN r.model_calls ELSE 0 END) AS calls_accepted
            FROM task_records r
            LEFT JOIN quality_outcomes o
              ON o.task_id = r.task_id AND o.id = (SELECT MAX(id) FROM quality_outcomes WHERE task_id=r.task_id)
            WHERE r.status='done'
            GROUP BY r.task_type, r.site
        """
        with self._lock:
            rows = [dict(r) for r in self._conn.execute(query)]
        types = []
        totals = {"tasks": 0, "accepted": 0, "rejected": 0, "revenue": 0.0,
                  "ai_cost": 0.0, "profit": 0.0, "seconds_accepted": 0.0}
        for row in rows:
            revenue = float(row["revenue"] or 0.0)
            ai_accepted = float(row["ai_cost_accepted"] or 0.0)
            seconds = float(row["seconds_accepted"] or 0.0)
            profit = revenue - ai_accepted
            accepted = int(row["accepted"] or 0)
            score = self.quality_score(task_type=row["task_type"])["score"]
            types.append({
                "task_type": row["task_type"], "site": row["site"],
                "tasks": int(row["tasks"]), "accepted": accepted,
                "rejected": int(row["rejected"] or 0),
                "pending": int(row["tasks"]) - accepted - int(row["rejected"] or 0),
                "avg_pay_usd": round(revenue / accepted, 6) if accepted else 0.0,
                "avg_seconds": round(seconds / accepted, 3) if accepted else 0.0,
                "ai_cost_usd": round(ai_accepted, 6),
                "ai_cost_total_usd": round(float(row["ai_cost_total"] or 0.0), 6),
                "profit_usd": round(profit, 6),
                "profit_per_hour_usd": round(profit / (seconds / 3600.0), 4) if seconds > 0 else 0.0,
                "quality_score": score,
                "losing": profit < 0 and accepted >= warn_min_accepted,
                "paused": self.is_paused(row["task_type"]),
            })
            totals["tasks"] += int(row["tasks"])
            totals["accepted"] += accepted
            totals["rejected"] += int(row["rejected"] or 0)
            totals["revenue"] += revenue
            totals["ai_cost"] += float(row["ai_cost_total"] or 0.0)
            totals["profit"] += profit
            totals["seconds_accepted"] += seconds
        totals["revenue"] = round(totals["revenue"], 6)
        totals["ai_cost"] = round(totals["ai_cost"], 6)
        totals["profit"] = round(totals["profit"], 6)
        totals["profit_per_hour_usd"] = round(
            totals["profit"] / (totals["seconds_accepted"] / 3600.0), 4
        ) if totals["seconds_accepted"] > 0 else 0.0
        types.sort(key=lambda r: r["profit_per_hour_usd"])
        return {"types": types, "totals": totals,
                "losing_types": [r["task_type"] for r in types if r["losing"]]}

    # -- daily report ---------------------------------------------------------------------

    def daily_report(self, day: str | None = None) -> dict:
        now = time.time()
        lt = time.localtime(now)
        start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, 0))
        end = start + 24 * 3600
        with self._lock:
            rows = [dict(r) for r in self._conn.execute(
                "SELECT * FROM task_records WHERE ts>=? AND ts<? ORDER BY ts", (start, end))]
            outcomes = [dict(r) for r in self._conn.execute(
                "SELECT * FROM quality_outcomes WHERE ts>=? AND ts<?", (start, end))]
        done = [r for r in rows if r["status"] == "done"]
        failed = [r for r in rows if r["status"] == "failed"]
        waiting = [r for r in rows if r["status"] == "waiting_human"]
        phases = ("nav_s", "snap_s", "model_s", "action_s", "paused_s",
                  "smart_wait_s", "quality_s", "checkpoint_s")
        slowest_steps = {
            phase: round(sum(float(r[phase] or 0.0) for r in rows) / len(rows), 4) if rows else 0.0
            for phase in phases
        }
        slowest_tasks = [
            {"task_id": r["task_id"], "url": r["url"], "status": r["status"],
             "total_s": round(float(r["total_s"] or 0.0), 3)}
            for r in sorted(rows, key=lambda r: float(r["total_s"] or 0.0), reverse=True)[:5]
        ]
        return {
            "date": time.strftime("%Y-%m-%d", lt),
            "finished": len(done),
            "failed": len(failed),
            "waiting_for_user": len(waiting),
            "avg_speed_s": round(sum(float(r["total_s"]) for r in done) / len(done), 4) if done else 0.0,
            "ai_spend_usd": round(sum(float(r["cost_usd"] or 0.0) for r in rows), 6),
            "ai_spend_today_usd": round(sum(float(r["cost_usd"] or 0.0) for r in rows), 6),
            "model_calls": sum(int(r["model_calls"] or 0) for r in rows),
            "accepted": sum(1 for o in outcomes if o["accepted"] == 1),
            "rejected": sum(1 for o in outcomes if o["accepted"] == 0),
            "sites": len({r["site"] for r in rows}),
            "slowest_steps_avg_s": slowest_steps,
            "slowest_tasks": slowest_tasks,
            "heal_attempts": sum(int(r["heal_attempts"] or 0) for r in rows),
            "local_fallback_tasks": sum(1 for r in rows if r["local_fallback"]),
        }
