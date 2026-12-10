from __future__ import annotations

import pytest

from app.rules.ast import (
    AstError,
    RuleOutcome,
    collect_read_facts,
    read_non_event_facts,
    validate_condition,
    validate_rule_outcome,
)
from app.rules.engine import MISSING, evaluate_condition
from tests.helpers import Night, make_client, post, rule, ruleset, run


def ev(node, facts):
    return evaluate_condition(node, lambda key: facts.get(key, MISSING))


def leaf(fact, op, value=None):
    node = {"fact": fact, "op": op}
    if op != "is_missing":
        node["value"] = value
    return node


def test_equality_is_strict_and_case_sensitive():
    assert ev(leaf("f.x", "eq", "Cash"), {"f.x": "Cash"}) is True
    assert ev(leaf("f.x", "eq", "cash"), {"f.x": "Cash"}) is False
    assert ev(leaf("f.x", "eq", " Cash"), {"f.x": "Cash"}) is False
    assert ev(leaf("f.x", "neq", "cash"), {"f.x": "Cash"}) is True


def test_booleans_are_not_numbers():
    assert ev(leaf("f.x", "eq", 1), {"f.x": True}) is False
    assert ev(leaf("f.x", "gte", 0), {"f.x": True}) is False
    assert ev(leaf("f.x", "eq", True), {"f.x": 1}) is False
    assert ev(leaf("f.x", "gt", 0), {"f.x": 5}) is True


def test_missing_values_are_false_except_is_missing():
    for op, value in [
        ("eq", 5),
        ("neq", 5),
        ("gt", 5),
        ("gte", 5),
        ("lt", 5),
        ("lte", 5),
        ("in", [5]),
        ("not_in", [5]),
        ("contains_any", ["a"]),
    ]:
        assert ev(leaf("f.missing", op, value), {}) is False, op
        assert ev(leaf("f.none", op, value), {"f.none": None}) is False, op
    assert ev(leaf("f.missing", "is_missing"), {}) is True
    assert ev(leaf("f.none", "is_missing"), {"f.none": None}) is True
    assert ev(leaf("f.zero", "is_missing"), {"f.zero": 0}) is False
    assert ev(leaf("f.false", "is_missing"), {"f.false": False}) is False


def test_not_inverts_missing_leaf():
    node = {"not": leaf("f.missing", "neq", 5)}
    assert ev(node, {}) is True


def test_numeric_operators():
    facts = {"f.x": 10}
    assert ev(leaf("f.x", "gt", 9), facts) is True
    assert ev(leaf("f.x", "gt", 10), facts) is False
    assert ev(leaf("f.x", "gte", 10), facts) is True
    assert ev(leaf("f.x", "lt", 11), facts) is True
    assert ev(leaf("f.x", "lte", 9), facts) is False
    assert ev(leaf("f.x", "gt", "9"), facts) is False
    assert ev(leaf("f.x", "gt", 9), {"f.x": "10"}) is False


def test_in_and_not_in_are_type_strict_and_empty_lists_differ():
    facts = {"f.x": 5}
    assert ev(leaf("f.x", "in", [1, 5]), facts) is True
    assert ev(leaf("f.x", "in", ["5"]), facts) is False
    assert ev(leaf("f.x", "in", [True]), {"f.x": 1}) is False
    assert ev(leaf("f.x", "not_in", [1, 2]), facts) is True
    assert ev(leaf("f.x", "in", []), facts) is False
    assert ev(leaf("f.x", "not_in", []), facts) is True


def test_contains_any_normalises_nfc_and_lowercase():
    facts = {"f.memo": "Cafe\u0301 LOAN payout"}
    assert ev(leaf("f.memo", "contains_any", ["café"]), facts) is True
    assert ev(leaf("f.memo", "contains_any", ["loan"]), facts) is True
    assert ev(leaf("f.memo", "contains_any", ["salary"]), facts) is False
    assert ev(leaf("f.memo", "contains_any", []), facts) is False
    assert ev(leaf("f.memo", "contains_any", [""]), facts) is True
    assert ev(leaf("f.memo", "contains_any", ["x"]), {"f.memo": 5}) is False


def test_all_any_not_group_semantics():
    assert ev({"all": []}, {}) is True
    assert ev({"any": []}, {}) is False
    true_leaf = leaf("f.x", "eq", 1)
    false_leaf = leaf("f.x", "eq", 2)
    assert ev({"all": [true_leaf, true_leaf]}, {"f.x": 1}) is True
    assert ev({"all": [true_leaf, false_leaf]}, {"f.x": 1}) is False
    assert ev({"any": [false_leaf, true_leaf]}, {"f.x": 1}) is True
    assert ev({"not": {"all": [true_leaf]}}, {"f.x": 1}) is False


def test_ast_validation_rejects_bad_structures():
    with pytest.raises(AstError):
        validate_condition(leaf("f.x", "between", 1))
    with pytest.raises(AstError):
        validate_condition(leaf("f.x", "gte", [1]))
    with pytest.raises(AstError):
        validate_condition({"fact": "f.x", "op": "in", "value": "a"})
    with pytest.raises(AstError):
        validate_condition({"fact": "f.x", "op": "contains_any", "value": [1]})
    with pytest.raises(AstError):
        validate_condition({"fact": "f.x"})
    with pytest.raises(AstError):
        validate_condition({"all": [leaf("f.x", "eq", 1)], "any": []})

    node = leaf("f.x", "eq", 1)
    for _ in range(5):
        node = {"all": [node]}
    with pytest.raises(AstError):
        validate_condition(node)


def test_outcome_validation():
    validate_rule_outcome(RuleOutcome("HOLD", "MULE_ACTIVITY", False))
    with pytest.raises(AstError):
        validate_rule_outcome(RuleOutcome("ACK", "NONE", False))
    with pytest.raises(AstError):
        validate_rule_outcome(RuleOutcome("HOLD", "FRAUD", False))


def test_read_facts_skips_event_fields_and_disabled_rules():
    rules = ruleset(
        rule(
            "R-1",
            "If the amount is 500 Taka or more and the payee has been "
            "confirmed as a fraudster, hold it as mule activity, and keep "
            "checking the rest.",
        ),
        rule(
            "R-2",
            "If the customer's latest SIM swap was 60 minutes ago or less, "
            "decline it as an account takeover, and keep checking the rest.",
            enabled=False,
        ),
    )
    from app.rules.compiler import compile_ruleset

    async def scenario():
        return await compile_ruleset(rules)

    compiled = run(scenario())
    facts = read_non_event_facts(compiled.rules)
    assert facts == ["counterparty.confirmed_fraud"]


def test_rules_run_in_priority_then_id_order_and_aggregate_reasons():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-B",
                        "If the amount is 1000 Taka or more, decline it as mule "
                        "activity, and keep checking the rest.",
                        priority=20,
                    ),
                    rule(
                        "R-A",
                        "If the amount is 500 Taka or more, hold it as card "
                        "testing, and keep checking the rest.",
                        priority=20,
                    ),
                    rule(
                        "R-FIRST",
                        "If the amount is 100 Taka or more, approve it with no "
                        "fraud reason, and keep checking the rest.",
                        priority=5,
                    ),
                )
            )
            await post(client, night.start_event())
            status, body = await post(client, night.transfer(1000))
            assert status == 200
            assert body["matched_rules"] == ["R-FIRST", "R-A", "R-B"]
            assert body["reason_codes"] == ["NONE", "CARD_TESTING", "MULE_ACTIVITY"]
            assert body["decision"] == "DECLINE"
            assert body["explanation"].startswith("DECLINE by R-FIRST, R-A, R-B")

    run(scenario())


def test_stop_rule_ends_evaluation_and_disabled_rules_are_skipped():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-STOP",
                        "If the amount is 500 Taka or more, approve it with no fraud "
                        "reason, and don't check any further rules.",
                        priority=1,
                    ),
                    rule(
                        "R-LATER",
                        "If the amount is 100 Taka or more, decline it as mule "
                        "activity, and keep checking the rest.",
                        priority=2,
                    ),
                )
            )
            await post(client, night.start_event())
            _, body = await post(client, night.transfer(1000))
            assert body["matched_rules"] == ["R-STOP"]
            assert body["decision"] == "APPROVE"
            assert body["reason_codes"] == ["NONE"]

    run(scenario())


def test_default_decision_is_used_when_no_rule_matches():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-NEVER",
                        "If the amount is 999999 Taka or more, hold it as mule "
                        "activity, and keep checking the rest.",
                    )
                )
            )
            await post(client, night.start_event())
            _, body = await post(client, night.transfer(1000))
            assert body["decision"] == "APPROVE"
            assert body["reason_codes"] == ["NONE"]
            assert body["matched_rules"] == []
            assert body["actions"] == []

    run(scenario())


def test_facts_include_null_for_missing_values():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-SIM",
                        "If the customer's latest SIM swap was 60 minutes ago or "
                        "less, hold it as an account takeover, and keep checking "
                        "the rest.",
                    )
                )
            )
            await post(client, night.start_event())
            _, body = await post(client, night.transfer(1000))
            assert body["facts"] == {"f.mins_since_sim_swap": None}
            assert body["decision"] == "APPROVE"

    run(scenario())
