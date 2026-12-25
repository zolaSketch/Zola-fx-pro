"""FASTBOT configuration.

Step 1 scope: engine settings only. The desktop UI and settings screen come
in later steps; every setting here is therefore also settable from
environment variables so the engine can run headless now.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Project root = the ``fastbot/`` folder (this file lives in src/fastbot/).
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    """Writable per-user data directory (vault, caches, learning DB).

    Dev runs keep using ``<project>/data``. A frozen (PyInstaller) build
    must NOT write next to the executable (Program Files is read-only for
    standard users), so it uses the OS per-user app-data folder:
    %LOCALAPPDATA%\FASTBOT on Windows. Override anytime with FASTBOT_DATA_DIR.
    """
    override = os.environ.get("FASTBOT_DATA_DIR")
    if override:
        path = Path(override)
    elif getattr(sys, "frozen", False):
        if sys.platform.startswith("win"):
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
            path = base / "FASTBOT"
        elif sys.platform == "darwin":
            path = Path.home() / "Library" / "Application Support" / "FASTBOT"
        else:
            path = Path.home() / ".local" / "share" / "fastbot"
    else:
        path = PROJECT_ROOT / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _discover_sandbox_chromium() -> Path | None:
    """Return the sandbox-bundled Chromium if present.

    In this sandbox the Playwright CDN (cdn.playwright.dev) is unreachable, so
    a Chromium 158 binary (from the @sparticuz/chromium npm tarball, which
    also bundles the required libnss3/libnspr4) lives under
    ``fastbot/.browsers/sparticuz/``. On a normal desktop the user instead
    runs ``playwright install chromium`` and this returns None, so Playwright
    uses its own managed browser.
    """
    exe = PROJECT_ROOT / ".browsers" / "sparticuz" / "chromium"
    return exe if exe.is_file() else None


def sandbox_library_env(chromium_path: Path | None) -> dict[str, str]:
    """Extra process env needed to run the sandbox Chromium (bundled libs)."""
    if chromium_path is None:
        return {}
    libs = chromium_path.parent / "libs" / "lib"
    if not libs.is_dir():
        return {}
    existing = os.environ.get("LD_LIBRARY_PATH", "")
    joined = str(libs) + (os.pathsep + existing if existing else "")
    return {"LD_LIBRARY_PATH": joined}


@dataclass
class Settings:
    headless: bool = True
    # None -> Playwright's managed Chromium (after `playwright install chromium`),
    # or the sandbox-bundled binary when present.
    chromium_path: str | None = None
    # Containers/sandboxes usually cannot use Chromium's OS sandbox.
    no_sandbox: bool = True
    # Speed rule 4: never download images/fonts/media unless a task needs them.
    block_heavy_resources: bool = True
    navigation_timeout_ms: int = 15_000
    # "domcontentloaded" (fast: snapshot/smart-wait handle late elements)
    # or "load" (wait for every subresource; quality speed-mode default).
    navigation_wait_until: str = "domcontentloaded"
    action_timeout_ms: int = 5_000
    # "local" = deterministic local planner (benchmark / pattern replay).
    # "browseruse" = Browser Use Agent driven by a cloud/local LLM (Step: model wiring).
    model_provider: str = "local"
    model_name: str | None = None  # e.g. FASTBOT_MODEL env, Browser Use model string
    # Optimistic cost estimate: USD charged per planner/model call, if known.
    cost_per_model_call_usd: float = 0.0
    # Step 3 pattern cache (SQLite). None -> <project>/data/patterns.db;
    # ":memory:" is supported (tests / isolated benchmark runs).
    cache_enabled: bool = True
    cache_db_path: str | None = None
    # Step 4: parallelism + provider routing.
    max_concurrent: int = 5
    cheap_model: str | None = None   # FASTBOT_CHEAP_MODEL
    smart_model: str | None = None   # FASTBOT_SMART_MODEL
    api_keys: tuple = ()             # FASTBOT_API_KEYS (comma-separated; never logged)
    rate_per_minute: int = 60        # per provider, shared limiter
    max_retries: int = 3
    retry_backoff_base_s: float = 0.5
    # Step 5 vault (path only here — the master password is NEVER read from
    # env/config; the app prompts for it once at startup).
    vault_path: str | None = None
    vault_idle_lock_seconds: float | None = 300.0
    # Step 6 desktop app settings. Secrets (api_keys above, telegram bot
    # token, ntfy topic) are runtime-only fields: SettingsStore persists
    # them ONLY inside the encrypted vault, never in settings.json.
    speed_mode: str = "balanced"  # turbo | balanced | quality
    local_model_path: str | None = None
    push_provider: str = "none"  # none | ntfy | telegram
    push_ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str | None = field(default=None, repr=False)
    push_telegram_chat_id: str | None = None
    telegram_bot_token: str | None = field(default=None, repr=False)
    # Step 9 Gmail (read-only): codes/links for waiting tasks + client
    # drafts. Inactive until the user connects (tokens live in the vault).
    gmail_enabled: bool = True
    gmail_code_wait_timeout_s: float = 90.0   # max wait for a code/link mail
    gmail_poll_active_s: float = 5.0          # history poll while tasks wait
    gmail_poll_idle_s: float = 60.0           # history poll when idle
    gmail_push_topic: str | None = None       # Pub/Sub topic for push (optional)
    gmail_client_secrets_path: str | None = None  # None -> <data>/gmail_credentials.json
    # Step 7 advanced features — every one is switchable. Anything that
    # could slow tasks can be turned off; safety guards (captcha/money)
    # are NOT switchable: the app always stops and asks the user.
    self_healing_enabled: bool = True       # retry differently, update script, then ask user
    learning_memory_enabled: bool = True    # site/task memory (aliases, mistakes, outcomes)
    speculative_execution_enabled: bool = True  # focus likely next field while model decides
    smart_wait_enabled: bool = True         # exact element/event waits, never fixed sleeps
    smart_wait_timeout_ms: int = 3_000
    quality_enabled: bool = True            # quality layer ON by default (switchable)
    quality_max_seconds: float = 3.0        # hard cap added by the quality gate, per task
    quality_max_rejection_rate: float = 0.30  # auto-pause a task type above this
    quality_min_samples: int = 5            # outcomes needed before auto-pause can trigger
    quality_cheap_model: str | None = None  # FASTBOT_QUALITY_MODEL (cheap verification pass)
    local_fallback_enabled: bool = True     # API/internet failure -> local model for simple steps
    local_model_name: str | None = None     # e.g. ollama model name for the downloaded model
    daily_report_enabled: bool = True
    crash_recovery_enabled: bool = True     # checkpoint after every step; resume after a cut
    profit_enabled: bool = True
    # Profit meter inputs (non-secret): pay offered per task type (USD).
    # Task types are derived from site + instruction shape (learning.py).
    pay_by_task_type: dict = field(default_factory=dict)
    default_pay_per_task_usd: float = 0.005  # a fraction of a cent, per the product brief
    paused_task_types: list = field(default_factory=list)  # user/profit/quality pauses
    learning_db_path: str | None = None     # None -> <project>/data/learning.db

    def apply_speed_mode(self, mode: str) -> "Settings":
        """Map the UI speed mode onto engine flags (Step 6).

        turbo:    block images/fonts/ads/trackers + pattern cache + route
                  to the cheap model — fastest possible.
        balanced: block heavy resources + cache (the Step-2..5 defaults).
        quality:  let images/fonts load and favour the smart model when
                  the step looks hard — slower, surer.
        """
        mode = (mode or "balanced").lower()
        self.speed_mode = mode
        if mode == "turbo":
            self.navigation_wait_until = "domcontentloaded"
            self.block_heavy_resources = True
            self.cache_enabled = True
            if self.model_name:
                self.cheap_model = self.model_name
        elif mode == "quality":
            self.navigation_wait_until = "load"
            self.block_heavy_resources = False
            self.cache_enabled = True
        else:  # balanced
            self.block_heavy_resources = True
            self.cache_enabled = True
        return self

    @classmethod
    def from_env(cls) -> "Settings":
        discovered = _discover_sandbox_chromium()
        env_path = os.environ.get("FASTBOT_CHROMIUM_PATH")
        return cls(
            headless=os.environ.get("FASTBOT_HEADLESS", "1") != "0",
            chromium_path=env_path or (str(discovered) if discovered else None),
            no_sandbox=os.environ.get("FASTBOT_NO_SANDBOX", "1") != "0",
            block_heavy_resources=os.environ.get("FASTBOT_BLOCK_HEAVY", "1") != "0",
            navigation_wait_until=os.environ.get("FASTBOT_NAV_WAIT", "domcontentloaded"),
            model_provider=os.environ.get("FASTBOT_MODEL_PROVIDER", "local").lower(),
            model_name=os.environ.get("FASTBOT_MODEL") or os.environ.get("BROWSER_USE_MODEL"),
            cost_per_model_call_usd=float(os.environ.get("FASTBOT_COST_PER_CALL_USD", "0") or 0),
            cache_enabled=os.environ.get("FASTBOT_CACHE", "1") != "0",
            cache_db_path=os.environ.get("FASTBOT_CACHE_DB") or None,
            max_concurrent=int(os.environ.get("FASTBOT_MAX_CONCURRENT", "5") or 5),
            cheap_model=os.environ.get("FASTBOT_CHEAP_MODEL") or None,
            smart_model=os.environ.get("FASTBOT_SMART_MODEL") or None,
            api_keys=tuple(k.strip() for k in (os.environ.get("FASTBOT_API_KEYS") or "").split(",") if k.strip()),
            rate_per_minute=int(os.environ.get("FASTBOT_RATE_PER_MINUTE", "60") or 60),
            max_retries=int(os.environ.get("FASTBOT_MAX_RETRIES", "3") or 3),
            retry_backoff_base_s=float(os.environ.get("FASTBOT_RETRY_BACKOFF_S", "0.5") or 0.5),
            vault_path=os.environ.get("FASTBOT_VAULT_PATH") or None,
            vault_idle_lock_seconds=(
                float(os.environ["FASTBOT_VAULT_IDLE_LOCK_S"])
                if os.environ.get("FASTBOT_VAULT_IDLE_LOCK_S") else 300.0
            ),
            speed_mode=os.environ.get("FASTBOT_SPEED_MODE", "balanced").lower(),
            local_model_path=os.environ.get("FASTBOT_LOCAL_MODEL_PATH") or None,
            push_provider=os.environ.get("FASTBOT_PUSH_PROVIDER", "none").lower(),
            push_ntfy_server=os.environ.get("FASTBOT_PUSH_NTFY_SERVER", "https://ntfy.sh"),
            ntfy_topic=os.environ.get("FASTBOT_PUSH_NTFY_TOPIC") or None,
            push_telegram_chat_id=os.environ.get("FASTBOT_PUSH_TELEGRAM_CHAT_ID") or None,
            telegram_bot_token=os.environ.get("FASTBOT_TELEGRAM_BOT_TOKEN") or None,
            gmail_enabled=os.environ.get("FASTBOT_GMAIL", "1") != "0",
            gmail_code_wait_timeout_s=float(os.environ.get("FASTBOT_GMAIL_WAIT_TIMEOUT_S", "90") or 90),
            gmail_poll_active_s=float(os.environ.get("FASTBOT_GMAIL_POLL_ACTIVE_S", "5") or 5),
            gmail_poll_idle_s=float(os.environ.get("FASTBOT_GMAIL_POLL_IDLE_S", "60") or 60),
            gmail_push_topic=os.environ.get("FASTBOT_GMAIL_PUSH_TOPIC") or None,
            gmail_client_secrets_path=os.environ.get("FASTBOT_GMAIL_CREDENTIALS") or None,
            self_healing_enabled=os.environ.get("FASTBOT_SELF_HEALING", "1") != "0",
            learning_memory_enabled=os.environ.get("FASTBOT_LEARNING", "1") != "0",
            speculative_execution_enabled=os.environ.get("FASTBOT_SPECULATIVE", "1") != "0",
            smart_wait_enabled=os.environ.get("FASTBOT_SMART_WAIT", "1") != "0",
            smart_wait_timeout_ms=int(os.environ.get("FASTBOT_SMART_WAIT_MS", "3000") or 3000),
            quality_enabled=os.environ.get("FASTBOT_QUALITY", "1") != "0",
            quality_max_seconds=float(os.environ.get("FASTBOT_QUALITY_MAX_S", "3") or 3),
            quality_max_rejection_rate=float(os.environ.get("FASTBOT_QUALITY_MAX_REJECT", "0.30") or 0.30),
            quality_min_samples=int(os.environ.get("FASTBOT_QUALITY_MIN_SAMPLES", "5") or 5),
            quality_cheap_model=os.environ.get("FASTBOT_QUALITY_MODEL") or None,
            local_fallback_enabled=os.environ.get("FASTBOT_LOCAL_FALLBACK", "1") != "0",
            local_model_name=os.environ.get("FASTBOT_LOCAL_MODEL_NAME") or None,
            daily_report_enabled=os.environ.get("FASTBOT_DAILY_REPORT", "1") != "0",
            crash_recovery_enabled=os.environ.get("FASTBOT_CRASH_RECOVERY", "1") != "0",
            profit_enabled=os.environ.get("FASTBOT_PROFIT", "1") != "0",
            default_pay_per_task_usd=float(os.environ.get("FASTBOT_DEFAULT_PAY_USD", "0.005") or 0.005),
            learning_db_path=os.environ.get("FASTBOT_LEARNING_DB") or None,
        )
