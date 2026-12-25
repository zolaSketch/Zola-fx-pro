"""Planner interface + deterministic local planner (Step 2: ID-based).

A planner turns (plain-language instruction + compact element snapshot)
into a batch of up to five actions in ONE call (speed rule 3). Actions
reference elements by the short numbered IDs from the Step-2 page reader;
the executor acts on those IDs directly without re-resolving labels.

If some instruction clauses cannot be matched on the *current* page (e.g.
a form step behind a "Continue" click), the plan is marked incomplete:
the engine executes the matched prefix, re-reads the new page, and plans
again — checking the page only when something actually changed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

from fastbot.browser.manager import PageSnapshot
from fastbot.browser.page_reader import CompactElement

MAX_ACTIONS_PER_CALL = 5

ActionSignature = tuple[str, str, str | None]


def signature(kind: str, target: str, value: str | None = None) -> ActionSignature:
    return (kind, re.sub(r"[^a-z0-9]+", " ", target.lower()).strip(), value)


@dataclass
class Action:
    kind: str  # fill | select | check | uncheck | click | extract
    target: str = ""  # plain-language target ("Email", "Submit") — semantic fallback
    value: str | None = None
    element_id: str | None = None  # Step-2 numbered ID from the page reader
    # Step 5: fill from the encrypted vault by key name. The planner/model
    # only ever sees this key name — the engine resolves the real value
    # locally at execution time.
    vault_key: str | None = None

    @property
    def sig(self) -> ActionSignature:
        return signature(self.kind, self.target, self.value)


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    # When a planner (e.g. Browser Use Agent) executes the task itself it
    # returns the final result text here and the engine skips its executor.
    direct_result: str | None = None
    model_calls: int = 1  # one batched planner call per plan, by design
    cost_usd: float | None = None  # None -> engine estimates from Settings
    # True when every instruction clause was applicable to this snapshot.
    # False means "execute this prefix, then re-read and plan the rest".
    complete: bool = True
    # Step 7: set by the fallback wrapper when the local model/deterministic
    # planner stepped in after a cloud/API failure.
    local_fallback: bool = False


class Planner(Protocol):
    # Browser Use navigates/executes on its own; the local planner needs the
    # engine to navigate first so it can plan against the real page snapshot.
    owns_navigation: bool

    async def plan(
        self,
        instruction: str,
        snapshot: PageSnapshot,
        history: frozenset[ActionSignature] = frozenset(),
        context: dict | None = None,
    ) -> Plan:
        ...


_FILL_RE = re.compile(r"^(?:fill|set|type|enter)\s+(.+?)\s+(?:with|to|=)\s+(.+)$", re.I)
_SELECT_RE = re.compile(r"^(?:select|choose)\s+(.+?)\s+(?:with|to|=)\s+(.+)$", re.I)
_CHECK_RE = re.compile(r"^(check|uncheck)\s+(.+)$", re.I)
_CLICK_RE = re.compile(r"^(?:click|press|tap)\s+(.+)$", re.I)
_BARE_FILL_RE = re.compile(r"^(.+?)\s+(?:with|to|=)\s+(.+)$", re.I)
_CLAUSE_SPLIT_RE = re.compile(r",\s*then\s+|\s+then\s+|,\s*and\s+|;\s*")


def _clean(text: str) -> str:
    return text.strip().strip(".").strip("\"'").strip()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


_KINDS_FOR_ACTION = {
    "fill": {"text-input", "textarea"},
    "select": {"select"},
    "check": {"checkbox"},
    "uncheck": {"checkbox"},
    "click": {"button", "link"},
}


def _find_element(desired: Action, elements: list[CompactElement],
                  aliases: dict | None = None) -> CompactElement | None:
    kinds = _KINDS_FOR_ACTION.get(desired.kind, set())
    target_norm = _norm(desired.target)
    # Step 7 learning memory: a previously healed label for this site
    # ("Email" actually labelled "E-mail address") matches directly.
    if aliases:
        alias = aliases.get(target_norm)
        if alias:
            alias_norm = _norm(alias)
            for element in elements:
                if kinds and element.kind not in kinds:
                    continue
                if _norm(element.label) == alias_norm:
                    return element
    best: CompactElement | None = None
    best_score = -1
    for element in elements:
        if kinds and element.kind not in kinds:
            continue
        label_norm = _norm(element.label)
        compact = lambda s: s.replace(" ", "")
        if label_norm == target_norm or compact(label_norm) == compact(target_norm):
            score = 3
        elif target_norm and target_norm in label_norm:
            score = 2
        elif label_norm and label_norm in target_norm:
            score = 1
        else:
            continue
        if score > best_score:
            best, best_score = element, score
    return best


class DeterministicLocalPlanner:
    """Matches simple instructions to numbered page elements in one call.

    Zero-cost and near-instant (Step-1 benchmark: 0.0001 s/task), and ready
    to be replaced clause-for-clause by an LLM planner emitting the same
    ID-based actions. Returns at most ``MAX_ACTIONS_PER_CALL`` actions.
    """

    owns_navigation = False
    is_model_planner = False  # deterministic: no model wait to speculate against

    async def plan(
        self,
        instruction: str,
        snapshot: PageSnapshot,
        history: frozenset[ActionSignature] = frozenset(),
        context: dict | None = None,
    ) -> Plan:
        desired = self.parse(instruction)
        matched: list[Action] = []
        unmatched = 0
        aliases = ((context or {}).get("memory_hints") or {}).get("label_aliases") or None
        for want in desired:
            if want.sig in history:
                continue  # already executed on an earlier page of this task
            if want.kind == "extract":
                matched.append(want)
                continue
            element = _find_element(want, snapshot.elements, aliases=aliases)
            if element is None:
                unmatched += 1
                continue
            matched.append(
                Action(
                    kind=want.kind,
                    target=want.target,
                    value=want.value,
                    element_id=element.element_id,
                    vault_key=want.vault_key,
                )
            )
        return Plan(
            actions=matched[:MAX_ACTIONS_PER_CALL],
            # >5 matched actions also means "not done": execute 5, re-plan rest.
            complete=(unmatched == 0 and len(matched) <= MAX_ACTIONS_PER_CALL),
        )

    @staticmethod
    def parse(instruction: str) -> list[Action]:
        """Parse instruction text into desired semantic actions (no page yet).

        Cached (Step-8 audit): the same instruction is re-parsed ~5x per
        task (template, hints, quality gate, task-type). Returns a fresh
        list each time; the Action objects are treated as immutable.
        """
        return list(_parse_cached(instruction or ""))


@lru_cache(maxsize=512)
def _parse_cached(instruction: str) -> tuple:
    return tuple(_parse_uncached(instruction))


def _parse_uncached(instruction: str) -> list[Action]:
    if True:
        actions: list[Action] = []
        clauses = [c for c in _CLAUSE_SPLIT_RE.split(instruction.strip()) if c and c.strip()]
        expanded: list[str] = []
        for clause in clauses:
            # "Fill Name with Ada, Select Course with X, Check I agree" is one
            # clause after the then-split; comma-split action lists whose
            # first part starts with an action verb. (Values containing
            # commas need the LLM planner — a known local-planner limit.)
            if "," in clause and re.match(
                r"^(fill|set|type|enter|select|choose|check|uncheck|click|press)\b",
                clause.strip(),
                re.I,
            ):
                expanded.extend(p.strip() for p in clause.split(",") if p.strip())
                continue
            expanded.append(clause)

        for clause in expanded:
            clause = _clean(clause)
            if not clause:
                continue
            if m := _SELECT_RE.match(clause):
                actions.append(Action("select", _clean(m.group(1)), _clean(m.group(2))))
            elif m := _CHECK_RE.match(clause):
                kind = "uncheck" if m.group(1).lower() == "uncheck" else "check"
                actions.append(Action(kind, _clean(m.group(2))))
            elif m := _FILL_RE.match(clause):
                target = re.sub(r"^(fill|set|type|enter)\s+", "", _clean(m.group(1)), flags=re.I)
                raw_value = _clean(m.group(2))
                if raw_value.lower().startswith("vault:"):
                    actions.append(Action("fill", target, None, vault_key=raw_value[6:].strip()))
                else:
                    actions.append(Action("fill", target, raw_value))
            elif m := _CLICK_RE.match(clause):
                actions.append(Action("click", _clean(m.group(1))))
            elif m := _BARE_FILL_RE.match(clause):
                # Bare "Email with a@b.c" / "Email with vault:email_main".
                raw_value = _clean(m.group(2))
                if raw_value.lower().startswith("vault:"):
                    actions.append(Action("fill", _clean(m.group(1)), None, vault_key=raw_value[6:].strip()))
                else:
                    actions.append(Action("fill", _clean(m.group(1)), raw_value))
            elif clause.lower() in {"submit", "submit the form", "send"}:
                actions.append(Action("click", "Submit"))
            else:
                # "read the heading", "open the page", ... -> just read the page.
                actions.append(Action("extract", "page"))
        if not actions:
            actions.append(Action("extract", "page"))
        return actions
