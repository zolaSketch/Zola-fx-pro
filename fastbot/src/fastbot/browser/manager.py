"""Persistent browser (speed rules 2+5): started once, contexts pooled.

One Playwright process for the whole session. Sequential work uses the
default session (one context/page, reused — Steps 1–3 behaviour). Parallel
work (Step 4 queue) calls :meth:`PersistentBrowser.new_session` to get an
isolated context+page per task, up to the configured concurrency; closing
a session closes only its context.

Step 2 additions: single-evaluate compact page snapshots (page_reader)
and resource blocking for images/fonts/media plus known ad/tracker hosts.
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from fastbot.browser.page_reader import (
    READ_TEXT_JS,
    SNAPSHOT_JS,
    CompactElement,
    PageSnapshot,
    build_compact_text,
)
from fastbot.config import Settings, sandbox_library_env

__all__ = ["PersistentBrowser", "PageSession", "PageSnapshot", "CompactElement", "should_block"]

_BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}
# Host substrings that mark ads/trackers regardless of resource type.
# Deliberately conservative: functional scripts are never blocked by type,
# only by these recognisably non-functional hosts.
_TRACKER_HOST_MARKERS = (
    "doubleclick.net",
    "googlesyndication.com",
    "google-analytics.com",
    "googletagmanager.com",
    "adsystem",
    "adservice",
    "amazon-adsystem",
    "facebook.net/tr",
    "hotjar.com",
    "clarity.ms",
    "mixpanel.com",
    "segment.io",
    "segment.com",
    "fullstory.com",
    "scorecardresearch",
    "quantserve",
    "outbrain.com",
    "taboola.com",
    "/pixel",
    "tracking.",
    "tracker.",
    "ads.",
)


def should_block(url: str, resource_type: str) -> bool:
    """Pure predicate (unit-testable): block heavy types + ad/tracker hosts."""
    if resource_type in _BLOCKED_RESOURCE_TYPES:
        return True
    lowered = url.lower()
    return any(marker in lowered for marker in _TRACKER_HOST_MARKERS)


class PageSession:
    """One isolated browser context + page — the unit of parallel work."""

    def __init__(self, context: BrowserContext, page: Page, settings: Settings, owned: bool = True):
        self.context = context
        self.page = page
        self.settings = settings
        self._owned = owned  # default session is closed with the browser, not per-task
        self.closed = False

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._owned:
            await self.context.close()

    async def reset(self) -> None:
        """Cheap state clearing between pooled tasks sharing this session.

        No navigation: the next task's goto replaces the page anyway.
        Measured ~free vs goto('about:blank')+clear_cookies (~30% slower
        pooled throughput in Step-4 bisect diagnostics).
        """
        try:
            await self.page.evaluate(
                "() => { try { localStorage.clear(); } catch (e) {} try { sessionStorage.clear(); } catch (e) {} }"
            )
        except Exception:
            pass
        try:
            await self.context.clear_cookies()
        except Exception:
            pass

    async def goto(self, url: str) -> float:
        started = time.perf_counter()
        # "domcontentloaded" by default (Step-8 audit: ~15% faster than
        # "load" locally, more on real pages); smart-wait covers elements
        # that render after DCL. Never "networkidle" (25x slower, Step 1).
        await self.page.goto(url, wait_until=self.settings.navigation_wait_until,
                             timeout=self.settings.navigation_timeout_ms)
        return time.perf_counter() - started

    async def wait_for_load(self) -> float:
        started = time.perf_counter()
        try:
            await self.page.wait_for_load_state(self.settings.navigation_wait_until,
                                                timeout=self.settings.navigation_timeout_ms)
        except Exception:
            pass
        return time.perf_counter() - started

    async def wait_for_navigation(self, from_url: str) -> float:
        """Smart wait (Step 7): block on the exact navigation EVENT, never
        a fixed sleep or polling loop.

        ``wait_for_url`` resolves the instant the URL actually changes;
        ``wait_for_load_state`` then waits for that page's load event.
        If nothing navigates (e.g. a panel opened), the URL wait times
        out after 3 s and the snapshot describes the current page.
        """
        started = time.perf_counter()
        try:
            # Exact navigation EVENT (no polling, no rAF): resolves the
            # moment the main frame navigates to a different URL.
            await self.page.wait_for_event(
                "framenavigated",
                predicate=lambda frame: frame.parent_frame is None and frame.url != from_url,
                timeout=3_000,
            )
        except Exception:
            pass  # no navigation happened; fall through to the load wait
        await self.wait_for_load()
        return time.perf_counter() - started

    async def wait_for_first_interactive(self, timeout_ms: int | None = None) -> float:
        """Smart wait: block until the first form control actually exists
        (event-driven ``wait_for_selector``), e.g. on slow JS-rendered
        pages. Returns seconds waited (0.0 on timeout)."""
        started = time.perf_counter()
        try:
            await self.page.wait_for_selector(
                "input, textarea, select, button, a[href]",
                state="visible",
                timeout=timeout_ms or self.settings.smart_wait_timeout_ms,
            )
            return time.perf_counter() - started
        except Exception:
            return time.perf_counter() - started

    async def wait_for_form_control(self, timeout_ms: int = 2000) -> float:
        """Smart wait (real-world fix): block until the first VISIBLE form
        control exists. JS-rendered pages often show header/nav elements
        at DOMContentLoaded but render the actual form hundreds of ms
        later; without this wait the planner burns a whole model round
        on an incomplete page. Event-driven (wait_for_selector), never
        a fixed sleep; on timeout returns the elapsed seconds anyway."""
        started = time.perf_counter()
        try:
            await self.page.wait_for_selector(
                "input:not([type=hidden]):not([disabled]), "
                "textarea:not([disabled]), select:not([disabled])",
                state="visible", timeout=timeout_ms,
            )
        except Exception:
            pass
        return time.perf_counter() - started

    async def focus_first_empty_field(self) -> str | None:
        """Speculative execution helper (Step 7): focus the first empty
        visible field and return its label/id — one evaluate, ~ms, run
        WHILE the model is deciding so the likely next step is pre-staged."""
        try:
            result = await self.page.evaluate(
                """() => {
                  const fields = Array.from(document.querySelectorAll(
                    'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea, select'));
                  for (const el of fields) {
                    const visible = el.offsetParent !== null || el.getClientRects().length;
                    if (!visible) continue;
                    const val = (el.value || '').trim();
                    if (val) continue;
                    el.focus();
                    if (el.select) { try { el.select(); } catch (e) {} }
                    const lab = el.getAttribute('aria-label') || el.name || el.id || el.placeholder || el.tagName;
                    return String(lab);
                  }
                  return null;
                }"""
            )
            return str(result) if result else None
        except Exception:
            return None

    async def snapshot(self) -> PageSnapshot:
        """ONE evaluate: compact numbered element list + short text excerpt."""
        started = time.perf_counter()
        try:
            data = await self.page.evaluate(SNAPSHOT_JS)
        except Exception:
            data = {"title": "", "text": "", "elements": [], "signals": []}
        elements = [
            CompactElement(
                element_id=str(item.get("id", "")),
                kind=str(item.get("kind", "")),
                label=str(item.get("label", "")),
                value=item.get("value"),
                html_id=item.get("htmlId"),
                name=item.get("name"),
            )
            for item in data.get("elements", [])
        ]
        title = str(data.get("title", ""))
        return PageSnapshot(
            url=self.page.url,
            title=title,
            text=str(data.get("text", "")),
            elements=elements,
            compact_text=build_compact_text(title, self.page.url, elements),
            snapshot_seconds=time.perf_counter() - started,
            signals=list(data.get("signals", [])),
        )

    async def read_text(self, max_chars: int = 2000) -> str:
        try:
            text = await self.page.evaluate(READ_TEXT_JS)
            return str(text)[:max_chars]
        except Exception:
            return ""

    async def screenshot(self) -> bytes:
        """Diagnostic ONLY (benchmark). The engine never screenshots by
        default: speed rule 1 is text/elements first, screenshots last resort."""
        return await self.page.screenshot(type="png")


class PersistentBrowser:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._playwright = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self.default_session: PageSession | None = None
        self.startup_seconds: float = 0.0
        self.sessions_created: int = 0

    async def _make_session(self, owned: bool) -> PageSession:
        context = await self.browser.new_context()
        if self.settings.block_heavy_resources:
            await context.route("**/*", self._route_handler)
        page = await context.new_page()
        page.set_default_timeout(self.settings.action_timeout_ms)
        page.set_default_navigation_timeout(self.settings.navigation_timeout_ms)
        self.sessions_created += 1
        return PageSession(context, page, self.settings, owned=owned)

    async def new_session(self) -> PageSession:
        """Fresh isolated context+page for one parallel task (Step 4)."""
        if self.browser is None:
            raise RuntimeError("browser not started")
        return await self._make_session(owned=True)

    async def start(self) -> "PersistentBrowser":
        started = time.perf_counter()
        self._playwright = await async_playwright().start()
        args = ["--disable-dev-shm-usage"]
        if self.settings.no_sandbox:
            args.append("--no-sandbox")
        launch_kwargs: dict = {"headless": self.settings.headless, "args": args}
        if self.settings.chromium_path:
            launch_kwargs["executable_path"] = self.settings.chromium_path
            extra_env = sandbox_library_env(Path(self.settings.chromium_path))
            if extra_env:
                launch_kwargs["env"] = {**os.environ, **extra_env}
        self.browser = await self._playwright.chromium.launch(**launch_kwargs)
        self.default_session = await self._make_session(owned=False)
        self.context = self.default_session.context
        self.page = self.default_session.page
        self.startup_seconds = time.perf_counter() - started
        return self

    async def _route_handler(self, route) -> None:
        request = route.request
        if should_block(request.url, request.resource_type):
            await route.abort()
        else:
            await route.continue_()

    async def close(self) -> None:
        if self.browser is not None:
            await self.browser.close()
            self.browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None
        self.context = None
        self.page = None
        self.default_session = None

    async def __aenter__(self) -> "PersistentBrowser":
        return await self.start()

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # -- default-session delegates (Steps 1–3 compatibility) ----------------

    async def goto(self, url: str) -> float:
        return await self.default_session.goto(url)

    async def wait_for_load(self) -> float:
        return await self.default_session.wait_for_load()

    async def wait_for_navigation(self, from_url: str) -> float:
        return await self.default_session.wait_for_navigation(from_url)

    async def snapshot(self) -> PageSnapshot:
        return await self.default_session.snapshot()

    async def read_text(self, max_chars: int = 2000) -> str:
        return await self.default_session.read_text(max_chars)

    async def screenshot(self) -> bytes:
        return await self.default_session.screenshot()
