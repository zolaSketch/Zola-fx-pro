"""Quality layer (Step 7): check the answer before it is submitted.

On by default (``Settings.quality_enabled``), switchable off. The gate
runs in the engine *before* the final submit click (and before returning
an extracted answer) and asks three cheap questions:

(a) **Rules** — re-read the task instructions: every requested fill /
    select must have a value (a vault key counts as filled — the real
    value stays local), every requested checkbox must be checked.
(b) **Cheap verification pass** — empty, copied, generic or off-topic
    answers are flagged by fast heuristics, plus an optional second
    pass through the cheap model (``quality_cheap_model`` /
    planner-provided ``cheap_check``) when one is configured. Vault
    values are redacted to ``***`` before any model sees the answer.
(c) **Never submit a guess** — a fail/unsure verdict parks the task on
    the human wait list with the filled form intact; the user reviews,
    then resumes and the submit proceeds.

Speed: heuristics are sub-millisecond; the whole gate is hard-capped by
``Settings.quality_max_seconds`` (the engine enforces the cap with
``asyncio.wait_for``) and its cost is recorded on the task timing
(``quality_seconds``). The check itself runs as its own coroutine so it
overlaps engine bookkeeping instead of serialising behind actions.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from fastbot.agent.planner import Action, DeterministicLocalPlanner

VAULT_PLACEHOLDER = "***vault***"

_GENERIC_VALUES = {
    "test", "testing", "abc", "xyz", "asdf", "hello", "hi", "n/a", "na",
    "none", "null", "todo", "tbd", "lorem ipsum", "placeholder", "sample",
    "example", "dummy", "fake", "xxx", "123", "1234", "12345", "password",
    ".", "..", "ok", "okay",
}
_FREE_TEXT_HINTS = (
    "comment", "review", "answer", "message", "feedback", "summary",
    "description", "explain", "opinion", "note", "essay", "response",
    "describe", "why",
)
_STOPWORDS = {
    "the", "a", "an", "and", "or", "to", "of", "with", "in", "on", "for",
    "fill", "click", "then", "select", "check", "enter", "type", "set",
    "please", "task", "page", "button", "field", "value", "your", "you",
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _keywords(text: str) -> set[str]:
    return {w for w in _norm(text).split() if len(w) > 2 and w not in _STOPWORDS}


@dataclass
class QualityVerdict:
    verdict: str  # pass | fail | unsure
    reasons: list = field(default_factory=list)
    seconds: float = 0.0
    cheap_model_used: bool = False

    @property
    def ok_to_submit(self) -> bool:
        return self.verdict == "pass"


def redact_answer(filled: dict) -> dict:
    """Strip vault-resolved values before anything leaves the process."""
    out = {}
    for label, value in (filled or {}).items():
        if value is VAULT_PLACEHOLDER or (isinstance(value, str) and value == VAULT_PLACEHOLDER):
            out[label] = VAULT_PLACEHOLDER
        else:
            out[label] = str(value)[:500]
    return out


class QualityChecker:
    """Deterministic cheap checks + optional cheap-model second pass."""

    def heuristic_check(
        self,
        instruction: str,
        filled: dict,
        checked: set | None = None,
        extracted_text: str = "",
        is_extract_task: bool = False,
        page_title: str = "",
    ) -> QualityVerdict:
        """filled: {field label: value or VAULT_PLACEHOLDER}.
        checked: normalized labels the user asked to check."""
        reasons: list[str] = []
        verdict = "pass"
        checked = checked or set()
        desired = DeterministicLocalPlanner.parse(instruction or "")

        # (a) rule re-read: everything asked for must be present.
        filled_norm = {_norm(k): v for k, v in (filled or {}).items()}
        for want in desired:
            t = _norm(want.target)
            if want.kind in {"fill", "select"}:
                value = filled_norm.get(t)
                if value is None and want.vault_key:
                    value = VAULT_PLACEHOLDER
                if value is None or (isinstance(value, str) and not value.strip()
                                     and value != VAULT_PLACEHOLDER):
                    reasons.append(f"rule: '{want.target}' was asked for but is empty")
                    verdict = "fail"
            elif want.kind == "check":
                if t not in checked:
                    reasons.append(f"rule: '{want.target}' was asked to be checked but is not")
                    verdict = "fail"

        # (b) empty / copied / generic / off-topic heuristics.
        values = [v for v in (filled or {}).values()
                  if isinstance(v, str) and v != VAULT_PLACEHOLDER]
        for label, value in (filled or {}).items():
            if not isinstance(value, str) or value == VAULT_PLACEHOLDER:
                continue
            text = value.strip()
            label_norm = _norm(label)
            is_free_text = any(h in label_norm for h in _FREE_TEXT_HINTS)
            if not text:
                reasons.append(f"empty: '{label}' has no value")
                verdict = "fail"
                continue
            if is_free_text and _norm(text) in _GENERIC_VALUES:
                reasons.append(f"generic: '{label}' answer looks like a placeholder")
                verdict = "fail"
            elif is_free_text and len(text) < 3:
                reasons.append(f"generic: '{label}' answer is too short to be real")
                verdict = "fail"
            if page_title and _norm(text) == _norm(page_title) and len(text) > 3:
                reasons.append(f"copied: '{label}' just repeats the page title")
                verdict = "fail"
            if is_free_text:
                overlap = _keywords(text) & _keywords(instruction)
                if text and not overlap and len(text) >= 8:
                    reasons.append(f"off-topic?: '{label}' shares no words with the instruction")
                    if verdict == "pass":
                        verdict = "unsure"
        # Copied across fields: the same long value pasted everywhere.
        non_empty = [v.strip().lower() for v in values if v.strip()]
        if len(non_empty) >= 3 and len(set(non_empty)) == 1 and len(non_empty[0]) > 3:
            reasons.append("copied: identical answer pasted into every field")
            verdict = "fail"

        # Extract-style tasks: the answer is the page text itself.
        if is_extract_task:
            if not (extracted_text or "").strip():
                reasons.append("empty: extracted answer is blank")
                verdict = "fail"
            elif len((extracted_text or "").strip()) < 10 and (filled or {}):
                reasons.append("generic: extracted answer is suspiciously short")
                if verdict == "pass":
                    verdict = "unsure"
        return QualityVerdict(verdict=verdict, reasons=reasons)

    async def cheap_model_pass(
        self,
        instruction: str,
        filled: dict,
        cheap_check: Callable[[str], Awaitable[str]],
    ) -> str:
        """Ask the cheap model to eyeball the (redacted) answer.
        Returns 'pass' | 'fail' | 'unsure'."""
        redacted = redact_answer(filled)
        prompt = (
            "You are checking a micro-task answer BEFORE it is submitted.\n"
            f"Instruction: {instruction}\n"
            f"Answer fields (vault values redacted): {redacted}\n"
            "Reply with exactly one word: PASS if the answer looks complete, "
            "specific and on-topic; FAIL if it is empty, generic, copied or "
            "off-topic; UNSURE if you cannot tell."
        )
        reply = (await cheap_check(prompt) or "").strip().lower()
        for word in ("fail", "unsure", "pass"):
            if reply.startswith(word):
                return word
        return "unsure"

    async def check(
        self,
        instruction: str,
        filled: dict,
        checked: set | None = None,
        extracted_text: str = "",
        is_extract_task: bool = False,
        page_title: str = "",
        cheap_check: Callable[[str], Awaitable[str]] | None = None,
        max_seconds: float = 3.0,
    ) -> QualityVerdict:
        """Full gate: heuristics first (instant), cheap model second
        (hard-capped). Never raises; a timeout degrades to 'unsure'."""
        started = time.perf_counter()
        verdict = self.heuristic_check(
            instruction, filled, checked=checked,
            extracted_text=extracted_text, is_extract_task=is_extract_task,
            page_title=page_title,
        )
        verdict.seconds = time.perf_counter() - started
        if cheap_check is None or verdict.verdict == "fail":
            return verdict  # a clear heuristic fail needs no second opinion

        async def _run() -> str:
            return await self.cheap_model_pass(instruction, filled, cheap_check)

        try:
            outcome = await asyncio.wait_for(_run(), timeout=max(0.1, max_seconds))
            verdict.cheap_model_used = True
            if outcome == "fail":
                verdict.verdict = "fail"
                verdict.reasons.append("cheap-model pass: answer looks empty/generic/copied/off-topic")
            elif outcome == "unsure" and verdict.verdict == "pass":
                verdict.verdict = "unsure"
                verdict.reasons.append("cheap-model pass: unsure")
        except asyncio.TimeoutError:
            verdict.reasons.append(
                f"cheap-model pass timed out after {max_seconds}s — treated as unsure")
            if verdict.verdict == "pass":
                verdict.verdict = "unsure"
        except Exception as exc:  # a broken checker must not submit blind
            verdict.reasons.append(f"cheap-model pass unavailable ({type(exc).__name__}) — treated as unsure")
            if verdict.verdict == "pass":
                verdict.verdict = "unsure"
        verdict.seconds = time.perf_counter() - started
        return verdict


def candidate_answer(actions: list[Action], completed_actions: list[Action] | None = None):
    """Build the (filled, checked) candidate answer from planned + already
    executed actions. Vault-backed values become placeholders — the real
    value never reaches the quality layer's model pass."""
    filled: dict[str, str] = {}
    checked: set[str] = set()
    for action in list(completed_actions or []) + list(actions or []):
        if action.kind in {"fill", "select"}:
            if action.vault_key:
                filled[action.target] = VAULT_PLACEHOLDER
            elif action.value is not None:
                filled[action.target] = action.value
        elif action.kind == "check":
            checked.add(_norm(action.target))
        elif action.kind == "uncheck":
            checked.discard(_norm(action.target))
    return filled, checked


_SUBMIT_WORDS = {"submit", "send", "finish", "complete"}


def is_submit_click(action: Action) -> bool:
    if action.kind != "click":
        return False
    target = _norm(action.target)
    return any(word in target.split() for word in _SUBMIT_WORDS) or target in {"submit answer", "send answer"}
