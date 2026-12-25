"""Pattern cache (Step 3): successful action sequences as reusable scripts.

Stored in a local SQLite database. A pattern is keyed by
``(site, path, task_template)`` — the site and page *structure* are tied in
through each script stage's recorded element structure — and versioned:
when a replay fails because the page changed, the model (planner) path
re-runs the task, and the fixed script is saved as a new version.

Script shape::

    {
      "stages": [
        {"url": ..., "structure": [["text-input", "name"], ...],
         "actions": [{"kind": "fill", "target": "Name", "value": "Ada",
                      "hint": {"id": "name", "name": "name", "label": "Name"}}]},
        ...
      ]
    }

``task_template`` is the value-free action intent, e.g.
``[["fill", "name"], ["click", "submit"]]`` — same kind of task with
different data maps to the same pattern, and replay rebinds fresh values
from the new task's parsed instruction.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_key TEXT NOT NULL,
    path TEXT NOT NULL,
    task_template TEXT NOT NULL,
    structure_hash TEXT NOT NULL,
    initial_url TEXT NOT NULL,
    script_json TEXT NOT NULL,
    version INTEGER NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_patterns_lookup
    ON patterns(site_key, path, task_template, version);
"""


def structure_hash(structure: list) -> str:
    payload = json.dumps(structure, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def canonical(script: dict) -> str:
    return json.dumps(script, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass
class StoredPattern:
    row_id: int
    site_key: str
    path: str
    task_template: list
    structure_hash: str
    initial_url: str
    script: dict
    version: int
    hits: int
    failures: int


class PatternStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            parent = Path(self.db_path).expanduser().parent
            parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()  # save() re-enters via lookup()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            # WAL + NORMAL sync (Step-8 audit): cache saves measured
            # ~2.9ms/task with per-commit fsync; WAL/NORMAL keeps
            # process-crash safety at a fraction of the cost.
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- lookup -------------------------------------------------------------

    def lookup(self, site_key: str, path: str, task_template: list) -> StoredPattern | None:
        template_json = json.dumps(task_template, ensure_ascii=False)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM patterns WHERE site_key = ? AND path = ? AND task_template = ? "
                "ORDER BY version DESC LIMIT 1",
                (site_key, path, template_json),
            ).fetchone()
        if row is None:
            return None
        return StoredPattern(
            row_id=row["id"],
            site_key=row["site_key"],
            path=row["path"],
            task_template=json.loads(row["task_template"]),
            structure_hash=row["structure_hash"],
            initial_url=row["initial_url"],
            script=json.loads(row["script_json"]),
            version=row["version"],
            hits=row["hits"],
            failures=row["failures"],
        )

    # -- save (new version only when the script actually changed) ----------

    def save(
        self,
        site_key: str,
        path: str,
        task_template: list,
        initial_structure: list,
        initial_url: str,
        script: dict,
    ) -> tuple[bool, int]:
        """Store script; return (saved_new_version, version)."""
        script_json = canonical(script)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing = self.lookup(site_key, path, task_template)
            if existing is not None and canonical(existing.script) == script_json:
                return False, existing.version
            version = (existing.version + 1) if existing else 1
            self._conn.execute(
                "INSERT INTO patterns (site_key, path, task_template, structure_hash, "
                "initial_url, script_json, version, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    site_key,
                    path,
                    json.dumps(task_template, ensure_ascii=False),
                    structure_hash(initial_structure),
                    initial_url,
                    script_json,
                    version,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            return True, version

    def record_hit(self, row_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE patterns SET hits = hits + 1 WHERE id = ?", (row_id,))
            self._conn.commit()

    def record_failure(self, row_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE patterns SET failures = failures + 1 WHERE id = ?", (row_id,)
            )
            self._conn.commit()

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM patterns").fetchone()
            return int(row["n"])
