"""Desktop-app core logic (Step 6) — pure Python, no Qt, no engine imports
beyond ``Settings``.

SPEED RULE FOR THE INTERFACE: the UI never sits in the task path. It only
*reads* cheap snapshots from a bridge (see ``engine_bridge``) on a timer.
This module owns:

- ``TaskCardState`` — the read-only snapshot rendered as a live card.
- ``AppController`` — poll() builds snapshots, fires alerts exactly once
  per human-pause episode, and records how long each UI tick took
  (the smoothness proof). Submits are O(1) hand-offs to the bridge.
- ``SettingsStore`` — settings.json holds NON-secret preferences only.
  API keys / push tokens / ntfy topic are persisted ONLY inside the
  encrypted vault (Step 5); with no unlocked vault they stay in memory.
- ``AlertService`` — loud sound + desktop notification + phone push,
  fired when a task starts waiting for the user. Every channel is
  fire-and-forget (daemon thread / Popen) and failure-isolated: a broken
  speaker can never block a task or the UI.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from fastbot.config import PROJECT_ROOT, Settings, data_dir

# --------------------------------------------------------------------------
# Snapshots (what the UI renders — plain data, built in microseconds)
# --------------------------------------------------------------------------


@dataclass
class TaskCardState:
    task_id: str
    url: str
    instruction: str
    status: str  # queued | running | waiting_human | done | failed
    current_step: str = ""
    elapsed_s: float = 0.0  # active seconds (paused time excluded)
    model_calls: int = 0
    cost_usd: float = 0.0
    cache_outcome: str = ""
    error: str | None = None
    waiting_s: float = 0.0  # >0 while parked on the human wait list
    pause_reason: str = ""
    pause_detail: str = ""
    focus_count: int = 0  # "jump to browser" presses (diagnostics)
    # Step 7: profit/quality context for the card + panels.
    task_type: str = ""
    pay_usd: float = 0.0
    quality_verdict: str = ""
    heal_attempts: int = 0
    local_fallback: bool = False
    # Step 9: client-message summary + draft waiting for the user.
    email_summary: str = ""
    draft_reply: str = ""

    @property
    def waiting(self) -> bool:
        return self.status == "waiting_human"

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "url": self.url,
            "instruction": self.instruction,
            "status": self.status,
            "current_step": self.current_step,
            "elapsed_s": round(self.elapsed_s, 2),
            "model_calls": self.model_calls,
            "cost_usd": round(self.cost_usd, 6),
            "cache_outcome": self.cache_outcome,
            "error": self.error,
            "waiting_s": round(self.waiting_s, 2),
            "pause_reason": self.pause_reason,
            "pause_detail": self.pause_detail,
            "focus_count": self.focus_count,
            "task_type": self.task_type,
            "pay_usd": round(self.pay_usd, 6),
            "quality_verdict": self.quality_verdict,
            "heal_attempts": self.heal_attempts,
            "local_fallback": self.local_fallback,
            "email_summary": self.email_summary,
            "draft_reply": self.draft_reply,
        }


@dataclass
class AlertEvent:
    task_id: str
    url: str
    reason: str
    detail: str


@dataclass
class AppSnapshot:
    cards: list[TaskCardState]
    stats: dict
    perf: dict

    @property
    def waiting_cards(self) -> list[TaskCardState]:
        return [c for c in self.cards if c.waiting]

    def to_dict(self) -> dict:
        return {
            "cards": [c.to_dict() for c in self.cards],
            "stats": self.stats,
            "perf": self.perf,
        }


# --------------------------------------------------------------------------
# Alert channels: sound, desktop notification, phone push (all optional,
# all fire-and-forget, all injectable for tests)
# --------------------------------------------------------------------------


class SoundPlayer:
    """Loud attention sound. Generates a two-tone beep WAV with the stdlib
    ``wave`` module (no assets, no deps) and plays it via the platform
    player in a daemon thread — never blocks the caller."""

    def __init__(self, play_fn: Callable[[Path], None] | None = None) -> None:
        self._play_fn = play_fn or self._default_play
        self._wav_path: Path | None = None
        self.play_count = 0  # diagnostics / tests
        self.last_error: str | None = None

    def _ensure_wav(self) -> Path:
        if self._wav_path and self._wav_path.is_file():
            return self._wav_path
        import tempfile

        path = Path(tempfile.gettempdir()) / "fastbot_alert.wav"
        if not path.is_file():
            rate = 22_050
            frames = bytearray()
            # Alternating 880/650 Hz, full-ish amplitude: loud and insistent.
            for i in range(rate * 3 // 2):  # 1.5 s
                freq = 880.0 if (i // (rate // 4)) % 2 == 0 else 650.0
                sample = int(0.85 * 32767 * math.sin(2 * math.pi * freq * i / rate))
                frames += struct.pack("<h", sample)
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(rate)
                wav.writeframes(bytes(frames))
        self._wav_path = path
        return path

    def _default_play(self, wav_path: Path) -> None:
        if sys.platform.startswith("win"):
            import winsound

            winsound.PlaySound(str(wav_path), winsound.SND_FILENAME)
            return
        players = (
            ["paplay", str(wav_path)],
            ["aplay", str(wav_path)],
            ["afplay", str(wav_path)],  # macOS
        )
        for cmd in players:
            try:
                subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                return
            except OSError:
                continue
        raise RuntimeError("no audio player found (paplay/aplay/afplay)")

    def play_loud(self) -> None:
        """Start the sound now; return immediately."""
        self.play_count += 1

        def _run() -> None:
            try:
                self._play_fn(self._ensure_wav())
            except Exception as exc:  # a broken speaker must never break anything
                self.last_error = f"{type(exc).__name__}: {exc}"

        threading.Thread(target=_run, daemon=True, name="fastbot-sound").start()


class DesktopNotifier:
    """OS desktop notification (system tray / notify-send / osascript).
    ``sender`` is injectable; the default is best-effort and non-blocking."""

    def __init__(self, sender: Callable[[str, str], None] | None = None) -> None:
        self._sender = sender or self._default_send
        self.sent: list[tuple[str, str]] = []  # diagnostics / tests
        self.last_error: str | None = None

    def _default_send(self, title: str, message: str) -> None:
        if sys.platform.startswith("darwin"):
            script = (
                f'display notification "{message}" with title "{title}"'
            )
            subprocess.Popen(
                ["osascript", "-e", script],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        elif sys.platform.startswith("win"):
            # No stdlib toast API; tray icon (Qt) handles Windows when the
            # desktop app runs. Headless fallback: nothing to do.
            return
        else:
            subprocess.Popen(
                ["notify-send", title, message],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

    def notify(self, title: str, message: str) -> None:
        self.sent.append((title, message))
        try:
            self._sender(title, message)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"


# opener(url: str, body: bytes, headers: dict, timeout: float) -> int (HTTP status)
UrlOpener = Callable[[str, bytes, dict, float], int]


def _urllib_opener(url: str, body: bytes, headers: dict, timeout: float) -> int:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (user's own push endpoint)
        return int(resp.status)


class PhoneNotifier:
    """Phone push via a free service chosen in Settings:

    - ``ntfy`` (https://ntfy.sh): free, no account — pick a hard-to-guess
      topic, install the ntfy app, subscribe. POST {server}/{topic}.
    - ``telegram``: free Bot API — user creates a bot via @BotFather and
      gives the token + their chat id. POST api.telegram.org/bot<token>/sendMessage.
    - ``none``: disabled.

    Sending happens on a daemon thread with a short timeout; failures are
    recorded, never raised into the UI/engine path.
    """

    def __init__(
        self,
        settings_getter: Callable[[], Settings],
        opener: UrlOpener | None = None,
        timeout_s: float = 5.0,
    ) -> None:
        self._get = settings_getter
        self._opener = opener or _urllib_opener
        self._timeout = timeout_s
        self.attempts: list[dict] = []  # diagnostics / tests (no secret bodies beyond URL)
        self.last_error: str | None = None

    def _build_request(self, title: str, message: str) -> tuple[str, bytes, dict] | None:
        s = self._get()
        provider = (s.push_provider or "none").lower()
        if provider == "ntfy":
            if not s.ntfy_topic:
                return None
            url = f"{s.push_ntfy_server.rstrip('/')}/{s.ntfy_topic}"
            return url, message.encode(), {"Title": title, "Priority": "high", "Tags": "warning"}
        if provider == "telegram":
            if not s.telegram_bot_token or not s.push_telegram_chat_id:
                return None
            url = f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage"
            body = json.dumps({"chat_id": s.push_telegram_chat_id, "text": f"{title}\n{message}"}).encode()
            return url, body, {"Content-Type": "application/json"}
        return None

    def available(self) -> bool:
        return self._build_request("ping", "ping") is not None

    def notify(self, title: str, message: str) -> None:
        """Fire-and-forget: returns immediately, sends on a daemon thread."""
        built = self._build_request(title, message)
        if built is None:
            return
        url, body, headers = built

        def _run() -> None:
            self.attempts.append({"url_host": url.split("/")[2] if "://" in url else url})
            try:
                self._opener(url, body, headers, self._timeout)
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"

        threading.Thread(target=_run, daemon=True, name="fastbot-phone-push").start()


class AlertService:
    """Fan-out for 'a task needs the user': loud sound + desktop
    notification + phone push. Each channel isolated from the others."""

    def __init__(
        self,
        sound: SoundPlayer | None = None,
        desktop: DesktopNotifier | None = None,
        phone: PhoneNotifier | None = None,
    ) -> None:
        self.sound = sound or SoundPlayer()
        self.desktop = desktop or DesktopNotifier()
        self.phone = phone  # may be None (push disabled/no settings yet)
        self.fired = 0

    def fire(self, event: AlertEvent) -> None:
        self.fired += 1
        title = "FASTBOT needs you"
        message = f"{event.reason}: {event.detail} — {event.url}"
        for channel in (self.sound.play_loud, lambda: self.desktop.notify(title, message)):
            try:
                channel()
            except Exception:
                pass  # channels self-isolate too; belt and braces
        if self.phone is not None:
            try:
                self.phone.notify(title, message)
            except Exception:
                pass


# --------------------------------------------------------------------------
# Settings persistence: preferences in JSON, secrets ONLY in the vault
# --------------------------------------------------------------------------

# Non-secret Settings fields persisted to settings.json.
_PUBLIC_FIELDS = (
    "model_provider", "model_name", "cheap_model", "smart_model",
    "cost_per_model_call_usd", "local_model_path", "max_concurrent",
    "speed_mode", "rate_per_minute", "max_retries", "cache_enabled",
    "block_heavy_resources", "headless", "push_provider",
    "push_ntfy_server", "push_telegram_chat_id", "vault_path",
    "vault_idle_lock_seconds",
    # Step 7 (all non-secret):
    "self_healing_enabled", "learning_memory_enabled",
    "speculative_execution_enabled", "smart_wait_enabled", "smart_wait_timeout_ms",
    "quality_enabled", "quality_max_seconds", "quality_max_rejection_rate",
    "quality_min_samples", "quality_cheap_model", "local_fallback_enabled",
    "local_model_name", "daily_report_enabled", "crash_recovery_enabled",
    "profit_enabled", "pay_by_task_type", "default_pay_per_task_usd",
    "paused_task_types", "learning_db_path",
    # Step 9 Gmail (non-secret config; tokens/secrets never here):
    "gmail_enabled", "gmail_code_wait_timeout_s", "gmail_poll_active_s",
    "gmail_poll_idle_s", "gmail_push_topic", "gmail_client_secrets_path",
)

# Secret name -> vault entry key (values never touch settings.json).
SECRET_VAULT_KEYS = {
    "api_keys": "model_api_keys",          # comma-separated, like the env var
    "telegram_bot_token": "push_telegram_bot_token",
    "ntfy_topic": "push_ntfy_topic",
}


@dataclass
class SettingsStore:
    path: Path = field(default_factory=lambda: data_dir() / "settings.json")

    # -- secrets ------------------------------------------------------------

    def secrets_from_vault(self, vault) -> dict:
        """Read persisted secrets from an unlocked vault ({} if none/locked)."""
        out: dict = {}
        if vault is None or getattr(vault, "is_locked", True):
            return out
        keys = set(vault.keys())
        for field_name, vault_key in SECRET_VAULT_KEYS.items():
            if vault_key in keys:
                out[field_name] = vault.get_text(vault_key)
        return out

    def secrets_to_vault(self, secrets: dict, vault) -> list[str]:
        """Persist provided secrets into the vault. Returns warnings."""
        warnings: list[str] = []
        provided = {k: v for k, v in (secrets or {}).items() if v}
        if not provided:
            return warnings
        if vault is None or getattr(vault, "is_locked", True):
            warnings.append(
                "Secrets kept in memory only — unlock the vault to persist them "
                "(they are never written to settings.json in plaintext)."
            )
            return warnings
        for field_name, vault_key in SECRET_VAULT_KEYS.items():
            value = provided.get(field_name)
            if value:
                vault.set_entry(vault_key, "text", value=str(value))
        return warnings

    # -- preferences file -----------------------------------------------------

    def load(self, vault=None) -> Settings:
        settings = Settings.from_env()
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text())
            except (OSError, ValueError):
                data = {}
            for name in _PUBLIC_FIELDS:
                if name in data:
                    setattr(settings, name, data[name])
        for field_name, value in self.secrets_from_vault(vault).items():
            if field_name == "api_keys":
                settings.api_keys = tuple(
                    k.strip() for k in str(value).split(",") if k.strip()
                )
            else:
                setattr(settings, field_name, value)
        settings.apply_speed_mode(settings.speed_mode)
        return settings

    def save(self, settings: Settings, secrets: dict | None = None, vault=None) -> list[str]:
        """Persist non-secret preferences (0600 file); secrets to vault only.

        Returns human-readable warnings (e.g. secrets kept memory-only).
        """
        data = {name: getattr(settings, name) for name in _PUBLIC_FIELDS}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        return self.secrets_to_vault(secrets or {}, vault)


def settings_to_view(settings: Settings) -> dict:
    """Settings-form view model. Secret fields are reported as booleans
    ('is set') so the UI can show 'saved in vault' without ever
    displaying the value."""
    return {
        "model_provider": settings.model_provider,
        "model_name": settings.model_name or "",
        "cheap_model": settings.cheap_model or "",
        "smart_model": settings.smart_model or "",
        "local_model_path": settings.local_model_path or "",
        "cost_per_model_call_usd": settings.cost_per_model_call_usd,
        "max_concurrent": settings.max_concurrent,
        "speed_mode": settings.speed_mode,
        "rate_per_minute": settings.rate_per_minute,
        "cache_enabled": settings.cache_enabled,
        "block_heavy_resources": settings.block_heavy_resources,
        "headless": settings.headless,
        "push_provider": settings.push_provider,
        "push_ntfy_server": settings.push_ntfy_server,
        "push_telegram_chat_id": settings.push_telegram_chat_id or "",
        "self_healing_enabled": settings.self_healing_enabled,
        "learning_memory_enabled": settings.learning_memory_enabled,
        "speculative_execution_enabled": settings.speculative_execution_enabled,
        "smart_wait_enabled": settings.smart_wait_enabled,
        "quality_enabled": settings.quality_enabled,
        "quality_max_seconds": settings.quality_max_seconds,
        "quality_max_rejection_rate": settings.quality_max_rejection_rate,
        "quality_min_samples": settings.quality_min_samples,
        "quality_cheap_model": settings.quality_cheap_model or "",
        "local_fallback_enabled": settings.local_fallback_enabled,
        "local_model_name": settings.local_model_name or "",
        "daily_report_enabled": settings.daily_report_enabled,
        "crash_recovery_enabled": settings.crash_recovery_enabled,
        "profit_enabled": settings.profit_enabled,
        "pay_by_task_type": dict(settings.pay_by_task_type or {}),
        "default_pay_per_task_usd": settings.default_pay_per_task_usd,
        "paused_task_types": list(settings.paused_task_types or []),
        "gmail_enabled": settings.gmail_enabled,
        "gmail_code_wait_timeout_s": settings.gmail_code_wait_timeout_s,
        "gmail_poll_active_s": settings.gmail_poll_active_s,
        "gmail_poll_idle_s": settings.gmail_poll_idle_s,
        "gmail_push_topic": settings.gmail_push_topic or "",
        "gmail_client_secrets_path": settings.gmail_client_secrets_path or "",
        "api_key_set": bool(settings.api_keys),
        "telegram_token_set": bool(settings.telegram_bot_token),
        "ntfy_topic_set": bool(settings.ntfy_topic),
    }


def apply_settings_view(settings: Settings, view: dict, secrets: dict | None = None) -> Settings:
    """Apply a settings-form submission onto a Settings object.

    Secret inputs follow the vault-screen convention: blank = keep the
    existing value (never displayed back, never cleared by accident).
    """
    for name in _PUBLIC_FIELDS:
        if name in view and view[name] is not None and view[name] != "":
            setattr(settings, name, view[name])
    if view.get("model_name") is not None:
        settings.model_name = view["model_name"] or None
    settings.cheap_model = view.get("cheap_model") or settings.cheap_model
    settings.smart_model = view.get("smart_model") or settings.smart_model
    settings.local_model_path = view.get("local_model_path") or None
    settings.max_concurrent = max(1, min(10, int(view.get("max_concurrent") or settings.max_concurrent)))
    settings.apply_speed_mode(view.get("speed_mode") or settings.speed_mode)
    # local-model choice: a path means "run this model locally via Browser Use"
    if (view.get("model_provider") or settings.model_provider) == "local_model" and settings.local_model_path:
        settings.model_provider = "browseruse"
        settings.model_name = settings.local_model_path
    for field_name, value in (secrets or {}).items():
        if value:
            if field_name == "api_keys":
                settings.api_keys = tuple(
                    k.strip() for k in str(value).split(",") if k.strip()
                )
            else:
                setattr(settings, field_name, value)
    return settings


def _site_of(url: str) -> str:
    from fastbot.agent.learning import site_of

    return site_of(url)


# --------------------------------------------------------------------------
# Controller: the only thing the widgets/preview talk to
# --------------------------------------------------------------------------


class AppController:
    """Mediates between a bridge (engine or fake) and any front-end.

    ``poll()`` is the UI timer tick: read snapshots, fire alerts on new
    human-pauses, measure tick cost. It never awaits, never locks the
    engine, and its cost is recorded so smoothness is measurable.
    """

    def __init__(self, bridge, alerts: AlertService | None = None,
                 learning_store=None, settings: Settings | None = None,
                 settings_store: SettingsStore | None = None) -> None:
        self.bridge = bridge
        self.alerts = alerts or AlertService()
        self.learning = learning_store
        self.settings = settings
        self.settings_store = settings_store
        self._alerted: set[str] = set()  # task_ids currently alerted (waiting)
        self._tick_ms: list[float] = []
        self._submit_ms: list[float] = []
        self.poll_count = 0
        self._card_info: dict[str, tuple[str, str]] = {}  # task_id -> (task_type, site)
        self._fake_recorded: set[str] = set()  # terminal fake tasks already recorded

    # -- actions (all non-blocking hand-offs) --------------------------------

    def submit_task(self, url: str, instruction: str) -> str:
        url = (url or "").strip()
        instruction = (instruction or "").strip()
        if not url or not instruction:
            raise ValueError("link and instruction are both required")
        if self.settings is not None:
            from fastbot.agent.learning import task_type_of

            task_type = task_type_of(url, instruction)
            paused_extra = list(self.settings.paused_task_types or [])
            if self.learning is not None and self.learning.is_paused(task_type, paused_extra):
                raise ValueError(
                    "This task type is paused (losing money / too many rejections / stopped "
                    f"by you): {task_type}. Resume it in the profit panel to run it again."
                )
            elif task_type in paused_extra:
                raise ValueError(f"This task type is paused: {task_type}")
        t0 = time.perf_counter()
        task_id = self.bridge.submit(url, instruction)
        self._submit_ms.append((time.perf_counter() - t0) * 1000.0)
        return task_id

    def focus_task(self, task_id: str) -> bool:
        return bool(self.bridge.focus(task_id))

    def resume_task(self, task_id: str) -> bool:
        return bool(self.bridge.resume(task_id))

    # -- the UI tick -----------------------------------------------------------

    # -- Step 9 Gmail ---------------------------------------------------------
    def gmail_status(self) -> dict:
        fn = getattr(self.bridge, "gmail_status", None)
        if callable(fn):
            try:
                return fn()
            except Exception:
                pass
        return {"enabled": bool(getattr(self.settings, "gmail_enabled", True)),
                "connected": False, "email": "", "push_topic": ""}

    def connect_gmail(self) -> bool:
        fn = getattr(self.bridge, "connect_gmail", None)
        return bool(fn()) if callable(fn) else False

    def disconnect_gmail(self) -> bool:
        fn = getattr(self.bridge, "disconnect_gmail", None)
        return bool(fn()) if callable(fn) else False

    def poll(self) -> AppSnapshot:
        t0 = time.perf_counter()
        cards = self.bridge.cards()
        now_waiting: set[str] = set()
        for card in cards:
            if card.waiting:
                now_waiting.add(card.task_id)
                if card.task_id not in self._alerted:
                    self.alerts.fire(AlertEvent(
                        task_id=card.task_id, url=card.url,
                        reason=card.pause_reason or "needs_you",
                        detail=card.pause_detail or card.current_step,
                    ))
        self._alerted = now_waiting  # back in running/finished -> can alert again next pause
        for card in cards:
            if card.task_id:
                self._card_info[card.task_id] = (card.task_type, card.url)
        self._record_fake_outcomes(cards)
        stats = self.bridge.stats()
        stats.update(self._learning_stats())
        stats["gmail"] = self.gmail_status()
        snapshot = AppSnapshot(cards=cards, stats=stats, perf=self.perf())
        self._tick_ms.append((time.perf_counter() - t0) * 1000.0)
        if len(self._tick_ms) > 400:  # rolling window, bounded memory
            del self._tick_ms[:200]
        self.poll_count += 1
        return snapshot

    # -- Step 7: profit / quality / report / recovery ---------------------------

    def _record_fake_outcomes(self, cards: list[TaskCardState]) -> None:
        """The fake bridge doesn't record; the controller files its terminal
        cards into the learning store so the profit/quality panels work in
        demos exactly like the real engine path."""
        if self.learning is None or self.settings is None:
            return
        if getattr(self.bridge, "records_outcomes", False):
            return  # real engine/queue already recorded these
        from fastbot.agent.learning import timing_to_record
        from fastbot.timing import TaskTiming

        for card in cards:
            if card.status in {"done", "failed"} and card.task_id not in self._fake_recorded:
                self._fake_recorded.add(card.task_id)
                timing = TaskTiming(
                    task_id=card.task_id, url=card.url, instruction=card.instruction,
                    status=card.status, total_seconds=card.elapsed_s,
                    model_calls=card.model_calls, cost_usd=card.cost_usd,
                    quality_verdict=card.quality_verdict or ("pass" if card.status == "done" else ""),
                    heal_attempts=card.heal_attempts, local_fallback_used=card.local_fallback,
                )
                try:
                    self.learning.record_task(timing_to_record(timing, self.settings))
                    if card.status == "done":
                        self.learning.record_quality_outcome(
                            card.task_id, card.task_type, _site_of(card.url), True,
                            source="auto",
                            max_rejection_rate=self.settings.quality_max_rejection_rate,
                            min_samples=self.settings.quality_min_samples)
                except Exception:
                    pass

    def _learning_stats(self) -> dict:
        if self.learning is None or self.settings is None:
            return {}
        out: dict = {}
        try:
            if self.settings.profit_enabled:
                out["profit"] = self.learning.profit_summary()
            if self.settings.daily_report_enabled:
                out["daily_report"] = self.learning.daily_report()
            out["quality"] = {
                "global": self.learning.quality_score(),
                "max_rejection_rate": self.settings.quality_max_rejection_rate,
                "paused_types": self.learning.paused_types(),
            }
            out["sites"] = self.learning.sites_summary()
        except Exception:
            pass
        try:
            out["recovered"] = self.bridge.recovered_tasks()
        except Exception:
            out["recovered"] = []
        return out

    def record_quality_outcome(self, task_id: str, accepted: bool, source: str = "user") -> dict:
        """File an accepted/rejected verdict (UI buttons) and let the
        store auto-pause the type if rejections breach the user's limit."""
        if self.learning is None or self.settings is None:
            return {"score": {"accepted": 0, "rejected": 0, "score": None}, "auto_paused": False}
        identity = self.learning.task_identity(task_id)
        if identity is None:
            info = self._card_info.get(task_id)
            if info is None:
                return {"score": {"accepted": 0, "rejected": 0, "score": None}, "auto_paused": False}
            task_type, url = info
            site = _site_of(url)
        else:
            task_type, site = identity
        result = self.learning.record_quality_outcome(
            task_id, task_type, site, accepted, source=source,
            max_rejection_rate=self.settings.quality_max_rejection_rate,
            min_samples=self.settings.quality_min_samples,
        )
        if result.get("auto_paused"):
            self._sync_paused_settings()
        return result

    def _sync_paused_settings(self) -> None:
        if self.settings is None or self.learning is None:
            return
        paused = [row["task_type"] for row in self.learning.paused_types()]
        merged = sorted(set(self.settings.paused_task_types or []) | set(paused))
        self.settings.paused_task_types = merged
        if self.settings_store is not None:
            try:
                self.settings_store.save(self.settings)
            except Exception:
                pass

    def stop_task_type(self, task_type: str, reason: str = "stopped by user") -> None:
        if self.learning is not None:
            self.learning.set_paused(task_type, reason)
        if self.settings is not None:
            paused = set(self.settings.paused_task_types or [])
            paused.add(task_type)
            self.settings.paused_task_types = sorted(paused)
            if self.settings_store is not None:
                try:
                    self.settings_store.save(self.settings)
                except Exception:
                    pass

    def resume_task_type(self, task_type: str) -> None:
        if self.learning is not None:
            self.learning.resume_type(task_type)
        if self.settings is not None and task_type in (self.settings.paused_task_types or []):
            self.settings.paused_task_types = [
                t for t in self.settings.paused_task_types if t != task_type
            ]
            if self.settings_store is not None:
                try:
                    self.settings_store.save(self.settings)
                except Exception:
                    pass

    def recovered_tasks(self) -> list[dict]:
        try:
            return self.bridge.recovered_tasks()
        except Exception:
            return []

    def resume_recovered(self, task_id: str) -> bool:
        try:
            return bool(self.bridge.resume_recovered(task_id))
        except Exception:
            return False

    def daily_report(self) -> dict:
        if self.learning is None:
            return {}
        try:
            return self.learning.daily_report()
        except Exception:
            return {}

    def perf(self) -> dict:
        def agg(samples: list[float]) -> dict:
            if not samples:
                return {"p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0, "n": 0}
            ordered = sorted(samples)
            def pct(q: float) -> float:
                idx = min(len(ordered) - 1, int(q * len(ordered)))
                return round(ordered[idx], 3)
            return {"p50_ms": pct(0.5), "p95_ms": pct(0.95),
                    "max_ms": round(ordered[-1], 3), "n": len(ordered)}

        return {
            "ui_tick": agg(self._tick_ms),
            "submit": agg(self._submit_ms),
            "polls": self.poll_count,
            "alerts_fired": self.alerts.fired,
            "sound_plays": self.alerts.sound.play_count,
            "desktop_notifications": len(self.alerts.desktop.sent),
            "phone_push_attempts": len(self.alerts.phone.attempts) if self.alerts.phone else 0,
        }

    def shutdown(self) -> None:
        try:
            self.bridge.shutdown()
        except Exception:
            pass
