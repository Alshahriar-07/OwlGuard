"""How several matching rules become one decision.

THIS COMBINATION IS NOT SPECIFIED BY THE OFFICIAL DOCUMENTS. The Problem
Statement (Section 8.2) only says that ``reason_codes`` comes "from the
matched rules", that order matters, and that ``matched_rules`` is "rule ids in
evaluation order"; it never says how two matching rules with different
decisions combine. The Rule Language document defines ``then`` per rule and
``stop`` (Section 1.2) but not the combination either.

OwlGuard therefore follows the operational interpretation recorded in
``Night_Watch_Project_Plan_v2/02_SOFTWARE_ARCHITECTURE.md``:

* rules are evaluated in priority order, then id, skipping disabled rules;
* each matching rule appends its id and its reason;
* each matching rule replaces the effective decision and reason;
* a matching rule with ``stop`` ends evaluation (no later rule is evaluated);
* if nothing matches, the ruleset default is the effective outcome and
  ``reason_codes`` is ``[default.reason]``.

Keeping the rule here (and not inside the pipeline) means a different
official interpretation can be adopted without touching ledger code. All
official, per-rule semantics (operators, stop, enabled) live in
``app/rules/engine.py`` and are unchanged by this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from .ast import CompiledRule


@dataclass(frozen=True)
class CombinedOutcome:
    decision: str
    reason_codes: list[str]
    matched_ids: list[str]
    matched_rules: list[CompiledRule]
    effective_reason: str


def combine_rule_outcomes(
    rules: Iterable[CompiledRule],
    matches: Callable[[CompiledRule], bool],
    default_decision: str,
    default_reason: str,
) -> CombinedOutcome:
    decision = default_decision
    reason = default_reason
    matched_ids: list[str] = []
    reasons: list[str] = []
    matched_rules: list[CompiledRule] = []

    for rule in rules:
        if not matches(rule):
            continue
        matched_ids.append(rule.id)
        reasons.append(rule.then.reason)
        decision = rule.then.decision
        reason = rule.then.reason
        matched_rules.append(rule)
        if rule.stop:
            break

    if not matched_ids:
        return CombinedOutcome(
            decision=default_decision,
            reason_codes=[default_reason],
            matched_ids=[],
            matched_rules=[],
            effective_reason=default_reason,
        )

    return CombinedOutcome(
        decision=decision,
        reason_codes=reasons,
        matched_ids=matched_ids,
        matched_rules=matched_rules,
        effective_reason=reason,
    )
