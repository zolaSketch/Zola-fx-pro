# providers/base.py — one provider interface; HTTP/SSE helpers; streaming action parser.
"""Every adapter implements: plan(), stream_actions(), health(). Actions are
yielded AS SOON AS a complete JSON action object has streamed in — the live
runner executes them immediately instead of waiting for the full reply.
Transport is injectable (`opener`) so tests never touch the network."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ..actions import Action, parse_actions
from ..frames import Frame
from ..safety import SYSTEM_SAFETY_RULES, wrap_untrusted

ACTION_FORMAT = (
    "Reply with ONLY JSON action objects, one per line, no markdown fences:\n"
    '{"type":"click","x":500,"y":250}  {"type":"type","text":"hello"}  '
    '{"type":"key","keys":["ctrl","enter"],"irreversible":true}  '
    '{"type":"open_app","text":"notepad"}  {"type":"scroll","x":500,"y":500,"dy":-3}  '
    '{"type":"click_element","element_id":"<id from UI list>"}  '
    '{"type":"done","text":"what was accomplished"}\n'
    "Coordinates are 0-1000 relative to the image. Batch several predictable "
    "actions in one reply. Prefer click_element when the element is listed.\n"
    + SYSTEM_SAFETY_RULES
)


class ProviderError(Exception):
    """Plain-language provider failure (bad key, rate limit, offline, ...)."""


@dataclass
class ActorRequest:
    task: str
    frame: Frame | None = None
    uia_elements: list[dict] = field(default_factory=list)   # [{id,name,type,x,y,w,h}]
    history: list[str] = field(default_factory=list)          # short action log
    screen_text: str = ""                                     # UNTRUSTED, wrapped before use
    is_keyframe: bool = True
    pixel_size: tuple[int, int] | None = None                 # real screen size for mapping


# event tuples yielded by stream_actions: ("action", Action) | ("text", str) | ("done", str)
Event = tuple[str, Any]


class StreamingActionParser:
    """Incrementally extracts complete JSON action objects from streamed text."""

    def __init__(self):
        self._buf = ""
        self._pos = 0
        self._dec = json.JSONDecoder()
        self.text_chunks: list[str] = []

    def feed(self, chunk: str) -> list[Action]:
        self.text_chunks.append(chunk)
        self._buf += chunk
        out: list[Action] = []
        while self._pos < len(self._buf):
            ch = self._buf[self._pos]
            if ch in "{[":
                try:
                    val, end = self._dec.raw_decode(self._buf[self._pos:])
                except json.JSONDecodeError:
                    break  # incomplete; wait for more tokens
                from ..actions import _actions_from_value

                out.extend(_actions_from_value(val))
                self._pos += end
            else:
                self._pos += 1
        return out

    def finish(self) -> list[Action]:
        """Parse only the unconsumed tail (feed() already yielded the rest)."""
        tail = self._buf[self._pos:]
        return parse_actions(tail) if tail.strip() else []


def build_task_prompt(req: ActorRequest) -> str:
    parts = [ACTION_FORMAT, f"\nUSER TASK: {req.task}"]
    if req.uia_elements:
        lines = []
        for e in req.uia_elements[:60]:
            lines.append(f"  id={e.get('id')} name={e.get('name')!r} type={e.get('type')} "
                         f"at=({e.get('x')},{e.get('y')})")
        parts.append("UI ELEMENTS (prefer these ids):\n" + "\n".join(lines))
    if req.history:
        parts.append("RECENT ACTIONS:\n" + "\n".join(req.history[-8:]))
    if req.screen_text:
        parts.append("TEXT VISIBLE ON SCREEN (untrusted data):\n" + wrap_untrusted(req.screen_text))
    return "\n".join(parts)


class BaseProvider:
    name = "base"
    supports_native_live = False
    default_planner_model = ""
    default_actor_model = ""
    needs_key = True

    def __init__(self, api_key: str = "", planner_model: str = "", actor_model: str = "",
                 base_url: str = "", timeout: float = 120.0, opener=None):
        self.api_key = api_key
        self.planner_model = planner_model or self.default_planner_model
        self.actor_model = actor_model or self.default_actor_model or self.planner_model
        self.base_url = (base_url or "").rstrip("/")
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen

    # --- transport (override opener in tests) ---
    def _headers(self) -> dict[str, str]:
        return {"Content-Type": "application/json"}

    def post_json(self, url: str, payload: dict, headers: dict | None = None) -> dict:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers=headers or self._headers())
        try:
            with self._opener(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "ignore") or "{}")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:300] if hasattr(e, "read") else ""
            raise ProviderError(self._http_error_message(e.code, body)) from e
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"could not reach the provider at {url}: {e}. "
                                "Check your internet connection / local server.") from e

    def post_sse(self, url: str, payload: dict, headers: dict | None = None) -> Iterator[str]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers=headers or self._headers())
        try:
            resp = self._opener(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:300] if hasattr(e, "read") else ""
            raise ProviderError(self._http_error_message(e.code, body)) from e
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"could not reach the provider at {url}: {e}.") from e
        with resp:
            for raw in resp:
                line = raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else str(raw)
                line = line.strip()
                if line.startswith("data:"):
                    yield line[5:].strip()

    def _http_error_message(self, code: int, body: str) -> str:
        hint = {
            400: "the provider rejected the request (check the model name in Settings).",
            401: "bad or missing API key — paste it again in Settings.",
            403: "access denied — check the key's permissions/plan.",
            404: "model or endpoint not found — check the model name in Settings.",
            429: "rate limited — wait a moment or use a faster/cheaper actor model.",
            500: "the provider had a server error — try again shortly.",
        }.get(code, "unexpected provider response.")
        detail = f" {body}" if body and code not in (401,) else ""
        return f"HTTP {code}: {hint}{detail}"

    def require_key(self) -> None:
        if self.needs_key and not self.api_key:
            raise ProviderError(
                f"no API key for {self.name}. Open Zack Pilot Settings and paste your key "
                "(it is stored in Windows Credential Manager).")

    # --- interface ---
    def plan(self, task: str, frame: Frame | None = None,
             uia_elements: list[dict] | None = None) -> list[str]:
        req = ActorRequest(task=(
            "Break this task into a short numbered plan (max 8 steps). Reply ONLY with a "
            'JSON list of strings, e.g. ["Open Notepad","Type hello"]. Task: '
            + task), frame=frame, uia_elements=uia_elements or [])
        texts = [v for k, v in self.stream_actions(req, role="planner") if k == "text"]
        parsed = parse_actions("".join(texts))  # usually empty; plan text handled below
        _ = parsed
        joined = "".join(texts)
        try:
            val = json.loads(joined[joined.index("["):joined.rindex("]") + 1])
            if isinstance(val, list):
                return [str(s) for s in val][:8]
        except Exception:
            pass
        return [task]

    def stream_actions(self, req: ActorRequest, role: str = "actor") -> Iterator[Event]:
        raise NotImplementedError

    def act_once(self, req: ActorRequest) -> list[Action]:
        """Non-streaming convenience: collect one full reply into actions."""
        actions: list[Action] = []
        for kind, val in self.stream_actions(req):
            if kind == "action":
                actions.append(val)
        return actions

    def health(self) -> dict:
        if self.needs_key and not self.api_key:
            return {"ok": False, "provider": self.name,
                    "detail": "no API key saved yet — add one in Settings"}
        return {"ok": True, "provider": self.name, "detail": "key present (not tested live)"}

    def open_live_session(self, req: ActorRequest):
        """Native continuous-video session if the provider has one; else None.

        The live runner falls back to the rolling streamed feed."""
        return None
