"""Step-4 tests: rate limiter/router/retry, parallel queue, human waits.

Run:  fastbot/.venv/bin/python -m unittest discover -s fastbot/tests -v
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastbot.agent.guardrails import is_money_text, money_click_guard, snapshot_guard  # noqa: E402
from fastbot.agent.planner import Action  # noqa: E402
from fastbot.agent.providers import (  # noqa: E402
    ModelRouter,
    ProviderPool,
    ProviderSpec,
    RateLimitError,
    SharedRateLimiter,
    call_with_rate_retry,
)
from fastbot.browser.page_reader import PageSnapshot  # noqa: E402
from fastbot.config import Settings  # noqa: E402

try:
    from test_step1 import _chromium_available  # noqa: E402
except ImportError:  # pragma: no cover
    _chromium_available = lambda settings: False  # type: ignore


class TestProviders(unittest.TestCase):
    def test_limiter_spaces_calls_per_provider(self):
        async def scenario():
            limiter = SharedRateLimiter(per_minute=600)  # 0.1s spacing
            t0 = time.monotonic()
            await limiter.acquire("a")
            await limiter.acquire("a")
            await limiter.acquire("a")
            elapsed = time.monotonic() - t0
            other0 = time.monotonic()
            await limiter.acquire("b")  # different provider: immediate
            return elapsed, time.monotonic() - other0

        elapsed, other = asyncio.run(scenario())
        self.assertGreaterEqual(elapsed, 0.19)  # 2 spacings of 0.1s
        self.assertLess(other, 0.05)

    def test_pool_spreads_and_prefers_free_provider(self):
        async def scenario():
            limiter = SharedRateLimiter(per_minute=600)
            pool = ProviderPool([ProviderSpec("a"), ProviderSpec("b")])
            names = [pool.next_provider(limiter).name for _ in range(4)]
            await limiter.acquire("a")  # a busy for 0.1s now
            preferred = pool.next_provider(limiter).name
            return names, preferred

        names, preferred = asyncio.run(scenario())
        self.assertEqual(names, ["a", "b", "a", "b"])
        self.assertEqual(preferred, "b")

    def test_router_cheap_simple_smart_on_failure_or_confusion(self):
        router = ModelRouter()
        self.assertEqual(router.decide({"elements_count": 5, "round": 0}).tier, "cheap")
        self.assertEqual(router.decide({"elements_count": 5, "previous_failed": True}).tier, "smart")
        self.assertEqual(router.decide({"elements_count": 0}).tier, "smart")
        self.assertEqual(router.decide({"elements_count": 500}).tier, "smart")
        self.assertEqual(router.decide({"elements_count": 5, "round": 3}).tier, "smart")

    def test_retry_switches_provider_on_rate_limit(self):
        async def scenario():
            pool = ProviderPool([ProviderSpec("p1"), ProviderSpec("p2")])
            limiter = SharedRateLimiter(per_minute=6000)
            attempts: list[str] = []
            sleeps: list[float] = []

            async def fake_sleep(seconds: float) -> None:
                sleeps.append(seconds)

            async def fn(spec: ProviderSpec) -> str:
                attempts.append(spec.name)
                if spec.name == "p1":
                    raise RateLimitError("429 too many requests")
                return f"ok-{spec.name}"

            result = await call_with_rate_retry(
                fn, pool, limiter, max_retries=3, backoff_base_s=0.5, sleep=fake_sleep
            )
            return result, attempts, sleeps

        result, attempts, sleeps = asyncio.run(scenario())
        self.assertEqual(result, "ok-p2")
        self.assertEqual(attempts, ["p1", "p2"])  # spread across keys
        self.assertEqual(sleeps, [0.5])  # short wait before retry

    def test_non_rate_limit_error_not_retried(self):
        async def scenario():
            pool = ProviderPool([ProviderSpec("p1"), ProviderSpec("p2")])
            limiter = SharedRateLimiter(per_minute=6000)
            attempts: list[str] = []

            async def fn(spec: ProviderSpec) -> str:
                attempts.append(spec.name)
                raise ValueError("boom")

            with self.assertRaises(ValueError):
                await call_with_rate_retry(fn, pool, limiter)
            return attempts

        self.assertEqual(asyncio.run(scenario()), ["p1"])


class TestGuardrails(unittest.TestCase):
    def test_money_text_detection(self):
        self.assertTrue(is_money_text("Click Withdraw"))
        self.assertTrue(is_money_text("make a deposit"))
        self.assertFalse(is_money_text("Fill Name and click Submit"))

    def test_snapshot_and_click_guards_respect_acks(self):
        snap = PageSnapshot(url="http://x", title="", text="", signals=["captcha-iframe"])
        self.assertEqual(snapshot_guard(snap, set())[0], "signal:captcha-iframe")
        self.assertIsNone(snapshot_guard(snap, {"signal:captcha-iframe"}))
        actions = [Action("fill", "Name", "Ada"), Action("click", "Withdraw"), Action("click", "Submit")]
        key, idx, _ = money_click_guard(actions, set())
        self.assertEqual((key, idx), ("money:withdraw", 1))
        self.assertIsNone(money_click_guard(actions, {"money:withdraw"}))


def _form_page(result_prefix: str = "Received") -> str:
    return f"""<!doctype html><title>F</title><h1>Form</h1>
<form id="f"><label for="name">Name</label><input id="name" name="name"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {{
  e.preventDefault();
  document.getElementById('result').textContent =
    '{result_prefix}: ' + document.getElementById('name').value;
}});</script>"""


_CAPTCHA_PAGE = """<!doctype html><title>Verify</title><h1>Verify</h1>
<div class="captcha"><iframe src="/recaptcha/anchor"></iframe><span>I'm not a robot</span></div>
<form id="f"><label for="name">Name</label><input id="name" name="name"><br>
<button type="submit">Submit</button></form><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  document.getElementById('result').textContent =
    'Received: ' + document.getElementById('name').value;
});</script>"""

_BANK_PAGE = """<!doctype html><title>Bank</title><h1>Bank</h1>
<form id="f"><label for="name">Name</label><input id="name" name="name"><br>
<button type="submit">Submit</button></form>
<button id="wd">Withdraw</button><div id="result"></div>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault();
  document.getElementById('result').textContent =
    'Received: ' + document.getElementById('name').value;
});</script>"""


class _Handler(BaseHTTPRequestHandler):
    pages: dict[str, str] = {}

    def do_GET(self):
        delay = 0.25 if self.path.startswith("/slow") else 0.0
        if delay:
            time.sleep(delay)
        body = self.pages.get(self.path)
        if body is None and self.path.startswith("/slow"):
            body = _form_page()
        if body is None:
            self.send_response(404); self.end_headers(); return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def _server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@unittest.skipUnless(_chromium_available(Settings.from_env()), "no Chromium binary available")
class TestQueueParallelAndHuman(unittest.TestCase):
    def test_five_slots_setting_and_isolation(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine
            from fastbot.tasks.queue import TaskQueue

            _Handler.pages = {f"/f{i}": _form_page() for i in range(9)}
            server, base = _server()
            settings = Settings.from_env()
            settings.cache_db_path = ":memory:"
            settings.max_concurrent = 3
            try:
                async with TaskEngine(settings=settings) as engine:
                    queue = TaskQueue(engine)  # max_concurrent from settings
                    handles = [
                        queue.submit(f"{base}/f{i}", f"Fill Name with User{i}, then click Submit.")
                        for i in range(9)
                    ]
                    results = await queue.wait_all()
                    stats = queue.stats()
                    await queue.shutdown()
                    return handles, results, stats
            finally:
                server.shutdown()

        handles, results, stats = asyncio.run(scenario())
        self.assertEqual(len(results), 9)
        self.assertTrue(all(h.ok for h in handles))
        for i, handle in enumerate(handles):
            self.assertIn(f"Received: User{i}", handle.result.output)
        self.assertEqual(stats["max_concurrent"], 3)
        self.assertEqual(stats["peak_concurrent"], 3)
        self.assertEqual(stats["completed"], 9)

    def test_captcha_pauses_frees_slot_and_resumes(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine
            from fastbot.tasks.queue import TaskQueue

            _Handler.pages = {
                "/captcha": _CAPTCHA_PAGE,
                "/n1": _form_page(),
                "/n2": _form_page(),
            }
            server, base = _server()
            settings = Settings.from_env()
            settings.cache_db_path = ":memory:"
            settings.max_concurrent = 2
            try:
                async with TaskEngine(settings=settings) as engine:
                    queue = TaskQueue(engine)
                    captcha = queue.submit(
                        f"{base}/captcha", "Fill Name with Ada, then click Submit.", task_id="cap1"
                    )
                    normals = [
                        queue.submit(f"{base}/n{i}", f"Fill Name with User{i}, then click Submit.")
                        for i in (1, 2)
                    ]
                    # Other tasks finish while the captcha task waits.
                    await queue.wait_all(include_human=False)
                    mid_status = captcha.status
                    mid_wait = queue.human_wait_list()
                    # User solves the check in the retained page.
                    await captcha.session.page.evaluate(
                        "() => document.querySelector('.captcha')?.remove()"
                    )
                    await queue.resume_human("cap1")
                    await queue.wait_all(include_human=True)
                    stats = queue.stats()
                    await queue.shutdown()
                    return captcha, normals, mid_status, mid_wait, stats
            finally:
                server.shutdown()

        captcha, normals, mid_status, mid_wait, stats = asyncio.run(scenario())
        self.assertEqual(mid_status, "waiting_human")
        self.assertEqual([w["task_id"] for w in mid_wait], ["cap1"])
        self.assertTrue(all(h.ok for h in normals))
        self.assertTrue(captcha.ok, captcha.result.error if captcha.result else captcha.status)
        self.assertIn("Received: Ada", captcha.result.output)
        self.assertEqual(stats["paused"], 1)
        self.assertEqual(stats["resumed"], 1)
        self.assertEqual(stats["completed"], 3)

    def test_money_task_pauses_twice_and_never_clicks_withdraw(self):
        async def scenario():
            from fastbot.tasks.engine import TaskEngine

            _Handler.pages = {"/bank": _BANK_PAGE}
            server, base = _server()
            settings = Settings.from_env()
            settings.cache_db_path = ":memory:"
            try:
                async with TaskEngine(settings=settings) as engine:
                    first = await engine.run_task(
                        f"{base}/bank",
                        "Fill Name with Ada, Click Withdraw, then click Submit.",
                        task_id="money1",
                    )
                    filled = await engine.browser.page.input_value("#name")
                    # User acknowledges the money instruction -> plans, then
                    # pauses again right before the Withdraw click.
                    second = await engine.resume_sequential("money1")
                    filled2 = await engine.browser.page.input_value("#name")
                    # User performs the withdrawal manually (button gone).
                    await engine.browser.page.evaluate(
                        "() => document.getElementById('wd')?.remove()"
                    )
                    third = await engine.resume_sequential("money1")
                    return first, second, third, filled, filled2
            finally:
                server.shutdown()

        first, second, third, filled, filled2 = asyncio.run(scenario())
        self.assertEqual(first.status, "waiting_human")
        self.assertEqual(second.status, "waiting_human")  # paused before Withdraw click
        self.assertEqual(filled, "")  # nothing executed before instruction ack
        self.assertEqual(filled2, "Ada")  # benign prefix (fill) ran, click did not
        self.assertEqual(third.status, "done")
        self.assertIn("Received: Ada", third.output)


if __name__ == "__main__":
    unittest.main()
