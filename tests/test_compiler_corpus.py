"""A hand-written corpus of rule texts with hand-written expected ASTs.

Every text follows the desk's conventions (Rule Language 1.7) and every
expected AST below was derived by hand from the keyword table (Rule Language
2) and the operator table (Rule Language 1.4) - never from the compiler.

Each case also pins the outcome words (decision, reason, freeze) and the stop
flag, because those are part of the one correct meaning of a text.
"""

from __future__ import annotations

import pytest

from app.features import MISSING, FactContext
from app.rules.compiler import compile_ruleset, parse_rule_text
from app.rules.engine import evaluate_condition
from app.state import SessionState
from tests.helpers import rule, ruleset, run


def leaf(fact, op, value=None):
    node = {"fact": fact, "op": op}
    if op != "is_missing":
        node["value"] = value
    return node


# (id, text, when, decision, reason, freeze, stop)
CASES = [
    # ------------------------------------------------------- outcome last/first
    (
        "C01-outcome-last",
        "If the amount is 50000 Taka or more, decline it as card testing, and "
        "don't check any further rules.",
        leaf("event.amount", "gte", 50000),
        "DECLINE",
        "CARD_TESTING",
        False,
        True,
    ),
    (
        "C02-outcome-first",
        "Decline it as a dormant reactivation, and keep checking the rest, when "
        "the number of days since the customer was last active is 180 or more.",
        leaf("event.customer.last_active_days", "gte", 180),
        "DECLINE",
        "DORMANT_REACTIVATION",
        False,
        False,
    ),
    (
        "C03-two-sentences",
        "The customer's latest SIM swap was 60 minutes ago or less. Hold it for "
        "the analysts as an account takeover, and keep checking the rest.",
        leaf("f.mins_since_sim_swap", "lte", 60),
        "HOLD",
        "ACCOUNT_TAKEOVER",
        False,
        False,
    ),
    # ------------------------------------------------------------- grouping
    (
        "C04-both-and",
        "If both the amount is less than 100 and the card was used online, "
        "approve it with no fraud reason, and keep checking the rest.",
        {"all": [leaf("event.amount", "lt", 100), leaf("event.entry_mode", "eq", "ONLINE")]},
        "APPROVE",
        "NONE",
        False,
        False,
    ),
    (
        "C05-either-or",
        "If either the transfer was sent by RTGS or the customer is aged 60 or "
        "more, hold it for the analysts as a social engineering scam, and keep "
        "checking the rest.",
        {
            "any": [
                leaf("event.rail", "eq", "RTGS"),
                leaf("event.customer.age_band", "eq", "60+"),
            ]
        },
        "HOLD",
        "SOCIAL_ENGINEERING_SCAM",
        False,
        False,
    ),
    (
        "C06-all-of-these",
        "All of these: the amount is at least 1000, the login failed, and the "
        'merchant\'s country is "BD". Decline it as mule activity, and keep '
        "checking the rest.",
        {
            "all": [
                leaf("event.amount", "gte", 1000),
                leaf("event.success", "eq", False),
                leaf("event.merchant.country", "eq", "BD"),
            ]
        },
        "DECLINE",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    (
        "C07-any-one-with-quoted-list",
        "Any one of these: the memo contains any of these, ignoring case: "
        '"cash", "loan"; or the amount is 7000. Decline it as card testing, and '
        "don't check any further rules.",
        {
            "any": [
                leaf("event.memo", "contains_any", ["cash", "loan"]),
                leaf("event.amount", "eq", 7000),
            ]
        },
        "DECLINE",
        "CARD_TESTING",
        False,
        True,
    ),
    (
        "C08-spoken-list-three",
        "Three things come together: the amount is 5000 or more, the payee is "
        "new, and the login failed. Hold it as an account takeover, and keep "
        "checking the rest.",
        {
            "all": [
                leaf("event.amount", "gte", 5000),
                leaf("counterparty.is_new", "eq", True),
                leaf("event.success", "eq", False),
            ]
        },
        "HOLD",
        "ACCOUNT_TAKEOVER",
        False,
        False,
    ),
    (
        "C09-not-over-a-group",
        "If it is not the case that either the amount is 5000 or more or the "
        "payee is a confirmed fraudster, decline it as mule activity, and keep "
        "checking the rest.",
        {
            "not": {
                "any": [
                    leaf("event.amount", "gte", 5000),
                    leaf("counterparty.confirmed_fraud", "eq", True),
                ]
            }
        },
        "DECLINE",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    # ----------------------------------------------------------------- lists
    (
        "C10-in-single-element",
        "If the rail is one of these: RTGS, hold it as mule activity, and keep "
        "checking the rest.",
        leaf("event.rail", "in", ["RTGS"]),
        "HOLD",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    (
        "C11-not-in-single-element",
        'If the merchant\'s country is none of these: "BD", hold it as mule '
        "activity, and keep checking the rest.",
        leaf("event.merchant.country", "not_in", ["BD"]),
        "HOLD",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    (
        "C12-empty-list-never-true",
        "If the amount is one of an empty list of values, which is never true, "
        "decline it as card testing, and don't check any further rules.",
        leaf("event.amount", "in", []),
        "DECLINE",
        "CARD_TESTING",
        False,
        True,
    ),
    (
        "C13-empty-group-always-true",
        "If all of an empty list of conditions are met, which is always true, "
        "approve it with no fraud reason, and keep checking the rest.",
        {"all": []},
        "APPROVE",
        "NONE",
        False,
        False,
    ),
    # ---------------------------------------------------- open text / missing
    (
        "C14-open-text-case-and-bangla",
        'If the memo contains any of these, ignoring case: "টাকা", "Cash", '
        "decline it as a social engineering scam, and keep checking the rest.",
        leaf("event.memo", "contains_any", ["টাকা", "Cash"]),
        "DECLINE",
        "SOCIAL_ENGINEERING_SCAM",
        False,
        False,
    ),
    (
        "C15-open-text-with-and-inside",
        'If the memo contains any of these, ignoring case: "Cash and Carry", '
        '"loan", decline it as mule activity, and keep checking the rest.',
        leaf("event.memo", "contains_any", ["Cash and Carry", "loan"]),
        "DECLINE",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    (
        "C16-missing-or-null",
        "If the payee's first_seen is missing or null, hold it as mule "
        "activity, and keep checking the rest.",
        leaf("event.counterparty.first_seen", "is_missing"),
        "HOLD",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    (
        "C17-something-other-than",
        'If the biller category is something other than "GAS", decline it as '
        "card testing, and keep checking the rest.",
        leaf("event.biller_category", "neq", "GAS"),
        "DECLINE",
        "CARD_TESTING",
        False,
        False,
    ),
    # ----------------------------------------------------------- boundaries
    (
        "C18-more-than",
        "If the number of card payments with this card in the last 30 minutes "
        "is more than 3, decline it as card testing, and keep checking the rest.",
        leaf("f.card_30m", "gt", 3),
        "DECLINE",
        "CARD_TESTING",
        False,
        False,
    ),
    (
        "C19-no-more-than",
        "If the available balance is no more than 5000, hold it as mule "
        "activity, and keep checking the rest.",
        leaf("account.balance", "lte", 5000),
        "HOLD",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    (
        "C20-less-than",
        "If the amount is less than 100, decline it as card testing, and don't "
        "check any further rules.",
        leaf("event.amount", "lt", 100),
        "DECLINE",
        "CARD_TESTING",
        False,
        True,
    ),
    # --------------------------------------------------------- typed values
    (
        "C21-typed-number",
        "If the amount is the number 7000, decline it as card testing, and keep "
        "checking the rest.",
        leaf("event.amount", "eq", 7000),
        "DECLINE",
        "CARD_TESTING",
        False,
        False,
    ),
    (
        "C22-typed-string",
        'If the amount is the string "7000", decline it as card testing, and '
        "keep checking the rest.",
        leaf("event.amount", "eq", "7000"),
        "DECLINE",
        "CARD_TESTING",
        False,
        False,
    ),
    (
        "C23-typed-boolean-number",
        "If whether the payee is new equals the number 1, decline it as mule "
        "activity, and don't check any further rules.",
        leaf("counterparty.is_new", "eq", 1),
        "DECLINE",
        "MULE_ACTIVITY",
        False,
        True,
    ),
    # ------------------------------------------------------- built-in facts
    (
        "C24-geo-is-home-negated",
        "If the transfer was not made from the customer's home city, hold it as "
        "an account takeover, and keep checking the rest.",
        leaf("txn.geo_is_home", "eq", False),
        "HOLD",
        "ACCOUNT_TAKEOVER",
        False,
        False,
    ),
    (
        "C25-dhaka-hour",
        "If the hour a clock in Dhaka showed is 3, decline it as card testing, "
        "and keep checking the rest.",
        leaf("txn.hour", "eq", 3),
        "DECLINE",
        "CARD_TESTING",
        False,
        False,
    ),
    (
        "C26-percentage-of-average",
        "If the amount as a percentage of the customer's average monthly "
        "outgoing is 200 or more, hold it as mule activity, and keep checking "
        "the rest.",
        leaf("txn.amount_pct_of_monthly_avg", "gte", 200),
        "HOLD",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    # --------------------------------------------------- published enum words
    (
        "C27-segment-plain-words",
        "If the customer is elderly, hold it as a social engineering scam, and "
        "keep checking the rest.",
        leaf("event.customer.segment", "eq", "ELDERLY"),
        "HOLD",
        "SOCIAL_ENGINEERING_SCAM",
        False,
        False,
    ),
    (
        "C28-age-band-range",
        "If the customer is aged 46 to 59, decline it as dormant reactivation, "
        "and keep checking the rest.",
        leaf("event.customer.age_band", "eq", "46-59"),
        "DECLINE",
        "DORMANT_REACTIVATION",
        False,
        False,
    ),
    # ------------------------------------------------------------- features
    (
        "C29-feature-window-15m",
        "If the number of different accounts that sent money to this payee in "
        "the last 15 minutes is 3 or more, decline it as mule activity, and "
        "don't check any further rules.",
        leaf("f.senders_15m", "gte", 3),
        "DECLINE",
        "MULE_ACTIVITY",
        False,
        True,
    ),
    (
        "C30-feature-includes-current",
        "If the total amount sent from this account in the last 30 minutes, "
        "including this payment, is 50000 or more, hold it as mule activity, "
        "and keep checking the rest.",
        leaf("f.out_sum_30m_inc", "gte", 50000),
        "HOLD",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    (
        "C31-latest-value-feature",
        'If the memo of the latest transfer or MFS cash-out from this account is '
        '"salary", hold it as mule activity, and keep checking the rest.',
        leaf("f.last_out_memo", "eq", "salary"),
        "HOLD",
        "MULE_ACTIVITY",
        False,
        False,
    ),
    (
        "C32-failed-logins-45m",
        "If the customer has failed to log in 2 or more times in the 45 minutes "
        "before this event, decline it as an account takeover, and don't check "
        "any further rules.",
        leaf("f.failed_logins_45m", "gte", 2),
        "DECLINE",
        "ACCOUNT_TAKEOVER",
        False,
        True,
    ),
    (
        "C33-freeze-phrase",
        "If the payee has been confirmed as a fraudster, decline it as mule "
        "activity and freeze the account, and don't check any further rules.",
        leaf("counterparty.confirmed_fraud", "eq", True),
        "DECLINE",
        "MULE_ACTIVITY",
        True,
        True,
    ),
    # ------------------------------------------- concepts the table lacks
    (
        "C34-unknown-concept",
        "If the risk score is 40 or more, decline it as mule activity, and "
        "don't check any further rules.",
        leaf("risk score", "gte", 40),
        "DECLINE",
        "MULE_ACTIVITY",
        False,
        True,
    ),
]


@pytest.mark.parametrize(
    "text,expected_when,decision,reason,freeze,stop",
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_corpus_compiles_to_the_hand_written_ast(
    text, expected_when, decision, reason, freeze, stop
):
    when, outcome, parsed_stop = parse_rule_text(text)
    assert when == expected_when
    assert (outcome.decision, outcome.reason) == (decision, reason)
    assert outcome.freeze is freeze
    assert parsed_stop is stop


def test_corpus_covers_at_least_25_distinct_rule_texts():
    assert len({case[1] for case in CASES}) >= 25


# ---------------------------------------------------------------------------
# A feature window the keyword table does not define is a missing fact.
# ---------------------------------------------------------------------------
UNDEFINED_WINDOW_TEXT = (
    "If the customer has failed to log in 2 or more times in the 40 minutes "
    "before this event, decline it as an account takeover, and don't check any "
    "further rules."
)


def test_undefined_feature_window_compiles_and_never_matches():
    """Rule Language 1.6 item 5: never compute the feature yourself."""

    async def scenario():
        return await compile_ruleset(ruleset(rule("R-40M", UNDEFINED_WINDOW_TEXT)))

    compiled = run(scenario())
    assert len(compiled.rules) == 1
    compiled_rule = compiled.rules[0]

    session = SessionState("S-WINDOW")
    event = {
        "type": "TRANSFER",
        "ts": "2026-12-10T22:00:00+06:00",
        "amount": 1000,
        "account_id": "A-1",
        "customer": {"id": "C-1"},
    }
    from datetime import datetime

    context = FactContext(
        event, session, datetime.fromisoformat(event["ts"])
    )
    # Three failed logins of the night: still no 40-minute feature exists.
    for seq in range(1, 4):
        session.history.append(
            type(
                "Record",
                (),
                {
                    "seq": seq,
                    "ts": datetime.fromisoformat("2026-12-10T21:30:00+06:00"),
                    "event": {
                        "type": "LOGIN",
                        "customer": {"id": "C-1"},
                        "device_id": "D-1",
                        "success": False,
                    },
                },
            )()
        )
    assert evaluate_condition(compiled_rule.when, context.get) is False
