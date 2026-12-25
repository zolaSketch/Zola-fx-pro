"""Browser Use planner: drives Browser Use's Agent with a real LLM.

Integration (browser-use 1.0 API, verified against the installed package):
``Agent(task=..., llm=<model string / pydantic-ai model>, browser=Browser(...))``
with ``Browser(headless=..., executable_path=..., keep_alive=True)`` so the
same browser object is reused across tasks (speed rule 2).

Step 4 adds, behind the same interface:

- a **provider pool** — multiple API keys/providers from settings
  (``cheap_model``/``smart_model`` per provider, keys from
  ``FASTBOT_API_KEYS``), spread by least-busy limiter slot;
- a **shared rate limiter** with automatic retry + short backoff waits,
  switching provider on rate-limit errors (``providers.py``);
- a **model router** — cheap/fast model for simple steps, smart model
  only when the previous step failed or the page looks confusing.

Requires ``FASTBOT_MODEL_PROVIDER=browseruse`` plus a model and the
provider's API-key env var(s). Without a model it fails loudly; the
benchmarks therefore use the deterministic local planner.
"""
from __future__ import annotations

import os

from fastbot.agent.planner import Plan
from fastbot.agent.providers import (
    ModelRouter,
    ProviderPool,
    ProviderSpec,
    SharedRateLimiter,
    call_with_rate_retry,
)
from fastbot.browser.manager import PageSnapshot
from fastbot.config import Settings


def _final_result_text(history) -> str:
    """Best-effort extraction of an Agent run's final text across versions."""
    for attr in ("final_result",):
        value = getattr(history, attr, None)
        if callable(value):
            try:
                text = value()
                if text:
                    return str(text)
            except Exception:
                pass
        elif value:
            return str(value)
    return ""


class BrowserUsePlanner:
    owns_navigation = True  # the Agent navigates and acts itself
    is_model_planner = True  # real model latency: engine may speculate meanwhile

    def __init__(
        self,
        settings: Settings,
        model: str | None = None,
        pool: ProviderPool | None = None,
        router: ModelRouter | None = None,
        limiter: SharedRateLimiter | None = None,
        vault=None,
    ) -> None:
        self.settings = settings
        # Optional unlocked Vault: values are handed to Browser Use's
        # sensitive-data mechanism (model sees <secret>key</secret>
        # placeholders only); key NAMES may be listed to the model.
        self.vault = vault
        self.model = (
            model
            or settings.model_name
            or os.environ.get("FASTBOT_MODEL")
            or os.environ.get("BROWSER_USE_MODEL")
        )
        self.router = router or ModelRouter()
        self.limiter = limiter or SharedRateLimiter(settings.rate_per_minute)
        if pool is not None:
            self.pool = pool
        elif self.model:
            self.pool = ProviderPool([ProviderSpec("default", self.model, self.model)])
        else:
            cheap = settings.cheap_model or settings.model_name
            smart = settings.smart_model or cheap
            if not cheap and not smart:
                raise ValueError(
                    "BrowserUsePlanner needs a model: set FASTBOT_MODEL / "
                    "FASTBOT_CHEAP_MODEL (+ FASTBOT_SMART_MODEL) and the "
                    "provider's API-key env var(s), or use "
                    "FASTBOT_MODEL_PROVIDER=local."
                )
            keys = list(settings.api_keys) or [None]
            self.pool = ProviderPool(
                [
                    ProviderSpec(f"provider-{i + 1}", cheap, smart, api_key=key)
                    for i, key in enumerate(keys)
                ]
            )
        self._browser = None  # built lazily, then reused (keep_alive)

    def _get_browser(self):
        if self._browser is None:
            from browser_use import Browser  # browser-use >= 1.0

            kwargs: dict = {"headless": self.settings.headless, "keep_alive": True}
            if self.settings.chromium_path:
                kwargs["executable_path"] = self.settings.chromium_path
            self._browser = Browser(**kwargs)
        return self._browser

    @staticmethod
    def _build_llm(spec: ProviderSpec, model_str: str):
        """Per-key LLM object when possible; otherwise the model string
        (Browser Use then resolves credentials from the environment)."""
        if spec.api_key:
            bare = model_str
            for prefix in ("openai/", "openai:"):
                if bare.startswith(prefix):
                    bare = bare[len(prefix):]
                    break
            try:
                from browser_use.llm import ChatOpenAI

                return ChatOpenAI(model=bare, api_key=spec.api_key)
            except Exception:
                pass
        return model_str

    async def plan(self, instruction: str, snapshot: PageSnapshot, history=frozenset(), context=None) -> Plan:
        from browser_use import Agent  # browser-use >= 1.0

        route_context = {**(context or {}), "elements_count": len(snapshot.elements)}
        decision = self.router.decide(route_context)
        task = (
            f"{instruction}\n"
            f"Start at {snapshot.url}. When finished, return the final visible page text."
        )
        sensitive_data = None
        if self.vault is not None and not self.vault.is_locked:
            sensitive_data = {}
            for meta in self.vault.list_entries():
                if meta["kind"] != "photo":
                    sensitive_data[meta["key"]] = self.vault.get_text(meta["key"])
            if sensitive_data:
                task += (
                    "\nVault keys available for personal-data fields: "
                    + ", ".join(sorted(sensitive_data))
                    + ". For those fields use <secret>KEY</secret> placeholders "
                    "instead of any real value; never invent personal data."
                )
            else:
                sensitive_data = None

        async def run_agent(spec: ProviderSpec) -> Plan:
            model_str = spec.model_for(decision.tier) or self.model
            # Text-only (real-world fix): Browser Use defaults to sending
            # a screenshot to the model EVERY step — slower, pricier, and
            # screenshots can reveal typed vault values. FASTBOT reads
            # pages as text by design, so vision stays off.
            agent_kwargs = dict(task=task, llm=self._build_llm(spec, model_str),
                                browser=self._get_browser(), use_vision=False)
            if sensitive_data:
                agent_kwargs["sensitive_data"] = sensitive_data
            try:
                agent = Agent(**agent_kwargs)
            except TypeError:
                agent_kwargs.pop("sensitive_data", None)
                agent_kwargs.pop("use_vision", None)
                agent = Agent(**agent_kwargs)
            agent_history = await agent.run(max_steps=10)
            result = _final_result_text(agent_history)
            # Honest counting: the Agent loop makes one model call per
            # internal step — report the real number, not 1.
            try:
                calls = max(1, int(agent_history.number_of_steps()))
            except Exception:
                calls = 1
            return Plan(actions=[], direct_result=result or None, model_calls=calls)

        return await call_with_rate_retry(
            run_agent,
            self.pool,
            self.limiter,
            max_retries=self.settings.max_retries,
            backoff_base_s=self.settings.retry_backoff_base_s,
        )

    async def cheap_check(self, prompt: str) -> str:
        """One cheap-tier model call for the quality layer (Step 7).
        Raises on failure — the quality checker converts that to 'unsure'."""
        from browser_use import Agent  # browser-use >= 1.0 (lazy)

        spec = self.pool.next_provider(self.limiter)
        model_str = spec.model_for("cheap") or self.model
        await self.limiter.acquire(spec.name)
        agent = Agent(task=prompt, llm=self._build_llm(spec, model_str),
                      browser=self._get_browser(), use_vision=False)
        history = await agent.run(max_steps=1)
        return _final_result_text(history)


class FallbackPlanner:
    """Local-model fallback (Step 7): when the cloud/API planner fails
    (offline, 5xx, quota, bad key), simple steps fall through to the
    local planner automatically instead of failing the task.

    The primary is tried first with its own retry/pool logic intact; only
    a hard failure reaches the fallback. ``Plan.local_fallback`` records
    that it stepped in so the engine can time/report it. The downloaded
    local model (``settings.local_model_path`` / ``local_model_name``)
    plugs in as ``local`` when configured; the deterministic planner is
    the always-available floor for parseable instructions.
    """

    is_model_planner = True  # speculation during the primary attempt is valid

    def __init__(self, primary, local, settings: Settings) -> None:
        self.primary = primary
        self.local = local
        self.settings = settings
        self.owns_navigation = getattr(primary, "owns_navigation", False)
        self.vault = getattr(primary, "vault", None)
        self.pool = getattr(primary, "pool", None)
        self.fallbacks_used = 0
        self.last_fallback_error: str | None = None

    async def plan(self, instruction: str, snapshot: PageSnapshot, history=frozenset(), context=None) -> Plan:
        try:
            return await self.primary.plan(instruction, snapshot, history, context=context)
        except Exception as exc:
            if not self.settings.local_fallback_enabled:
                raise
            self.last_fallback_error = f"{type(exc).__name__}: {exc}"
            plan = await self.local.plan(instruction, snapshot, history, context=context)
            if not plan.actions and plan.direct_result is None:
                raise  # local floor couldn't do it either: surface the real failure
            plan.local_fallback = True
            self.fallbacks_used += 1
            return plan

    async def cheap_check(self, prompt: str) -> str:
        """Cheap-model verification hook for the quality layer (Step 7)."""
        primary_check = getattr(self.primary, "cheap_check", None)
        if callable(primary_check):
            return await primary_check(prompt)
        local_check = getattr(self.local, "cheap_check", None)
        if callable(local_check):
            return await local_check(prompt)
        raise RuntimeError("no cheap model available for the quality pass")
