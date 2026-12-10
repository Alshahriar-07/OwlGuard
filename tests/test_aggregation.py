"""The multi-rule combination, isolated and documented.

The official documents do not specify how several matching rules combine
(Problem Statement 8.2 only says reason_codes come from the matched rules and
that order matters). These tests pin the operational interpretation recorded
in 02_SOFTWARE_ARCHITECTURE.md so a future change is deliberate.
"""

from __future__ import annotations

from app.rules.ast import CompiledRule, RuleOutcome
from app.rules.combine import combine_rule_outcomes
from tests.helpers import Night, make_client, post, rule, ruleset, run


def compiled(rule_id: str, decision: str, reason: str, stop: bool = False) -> CompiledRule:
    return CompiledRule(
        id=rule_id,
        priority=10,
        enabled=True,
        when={"all": []},
        then=RuleOutcome(decision=decision, reason=reason),
        stop=stop,
    )


def test_every_matching_rule_appends_its_reason_and_the_last_match_decides():
    rules = [
        compiled("R-1", "HOLD", "MULE_ACTIVITY"),
        compiled("R-2", "DECLINE", "ACCOUNT_TAKEOVER"),
    ]
    seen = []

    def matches(rule):
        seen.append(rule.id)
        return True

    result = combine_rule_outcomes(rules, matches, "APPROVE", "NONE")
    assert seen == ["R-1", "R-2"]
    assert result.decision == "DECLINE"
    assert result.reason_codes == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"]
    assert result.matched_ids == ["R-1", "R-2"]
    assert result.effective_reason == "ACCOUNT_TAKEOVER"


def test_a_matching_stop_rule_ends_evaluation():
    rules = [
        compiled("R-1", "HOLD", "MULE_ACTIVITY", stop=True),
        compiled("R-2", "DECLINE", "ACCOUNT_TAKEOVER"),
    ]
    seen = []

    def matches(rule):
        seen.append(rule.id)
        return True

    result = combine_rule_outcomes(rules, matches, "APPROVE", "NONE")
    assert seen == ["R-1"]  # R-2 is never evaluated
    assert result.decision == "HOLD"
    assert result.reason_codes == ["MULE_ACTIVITY"]


def test_a_stop_rule_that_does_not_match_has_no_effect():
    rules = [
        compiled("R-1", "DECLINE", "MULE_ACTIVITY", stop=True),
        compiled("R-2", "HOLD", "CARD_TESTING"),
    ]
    result = combine_rule_outcomes(
        rules, lambda rule: rule.id == "R-2", "APPROVE", "NONE"
    )
    assert result.decision == "HOLD"
    assert result.matched_ids == ["R-2"]


def test_no_match_uses_the_ruleset_default():
    result = combine_rule_outcomes(
        [compiled("R-1", "DECLINE", "MULE_ACTIVITY")],
        lambda rule: False,
        "HOLD",
        "CARD_TESTING",
    )
    assert result.decision == "HOLD"
    assert result.reason_codes == ["CARD_TESTING"]
    assert result.matched_ids == []
    assert result.effective_reason == "CARD_TESTING"


def test_end_to_end_aggregation_in_priority_order():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-HOLD",
                        "If the amount is 500 or more, hold it as mule "
                        "activity, and keep checking the rest.",
                        priority=20,
                    ),
                    rule(
                        "R-APPROVE",
                        "If the payee is new, approve it with no fraud reason, "
                        "and keep checking the rest.",
                        priority=10,
                    ),
                )
            )
            await post(client, night.start_event())
            return await post(client, night.transfer(1000))

    status, body = run(scenario())
    assert status == 200
    # R-APPROVE (priority 10) matches first, R-HOLD (priority 20) last, so the
    # operational interpretation lets the last match decide: HOLD.
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["NONE", "MULE_ACTIVITY"]
    assert body["matched_rules"] == ["R-APPROVE", "R-HOLD"]
    assert body["facts"] == {"counterparty.is_new": True}
    assert "R-APPROVE, R-HOLD" in body["explanation"]


def test_end_to_end_stop_rule_stops_later_matches():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-FIRST",
                        "If the payee is new, decline it as mule activity, "
                        "and don't check any further rules.",
                        priority=10,
                    ),
                    rule(
                        "R-LATER",
                        "If the amount is 500 or more, hold it as card testing, "
                        "and keep checking the rest.",
                        priority=20,
                    ),
                )
            )
            await post(client, night.start_event())
            return await post(client, night.transfer(1000))

    _status, body = run(scenario())
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["MULE_ACTIVITY"]
    assert body["matched_rules"] == ["R-FIRST"]
