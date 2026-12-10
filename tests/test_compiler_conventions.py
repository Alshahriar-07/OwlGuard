"""Audit of the compiler against every convention in Rule Language 1.7.

One test per published convention: names, numbers, open text, published enum
words, types, boundaries, negation and missing, lists, empty lists/groups,
grouping, and the outcome words. The unknown-keyword rule is tested both at
AST level and end to end.
"""

from __future__ import annotations

import pytest

from app.diagnostics import diagnostics
from app.rules.ast import AstError, validate_condition
from app.rules.compiler import compile_ruleset, parse_rule_text
from tests.helpers import Night, empty_ruleset, make_client, post, rule, ruleset, run


def cond(text: str) -> dict:
    when, _outcome, _stop = parse_rule_text(
        f"If {text}, hold it as mule activity, and keep checking the rest."
    )
    return when


def leaf(fact, op, value=None):
    node = {"fact": fact, "op": op}
    if op != "is_missing":
        node["value"] = value
    return node


def outcome(text: str, condition: str = "the amount is 500 or more"):
    return parse_rule_text(
        f"If {condition}, {text}, and keep checking the rest."
    )[1]


# ---------------------------------------------------------------- outcome words
@pytest.mark.parametrize(
    "phrase,decision,reason",
    [
        ("decline it as an account takeover", "DECLINE", "ACCOUNT_TAKEOVER"),
        ("decline it as mule activity", "DECLINE", "MULE_ACTIVITY"),
        ("decline it as a social engineering scam", "DECLINE", "SOCIAL_ENGINEERING_SCAM"),
        ("decline it as card testing", "DECLINE", "CARD_TESTING"),
        ("decline it as a dormant reactivation", "DECLINE", "DORMANT_REACTIVATION"),
        ("hold it for the analysts as mule activity", "HOLD", "MULE_ACTIVITY"),
        ("hold it as an account takeover", "HOLD", "ACCOUNT_TAKEOVER"),
        ("approve it with no fraud reason", "APPROVE", "NONE"),
    ],
)
def test_every_outcome_word_pair(phrase, decision, reason):
    parsed = outcome(phrase)
    assert (parsed.decision, parsed.reason) == (decision, reason)


def test_freeze_and_stop_phrases():
    when, parsed, stop = parse_rule_text(
        "If the amount is 500 or more, decline it as mule activity and freeze "
        "the account, and don't check any further rules."
    )
    assert parsed.freeze is True and stop is True
    assert when == leaf("event.amount", "gte", 500)

    _, parsed, stop = parse_rule_text(
        "If the amount is 500 or more, decline it as mule activity and freeze "
        "the account, and keep checking the rest."
    )
    assert parsed.freeze is True and stop is False

    _, parsed, stop = parse_rule_text(
        "If the amount is 500 or more, hold it as mule activity, and keep "
        "checking the rest."
    )
    assert parsed.freeze is False and stop is False


def test_outcome_may_come_before_the_condition():
    when, parsed, stop = parse_rule_text(
        "Decline it as card testing and freeze the account when the amount is "
        "100 or less. Once that matches, don't check any further rules."
    )
    assert when == leaf("event.amount", "lte", 100)
    assert parsed.decision == "DECLINE"
    assert parsed.freeze is True and stop is True


# --------------------------------------------------------------------- numbers
def test_numbers_are_digits_with_optional_units():
    assert cond("the amount is 500 Taka or more") == leaf("event.amount", "gte", 500)
    assert cond("the amount is more than -5") == leaf("event.amount", "gt", -5)
    assert cond("the amount is at least 50000") == leaf("event.amount", "gte", 50000)
    assert cond("the amount is 7000") == leaf("event.amount", "eq", 7000)


# ---------------------------------------------------------------- open text
def test_open_text_values_keep_case_spacing_and_bangla():
    assert cond('the memo contains any of these, ignoring case: "Cash", "টাকা loan"') == {
        "fact": "event.memo",
        "op": "contains_any",
        "value": ["Cash", "টাকা loan"],
    }
    assert cond('the payee\'s name is "Rakib Traders"') == leaf(
        "event.counterparty.name", "eq", "Rakib Traders"
    )


# ------------------------------------------------------- published enum words
def test_published_enum_values_in_plain_words():
    assert cond("the transfer was sent by RTGS") == leaf("event.rail", "eq", "RTGS")
    assert cond("the customer is in the SALARIED segment") == leaf(
        "event.customer.segment", "eq", "SALARIED"
    )
    assert cond("the customer is an elderly customer") == leaf(
        "event.customer.segment", "eq", "ELDERLY"
    )
    assert cond("the customer is aged 60 or more") == leaf(
        "event.customer.age_band", "eq", "60+"
    )
    assert cond("the card was used online") == leaf(
        "event.entry_mode", "eq", "ONLINE"
    )


# ---------------------------------------------------------------------- types
def test_named_types_keep_the_published_type():
    assert cond("the amount is the number 7000") == leaf("event.amount", "eq", 7000)
    assert cond('the amount is the string "7000"') == leaf(
        "event.amount", "eq", "7000"
    )
    assert cond("the login succeeded") == leaf("event.success", "eq", True)
    assert cond("the login failed") == leaf("event.success", "eq", False)


# ----------------------------------------------------------------- boundaries
@pytest.mark.parametrize(
    "text,op,value",
    [
        ("the amount is 500 or more", "gte", 500),
        ("the amount is at least 500", "gte", 500),
        ("the amount is 500 or less", "lte", 500),
        ("the amount is no more than 500", "lte", 500),
        ("the amount is more than 500", "gt", 500),
        ("the amount is less than 500", "lt", 500),
        ("the latest SIM swap was no more than 60 minutes ago", "lte", 60),
        ("the latest SIM swap was 60 minutes ago or less", "lte", 60),
        ("the latest SIM swap was more than 60 minutes ago", "gt", 60),
        ("the latest SIM swap was at least 60 minutes ago", "gte", 60),
    ],
)
def test_boundary_wording(text, op, value):
    assert cond(text) == {
        "fact": "f.mins_since_sim_swap" if "SIM" in text else "event.amount",
        "op": op,
        "value": value,
    }


# ---------------------------------------------------------- negation / missing
def test_negation_and_missing_conventions():
    assert cond("the amount is not equal to 7000") == leaf(
        "event.amount", "neq", 7000
    )
    assert cond('the customer\'s age band is not equal to "60+"') == leaf(
        "event.customer.age_band", "neq", "60+"
    )
    assert cond("the payee's first_seen is missing or null") == leaf(
        "event.counterparty.first_seen", "is_missing"
    )
    assert cond("it is not the case that the payee is new") == {
        "not": leaf("counterparty.is_new", "eq", True)
    }


# ---------------------------------------------------------------------- lists
def test_list_wording():
    assert cond("the rail is one of these: NPSB, RTGS") == leaf(
        "event.rail", "in", ["NPSB", "RTGS"]
    )
    assert cond('the merchant\'s country is none of these: "BD"') == leaf(
        "event.merchant.country", "not_in", ["BD"]
    )
    # An empty list is never true.
    assert cond("one of an empty list of values, which is never true") == {"any": []}


# ------------------------------------------------------------------- grouping
def test_grouping_wording():
    a = leaf("event.amount", "gte", 500)
    b = leaf("counterparty.is_new", "eq", True)
    assert cond("both the amount is 500 or more and the payee is new") == {
        "all": [a, b]
    }
    assert cond("either the amount is 500 or more or the payee is new") == {
        "any": [a, b]
    }
    assert cond(
        "all of these: the amount is 500 or more, the payee is new"
    ) == {"all": [a, b]}
    assert cond(
        "any one of these: the amount is 500 or more, the payee is new"
    ) == {"any": [a, b]}
    assert cond(
        "two things come together: the amount is 500 or more, and the payee is new"
    ) == {"all": [a, b]}
    assert cond("all of an empty list of conditions are met, which is always true") == {
        "all": []
    }


def test_nesting_depth_is_capped_at_five():
    def nested(levels: int) -> dict:
        root: dict = {"all": []}
        node = root
        for _ in range(levels - 1):
            child: dict = {"all": []}
            node["all"].append(child)
            node = child
        node["all"].append(leaf("event.amount", "gte", 1))
        return root

    # MAX_DEPTH counts nodes: a leaf at level 5 is the deepest legal shape.
    validate_condition(nested(4))
    with pytest.raises(AstError):
        validate_condition(nested(5))


# --------------------------------------------------------- unknown keywords
def test_unknown_keyword_compiles_to_a_missing_fact():
    assert cond("the risk score is 5 or more") == leaf("risk score", "gte", 5)
    assert cond(
        "either the risk score is 5 or more or the payee is new"
    ) == {"any": [leaf("risk score", "gte", 5), leaf("counterparty.is_new", "eq", True)]}


def test_unknown_keyword_end_to_end_is_missing_and_never_matches():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-UNKNOWN",
                        "If the risk score is 5 or more, decline it as mule "
                        "activity, and don't check any further rules.",
                    )
                )
            )
            assert (await post(client, night.start_event()))[0] == 200
            status, body = await post(client, night.transfer(1000))
            assert status == 200
            assert body["decision"] == "APPROVE"
            assert body["reason_codes"] == ["NONE"]
            assert body["matched_rules"] == []
            assert body["facts"] == {"risk score": None}

    run(scenario())


# --------------------------------------------- untranslatable rules reporting
def test_untranslatable_rule_is_reported_and_never_matches():
    diagnostics.reset()

    async def scenario():
        return await compile_ruleset(
            ruleset(rule("R-BAD", "zzz zzz zzz")), session_id="S-AUDIT"
        )

    compiled = run(scenario())
    assert compiled.rules[0].when == {"any": []}
    snapshot = diagnostics.snapshot(sessions=0)
    assert snapshot["compile_limitations"] == 1
    assert snapshot["rulesets_compiled"] == 1
    assert snapshot["recent_limitations"][0]["rule_id"] == "R-BAD"
    assert snapshot["recent_limitations"][0]["session_id"] == "S-AUDIT"


def test_strict_mode_never_silently_accepts_an_untranslatable_rule():
    from app.errors import CompilationError

    async def scenario():
        with pytest.raises(CompilationError):
            await compile_ruleset(ruleset(rule("R-BAD", "zzz zzz zzz")), strict=True)

    run(scenario())


def test_diagnostics_endpoint_reports_compilation_health():
    diagnostics.reset()

    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(rule("R-BAD", "zzz zzz zzz")))
            assert (await post(client, night.start_event())) == (
                200,
                {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []},
            )
            response = await client.get("/diagnostics")
            assert response.status_code == 200
            body = response.json()
            assert body["compile_limitations"] == 1
            assert body["recent_limitations"][0]["rule_id"] == "R-BAD"
            assert "accounts" not in body and "config" not in body

    run(scenario())


def test_no_provider_call_is_made_while_compiling_the_published_language(monkeypatch):
    calls = {"n": 0}

    async def forbidden(rule):
        calls["n"] += 1
        raise AssertionError("provider must not be used for published rules")

    monkeypatch.setattr("app.rules.compiler._translate_with_provider", forbidden)

    async def scenario():
        await compile_ruleset(
            ruleset(
                rule(
                    "R-OK",
                    "If the amount is 500 or more, decline it as mule activity, "
                    "and keep checking the rest.",
                )
            )
        )
        return calls["n"]

    assert run(scenario()) == 0


def test_no_provider_call_during_transaction_processing(monkeypatch):
    calls = {"n": 0}

    async def forbidden(rule):
        calls["n"] += 1
        return None

    monkeypatch.setattr("app.rules.compiler._translate_with_provider", forbidden)

    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-1",
                        "If the amount is 500 or more, hold it as mule activity, "
                        "and keep checking the rest.",
                    )
                )
            )
            await post(client, night.start_event())
            for _ in range(5):
                assert (await post(client, night.transfer(1000)))[0] == 200
        return calls["n"]

    assert run(scenario()) == 0
