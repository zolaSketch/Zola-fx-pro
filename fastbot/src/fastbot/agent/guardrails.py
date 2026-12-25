"""Human-stop guardrails (Step 4): captcha / human check / money movement.

Pure detection functions (unit-testable without a browser). The engine
turns a detection into a HumanPause: that task is parked on the wait list
with its browser context retained, its concurrency slot freed, and it
resumes from its checkpoint after the user finishes the check. The app
NEVER solves a captcha and NEVER executes a money-movement click itself —
a money click that caused a pause is dropped on resume (the user performs
it manually), everything after it continues.

Guard keys in a checkpoint's ``acked_guards`` set suppress re-pausing on
the same trigger after the user has dealt with it (e.g. a reCAPTCHA widget
that still exists on the page after being solved).
"""
from __future__ import annotations

from fastbot.agent.planner import Action, _norm
from fastbot.browser.page_reader import PageSnapshot

MONEY_WORDS = (
    "withdraw",
    "withdrawal",
    "cash out",
    "cashout",
    "payout",
    "pay out",
    "deposit",
    "add funds",
    "top up",
)
_MONEY_NORM_WORDS = tuple(_norm(word) for word in MONEY_WORDS)


def is_money_text(text: str) -> bool:
    """True if text mentions moving money (withdraw/deposit/...)."""
    normed = f" {_norm(text)} "
    return any(word in normed for word in _MONEY_NORM_WORDS)


def snapshot_guard(snapshot: PageSnapshot, acked: frozenset[str] | set[str]) -> tuple[str, str, str] | None:
    """Return (guard_key, reason, detail) for an unacked page signal."""
    for signal in snapshot.signals:
        key = f"signal:{signal}"
        if key not in acked:
            return key, "captcha_or_human_check", f"page signal: {signal}"
    return None


def money_click_guard(actions: list[Action], acked: frozenset[str] | set[str]) -> tuple[str, int, Action] | None:
    """First money-movement click in a plan: (guard_key, index, action)."""
    for index, action in enumerate(actions):
        if action.kind == "click" and is_money_text(action.target):
            key = f"money:{_norm(action.target)}"
            if key not in acked:
                return key, index, action
    return None
