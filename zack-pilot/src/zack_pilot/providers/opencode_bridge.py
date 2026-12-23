# providers/opencode_bridge.py — reuse any provider/key already configured in OpenCode.
"""OpenCode has no model of its own: it fronts Anthropic/OpenAI/Google/local
models with the user's existing setup. Zack Pilot talks to a local OpenCode
server (`opencode serve`, default http://127.0.0.1:4096): it reads the
configured providers, creates/reuses a session, sends the task + current
frame + UI-element list as a message, and parses the reply into actions.
If the server is not running, health() explains exactly how to start it —
Zack Pilot never asks for a second copy of a key OpenCode already holds."""
from __future__ import annotations

import json
import shutil
import urllib.request
from collections.abc import Iterator

from ..actions import parse_actions
from .base import ActorRequest, BaseProvider, Event, ProviderError, build_task_prompt

DEFAULT_BASE = "http://127.0.0.1:4096"


class OpenCodeBridgeProvider(BaseProvider):
    name = "opencode"
    needs_key = False  # keys live in OpenCode's own config, by design

    def __init__(self, **kw):
        super().__init__(**kw)
        if not self.base_url:
            self.base_url = DEFAULT_BASE
        self._session_id: str | None = None

    # ---------- discovery ----------
    def _get(self, path: str) -> dict:
        req = urllib.request.Request(f"{self.base_url}{path}", method="GET",
                                     headers={"Accept": "application/json"})
        with self._opener(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8", "ignore") or "{}")

    def configured_providers(self) -> list[str]:
        try:
            data = self._get("/config/providers")
            providers = data.get("providers") or data.get("data") or []
            out = []
            for p in providers if isinstance(providers, list) else []:
                if isinstance(p, dict) and p.get("id"):
                    out.append(str(p["id"]))
            return out
        except Exception:
            return []

    def health(self) -> dict:
        cli = shutil.which("opencode")
        try:
            self._get("/global/health")
            provs = self.configured_providers()
            detail = (f"OpenCode server reachable at {self.base_url}; "
                      f"providers configured in OpenCode: {', '.join(provs) or '(none listed — run: opencode auth list)'}; "
                      "Zack Pilot reuses those keys.")
            return {"ok": True, "provider": self.name, "detail": detail}
        except Exception as e:  # noqa: BLE001
            cli_note = (f"opencode CLI found at {cli}" if cli else "opencode CLI not found on PATH")
            return {"ok": False, "provider": self.name,
                    "detail": (f"OpenCode server not reachable at {self.base_url} ({e}). "
                               f"Start it with: opencode serve --port 4096  ({cli_note}), "
                               "configure your provider there once (`opencode auth`), "
                               "then Zack Pilot can reuse it with no extra key.")}

    # ---------- session + messaging ----------
    def _ensure_session(self) -> str:
        if self._session_id:
            return self._session_id
        try:
            created = self.post_json(f"{self.base_url}/session", {})
        except ProviderError:
            # some versions want a title
            created = self.post_json(f"{self.base_url}/session", {"title": "Zack Pilot"})
        sid = created.get("id") or (created.get("data") or {}).get("id")
        if not sid:
            raise ProviderError("OpenCode server did not return a session id. "
                                "Check `opencode serve` version/ logs.")
        self._session_id = str(sid)
        return self._session_id

    def stream_actions(self, req: ActorRequest, role: str = "actor") -> Iterator[Event]:
        h = self.health()
        if not h["ok"]:
            raise ProviderError(h["detail"])
        sid = self._ensure_session()
        parts: list[dict] = [{"type": "text", "text": build_task_prompt(req)}]
        if req.frame is not None:
            mime, b64 = req.frame.to_b64()
            parts.append({"type": "file", "mime": mime,
                          "url": f"data:{mime};base64,{b64}", "filename": "screen.jpg"})
        try:
            reply = self.post_json(f"{self.base_url}/session/{sid}/message",
                                   {"parts": parts})
        except ProviderError as e:
            raise ProviderError(
                f"OpenCode bridge request failed ({e}). If your OpenCode version "
                "differs, run `opencode serve` and check its API docs; Zack Pilot "
                "will also work with a direct provider key in Settings.") from e
        text = _extract_reply_text(reply)
        yield ("text", text)
        for a in parse_actions(text):
            yield ("action", a)
        yield ("done", "")


def _extract_reply_text(reply: dict) -> str:
    """Pull assistant text out of OpenCode message shapes (defensive)."""
    texts: list[str] = []
    def walk(x):
        if isinstance(x, dict):
            if x.get("type") == "text" and isinstance(x.get("text"), str):
                texts.append(x["text"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(reply)
    return "\n".join(texts)
