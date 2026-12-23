# config.py — user settings (provider/model/fps/lists). NEVER stores API keys.
"""Settings live in %LOCALAPPDATA%\\ZackPilot\\settings.json on Windows
(~/.config/zack-pilot on other OSes). Keys are only in Credential Manager."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field


def default_config_dir() -> str:
    env = os.environ.get("ZACKPILOT_CONFIG_DIR")
    if env:
        return env
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "ZackPilot")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/ZackPilot")
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(xdg, "zack-pilot")


@dataclass
class Settings:
    provider: str = "openai"              # anthropic|openai|google|openrouter|ollama|lmstudio|opencode|simulated
    planner_model: str = ""                # empty = provider default planner
    actor_model: str = ""                  # empty = same as planner; set a fast/cheap model for speed
    base_url: str = ""                     # override for local servers (ollama/lmstudio/opencode)
    fps: int = 20                          # capture rate 15..30 recommended
    max_frame_width: int = 1280
    change_threshold: float = 8.0
    mouse_speed: float = 1.0               # cursor travel multiplier (follow-along vs fast)
    allow_apps: list[str] = field(default_factory=list)
    deny_apps: list[str] = field(default_factory=list)
    confirm_high_risk: bool = True
    speculative_voice: bool = True         # start reversible prep steps from partial speech
    custom_instructions: str = ""
    # simulated-provider knobs (benchmark/tests only; clearly labelled in output)
    sim_latency_ms: int = 900

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Settings:
        allowed = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (d or {}).items() if k in allowed})


class Config:
    def __init__(self, config_dir: str | None = None):
        self.dir = config_dir or default_config_dir()
        self.path = os.path.join(self.dir, "settings.json")
        self.settings = self.load()

    def load(self) -> Settings:
        try:
            with open(self.path, encoding="utf-8") as f:
                return Settings.from_dict(json.load(f))
        except Exception:
            return Settings()

    def save(self, settings: Settings | None = None) -> Settings:
        if settings is not None:
            self.settings = settings
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.settings.to_dict(), f, indent=2)
        os.replace(tmp, self.path)
        return self.settings
