"""AI provider plumbing (Step 4): shared rate limiter, key pool, model router.

- ``SharedRateLimiter``: one limiter shared by ALL tasks (per-provider
  minimum spacing between calls). Reserving a slot is atomic, so parallel
  tasks queue for future slots instead of stampeding a provider.
- ``ProviderPool``: multiple providers/API keys; each call picks the
  provider whose limiter frees soonest (ties rotate), spreading load.
- ``ModelRouter``: cheap/fast model for simple steps; smarter model only
  when the previous step failed or the page looks confusing (no/too many
  elements, repeated rounds).
- ``call_with_rate_retry``: automatic retry on rate-limit errors with
  short exponential waits, switching provider per attempt.

Everything here is provider-agnostic and unit-tested with fakes; the
Browser Use planner consumes it for real cloud/local models. The local
deterministic planner makes no provider calls, so it bypasses limiting.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


class RateLimitError(Exception):
    """Provider throttled the call (HTTP 429 / quota)."""


def is_rate_limit_error(exc: BaseException) -> bool:
    status = getattr(exc, "status", None) or getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status == 429 or str(status) == "429":
        return True
    if isinstance(exc, RateLimitError):
        return True
    message = str(exc).lower()
    return "429" in message or "rate limit" in message or "too many requests" in message or "quota" in message


@dataclass
class ProviderSpec:
    name: str
    cheap_model: str | None = None
    smart_model: str | None = None
    api_key: str | None = None  # never logged

    def model_for(self, tier: str) -> str | None:
        return self.smart_model if tier == "smart" else (self.cheap_model or self.smart_model)


class SharedRateLimiter:
    """Per-provider minimum-spacing limiter, shared across all tasks."""

    def __init__(self, per_minute: int = 60) -> None:
        self.default_per_minute = max(1, int(per_minute))
        self._intervals: dict[str, float] = {}
        self._next_free: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self.acquired = 0

    def _interval(self, provider_name: str) -> float:
        return self._intervals.get(provider_name, 60.0 / self.default_per_minute)

    def set_rate(self, provider_name: str, per_minute: int) -> None:
        """Per-provider override (shared default still applies to others)."""
        self._intervals[provider_name] = 60.0 / max(1, int(per_minute))

    async def acquire(self, provider_name: str) -> float:
        """Reserve the earliest slot >= now for this provider; wait for it."""
        async with self._lock:
            now = time.monotonic()
            scheduled = max(now, self._next_free.get(provider_name, now))
            self._next_free[provider_name] = scheduled + self._interval(provider_name)
            self.acquired += 1
        wait = scheduled - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        return wait

    def available_in(self, provider_name: str) -> float:
        return max(0.0, self._next_free.get(provider_name, 0.0) - time.monotonic())


@dataclass
class ProviderPool:
    providers: list[ProviderSpec] = field(default_factory=list)
    _cursor: int = 0

    def next_provider(self, limiter: SharedRateLimiter, exclude: frozenset[str] = frozenset()) -> ProviderSpec:
        """Provider freeing soonest (round-robin tie-break), minus exclusions."""
        candidates = [p for p in self.providers if p.name not in exclude] or list(self.providers)
        if not candidates:
            raise ValueError("provider pool is empty")
        best: ProviderSpec | None = None
        best_wait = float("inf")
        for offset in range(len(candidates)):
            spec = candidates[(self._cursor + offset) % len(candidates)]
            wait = limiter.available_in(spec.name)
            if wait < best_wait:
                best, best_wait = spec, wait
                if wait == 0.0:
                    break
        assert best is not None
        self._cursor = (self.providers.index(best) + 1) % len(self.providers)
        return best


@dataclass
class RouteDecision:
    tier: str  # "cheap" | "smart"
    reason: str


class ModelRouter:
    """Cheap/fast for simple steps; smart only on failure/confusion."""

    def __init__(self, max_simple_elements: int = 25, max_simple_round: int = 1) -> None:
        self.max_simple_elements = max_simple_elements
        self.max_simple_round = max_simple_round

    def decide(self, context: dict | None) -> RouteDecision:
        ctx = context or {}
        if ctx.get("previous_failed"):
            return RouteDecision("smart", "previous step failed")
        elements = ctx.get("elements_count")
        if elements is not None:
            if elements == 0:
                return RouteDecision("smart", "no elements parsed (confusing page)")
            if elements > self.max_simple_elements:
                return RouteDecision("smart", f"many elements ({elements})")
        if int(ctx.get("round", 0)) > self.max_simple_round:
            return RouteDecision("smart", "repeated rounds without finishing")
        return RouteDecision("cheap", "simple step")


async def call_with_rate_retry(
    fn: Callable[[ProviderSpec], Awaitable[T]],
    pool: ProviderPool,
    limiter: SharedRateLimiter,
    *,
    max_retries: int = 3,
    backoff_base_s: float = 0.5,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """Call fn(provider) with limiter + retry/switch-provider on 429s."""
    tried: set[str] = set()
    last_exc: BaseException | None = None
    for attempt in range(max_retries + 1):
        spec = pool.next_provider(limiter, exclude=frozenset(tried))
        tried.add(spec.name)
        await limiter.acquire(spec.name)
        try:
            return await fn(spec)
        except Exception as exc:
            last_exc = exc
            if not is_rate_limit_error(exc) or attempt >= max_retries:
                raise
            await sleep(backoff_base_s * (2 ** attempt))  # short waits: 0.5, 1, 2, ...
    assert last_exc is not None
    raise last_exc
