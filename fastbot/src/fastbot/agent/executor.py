"""Executes a Plan's actions on the persistent page (Step 2: fast path).

Fast path: the whole batch (≤5 actions) runs in ONE in-page evaluate,
addressing elements by their numbered ``data-fastbot-id`` and verifying
each fill/select/check by reading the value back inside the same script.
No locator-resolution round-trips, no waits between actions, and the page
is not re-read between actions — a click ends the batch, because a click
may navigate and invalidate every ID.

Fallback: if the fast path reports a missing element/value mismatch (or
the evaluate itself fails), remaining actions run through Playwright
locators (ID selector first, then semantic label/role strategies), which
is slower but robust against framework-controlled inputs.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from playwright.async_api import Page

from fastbot.agent.planner import Action


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


@dataclass
class ExecResult:
    seconds: float = 0.0
    ok: bool = True
    completed: list[Action] = field(default_factory=list)  # actions fully applied
    failed_action: Action | None = None
    error: str | None = None
    clicked: bool = False  # a click ended the batch (page may have changed)
    used_fallback: bool = False
    # Page text captured in the same JS execution right after a click —
    # lets the engine finish without another snapshot/read round-trip.
    page_text_after_click: str | None = None


_BATCH_JS = r"""
(actions) => {
  const results = [];
  const setValue = (el, v) => {
    const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
    setter.call(el, v);
  };
  const fail = (action, reason) => ({ok: false, failed: action, reason, results});
  for (const a of actions) {
    const el = a.elementId ? document.querySelector('[data-fastbot-id="' + a.elementId + '"]') : null;
    if (!el) return fail(a, 'missing element #' + a.elementId);
    try {
      try { const r = el.getBoundingClientRect();
            if (r.bottom < 0 || r.top > window.innerHeight || r.right < 0 || r.left > window.innerWidth)
              el.scrollIntoView({block: 'center', inline: 'nearest'}); } catch (e) {}
      if (a.kind === 'fill') {
        el.focus();
        setValue(el, a.value == null ? '' : a.value);
        el.dispatchEvent(new InputEvent('input', {bubbles: true, data: a.value || ''}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        if (el.value !== (a.value || '')) return fail(a, 'fill did not stick');
        results.push({kind: a.kind, elementId: a.elementId});
      } else if (a.kind === 'select') {
        const opts = Array.from(el.options || []);
        const opt = opts.find(o => o.text.trim() === a.value || o.value === a.value);
        if (!opt) return fail(a, 'option not found');
        el.selectedIndex = opt.index;
        el.dispatchEvent(new Event('change', {bubbles: true}));
        el.dispatchEvent(new Event('input', {bubbles: true}));
        results.push({kind: a.kind, elementId: a.elementId});
      } else if (a.kind === 'check' || a.kind === 'uncheck') {
        const want = a.kind === 'check';
        if (el.checked !== want) el.click();
        if (el.checked !== want) return fail(a, 'checkbox state mismatch');
        results.push({kind: a.kind, elementId: a.elementId});
      } else if (a.kind === 'extract') {
        results.push({kind: a.kind, elementId: a.elementId || null});
      } else if (a.kind === 'click') {
        el.click();
        let pageText = '';
        try { pageText = document.body ? document.body.innerText.slice(0, 2000) : ''; } catch (e) { pageText = ''; }
        results.push({kind: a.kind, elementId: a.elementId});
        return {ok: true, results, clicked: true, pageText};
      } else {
        return fail(a, 'unknown kind ' + a.kind);
      }
    } catch (e) {
      return fail(a, String(e));
    }
  }
  return {ok: true, results};
}
"""



_HINT_BATCH_JS = r"""
(actions) => {
  const norm = (s) => String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  const setValue = (el, v) => {
    const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
  };
  const findEl = (a) => {
    if (a.hintId) { const e = document.getElementById(a.hintId); if (e) return e; }
    if (a.hintName) {
      const safe = a.hintName.replace(/["\\]/g, '');
      const e = document.querySelector('[name="' + safe + '"]');
      if (e) return e;
    }
    const want = norm(a.target || a.hintLabel || '');
    if (!want) return null;
    if (a.kind === 'click') {
      const cand = Array.from(document.querySelectorAll('button, a[href], input[type="submit"], input[type="button"], [role="button"], [role="link"]'));
      const textOf = (e) => norm(e.innerText || e.value || e.getAttribute('aria-label') || '');
      return cand.find(e => textOf(e) === want) || cand.find(e => textOf(e).includes(want)) || null;
    }
    const labels = Array.from(document.querySelectorAll('label'));
    const lab = labels.find(l => norm(l.innerText) === want) || labels.find(l => norm(l.innerText).includes(want));
    if (lab) {
      if (lab.control) return lab.control;
      if (lab.htmlFor) { const e = document.getElementById(lab.htmlFor); if (e) return e; }
      const c = lab.querySelector('input, select, textarea');
      if (c) return c;
    }
    const inputs = Array.from(document.querySelectorAll('input, select, textarea'));
    return inputs.find(e => norm(e.getAttribute('aria-label') || e.placeholder || e.name || e.id || '') === want) || null;
  };
  const results = [];
  const fail = (action, reason) => ({ok: false, failed: action, reason, results});
  const frameSrcs = Array.from(document.querySelectorAll('iframe')).map(f => f.src || '');
  if (frameSrcs.some(s => /recaptcha|hcaptcha|turnstile/i.test(s))) return {ok: false, reason: 'HUMAN_PAUSE:captcha_or_human_check:signal:captcha-iframe', results: []};
  if (document.querySelector('[data-sitekey], [class*="captcha" i], [id*="captcha" i]')) return {ok: false, reason: 'HUMAN_PAUSE:captcha_or_human_check:signal:captcha-widget', results: []};
  const lowText = document.body ? document.body.innerText.toLowerCase() : '';
  if (lowText.includes('not a robot') || lowText.includes('verify you are human') || lowText.includes('are you a robot')) return {ok: false, reason: 'HUMAN_PAUSE:captcha_or_human_check:signal:captcha-text', results: []};
  const MONEY = ['withdraw', 'withdrawal', 'cash out', 'cashout', 'payout', 'pay out', 'deposit', 'add funds', 'top up'];
  for (const a of actions) {
    const el = findEl(a);
    if (!el) return fail(a, 'hint target not found: ' + a.kind + ' ' + (a.target || a.hintLabel || a.hintId || a.hintName));
    try {
      try { const r = el.getBoundingClientRect();
            if (r.bottom < 0 || r.top > window.innerHeight || r.right < 0 || r.left > window.innerWidth)
              el.scrollIntoView({block: 'center', inline: 'nearest'}); } catch (e) {}
      if (a.kind === 'fill') {
        el.focus();
        setValue(el, a.value == null ? '' : a.value);
        el.dispatchEvent(new InputEvent('input', {bubbles: true, data: a.value || ''}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        if (el.value !== (a.value || '')) return fail(a, 'fill did not stick');
        results.push({kind: a.kind});
      } else if (a.kind === 'select') {
        const opts = Array.from(el.options || []);
        const opt = opts.find(o => o.text.trim() === a.value || o.value === a.value);
        if (!opt) return fail(a, 'option not found');
        el.selectedIndex = opt.index;
        el.dispatchEvent(new Event('change', {bubbles: true}));
        el.dispatchEvent(new Event('input', {bubbles: true}));
        results.push({kind: a.kind});
      } else if (a.kind === 'check' || a.kind === 'uncheck') {
        const wantState = a.kind === 'check';
        if (el.checked !== wantState) el.click();
        if (el.checked !== wantState) return fail(a, 'checkbox state mismatch');
        results.push({kind: a.kind});
      } else if (a.kind === 'extract') {
        results.push({kind: a.kind});
      } else if (a.kind === 'click') {
        if (MONEY.includes(norm(a.target))) return fail(a, 'HUMAN_PAUSE:money_movement:money:' + norm(a.target));
        el.click();
        let pageText = '';
        try { pageText = document.body ? document.body.innerText.slice(0, 2000) : ''; } catch (e) { pageText = ''; }
        results.push({kind: a.kind});
        return {ok: true, results, clicked: true, pageText};
      } else {
        return fail(a, 'unknown kind ' + a.kind);
      }
    } catch (e) {
      return fail(a, String(e));
    }
  }
  return {ok: true, results};
}
"""

async def _first_locator(page: Page, candidates):
    for locator in candidates:
        try:
            if await locator.count() > 0:
                return locator
        except Exception:
            continue
    return None


class ActionExecutor:
    def __init__(self, action_timeout_ms: int = 5000) -> None:
        self.action_timeout_ms = action_timeout_ms

    async def execute(self, page: Page, actions: list[Action]) -> ExecResult:
        started = time.perf_counter()
        result = ExecResult()
        if not actions:
            result.seconds = time.perf_counter() - started
            return result

        payload = [
            {"kind": a.kind, "value": a.value, "elementId": a.element_id}
            for a in actions
        ]
        fast_ok = False
        try:
            outcome = await page.evaluate(_BATCH_JS, payload)
        except Exception as exc:
            # A click that navigates can destroy the execution context
            # before the result returns. If a click was in the batch, that
            # is a successful click, not a failure: count through the click.
            message = str(exc)
            click_idx = next((i for i, a in enumerate(actions) if a.kind == "click"), None)
            if click_idx is not None and ("Execution context was destroyed" in message or "navigation" in message.lower()):
                outcome = {"ok": True, "clicked": True, "results": [{}] * (click_idx + 1), "pageText": None}
            else:
                outcome = {"ok": False, "reason": f"evaluate failed: {exc}", "results": []}

        done_count = len(outcome.get("results", []))
        result.completed = list(actions[:done_count])
        if outcome.get("ok"):
            fast_ok = True
            result.clicked = bool(outcome.get("clicked"))
            result.page_text_after_click = outcome.get("pageText") or None
            # A click ends the JS batch by design; any planned actions after
            # it belong to the next page (planner marks those incomplete),
            # so unexecuted tail actions are NOT failures here.
            result.ok = True
        else:
            result.error = str(outcome.get("reason", "fast path failed"))

        if not fast_ok:
            result.used_fallback = True
            remaining = actions[done_count:]
            try:
                await self._fallback_execute(page, remaining)
                result.completed = list(actions)
                result.ok = True
                result.error = None
                if remaining and remaining[-1].kind == "click":
                    result.clicked = True
            except Exception as exc:
                result.ok = False
                result.error = f"{result.error}; fallback: {type(exc).__name__}: {exc}"
                result.failed_action = remaining[0] if remaining else None
        result.seconds = time.perf_counter() - started
        return result


    async def execute_by_hints(self, page: Page, commands: list[dict]) -> ExecResult:
        """Step-3 replay: run stored script commands resolved by selector
        hints inside ONE evaluate — no snapshot, no planner, no model."""
        started = time.perf_counter()
        result = ExecResult()
        payload = [
            {
                "kind": c["kind"],
                "target": c.get("target", ""),
                "value": c.get("value"),
                "hintId": (c.get("hint") or {}).get("id"),
                "hintName": (c.get("hint") or {}).get("name"),
                "hintLabel": (c.get("hint") or {}).get("label"),
            }
            for c in commands
        ]
        try:
            outcome = await page.evaluate(_HINT_BATCH_JS, payload)
        except Exception as exc:
            message = str(exc)
            click_idx = next((i for i, c in enumerate(commands) if c["kind"] == "click"), None)
            if click_idx is not None and ("Execution context was destroyed" in message or "navigation" in message.lower()):
                outcome = {"ok": True, "clicked": True, "results": [{}] * (click_idx + 1), "pageText": None}
            else:
                outcome = {"ok": False, "reason": f"hint evaluate failed: {exc}", "results": []}
        done = outcome.get("results", [])
        result.completed = [
            Action(kind=commands[i]["kind"], target=commands[i].get("target", ""), value=commands[i].get("value"))
            for i in range(min(len(done), len(commands)))
        ]
        result.ok = bool(outcome.get("ok"))
        result.clicked = bool(outcome.get("clicked"))
        result.page_text_after_click = outcome.get("pageText") or None
        if not result.ok:
            result.error = str(outcome.get("reason", "hint replay failed"))
        result.seconds = time.perf_counter() - started
        return result

    # -- robust Playwright fallback (Step-1 strategies, ID first) ----------

    async def _fallback_execute(self, page: Page, actions: list[Action]) -> None:
        for index, action in enumerate(actions):
            await self._execute_one(page, action, last=(index == len(actions) - 1))

    async def _execute_one(self, page: Page, action: Action, last: bool = True) -> None:
        if action.kind == "extract":
            return
        if action.kind == "fill":
            locator = await self._resolve(page, action, kinds=("textbox",))
            if locator is None:
                raise LookupError(f"field not found: {action.target!r}")
            await locator.fill(action.value or "", timeout=self.action_timeout_ms)
        elif action.kind == "select":
            locator = await self._resolve(page, action, kinds=("combobox",))
            if locator is None:
                raise LookupError(f"select field not found: {action.target!r}")
            try:
                await locator.select_option(label=action.value, timeout=self.action_timeout_ms)
            except Exception:
                await locator.select_option(value=_slug(action.value or ""), timeout=self.action_timeout_ms)
        elif action.kind in {"check", "uncheck"}:
            locator = await self._resolve(page, action, kinds=("checkbox",))
            if locator is None:
                raise LookupError(f"checkbox not found: {action.target!r}")
            if action.kind == "check":
                await locator.check(timeout=self.action_timeout_ms)
            else:
                await locator.uncheck(timeout=self.action_timeout_ms)
        elif action.kind == "click":
            locator = await self._resolve(page, action, kinds=())
            if locator is None:
                raise LookupError(f"click target not found: {action.target!r}")
            await locator.click(timeout=self.action_timeout_ms)
            if not last:  # subsequent actions need the settled (new) page
                try:
                    await page.wait_for_load_state("load", timeout=3000)
                except Exception:
                    pass
        else:
            raise ValueError(f"unknown action kind: {action.kind!r}")

    async def _resolve(self, page: Page, action: Action, kinds=("textbox",)):
        candidates = []
        if action.element_id:
            candidates.append(page.locator(f'[data-fastbot-id="{action.element_id}"]'))
        if action.kind == "click":
            candidates += [
                page.get_by_role("button", name=action.target, exact=False),
                page.get_by_role("link", name=action.target, exact=False),
                page.locator(f"text={action.target}"),
            ]
            if action.target.lower() == "submit":
                candidates.insert(0, page.locator('button[type="submit"], input[type="submit"]'))
        else:
            slug = _slug(action.target)
            candidates += [
                page.get_by_label(action.target, exact=False),
                page.get_by_placeholder(action.target, exact=False),
                page.locator(f"#{slug}"),
                page.locator(f'[name="{slug}"]'),
                page.locator(f'[name="{action.target}"]'),
            ]
            for kind in kinds:
                candidates.append(page.get_by_role(kind, name=action.target, exact=False))
        return await _first_locator(page, candidates)
