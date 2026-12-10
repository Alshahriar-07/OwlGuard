"""Strict structural validation of compiled rules.

The AST shape is defined in Rule Language 1.1. Everything is validated here,
including the maximum nesting depth of 5, so a malformed compiler result can
never reach the deterministic evaluator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..constants import DECISIONS, REASONS

MAX_DEPTH = 5
OPERATORS = frozenset(
    {
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains_any",
        "is_missing",
    }
)
NUMERIC_OPS = frozenset({"gt", "gte", "lt", "lte"})
LIST_OPS = frozenset({"in", "not_in"})


class AstError(ValueError):
    """The generated condition/outcome is not a valid rule."""


@dataclass(frozen=True)
class RuleOutcome:
    decision: str
    reason: str
    freeze: bool = False


@dataclass(frozen=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    then: RuleOutcome
    stop: bool
    source_text: str = ""
    read_facts: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: tuple[CompiledRule, ...]

    def enabled_rules_in_order(self) -> list[CompiledRule]:
        """Ascending priority, ties by ascending rule id (code-point order)."""
        enabled = [rule for rule in self.rules if rule.enabled]
        return sorted(enabled, key=lambda rule: (rule.priority, rule.id))


def _is_number(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_value(op: str, value) -> None:
    if op == "is_missing":
        return
    if op in NUMERIC_OPS:
        if not _is_number(value):
            raise AstError(f"{op} requires an integer value")
        return
    if op in LIST_OPS:
        if not isinstance(value, list):
            raise AstError(f"{op} requires an array value")
        return
    if op == "contains_any":
        if not isinstance(value, list) or not all(
            isinstance(item, str) for item in value
        ):
            raise AstError("contains_any requires an array of strings")
        return
    if op in {"eq", "neq"}:
        if isinstance(value, (dict, list)):
            raise AstError(f"{op} requires a scalar value")
        return
    raise AstError(f"unsupported operator {op!r}")


def validate_condition(node, level: int = 1) -> None:
    if level > MAX_DEPTH:
        raise AstError("condition nesting deeper than 5")
    if not isinstance(node, dict):
        raise AstError("condition must be an object")
    keys = set(node)
    if "all" in keys or "any" in keys:
        if len(keys) != 1:
            raise AstError("group condition must have exactly one key")
        children = node["all"] if "all" in keys else node["any"]
        if not isinstance(children, list):
            raise AstError("group children must be an array")
        for child in children:
            validate_condition(child, level + 1)
        return
    if "not" in keys:
        if len(keys) != 1:
            raise AstError("not must have exactly one child")
        validate_condition(node["not"], level + 1)
        return
    if "fact" not in keys or "op" not in keys:
        raise AstError("leaf must have fact and op")
    if not isinstance(node["fact"], str) or not node["fact"]:
        raise AstError("fact must be a non-empty string")
    if node["op"] not in OPERATORS:
        raise AstError(f"unsupported operator {node['op']!r}")
    if node["op"] == "is_missing":
        _validate_value(node["op"], node.get("value"))
        return
    if "value" not in keys:
        raise AstError("leaf must have a value")
    _validate_value(node["op"], node["value"])


def validate_rule_outcome(outcome: RuleOutcome) -> None:
    if outcome.decision not in DECISIONS:
        raise AstError(f"invalid decision {outcome.decision!r}")
    if outcome.reason not in REASONS:
        raise AstError(f"invalid reason {outcome.reason!r}")
    if not isinstance(outcome.freeze, bool):
        raise AstError("freeze must be a boolean")


def collect_read_facts(condition) -> list[str]:
    """Every keyword the condition reads, in first-encounter order."""
    found: list[str] = []

    def walk(node) -> None:
        if "all" in node or "any" in node:
            for child in node["all"] if "all" in node else node["any"]:
                walk(child)
        elif "not" in node:
            walk(node["not"])
        else:
            fact = node["fact"]
            if fact not in found:
                found.append(fact)

    walk(condition)
    return found


def read_non_event_facts(rules: tuple[CompiledRule, ...]) -> list[str]:
    """Facts echoed in the response: non event.* reads of enabled rules only."""
    seen: list[str] = []
    for rule in sorted(
        (rule for rule in rules if rule.enabled),
        key=lambda rule: (rule.priority, rule.id),
    ):
        for fact in rule.read_facts:
            if fact.startswith("event."):
                continue
            if fact not in seen:
                seen.append(fact)
    return seen
