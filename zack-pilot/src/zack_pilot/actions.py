# actions.py — the action schema every provider must emit, plus tolerant JSON parsing.
"""Models return JSON like {"actions":[{"type":"click","x":500,"y":250}, ...]}.
Coordinates are 0..1000 relative (the convention used by computer-use APIs),
so a downscaled/cropped frame never breaks targeting. Element clicks carry a
UI Automation element id instead of coordinates when available."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

ACTION_TYPES = {
    "click", "double_click", "move", "drag", "scroll", "type", "key",
    "open_app", "wait", "done", "ask_user", "click_element", "set_text", "note",
}


@dataclass
class Action:
    type: str
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    button: str = "left"
    text: str = ""
    keys: list[str] = field(default_factory=list)
    ms: int = 0
    element_id: str = ""
    irreversible_hint: bool = False   # model says "this cannot be undone"
    reversible_prep: bool = False     # safe to start speculatively (open/focus/scroll)
    raw: dict[str, Any] = field(default_factory=dict)

    def describe(self) -> str:
        t = self.type
        if t in ("click", "double_click"):
            return f"{t} at ({self.x},{self.y})" + (f" element {self.element_id}" if self.element_id else "")
        if t == "click_element":
            return f"click element {self.element_id}"
        if t == "type":
            return f"type {self.text[:60]!r}"
        if t == "set_text":
            return f"set text of {self.element_id or 'focused field'} to {self.text[:60]!r}"
        if t == "key":
            return f"press {'+'.join(self.keys)}"
        if t == "open_app":
            return f"open {self.text}"
        if t == "scroll":
            return f"scroll at ({self.x},{self.y})"
        if t == "drag":
            return f"drag ({self.x},{self.y}) -> ({self.x2},{self.y2})"
        if t == "wait":
            return f"wait {self.ms}ms"
        if t == "done":
            return f"done: {self.text[:80]}"
        if t == "ask_user":
            return f"ask user: {self.text[:80]}"
        return t

    def to_dict(self) -> dict:
        return {"type": self.type, "x": self.x, "y": self.y, "x2": self.x2, "y2": self.y2,
                "button": self.button, "text": self.text, "keys": self.keys, "ms": self.ms,
                "element_id": self.element_id}


def _num(d: dict, *names: str) -> int | None:
    for n in names:
        v = d.get(n)
        if isinstance(v, (int, float)):
            return int(v)
    return None


def coerce_action(d: Any) -> Action | None:
    if not isinstance(d, dict):
        return None
    t = str(d.get("type") or d.get("action") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if t not in ACTION_TYPES:
        return None
    keys = d.get("keys") or d.get("key") or d.get("combo") or []
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.replace("+", " ").split() if k.strip()]
    text = str(d.get("text") or d.get("value") or d.get("app") or d.get("name") or "")
    a = Action(
        type=t,
        x=_num(d, "x", "X", "px", "coordinate_x"),
        y=_num(d, "y", "Y", "py", "coordinate_y"),
        x2=_num(d, "x2", "x_end", "to_x"),
        y2=_num(d, "y2", "y_end", "to_y"),
        button=str(d.get("button") or "left").lower(),
        text=text,
        keys=[str(k) for k in keys],
        ms=int(_num(d, "ms", "duration_ms", "duration") or 0),
        element_id=str(d.get("element_id") or d.get("element") or d.get("id") or ""),
        irreversible_hint=bool(d.get("irreversible") or d.get("requires_confirmation")),
        reversible_prep=bool(d.get("reversible_prep")),
        raw=d,
    )
    if t == "scroll":
        a.x = a.x if a.x is not None else 500
        a.y = a.y if a.y is not None else 500
        if d.get("dy") not in (None,):
            a.ms = int(d["dy"]) if isinstance(d.get("dy"), (int, float)) else a.ms
        if d.get("amount") not in (None,):
            a.text = str(d.get("amount"))
    if t in ("click", "double_click", "click_element") and a.element_id and a.x is None:
        pass  # executor resolves via UIA
    if t in ("click", "double_click", "move", "drag") and a.x is None and not a.element_id:
        return None  # a pixel action with no target is useless; drop it loudly upstream
    if t == "wait" and a.ms <= 0:
        a.ms = 300
    return a


def extract_json_objects(text: str) -> list[Any]:
    """Yield complete JSON values found in a (possibly streamed) text buffer.

    Used for streaming: as tokens arrive we pull out each finished action
    object immediately instead of waiting for the whole reply."""
    out: list[Any] = []
    i, n = 0, len(text)
    dec = json.JSONDecoder()
    while i < n:
        ch = text[i]
        if ch in "{[":
            try:
                val, end = dec.raw_decode(text[i:])
            except json.JSONDecodeError:
                break  # incomplete object; wait for more tokens
            out.append(val)
            i += end
        else:
            i += 1
    return out


def parse_actions(text: str) -> list[Action]:
    """Parse every complete action from model output text (tolerant of prose)."""
    actions: list[Action] = []
    for val in extract_json_objects(text):
        actions.extend(_actions_from_value(val))
    if not actions:
        # last resort: fenced json blocks
        for block in re.findall(r"```(?:json)?\s*(.*?)```", text, re.S):
            for val in extract_json_objects(block):
                actions.extend(_actions_from_value(val))
    return actions


def _actions_from_value(val: Any) -> list[Action]:
    if isinstance(val, list):
        return [a for a in (coerce_action(v) for v in val) if a]
    if isinstance(val, dict):
        if isinstance(val.get("actions"), list):
            return [a for a in (coerce_action(v) for v in val["actions"]) if a]
        a = coerce_action(val)
        return [a] if a else []
    return []
