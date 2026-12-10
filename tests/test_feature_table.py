"""Every keyword-table feature, verified against a hand-computed history.

The expected values below were computed by hand from the Rule Language
keyword table (Section 2), not read from the implementation. Each assertion
pins event types, key, window (inclusive), current-event inclusion and the
empty value for the feature it names.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.features import MISSING, _FEATURES, dig, feature_value
from app.state import HistoryEvent

BASE = datetime.fromisoformat("2026-12-10T22:00:00+06:00")


def at(minutes: float) -> datetime:
    return BASE + timedelta(minutes=minutes)


def past(event_type: str, minutes: float, **fields) -> dict:
    return {"type": event_type, "ts": at(minutes).isoformat(), **fields}


C1 = {"id": "C-1"}
C2 = {"id": "C-2"}

HISTORY_EVENTS = [
    # transfers from A-1 (payee X-9 is new, X-7 is known) and from A-2
    past("TRANSFER", -5, account_id="A-1", amount=100, device_id="D-1",
         customer=C1, memo="salary",
         counterparty={"account_id": "X-9", "first_seen": None}),
    past("TRANSFER", -10, account_id="A-1", amount=200, device_id="D-2",
         customer=C1,
         counterparty={"account_id": "X-7", "first_seen": "2025-01-01"}),
    past("TRANSFER", -11, account_id="A-1", amount=300, device_id="D-1",
         customer=C1,
         counterparty={"account_id": "X-9", "first_seen": None}),
    past("TRANSFER", -20, account_id="A-2", amount=400, device_id="D-3",
         customer=C1,
         counterparty={"account_id": "X-9", "first_seen": None}),
    past("TRANSFER", -31, account_id="A-1", amount=500, device_id="D-2",
         customer=C1,
         counterparty={"account_id": "X-9", "first_seen": None}),
    past("TRANSFER", -40, account_id="A-1", amount=9999, device_id="D-1",
         customer=C1,
         counterparty={"account_id": "X-7", "first_seen": "2025-01-01"}),
    past("TRANSFER", -45, account_id="A-1", amount=10000, device_id="D-1",
         customer=C1,
         counterparty={"account_id": "X-7", "first_seen": "2025-01-01"}),
    past("TRANSFER", -70, account_id="A-1", amount=20000, device_id="D-1",
         customer=C1,
         counterparty={"account_id": "X-7", "first_seen": "2025-01-01"}),
    # MFS cash-outs (agents, customer-scoped count, account-scoped count/max)
    past("MFS_CASHOUT", -5, account_id="A-1", customer=C1, agent_id="AG-1", amount=700),
    past("MFS_CASHOUT", -12, account_id="A-1", customer=C1, agent_id="AG-2", amount=800),
    past("MFS_CASHOUT", -6, account_id="A-2", customer=C1, agent_id="AG-1", amount=50),
    # card payments on one card
    past("CARD_TXN", -3, account_id="A-1", customer=C1, card_id="CARD-1", amount=50),
    past("CARD_TXN", -8, account_id="A-1", customer=C1, card_id="CARD-1", amount=100),
    past("CARD_TXN", -11, account_id="A-1", customer=C1, card_id="CARD-1", amount=5000),
    # bill payments
    past("BILL_PAY", -5, account_id="A-1", customer=C1, amount=90),
    past("BILL_PAY", -25, account_id="A-1", customer=C1, amount=80),
    # logins (success, failure, other customer, other device)
    past("LOGIN", -2, customer=C1, device_id="D-1", success=True),
    past("LOGIN", -7, customer=C1, device_id="D-1", success=False),
    past("LOGIN", -9, customer=C2, device_id="D-1", success=True),
    past("LOGIN", -22, customer=C1, device_id="D-2", success=True),
    past("LOGIN", -35, customer=C1, device_id="D-2", success=False),
    # security events
    past("SIM_SWAP", -15, customer=C1),
    past("PASSWORD_RESET", -18, customer=C1, method="SMS_OTP"),
    past("DEVICE_CHANGE", -25, customer=C1, new_device_id="D-9"),
]

HISTORY = [
    HistoryEvent(seq=index + 1, event=item, ts=datetime.fromisoformat(item["ts"]))
    for index, item in enumerate(
        sorted(HISTORY_EVENTS, key=lambda item: item["ts"])
    )
]

CURRENT = {
    "type": "TRANSFER",
    "ts": BASE.isoformat(),
    "account_id": "A-1",
    "amount": 1000,
    "device_id": "D-1",
    "geo": "Dhaka",
    "customer": {"id": "C-1", "home_geo": "Dhaka", "avg_monthly_out": 30000},
    "counterparty": {"account_id": "X-9", "first_seen": None},
}

# keyword -> expected value, computed by hand from the keyword table.
EXPECTED = {
    # agents / bills / cards. The current TRANSFER has no card_id, so every
    # card feature is missing here (Rule Language 1.6 item 5). The card
    # values themselves are verified in test_card_features_with_a_card_event.
    "f.agents_90m": 2,              # AG-1, AG-2 (all cash-outs of A-1 in 90m)
    "f.bills_20m": 1,               # only -5 (the -25 bill is outside 20m)
    "f.card_30m": MISSING,
    "f.card_cnt_5m": MISSING,
    "f.card_count_10m": MISSING,
    "f.card_max_120m": MISSING,
    "f.card_max_30m": MISSING,
    "f.card_txn_15m": MISSING,
    # cash
    "f.cash_count_60m": 3,          # customer C-1 on A-1, A-1, A-2
    "f.cash_max_45m": 800,          # account A-1 only
    "f.cashouts_10m": 1,            # only -5
    # counterparty
    "f.cp_senders_30m": 2,          # A-1 and A-2, current A-1 counts
    "f.cust_amt_60m": 21499,        # transfers within 60m (logins have no amount)
    # device
    "f.dev_big_60m": 1,             # only the 10000 transfer (9999 is below)
    "f.dev_fail_30m": 1,            # -7 on D-1 (the -35 failure is on D-2)
    "f.dev_people_60m": 2,          # C-1 and C-2 on D-1
    "f.devices_60m": 2,             # D-1 and D-2
    # failed logins
    "f.failed_25m": 1,
    "f.failed_logins_20m": 1,
    "f.failed_logins_30m": 1,
    "f.failed_logins_45m": 2,       # -7 and -35
    "f.failed_logins_60m": 2,
    # latest values
    "f.last_memo": "salary",
    "f.last_out_memo": MISSING,     # latest outgoing (-3 card payment) has no memo
    "f.last_reset_method": "SMS_OTP",
    "f.new_device": "D-9",
    # minutes since
    "f.mins_since_device_change": 25,
    "f.mins_since_fail": 7,
    "f.mins_since_login": 2,
    "f.mins_since_out": 3,
    "f.mins_since_reset": 18,
    "f.mins_since_sim_swap": 15,
    # outgoing counts
    "f.out_cnt_60m": 13,
    "f.out_count_10m": 6,
    "f.out_count_15m": 9,
    "f.out_count_20m": 9,
    "f.out_count_25m": 10,
    "f.out_count_30m": 10,
    # outgoing sums
    "f.out_new_sum_90m": 900,       # A-1 transfers to new payees (-5, -11, -31)
    "f.out_sum_15m": 7340,
    "f.out_sum_30m": 7420,
    "f.out_sum_30m_inc": 8420,      # current 1000 counts
    "f.out_sum_60m": 27919,
    "f.out_sum_90m": 47919,
    # payee senders
    "f.payers_60m": 2,              # current excluded
    "f.senders_15m": 1,             # A-1 only, current counts
    "f.senders_to_cp_60m": 2,
    "f.small_card_10m": MISSING,    # current TRANSFER has no card_id
    "f.tr_max_60m": 10000,
}


@pytest.mark.parametrize("keyword,expected", sorted(EXPECTED.items()))
def test_feature_matches_the_keyword_table(keyword, expected):
    assert keyword in _FEATURES
    value = feature_value(keyword, CURRENT, HISTORY, BASE)
    assert value == expected


def test_all_49_keyword_spellings_are_covered():
    assert set(EXPECTED) == set(_FEATURES)
    # 49 spellings describe the 39 rows of the official keyword table.
    assert len(_FEATURES) == 49


def test_missing_key_on_the_current_event_makes_keyed_features_missing():
    current = {"type": "LOGIN", "ts": BASE.isoformat(), "customer": C1,
               "device_id": "D-1", "success": True}
    assert feature_value("f.out_count_10m", current, HISTORY, BASE) is MISSING
    assert feature_value("f.card_30m", current, HISTORY, BASE) is MISSING
    assert feature_value("f.agents_90m", current, HISTORY, BASE) is MISSING


CARD_CURRENT = {
    "type": "CARD_TXN",
    "ts": BASE.isoformat(),
    "account_id": "A-1",
    "amount": 2000,
    "card_id": "CARD-1",
    "device_id": "D-1",
    "customer": C1,
}


def test_card_features_with_a_card_event():
    assert feature_value("f.card_30m", CARD_CURRENT, HISTORY, BASE) == 3
    assert feature_value("f.card_cnt_5m", CARD_CURRENT, HISTORY, BASE) == 1
    assert feature_value("f.card_count_10m", CARD_CURRENT, HISTORY, BASE) == 2
    assert feature_value("f.card_txn_15m", CARD_CURRENT, HISTORY, BASE) == 3
    # card_max_120m counts the current card payment; card_max_30m does not.
    assert feature_value("f.card_max_120m", CARD_CURRENT, HISTORY, BASE) == 5000
    assert feature_value("f.card_max_30m", CARD_CURRENT, HISTORY, BASE) == 5000
    assert feature_value("f.small_card_10m", CARD_CURRENT, HISTORY, BASE) == 2


def test_empty_history_gives_the_tables_empty_value():
    for keyword, spec in _FEATURES.items():
        if spec.include_current:
            continue  # the current event contributes by definition
        if dig(CURRENT, spec.key) is MISSING:
            continue  # the feature does not apply to this event at all
        assert feature_value(keyword, CURRENT, [], BASE) == spec.default
