from __future__ import annotations

import json

import pytest

import app.processing as processing
from app.errors import CompilationError
from app.rules.compiler import compile_ruleset, parse_rule_text
from scripts.night0_replay import load_fixture
from tests.helpers import Night, make_client, post, rule, ruleset, run


def parse_condition(text: str) -> dict:
    when, _outcome, _stop = parse_rule_text(
        f"If {text}, hold it as mule activity, and keep checking the rest."
    )
    return when


def leaf(fact, op, value=None):
    node = {"fact": fact, "op": op}
    if op != "is_missing":
        node["value"] = value
    return node


def test_published_night0_rules_compile_to_the_published_ast():
    fixture = load_fixture()
    rules_2 = fixture["deliveries"][4]["event"]["rules"]

    async def scenario():
        return await compile_ruleset(rules_2)

    compiled = run(scenario())
    by_id = {rule.id: rule for rule in compiled.rules}

    assert by_id["R-ATO-02"].when == {
        "all": [
            leaf("f.mins_since_sim_swap", "lte", 60),
            leaf("counterparty.is_new", "eq", True),
            {
                "any": [
                    leaf("event.amount", "gte", 50000),
                    leaf("f.out_count_10m", "gte", 1),
                ]
            },
        ]
    }
    assert by_id["R-ATO-02"].then.decision == "DECLINE"
    assert by_id["R-ATO-02"].then.freeze is True
    assert by_id["R-ATO-02"].stop is True

    assert by_id["R-ATO-03"].when == {
        "all": [
            leaf("f.failed_logins_45m", "gte", 2),
            leaf("f.mins_since_sim_swap", "lte", 60),
        ]
    }
    assert by_id["R-ATO-03"].then.decision == "HOLD"
    assert by_id["R-ATO-03"].then.freeze is False
    assert by_id["R-ATO-03"].stop is False


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "the number of outgoing payments (transfers, MFS cash-outs, card "
            "payments or bill payments) from this account in the 10 minutes "
            "before this one is 3 or more",
            leaf("f.out_count_10m", "gte", 3),
        ),
        (
            "the number of outgoing payments from this account in the last 60 "
            "minutes is 3 or more",
            leaf("f.out_cnt_60m", "gte", 3),
        ),
        (
            "the total amount sent from this account in the last 30 minutes is "
            "5000 or more",
            leaf("f.out_sum_30m", "gte", 5000),
        ),
        (
            "the total amount sent from this account in the last 30 minutes, "
            "including this payment, is 5000 or more",
            leaf("f.out_sum_30m_inc", "gte", 5000),
        ),
        (
            "the sum of transfers to payees this customer has never paid before "
            "from this account in the last 90 minutes is 1000 or more",
            leaf("f.out_new_sum_90m", "gte", 1000),
        ),
        (
            "the number of card payments with this card in the last 5 minutes is "
            "2 or more",
            leaf("f.card_cnt_5m", "gte", 2),
        ),
        (
            "the number of card payments with this card in the last 10 minutes is "
            "2 or more",
            leaf("f.card_count_10m", "gte", 2),
        ),
        (
            "the number of card payments with this card in the last 15 minutes is "
            "2 or more",
            leaf("f.card_txn_15m", "gte", 2),
        ),
        (
            "the number of card payments with this card in the last 30 minutes is "
            "2 or more",
            leaf("f.card_30m", "gte", 2),
        ),
        (
            "the largest card payment amount on this card in the last 30 minutes "
            "is 5000 or more",
            leaf("f.card_max_30m", "gte", 5000),
        ),
        (
            "the largest card payment amount on this card in the last 120 minutes "
            "is 5000 or more",
            leaf("f.card_max_120m", "gte", 5000),
        ),
        (
            "the number of card payments of at most 100 Taka with this card in "
            "the last 10 minutes is 3 or more",
            leaf("f.small_card_10m", "gte", 3),
        ),
        (
            "the number of MFS cash-outs from this account in the last 10 minutes "
            "is 2 or more",
            leaf("f.cashouts_10m", "gte", 2),
        ),
        (
            "the number of MFS cash-outs by this customer in the last 60 minutes "
            "is 2 or more",
            leaf("f.cash_count_60m", "gte", 2),
        ),
        (
            "the largest MFS cash-out amount from this account in the last 45 "
            "minutes is 5000 or more",
            leaf("f.cash_max_45m", "gte", 5000),
        ),
        (
            "the number of different MFS agents who paid out cash from this "
            "account in the last 90 minutes is 2 or more",
            leaf("f.agents_90m", "gte", 2),
        ),
        (
            "the number of bill payments from this account in the last 20 minutes "
            "is 2 or more",
            leaf("f.bills_20m", "gte", 2),
        ),
        (
            "the largest transfer amount from this account in the last 60 minutes "
            "is 5000 or more",
            leaf("f.tr_max_60m", "gte", 5000),
        ),
        (
            "the number of different accounts that sent money to this payee in "
            "the last 15 minutes is 2 or more",
            leaf("f.senders_15m", "gte", 2),
        ),
        (
            "the number of different accounts that sent money to this payee in "
            "the last 30 minutes is 2 or more",
            leaf("f.cp_senders_30m", "gte", 2),
        ),
        (
            "the number of different accounts that sent money to this payee in "
            "the last 60 minutes is 2 or more",
            leaf("f.payers_60m", "gte", 2),
        ),
        (
            "the number of different accounts that sent money to this payee in "
            "the last 60 minutes, including this transfer, is 2 or more",
            leaf("f.senders_to_cp_60m", "gte", 2),
        ),
        (
            "the total amount of transfers and logins by this customer in the "
            "last 60 minutes is 10000 or more",
            leaf("f.cust_amt_60m", "gte", 10000),
        ),
        (
            "the number of transfers or MFS cash-outs from this device of at "
            "least 10000 Taka in the last 60 minutes is 2 or more",
            leaf("f.dev_big_60m", "gte", 2),
        ),
        (
            "the number of failed logins from this device in the last 30 minutes "
            "is 2 or more",
            leaf("f.dev_fail_30m", "gte", 2),
        ),
        (
            "the number of different customers who logged in or transferred from "
            "this device in the last 60 minutes is 2 or more",
            leaf("f.dev_people_60m", "gte", 2),
        ),
        (
            "the number of different devices this customer logged in from in the "
            "last 60 minutes is 2 or more",
            leaf("f.devices_60m", "gte", 2),
        ),
        (
            "the customer has failed to log in 2 or more times in the 45 minutes "
            "before this event",
            leaf("f.failed_logins_45m", "gte", 2),
        ),
        (
            "the customer has 3 or more failed logins in the last 20 minutes",
            leaf("f.failed_logins_20m", "gte", 3),
        ),
        (
            "the customer's latest SIM swap was 60 minutes ago or less",
            leaf("f.mins_since_sim_swap", "lte", 60),
        ),
        (
            "the memo of the latest transfer from this account contains any of "
            'these, ignoring case: "loan", "refund"',
            leaf("f.last_memo", "contains_any", ["loan", "refund"]),
        ),
        (
            "the memo of the latest transfer or MFS cash-out from this account "
            'contains any of these, ignoring case: "cash"',
            leaf("f.last_out_memo", "contains_any", ["cash"]),
        ),
        (
            'the method of the latest password reset is "CALL_CENTER"',
            leaf("f.last_reset_method", "eq", "CALL_CENTER"),
        ),
        (
            'the new device of the latest device change is "D-9"',
            leaf("f.new_device", "eq", "D-9"),
        ),
        (
            "the available balance is 5000 or less",
            leaf("account.balance", "lte", 5000),
        ),
        ("the hour a clock in Dhaka showed is 3", leaf("txn.hour", "eq", 3)),
        (
            "the amount as a percentage of the customer's average monthly "
            "outgoing is 200 or more",
            leaf("txn.amount_pct_of_monthly_avg", "gte", 200),
        ),
        (
            "how many days ago the customer first paid this payee is 2 or less",
            leaf("counterparty.first_seen_days", "lte", 2),
        ),
        (
            "how many minutes since the customer added this payee as a "
            "beneficiary is 30 or less",
            leaf("counterparty.mins_since_beneficiary_add", "lte", 30),
        ),
        (
            "the customer's segment is ELDERLY",
            leaf("event.customer.segment", "eq", "ELDERLY"),
        ),
        (
            "the customer is aged 60 or more",
            leaf("event.customer.age_band", "eq", "60+"),
        ),
        ("sent by RTGS", leaf("event.rail", "eq", "RTGS")),
        ("the card was used online", leaf("event.entry_mode", "eq", "ONLINE")),
        ("the login failed", leaf("event.success", "eq", False)),
        (
            "the event was made from the customer's home city",
            leaf("txn.geo_is_home", "eq", True),
        ),
        (
            "the payee has been confirmed as a fraudster",
            leaf("counterparty.confirmed_fraud", "eq", True),
        ),
        (
            "the payee's first_seen is missing or null",
            leaf("event.counterparty.first_seen", "is_missing"),
        ),
        (
            'the merchant\'s country is none of these: "BD"',
            leaf("event.merchant.country", "not_in", ["BD"]),
        ),
        (
            'the biller category is one of these: "ELECTRICITY", "GAS"',
            leaf("event.biller_category", "in", ["ELECTRICITY", "GAS"]),
        ),
        ("the amount is not equal to 5000", leaf("event.amount", "neq", 5000)),
        ("the amount is more than 5000", leaf("event.amount", "gt", 5000)),
        ("the amount is less than 5000", leaf("event.amount", "lt", 5000)),
        ("the amount is at most 5000", leaf("event.amount", "lte", 5000)),
        ("the amount is at least 5000", leaf("event.amount", "gte", 5000)),
    ],
)
def test_phrase_compiles_to_expected_leaf(text, expected):
    assert parse_condition(text) == expected


def test_nested_groups_compile():
    both = parse_condition(
        "both the amount is 5000 or more and the payee has been confirmed as a fraudster"
    )
    assert both == {
        "all": [
            leaf("event.amount", "gte", 5000),
            leaf("counterparty.confirmed_fraud", "eq", True),
        ]
    }

    either = parse_condition(
        "either the amount is 5000 or more or the payee has been confirmed as a fraudster"
    )
    assert either == {
        "any": [
            leaf("event.amount", "gte", 5000),
            leaf("counterparty.confirmed_fraud", "eq", True),
        ]
    }

    negated = parse_condition("it is not the case that the amount is 5000 or more")
    assert negated == {"not": leaf("event.amount", "gte", 5000)}

    listed = parse_condition(
        "all of these: the amount is 5000 or more, the payee has been "
        "confirmed as a fraudster"
    )
    assert listed == {
        "all": [
            leaf("event.amount", "gte", 5000),
            leaf("counterparty.confirmed_fraud", "eq", True),
        ]
    }

    three = parse_condition(
        "three things come together: the amount is 5000 or more, the payee has "
        "been confirmed as a fraudster, and the login failed"
    )
    assert three == {
        "all": [
            leaf("event.amount", "gte", 5000),
            leaf("counterparty.confirmed_fraud", "eq", True),
            leaf("event.success", "eq", False),
        ]
    }


def test_empty_groups():
    assert parse_condition(
        "all of an empty list of conditions are met, which is always true"
    ) == {"all": []}
    assert parse_condition(
        "the amount is one of an empty list of values, which is never true"
    ) == {"all": []} or parse_condition(
        "the amount is one of an empty list of values, which is never true"
    ) == leaf("event.amount", "in", [])


def test_unknown_keyword_compiles_as_a_missing_fact():
    node = parse_condition("the risk score is 5 or more")
    assert node == leaf("risk score", "gte", 5)


def test_strict_mode_raises_on_uncompilable_text():
    async def scenario():
        with pytest.raises(CompilationError):
            await compile_ruleset(
                ruleset(rule("R-BAD", "zzz zzz zzz")), strict=True
            )

    run(scenario())


def test_failed_rules_update_keeps_previous_ruleset(monkeypatch):
    real = processing.compile_ruleset

    async def fake(payload, **kwargs):
        if payload["version"] == "BAD":
            raise CompilationError("boom")
        return await real(payload, **kwargs)

    monkeypatch.setattr(processing, "compile_ruleset", fake)

    hold = rule(
        "R-HOLD",
        "If the amount is 100 Taka or more, hold it as mule activity, and keep "
        "checking the rest.",
    )

    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(hold))
            assert (await post(client, night.start_event()))[0] == 200
            assert (await post(client, night.transfer(1000)))[1]["decision"] == "HOLD"

            update = night.event(
                "RULES_UPDATE",
                rules=ruleset(version="BAD"),
            )
            assert (await post(client, update)) == (422, {"error": "COMPILATION_FAILED"})
            assert (await post(client, update)) == (422, {"error": "COMPILATION_FAILED"})

            later = await post(client, night.transfer(1000))
            assert later[1]["decision"] == "HOLD"
            assert later[1]["matched_rules"] == ["R-HOLD"]

    run(scenario())


def test_failed_session_start_leaves_no_active_rules(monkeypatch):
    real = processing.compile_ruleset

    async def fake(payload, **kwargs):
        raise CompilationError("boom")

    monkeypatch.setattr(processing, "compile_ruleset", fake)

    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(rule("R-1", "whatever")))
            status, body = await post(client, night.start_event())
            assert (status, body) == (422, {"error": "COMPILATION_FAILED"})

            transfer = await post(client, night.transfer(1000))
            assert transfer[0] == 200
            assert transfer[1]["decision"] == "APPROVE"
            assert transfer[1]["matched_rules"] == []
            assert transfer[1]["facts"] == {}

    run(scenario())
