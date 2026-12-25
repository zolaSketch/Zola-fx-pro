"""Step-7 tests: self-healing, learning memory, speculative execution,
smart wait, profit meter, daily report, local fallback, safety limits,
crash recovery, and the quality layer (gate, scores, auto-pause).

Every feature is also exercised switched OFF where that matters.
Run:  fastbot/.venv/bin/python -m unittest discover -s fastbot/tests -v
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.agent.checkpoint_store import CheckpointStore, payload_to_checkpoint  # noqa: E402
from fastbot.agent.learning import LearningStore, task_type_of, timing_to_record  # noqa: E402
from fastbot.agent.planner import Action, DeterministicLocalPlanner, Plan  # noqa: E402
from fastbot.browser.page_reader import CompactElement  # noqa: E402
from fastbot.config import Settings  # noqa: E402
from fastbot.timing import TaskTiming  # noqa: E402
from fastbot.ui.app_controller import SettingsStore  # noqa: E402

try:
    from test_step1 import _chromium_available  # noqa: E402
except ImportError:  # pragma: no cover
    _chromium_available = lambda settings: False  # type: ignore


# ---------------------------------------------------------------------------
# Localhost pages
# ---------------------------------------------------------------------------

HITS: dict[str, int] = {}


def _hits(key: str) -> int:
    return HITS.get(key, 0)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body: str) -> None:
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        path = self.path
        if path.startswith("/hit"):
            key = path.split("k=")[-1].split("&")[0]
            HITS[key] = HITS.get(key, 0) + 1
            self._send("ok")
            return
        if path == "/form":
            self._send("""<!doctype html><title>F</title><h1>Form</h1>
            <label for="name">Name</label><input id="name" name="name"><br>
            <button id="go" onclick="document.getElementById('r').textContent='saved:'+document.getElementById('name').value">Submit</button>
            <div id="r"></div>""")
        elif path == "/fullname":
            self._send("""<!doctype html><title>F</title><h1>Form</h1>
            <label for="name">Full name</label><input id="name" name="name"><br>
            <button id="go" onclick="document.getElementById('r').textContent='saved:'+document.getElementById('name').value">Submit</button>
            <div id="r"></div>""")
        elif path == "/ariaonly":
            # No <label> element; the field is only findable by aria-label.
            self._send("""<!doctype html><title>F</title><h1>Form</h1>
            <input id="xyz" name="zz" aria-label="Full name" placeholder="Full name"><br>
            <button id="go" onclick="document.getElementById('r').textContent='saved:'+document.getElementById('xyz').value">Submit</button>
            <div id="r"></div>""")
        elif path == "/delayed":
            self._send("""<!doctype html><title>Slow</title><h1>Loading…</h1><div id="slot"></div>
            <script>setTimeout(() => {
              document.getElementById('slot').innerHTML =
                '<label for="name">Name</label><input id="name">' +
                '<button id="go" onclick="document.getElementById(\\'r\\').textContent=\\'saved:\\'+document.getElementById(\\'name\\').value">Submit</button><div id="r"></div>';
            }, 700);</script>""")
        elif path == "/comment":
            self._send("""<!doctype html><title>C</title><h1>Leave a comment</h1>
            <label for="c">Comment</label><textarea id="c"></textarea><br>
            <button id="go" onclick="fetch('/hit?k=comment').then(()=>{document.getElementById('r').textContent='submitted'})">Submit</button>
            <div id="r"></div>""")
        elif path == "/partial":
            # Name exists, Email never appears.
            self._send("""<!doctype html><title>P</title><h1>Partial</h1>
            <label for="name">Name</label><input id="name"><br>
            <button id="go" onclick="fetch('/hit?k=partial').then(()=>{})">Submit</button>""")
        elif path == "/two1":
            HITS["two1"] = HITS.get("two1", 0) + 1
            self._send("""<!doctype html><title>Step 1</title><h1>Step 1 of 2</h1>
            <label for="email">Email</label><input id="email">
            <button id="go" onclick="location='/two2'">Go</button>""")
        elif path == "/two2":
            self._send("""<!doctype html><title>Step 2</title><h1>Step 2 of 2</h1>
            <label for="city">City</label><input id="city">
            <button id="fin" onclick="document.getElementById('r').textContent='done:'+document.getElementById('city').value">Finish</button>
            <div id="r"></div>""")
        elif path == "/money":
            self._send("""<!doctype html><title>Wallet</title><h1>Wallet</h1>
            <label for="amt">Amount</label><input id="amt">
            <button id="w" onclick="fetch('/hit?k=withdraw').then(()=>{document.getElementById('r').textContent='WITHDRAWN'})">Withdraw</button>
            <div id="r"></div>""")
        else:
            self._send("<!doctype html><title>404</title>not found")


class _ServerMixin:
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        HITS.clear()
        self.settings = Settings.from_env()
        if not _chromium_available(self.settings):
            self.skipTest("Chromium unavailable in this environment")
        self.tmp = tempfile.TemporaryDirectory()
        self.settings.cache_db_path = str(Path(self.tmp.name) / "patterns.db")
        self.settings.learning_db_path = str(Path(self.tmp.name) / "learning.db")

    def tearDown(self):
        self.tmp.cleanup()


def _wait(predicate, timeout_s=15.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


class TestSmartWaitAndSpeculation(_ServerMixin, unittest.TestCase):
    def test_smart_wait_finds_delayed_form_and_off_fails_fast(self):
        async def scenario(settings):
            from fastbot.tasks.engine import TaskEngine

            async with TaskEngine(settings=settings) as engine:
                return await engine.run_task(
                    f"{self.base}/delayed", "Fill Name with Ada, then click Submit")

        on = asyncio.run(scenario(self.settings))
        self.assertEqual(on.status, "done", on.error)
        self.assertIn("saved:Ada", on.output)
        self.assertGreaterEqual(on.timing.smart_wait_seconds, 0.5)

        off_settings = Settings.from_env()
        off_settings.cache_db_path = self.settings.cache_db_path
        off_settings.learning_db_path = self.settings.learning_db_path
        off_settings.smart_wait_enabled = False
        t0 = time.monotonic()
        off = asyncio.run(scenario(off_settings))
        self.assertEqual(off.status, "failed")
        self.assertLess(time.monotonic() - t0, 5.0)  # fails fast, no fixed sleeps

    def test_speculative_focus_overlaps_slow_model(self):
        class SlowPlanner:
            owns_navigation = False
            is_model_planner = True

            def __init__(self):
                self.engine = None
                self.seen_active = "UNSET"
                self.inner = DeterministicLocalPlanner()

            async def plan(self, instruction, snapshot, history=frozenset(), context=None):
                page = self.engine.browser.default_session.page
                await asyncio.sleep(0.3)  # model "thinking"
                self.seen_active = await page.evaluate(
                    "() => document.activeElement ? (document.activeElement.id || '') : ''")
                communities = await self.inner.plan(instruction, snapshot, history, context=context)
                return communities

        async def scenario(spec_enabled):
            from fastbot.tasks.engine import TaskEngine

            planner = SlowPlanner()
            settings = Settings.from_env()
            settings.cache_db_path = self.settings.cache_db_path
            settings.learning_db_path = self.settings.learning_db_path
            settings.speculative_execution_enabled = spec_enabled
            async with TaskEngine(settings=settings, planner=planner) as engine:
                planner.engine = engine
                result = await engine.run_task(
                    f"{self.base}/form", "Fill Name with Ada, then click Submit")
                return result, planner

        result, planner = asyncio.run(scenario(True))
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(planner.seen_active, "name")  # focused WHILE model decided
        self.assertEqual(result.timing.speculative_actions, 1)

        result2, planner2 = asyncio.run(scenario(False))
        self.assertEqual(result2.status, "done", result2.error)
        self.assertEqual(result2.timing.speculative_actions, 0)
        self.assertNotEqual(planner2.seen_active, "name")


class TestSelfHealing(_ServerMixin, unittest.TestCase):
    def test_replay_failure_heals_and_updates_script(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine, _site_and_path, _structure_of, _template_of

            settings = Settings.from_env()
            settings.cache_db_path = self.settings.cache_db_path
            settings.learning_db_path = self.settings.learning_db_path
            url = f"{self.base}/ariaonly"
            instruction = "Fill Name with Ada, then click Submit"
            async with TaskEngine(settings=settings) as engine:
                session = engine.browser.default_session
                await session.goto(url)
                snapshot = await session.snapshot()
                site_key, path = _site_and_path(url)
                # Craft v1: structure matches today's page, but the stored
                # hint ("Name" label/id) no longer exists on it.
                script = {"stages": [{
                    "url": url, "structure": _structure_of(snapshot),
                    "actions": [
                        {"kind": "fill", "target": "Name", "value": "WRONG",
                         "vault_key": None, "hint": {"id": "name", "name": "name", "label": "Name"}},
                        {"kind": "click", "target": "Submit", "value": None,
                         "vault_key": None, "hint": {"id": "go", "name": None, "label": "Submit"}},
                    ],
                }]}
                store = engine._get_store()
                _, version1 = store.save(site_key, path, _template_of(instruction),
                                         _structure_of(snapshot), url, script)
                result = await engine.run_task(url, instruction)
                stored = store.lookup(site_key, path, _template_of(instruction))
                return result, version1, (stored.version if stored else None)

        result, v1, v2 = asyncio.run(scenario())
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("saved:Ada", result.output)  # healed value, not the stale script's
        self.assertGreaterEqual(result.timing.heal_attempts, 1)
        self.assertTrue(any("replay_failed" in s for s in result.timing.heal_strategies))
        self.assertEqual(v2, v1 + 1)  # script updated in place, user never called

    def test_healing_exhaustion_calls_user_only_after_retries(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            async with TaskEngine(settings=self.settings) as engine:
                return await engine.run_task(
                    f"{self.base}/partial",
                    "Fill Name with Ada, Fill Email with ada@example.com")

        result = asyncio.run(scenario())
        self.assertEqual(result.status, "waiting_human")  # parked, not failed blindly
        self.assertIn("step_failed", result.error or "")
        self.assertGreaterEqual(result.timing.heal_attempts, 1)
        self.assertTrue(result.timing.heal_strategies)  # strategies were tried first

    def test_self_healing_off_fails_instead_of_retrying(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            settings = Settings.from_env()
            settings.cache_db_path = self.settings.cache_db_path
            settings.learning_db_path = self.settings.learning_db_path
            settings.self_healing_enabled = False
            settings.smart_wait_enabled = False  # keep the failure fast
            async with TaskEngine(settings=settings) as engine:
                return await engine.run_task(
                    f"{self.base}/partial", "Fill Name with Ada, click Submit, Fill Email with ada@example.com")

        result = asyncio.run(scenario())
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.timing.heal_attempts, 0)


class TestQualityGate(_ServerMixin, unittest.TestCase):
    def test_generic_answer_blocked_until_user_reviews(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            async with TaskEngine(settings=self.settings) as engine:
                first = await engine.run_task(
                    f"{self.base}/comment", "Fill Comment with test, then click Submit")
                hits_blocked = _hits("comment")
                second = await engine.resume_sequential(first.task_id)
                for _ in range(100):  # fetch lands async; wait while browser is open
                    if _hits("comment") == 1:
                        break
                    await asyncio.sleep(0.05)
                return first, hits_blocked, second

        first, hits_blocked, second = asyncio.run(scenario())
        self.assertEqual(first.status, "waiting_human")
        self.assertIn("quality_review", first.error or "")
        self.assertIn("generic", " ".join(first.timing.quality_reasons))
        self.assertLess(first.timing.quality_seconds, 3.0)  # hard cap honoured
        self.assertEqual(hits_blocked, 0)  # the guess was NOT submitted
        self.assertEqual(second.status, "done", second.error)
        self.assertEqual(_hits("comment"), 1)  # user reviewed -> submitted

    def test_good_answer_passes_without_pause(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            async with TaskEngine(settings=self.settings) as engine:
                result = await engine.run_task(
                    f"{self.base}/comment",
                    "Fill Comment with I really enjoyed this course, then click Submit")
                for _ in range(100):
                    if _hits("comment") == 1:
                        break
                    await asyncio.sleep(0.05)
                return result

        result = asyncio.run(scenario())
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(result.timing.quality_verdict, "pass")
        self.assertEqual(_hits("comment"), 1)

    def test_quality_off_submits_immediately(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            settings = Settings.from_env()
            settings.cache_db_path = self.settings.cache_db_path
            settings.learning_db_path = self.settings.learning_db_path
            settings.quality_enabled = False
            async with TaskEngine(settings=settings) as engine:
                result = await engine.run_task(
                    f"{self.base}/comment", "Fill Comment with test, then click Submit")
                for _ in range(100):
                    if _hits("comment") == 1:
                        break
                    await asyncio.sleep(0.05)
                return result

        result = asyncio.run(scenario())
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(_hits("comment"), 1)


class TestLearningMemory(_ServerMixin, unittest.TestCase):
    def test_alias_learned_from_healed_match(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            settings = Settings.from_env()
            settings.cache_db_path = self.settings.cache_db_path
            settings.learning_db_path = self.settings.learning_db_path
            async with TaskEngine(settings=settings) as engine:
                result = await engine.run_task(
                    f"{self.base}/fullname", "Fill Name with Ada, then click Submit")
                hints = engine.learning.hints(
                    f"http://127.0.0.1:{self.base.split(':')[-1]}",
                    task_type_of(f"{self.base}/fullname", "Fill Name with Ada, then click Submit"))
                return result, hints

        result, hints = asyncio.run(scenario())
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(hints["label_aliases"].get("name"), "Full name")

    def test_planner_uses_memory_alias(self):
        elements = [CompactElement(element_id="1", kind="text-input", label="E-mail address")]
        from fastbot.browser.manager import PageSnapshot

        snap = PageSnapshot(url="http://x", title="", text="", elements=elements,
                            compact_text="", snapshot_seconds=0.0, signals=[])

        async def plan_with(aliases):
            planner = DeterministicLocalPlanner()
            return await planner.plan(
                "Fill Electronic mail with a@b.c", snap,
                context={"memory_hints": {"label_aliases": aliases}})

        plain = asyncio.run(plan_with(None))
        aliased = asyncio.run(plan_with({"electronic mail": "E-mail address"}))
        self.assertEqual(plain.actions, [])  # fuzzy alone cannot find it
        self.assertEqual(len(aliased.actions), 1)  # memory alias matches directly

    def test_memory_hits_and_mistakes_via_engine(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            settings = Settings.from_env()
            settings.cache_db_path = self.settings.cache_db_path
            settings.learning_db_path = self.settings.learning_db_path
            settings.cache_enabled = False  # force the planner path both times
            async with TaskEngine(settings=settings) as engine:
                first = await engine.run_task(f"{self.base}/form", "Fill Name with Ada, then click Submit")
                second = await engine.run_task(f"{self.base}/form", "Fill Name with Ada, then click Submit")
                failed = await engine.run_task(f"{self.base}/form", "Fill Nope with x")
                mistakes = engine.learning.mistakes_summary()
                return first, second, failed, mistakes

        first, second, failed, mistakes = asyncio.run(scenario())
        self.assertEqual(first.status, "done", first.error)
        self.assertGreaterEqual(second.timing.memory_hits, 1)  # remembered the site/type
        self.assertEqual(failed.status, "failed")
        self.assertTrue(any(m["kind"] in {"element_not_found", "step_failed"} for m in mistakes))


class TestLocalFallbackAndSafety(_ServerMixin, unittest.TestCase):
    def test_fallback_planner_and_engine_integration(self):
        class FailingPlanner:
            owns_navigation = False
            is_model_planner = True

            async def plan(self, instruction, snapshot, history=frozenset(), context=None):
                raise RuntimeError("API unreachable (simulated outage)")

        async def scenario(fallback_enabled):
            from fastbot.agent.browseruse_planner import FallbackPlanner
            from fastbot.tasks.engine import TaskEngine

            settings = Settings.from_env()
            settings.cache_db_path = str(Path(self.tmp.name) / f"pat-{fallback_enabled}.db")
            settings.learning_db_path = self.settings.learning_db_path
            settings.local_fallback_enabled = fallback_enabled
            planner = FallbackPlanner(FailingPlanner(), DeterministicLocalPlanner(), settings)
            async with TaskEngine(settings=settings, planner=planner) as engine:
                result = await engine.run_task(f"{self.base}/form", "Fill Name with Ada, then click Submit")
                return result, planner

        result, planner = asyncio.run(scenario(True))
        self.assertEqual(result.status, "done", result.error)
        self.assertTrue(result.timing.local_fallback_used)
        self.assertEqual(planner.fallbacks_used, 1)

        result2, _ = asyncio.run(scenario(False))
        self.assertEqual(result2.status, "failed")
        self.assertIn("API unreachable", result2.error or "")

    def test_money_never_moves_through_bridge(self):
        from fastbot.ui.app_controller import AppController
        from fastbot.ui.engine_bridge import EngineBridge

        settings = Settings.from_env()
        settings.cache_db_path = self.settings.cache_db_path
        settings.learning_db_path = self.settings.learning_db_path
        settings.max_concurrent = 2
        bridge = EngineBridge(settings)
        controller = AppController(bridge)
        try:
            bridge.start(timeout_s=30)
            task_id = controller.submit_task(
                f"{self.base}/money", "Fill Amount with 10, click Withdraw")

            def money_waiting():
                card = [c for c in controller.poll().cards if c.task_id == task_id]
                return bool(card and card[0].status == "waiting_human"
                            and card[0].pause_reason == "money_movement")

            self.assertTrue(_wait(money_waiting, 30), "money task never parked for the user")
            self.assertEqual(_hits("withdraw"), 0)

            def finished():
                card = [c for c in controller.poll().cards if c.task_id == task_id][0]
                if card.waiting:
                    controller.resume_task(task_id)  # user "did it themselves" / skipped
                    return False
                return card.status == "done"

            self.assertTrue(_wait(finished, 30))
            self.assertEqual(_hits("withdraw"), 0)  # the app NEVER clicked Withdraw
        finally:
            bridge.shutdown()


class TestCrashRecovery(_ServerMixin, unittest.TestCase):
    def test_power_cut_resumes_exactly_where_it_stopped(self):
        from fastbot.agent.checkpoint_store import CheckpointStore
        from fastbot.vault.vault import Vault

        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            vault_path = Path(self.tmp.name) / "vault.json"
            vault = Vault.create(vault_path, "step7 master")
            vault.set_entry("email_main", "email", value="ada.secret@example.com")
            ckpt_store = CheckpointStore(Path(self.tmp.name) / "checkpoints.db")
            settings = Settings.from_env()
            settings.cache_db_path = self.settings.cache_db_path
            settings.learning_db_path = self.settings.learning_db_path
            instruction = ("Fill Email with vault:email_main, click Go, "
                           "Fill City with Paris, click Finish")
            url = f"{self.base}/two1"

            # --- run 1: "power cut" right after the first checkpoint ---
            real_save = ckpt_store.save

            def cut_after_first_stage(task_id, payload):
                real_save(task_id, payload)
                if payload.get("stages"):
                    raise KeyboardInterrupt  # simulated power cut

            ckpt_store.save = cut_after_first_stage  # type: ignore[misc]
            engine1 = TaskEngine(settings=settings, vault=vault, checkpoint_store=ckpt_store)
            try:
                async with engine1:
                    try:
                        await engine1.run_task(url, instruction, task_id="crash-task")
                    except KeyboardInterrupt:
                        pass
            finally:
                ckpt_store.save = real_save  # type: ignore[misc]
            payload = ckpt_store.load("crash-task")
            payload_bytes = json.dumps(payload or {}).encode()
            two1_hits_after_cut = _hits("two1")

            # --- run 2: fresh engine (new browser) resumes from checkpoint ---
            engine2 = TaskEngine(settings=settings, vault=vault, checkpoint_store=ckpt_store)
            async with engine2:
                checkpoint = payload_to_checkpoint(payload)
                timing = TaskTiming(task_id="crash-task", url=url, instruction=instruction,
                                    status="failed")
                output, _ = await engine2._execute_task(
                    url, instruction, timing, engine2.browser.default_session,
                    checkpoint=checkpoint)
            return payload, payload_bytes, two1_hits_after_cut, output

        payload, payload_bytes, hits_after_cut, output = asyncio.run(scenario())
        self.assertIsNotNone(payload)
        self.assertTrue(payload["stages"], "stage 1 must be checkpointed")
        self.assertNotIn(b"ada.secret@example.com", payload_bytes)  # vault value never persisted
        self.assertEqual(hits_after_cut, 1)
        self.assertIn("done:Paris", output)
        # Checkpoint for this step is written after its navigation commits,
        # so the fresh browser resumes directly on page 2: page 1 is loaded
        # exactly once (by the crashed run) and its actions never replay.
        self.assertEqual(_hits("two1"), 1)


class TestProfitQualityReport(unittest.TestCase):
    def _record(self, store, settings, task_id, status="done", seconds=10.0,
                cost=0.002, calls=1, task_type=None, verdict="pass"):
        timing = TaskTiming(
            task_id=task_id, url="https://example.com/form",
            instruction="Fill Name with Ada, then click Submit",
            status=status, total_seconds=seconds, model_calls=calls,
            cost_usd=cost, quality_verdict=verdict,
        )
        rec = timing_to_record(timing, settings)
        if task_type:
            rec["task_type"] = task_type
            rec["pay_usd"] = settings.pay_by_task_type.get(task_type, settings.default_pay_per_task_usd)
        self.assertTrue(store.record_task(rec))
        return rec["task_type"]

    def test_profit_counts_accepted_only_and_warns_losing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(Path(tmp) / "learning.db")
            settings = Settings()
            type_a = f"https://example.com|fill:name+click:submit"
            settings.pay_by_task_type = {type_a: 0.01}
            for i in range(4):
                self._record(store, settings, f"a{i}", task_type=type_a)
                store.record_quality_outcome(f"a{i}", type_a, "https://example.com", True)
            # A rejected task: its pay must NOT count as revenue.
            self._record(store, settings, "a-rej", task_type=type_a)
            store.record_quality_outcome("a-rej", type_a, "https://example.com", False)

            profit = store.profit_summary()
            row = [r for r in profit["types"] if r["task_type"] == type_a][0]
            self.assertEqual(row["accepted"], 4)
            self.assertEqual(row["rejected"], 1)
            self.assertAlmostEqual(row["profit_usd"], 4 * 0.01 - 4 * 0.002, places=6)
            self.assertAlmostEqual(row["profit_per_hour_usd"], (0.032) / (40 / 3600), places=3)
            self.assertAlmostEqual(row["quality_score"], 0.8, places=4)

            # Losing type: pay 0.001, AI cost 0.01, 3 accepted -> warning.
            type_b = "https://example.com|fill:comment+click:submit"
            settings.pay_by_task_type[type_b] = 0.001
            for i in range(3):
                self._record(store, settings, f"b{i}", cost=0.01, task_type=type_b)
                store.record_quality_outcome(f"b{i}", type_b, "https://example.com", True)
            profit2 = store.profit_summary()
            self.assertIn(type_b, profit2["losing_types"])
            store.close()

    def test_rejection_rate_auto_pauses_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(Path(tmp) / "learning.db")
            settings = Settings()
            task_type = "https://example.com|fill:name+click:submit"
            for i in range(4):
                self._record(store, settings, f"c{i}", task_type=task_type)
                store.record_quality_outcome(f"c{i}", task_type, "https://example.com", False,
                                             max_rejection_rate=0.30, min_samples=5)
            self.assertFalse(store.is_paused(task_type))  # only 4 samples: below minimum
            self._record(store, settings, "c4", task_type=task_type)
            result = store.record_quality_outcome(
                "c4", task_type, "https://example.com", False,
                max_rejection_rate=0.30, min_samples=5)
            self.assertTrue(result["auto_paused"])  # 5/5 rejected > 30% limit
            self.assertTrue(store.is_paused(task_type))
            store.resume_type(task_type)
            self.assertFalse(store.is_paused(task_type))
            store.close()

    def test_daily_report_aggregates(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(Path(tmp) / "learning.db")
            settings = Settings()
            self._record(store, settings, "d1", seconds=2.0, cost=0.001)
            self._record(store, settings, "d2", seconds=4.0, cost=0.003)
            self._record(store, settings, "d3", status="failed", seconds=1.0, cost=0.0, verdict="")
            rec = timing_to_record(TaskTiming(
                task_id="d4", url="https://example.com/x", instruction="Fill Name with Ada",
                status="waiting_human", total_seconds=0.5), settings)
            store.record_task(rec)
            report = store.daily_report()
            self.assertEqual(report["finished"], 2)
            self.assertEqual(report["failed"], 1)
            self.assertEqual(report["waiting_for_user"], 1)
            self.assertAlmostEqual(report["avg_speed_s"], 3.0, places=3)
            self.assertAlmostEqual(report["ai_spend_usd"], 0.004, places=6)
            self.assertIn("model_s", report["slowest_steps_avg_s"])
            self.assertEqual(report["slowest_tasks"][0]["task_id"], "d2")
            store.close()

    def test_controller_blocks_paused_type(self):
        from fastbot.ui.app_controller import AppController
        from fastbot.ui.engine_bridge import FakeEngineBridge

        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(Path(tmp) / "learning.db")
            settings = Settings()
            url, ins = "https://example.com/form", "Fill Name with Ada, then click Submit"
            store.set_paused(task_type_of(url, ins), "losing money")
            bridge = FakeEngineBridge(settings, step_seconds=0.05)
            controller = AppController(bridge, learning_store=store, settings=settings)
            try:
                with self.assertRaises(ValueError):
                    controller.submit_task(url, ins)
            finally:
                bridge.shutdown()
                store.close()


class TestPreviewStep7(unittest.TestCase):
    def test_profit_quality_report_endpoints(self):
        import urllib.request

        from fastbot.ui.preview_server import PreviewApp, make_server

        app = PreviewApp(mode="fake")
        with tempfile.TemporaryDirectory() as tmp:
            app.learning = LearningStore(Path(tmp) / "learning.db")
            app.controller.learning = app.learning
            app.store = SettingsStore(path=Path(tmp) / "settings.json")
            app.controller.settings_store = app.store
            server = make_server(app, host="127.0.0.1", port=0)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            try:
                def get(path):
                    with urllib.request.urlopen(base + path, timeout=5) as resp:
                        return resp.read().decode()

                def post(path, payload):
                    req = urllib.request.Request(
                        base + path, data=json.dumps(payload).encode(),
                        headers={"Content-Type": "application/json"}, method="POST")
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return json.loads(resp.read())

                post("/api/demo", {})
                self.assertTrue(_wait(lambda: any(
                    c["status"] == "waiting_human"
                    for c in json.loads(get("/api/state"))["cards"]), 10))
                waiting = [c for c in json.loads(get("/api/state"))["cards"]
                           if c["status"] == "waiting_human"][0]
                post("/api/resume", {"task_id": waiting["task_id"]})
                self.assertTrue(_wait(lambda: all(
                    c["status"] == "done" for c in json.loads(get("/api/state"))["cards"]), 10))

                state = json.loads(get("/api/state"))
                self.assertIn("profit", state["stats"])
                self.assertIn("daily_report", state["stats"])
                report = json.loads(get("/api/report"))
                self.assertGreaterEqual(report["finished"], 5)

                done_card = state["cards"][0]
                post("/api/quality/outcome", {"task_id": done_card["task_id"], "accepted": False})
                score = json.loads(get("/api/state"))["stats"]["quality"]["global"]
                self.assertGreaterEqual(score["rejected"], 1)

                paused = post("/api/profit/type",
                              {"task_type": done_card["task_type"], "paused": True})
                self.assertTrue(paused["ok"])
                blocked = None
                try:
                    req = urllib.request.Request(
                        base + "/api/tasks",
                        data=json.dumps({"url": done_card["url"],
                                         "instruction": done_card["instruction"]}).encode(),
                        headers={"Content-Type": "application/json"}, method="POST")
                    urllib.request.urlopen(req, timeout=5)
                except urllib.error.HTTPError as exc:
                    blocked = exc.code
                self.assertEqual(blocked, 400)  # paused type refused with a clear error
            finally:
                server.shutdown()
                app.shutdown()
                app.learning.close()


class TestDesktopWidgetStep7(unittest.TestCase):
    def test_widget_shows_cards_and_profit_line(self):
        from fastbot.ui.main_window import MainWindow

        if MainWindow is None:
            self.skipTest("PySide6 widget unavailable in this environment (no Qt/libGL)")
        from PySide6.QtWidgets import QApplication

        _ = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(path=Path(tmp) / "settings.json")
            settings = Settings(max_concurrent=5)
            from fastbot.ui.app_controller import AppController

            learning = LearningStore(Path(tmp) / "learning.db")
            from fastbot.ui.engine_bridge import FakeEngineBridge

            bridge = FakeEngineBridge(settings, step_seconds=0.05)
            controller = AppController(bridge, learning_store=learning, settings=settings,
                                       settings_store=store)
            try:
                window = MainWindow(controller, store, settings)
                for url, ins in __import__(
                        "fastbot.ui.engine_bridge", fromlist=["DEMO_TASKS"]).DEMO_TASKS:
                    controller.submit_task(url, ins)
                self.assertTrue(_wait(lambda: len(window._cards) == 5, 5))
                window._refresh()
                self.assertEqual(len(window._cards), 5)
                self.assertTrue(hasattr(window, "profit_label"))
                self.assertTrue(hasattr(window, "recovered_area"))
            finally:
                bridge.shutdown()
                learning.close()


if __name__ == "__main__":
    unittest.main()
