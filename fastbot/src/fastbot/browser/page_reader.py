"""Text-based page reading (Step 2): compact, clickable/fillable-only list.

One in-page evaluate returns everything the planner needs:

- a short numbered list of only interactive elements, each tagged with a
  temporary ``data-fastbot-id`` attribute the executor can act on directly;
- a short visible-text excerpt (for read tasks and final output).

That replaces Step 1's three separate round-trips (title + full ARIA
snapshot + innerText) with a single round-trip, and sends the model a few
hundred characters instead of the whole page.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CompactElement:
    element_id: str  # short numbered id, e.g. "3"
    kind: str  # text-input | textarea | select | checkbox | radio | button | link | ...
    label: str  # accessible name / associated label / button text
    value: str | None = None  # current value, selected option text, or checked state
    # Selector hints captured for Step-3 pattern scripts (replay without a
    # fresh snapshot/planner round): the element's own id/name attributes.
    html_id: str | None = None
    name: str | None = None


@dataclass
class PageSnapshot:
    url: str
    title: str
    text: str  # visible-text excerpt (first 800 chars)
    elements: list[CompactElement] = field(default_factory=list)
    compact_text: str = ""  # the exact text handed to the planner
    snapshot_seconds: float = 0.0
    # Step-4 human-check signals detected in-page (captcha widgets/phrases).
    signals: list[str] = field(default_factory=list)

    @property
    def aria(self) -> str:
        # Backwards-compatible alias: Step 1 exposed the ARIA tree here;
        # Step 2's compact element list is the (much smaller) successor.
        return self.compact_text


SNAPSHOT_JS = r"""
() => {
  const labelOf = (el) => {
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return aria.trim();
    const lb = el.getAttribute('aria-labelledby');
    if (lb) {
      const t = lb.split(/\s+/).map(id => (document.getElementById(id) || {}).innerText || '').join(' ').trim();
      if (t) return t;
    }
    if (el.labels && el.labels.length) { const t = el.labels[0].textContent.trim(); if (t) return t; }
    const wrap = el.closest ? el.closest('label') : null;
    if (wrap) { const t = wrap.textContent.trim(); if (t) return t; }
    if (el.placeholder) return el.placeholder.trim();
    if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') return el.textContent.trim();
    if (el.tagName === 'A') return el.textContent.trim();
    if (el.value && (el.type === 'submit' || el.type === 'button')) return String(el.value).trim();
    return el.name || el.id || el.tagName.toLowerCase();
  };
  const visible = (el) => {
    if (el.disabled || el.type === 'hidden') return false;
    if (el.checkVisibility) return el.checkVisibility({opacityProperty: true});
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const kindOf = (el) => {
    const role = el.getAttribute('role') || '';
    if (el.tagName === 'SELECT' || role === 'combobox' || role === 'listbox') return 'select';
    if (el.tagName === 'TEXTAREA' || role === 'textbox' && el.tagName !== 'INPUT') return 'textarea';
    if (el.tagName === 'A') return 'link';
    if (el.tagName === 'BUTTON' || (el.tagName === 'INPUT' && ['submit', 'button'].includes(el.type))) return 'button';
    if (el.tagName === 'INPUT') {
      if (el.type === 'checkbox' || role === 'checkbox') return 'checkbox';
      if (el.type === 'radio' || role === 'radio') return 'radio';
      return 'text-input';
    }
    if (role === 'checkbox') return 'checkbox';
    if (role === 'radio') return 'radio';
    if (role === 'textbox') return 'text-input';
    if (role === 'button') return 'button';
    return el.tagName.toLowerCase();
  };
  const valueOf = (el, kind) => {
    if (kind === 'checkbox' || kind === 'radio') return el.checked ? 'checked' : 'unchecked';
    if (kind === 'select') {
      const opt = el.options && el.selectedIndex >= 0 ? el.options[el.selectedIndex] : null;
      return opt ? opt.text.trim() : null;
    }
    if (el.tagName === 'INPUT' && el.type === 'password') return null;  // never read secrets into a snapshot
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') return el.value || null;
    return null;
  };
  const selector = 'a[href],button,input,select,textarea,[role="button"],[role="textbox"],[role="checkbox"],[role="combobox"],[role="radio"],[role="link"]';
  // Lazy: stop checking visibility once we have 400 — on huge real
  // pages the old filter() ran checkVisibility on EVERY match first.
  const nodes = [];
  for (const el of document.querySelectorAll(selector)) {
    if (!visible(el)) continue;
    nodes.push(el);
    if (nodes.length >= 400) break;
  }
  const elements = nodes.map((el, i) => {
    const id = String(i + 1);
    el.setAttribute('data-fastbot-id', id);
    const kind = kindOf(el);
    return {id, kind, label: labelOf(el), value: valueOf(el, kind), htmlId: el.id || null, name: el.name || null};
  });
  // Text excerpt without layout thrash (Step-8 audit: innerText on a
  // 200-field page cost ~25ms vs ~19ms here; labels use textContent too).
  let bodyText = '';
  if (document.body) {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node; const skip = {SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEMPLATE: 1};
    while ((node = walker.nextNode()) && bodyText.length < 800) {
      const parent = node.parentElement;
      if (!parent || skip[parent.tagName]) continue;
      const piece = node.textContent.trim();
      if (piece) bodyText += (bodyText ? ' ' : '') + piece;
    }
  }
  const signals = [];
  const frameSrcs = Array.from(document.querySelectorAll('iframe')).map(f => f.src || '');
  if (frameSrcs.some(s => /recaptcha|hcaptcha|turnstile|challenges\.cloudflare/i.test(s))) signals.push('captcha-iframe');
  if (document.querySelector('[data-sitekey], [class*="g-recaptcha" i], [class*="h-captcha" i], [id*="captcha" i], [class*="captcha" i]')) signals.push('captcha-widget');
  // Phrase scan over the excerpt plus headings / captcha-ish elements
  // only — the old code built + lowercased the ENTIRE body text
  // (megabytes on real pages) inside every snapshot.
  let signalText = bodyText;
  try {
    const heads = document.querySelectorAll('h1, h2, h3, [class*="captcha" i], [id*="captcha" i], [data-sitekey], [class*="robot" i]');
    for (const h of heads) { signalText += ' ' + (h.textContent || ''); if (signalText.length > 10000) break; }
  } catch (e) {}
  const low = signalText.toLowerCase();
  const phrases = ["i'm not a robot", "i am not a robot", "verify you are human", "verify you're human", "are you a robot", "human verification", "complete the captcha", "security check"];
  for (const ph of phrases) { if (low.includes(ph)) { signals.push('captcha-text'); break; } }
  return {title: document.title || '', text: bodyText.slice(0, 800), elements, signals};
}
"""

READ_TEXT_JS = "() => (document.body ? document.body.innerText.slice(0, 2000) : '')"


def build_compact_text(title: str, url: str, elements: list[CompactElement]) -> str:
    lines = [f"Page: {title} ({url})", "Elements:"]
    for el in elements:
        suffix = ""
        if el.value:
            suffix = f" = {el.value}" if el.kind != "checkbox" else f" [{el.value}]"
        lines.append(f'{el.element_id}: {el.kind} "{el.label}"{suffix}')
    return "\n".join(lines)
