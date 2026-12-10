"""Deterministic rule evaluator (Rule Language 1.3 / 1.4).

No third truth value and no exceptions: every leaf is exactly true or false.
A missing / null / type-incompatible fact makes the leaf false for every
operator except ``is_missing``. Booleans are never numbers, strings compare
exactly (case-sensitive, no trimming), and ``contains_any`` normalises both
sides with Unicode NFC and lower-casing.
"""

from __future__ import annotations

import unicodedata

MISSING = object()


def is_number(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def same_json_type(left, right) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool)
    if left is None or right is None:
        return left is None and right is None
    if is_number(left) or is_number(right):
        return is_number(left) and is_number(right)
    if isinstance(left, str) or isinstance(right, str):
        return isinstance(left, str) and isinstance(right, str)
    return type(left) is type(right)


def _normalise_text(value: str) -> str:
    return unicodedata.normalize("NFC", value).lower()


def _leaf(node: dict, get_fact) -> bool:
    fact = get_fact(node["fact"])
    op = node["op"]

    if op == "is_missing":
        return fact is MISSING or fact is None

    if fact is MISSING or fact is None:
        return False

    value = node.get("value")

    if op == "eq":
        return same_json_type(fact, value) and fact == value
    if op == "neq":
        return same_json_type(fact, value) and fact != value
    if op in {"gt", "gte", "lt", "lte"}:
        if not is_number(fact) or not is_number(value):
            return False
        if op == "gt":
            return fact > value
        if op == "gte":
            return fact >= value
        if op == "lt":
            return fact < value
        return fact <= value
    if op == "in":
        if not isinstance(value, list):
            return False
        return any(same_json_type(fact, item) and fact == item for item in value)
    if op == "not_in":
        if not isinstance(value, list):
            return False
        return not any(
            same_json_type(fact, item) and fact == item for item in value
        )
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list):
            return False
        haystack = _normalise_text(fact)
        for item in value:
            if not isinstance(item, str):
                continue
            if _normalise_text(item) in haystack:
                return True
        return False
    return False


def evaluate_condition(node, get_fact) -> bool:
    if "all" in node:
        return all(evaluate_condition(child, get_fact) for child in node["all"])
    if "any" in node:
        return any(evaluate_condition(child, get_fact) for child in node["any"])
    if "not" in node:
        return not evaluate_condition(node["not"], get_fact)
    return _leaf(node, get_fact)
