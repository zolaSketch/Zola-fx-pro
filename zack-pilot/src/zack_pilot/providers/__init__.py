# providers/__init__.py — factory: build the adapter for the provider chosen in Settings.
"""Providers: anthropic, openai, google, openrouter, ollama, lmstudio,
opencode (bridge reusing OpenCode's config), simulated (benchmarks/tests)."""
from __future__ import annotations

from ..config import Settings
from ..credentials import CredentialStore
from .anthropic import AnthropicProvider
from .base import BaseProvider, ProviderError
from .google import GoogleProvider
from .openai_compat import make_lmstudio, make_ollama, make_openai, make_openrouter
from .opencode_bridge import OpenCodeBridgeProvider
from .simulated import SimulatedProvider

__all__ = ["make_provider", "BaseProvider", "ProviderError", "SimulatedProvider"]


def make_provider(settings: Settings, creds: CredentialStore | None = None,
                  sim_latency_ms: int | None = None) -> BaseProvider:
    name = (settings.provider or "openai").lower()
    key = creds.get(name) if creds is not None else ""
    common = dict(api_key=key or "",
                  planner_model=settings.planner_model,
                  actor_model=settings.actor_model,
                  base_url=settings.base_url)
    if name == "anthropic":
        return AnthropicProvider(**common)
    if name == "openai":
        return make_openai(**_swap_empty(common))
    if name == "openrouter":
        return make_openrouter(**_swap_empty(common))
    if name == "google":
        return GoogleProvider(**common)
    if name == "ollama":
        return make_ollama(**common)
    if name == "lmstudio":
        return make_lmstudio(**common)
    if name == "opencode":
        return OpenCodeBridgeProvider(**common)
    if name == "simulated":
        return SimulatedProvider(latency_ms=sim_latency_ms or settings.sim_latency_ms)
    raise ProviderError(f"unknown provider {name!r} — choose one in Settings.")


def _swap_empty(common: dict) -> dict:
    # openai/openrouter factories fill their own model defaults when blank
    return common
