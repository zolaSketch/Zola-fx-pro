# providers/openai_compat.py — OpenAI, OpenRouter, Ollama and LM Studio (all OpenAI-compatible).
"""One adapter, four endpoints. Vision messages follow the OpenAI chat format;
replies are consumed as SSE so actions execute the moment they stream in."""
from __future__ import annotations

import json
from collections.abc import Iterator

from .base import (
    ActorRequest,
    BaseProvider,
    Event,
    StreamingActionParser,
    build_task_prompt,
)


class OpenAICompatProvider(BaseProvider):
    """Covers OpenAI / OpenRouter / Ollama / LM Studio / any compat server."""

    def __init__(self, name: str, default_base: str, **kw):
        super().__init__(**kw)
        self.name = name
        if not self.base_url:
            self.base_url = default_base

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        if self.name == "openrouter":
            h["HTTP-Referer"] = "https://github.com/zolaSketch/Zola-fx-pro"
            h["X-Title"] = "Zack Pilot"
        return h

    def _messages(self, req: ActorRequest) -> list[dict]:
        content: list[dict] = [{"type": "text", "text": build_task_prompt(req)}]
        if req.frame is not None:
            mime, b64 = req.frame.to_b64()
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{b64}"}})
        return [{"role": "user", "content": content}]

    def stream_actions(self, req: ActorRequest, role: str = "actor") -> Iterator[Event]:
        self.require_key()
        model = self.planner_model if role == "planner" else self.actor_model
        if not model:
            from .base import ProviderError
            raise ProviderError(f"no model configured for {self.name} — set one in Settings.")
        payload = {"model": model, "stream": True, "temperature": 0.2,
                   "messages": self._messages(req)}
        parser = StreamingActionParser()
        for data in self.post_sse(f"{self.base_url}/chat/completions", payload):
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except Exception:
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or choices[0].get("message") or {}
            text = delta.get("content") or ""
            if text:
                for a in parser.feed(text):
                    yield ("action", a)
                yield ("text", text)
        for a in parser.finish():
            yield ("action", a)
        yield ("done", "")

    def health(self) -> dict:
        if self.needs_key and not self.api_key and self.name not in ("ollama", "lmstudio"):
            return {"ok": False, "provider": self.name,
                    "detail": "no API key saved yet — add one in Settings"}
        try:
            req_url = f"{self.base_url}/models"
            import urllib.request
            r = urllib.request.Request(req_url, headers=self._headers())
            with self._opener(r, timeout=min(self.timeout, 15)) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore") or "{}")
            ids = [m.get("id") for m in (data.get("data") or [])][:5]
            return {"ok": True, "provider": self.name,
                    "detail": f"reachable; models include: {', '.join([i for i in ids if i]) or '(list empty)'}"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "provider": self.name, "detail": f"unreachable: {e}"}


def make_openai(**kw) -> OpenAICompatProvider:
    return OpenAICompatProvider(name="openai", default_base="https://api.openai.com/v1",
                                planner_model=kw.pop("planner_model", "") or "gpt-4o",
                                actor_model=kw.pop("actor_model", "") or "gpt-4o-mini", **kw)


def make_openrouter(**kw) -> OpenAICompatProvider:
    return OpenAICompatProvider(
        name="openrouter", default_base="https://openrouter.ai/api/v1",
        planner_model=kw.pop("planner_model", "") or "openai/gpt-4o",
        actor_model=kw.pop("actor_model", "") or "openai/gpt-4o-mini", **kw)


def make_ollama(**kw) -> OpenAICompatProvider:
    p = OpenAICompatProvider(
        name="ollama", default_base="http://127.0.0.1:11434/v1",
        planner_model=kw.pop("planner_model", "") or "llava",
        actor_model=kw.pop("actor_model", "") or "llava", **kw)
    p.needs_key = False
    return p


def make_lmstudio(**kw) -> OpenAICompatProvider:
    p = OpenAICompatProvider(
        name="lmstudio", default_base="http://127.0.0.1:1234/v1",
        planner_model=kw.pop("planner_model", "") or "",
        actor_model=kw.pop("actor_model", "") or "", **kw)
    p.needs_key = False
    return p
