# providers/anthropic.py — Anthropic Claude adapter (streaming Messages API with vision).
"""POST /v1/messages with stream=true; SSE `content_block_delta` text events are
parsed into actions as they arrive."""
from __future__ import annotations

import json
from collections.abc import Iterator

from .base import ActorRequest, BaseProvider, Event, StreamingActionParser, build_task_prompt


class AnthropicProvider(BaseProvider):
    name = "anthropic"
    default_planner_model = "claude-sonnet-4-5"
    default_actor_model = "claude-haiku-4-5"

    def _headers(self) -> dict[str, str]:
        return {"Content-Type": "application/json", "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01"}

    def _content(self, req: ActorRequest) -> list[dict]:
        blocks: list[dict] = []
        if req.frame is not None:
            mime, b64 = req.frame.to_b64()
            blocks.append({"type": "image",
                           "source": {"type": "base64", "media_type": mime, "data": b64}})
        blocks.append({"type": "text", "text": build_task_prompt(req)})
        return blocks

    def stream_actions(self, req: ActorRequest, role: str = "actor") -> Iterator[Event]:
        self.require_key()
        model = self.planner_model if role == "planner" else self.actor_model
        payload = {"model": model, "max_tokens": 2048, "stream": True,
                   "messages": [{"role": "user", "content": self._content(req)}]}
        parser = StreamingActionParser()
        url = f"{self.base_url or 'https://api.anthropic.com/v1'}/messages"
        for data in self.post_sse(url, payload):
            if data == "[DONE]":
                break
            try:
                ev = json.loads(data)
            except Exception:
                continue
            if ev.get("type") == "content_block_delta":
                text = (ev.get("delta") or {}).get("text") or ""
                if text:
                    for a in parser.feed(text):
                        yield ("action", a)
                    yield ("text", text)
            elif ev.get("type") == "error":
                from .base import ProviderError
                raise ProviderError(f"Anthropic error event: {ev.get('error')}")
        for a in parser.finish():
            yield ("action", a)
        yield ("done", "")

    def health(self) -> dict:
        if not self.api_key:
            return {"ok": False, "provider": self.name, "detail": "no API key saved yet — add one in Settings"}
        return {"ok": True, "provider": self.name,
                "detail": f"key present; planner={self.planner_model} actor={self.actor_model}"}
