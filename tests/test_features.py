from __future__ import annotations

from datetime import datetime, timedelta

from app.features import MISSING, FactContext, feature_value
from app.state import Account, HistoryEvent, SessionState

BASE = datetime.fromisoformat("2026-12-10T22:00:00+06:00")


def at(minutes: float) -> datetime:
    return BASE + timedelta(minutes=minutes)


def event(event_type: str, minutes: float, **fields) -> dict:
    return {"type": event_type, "ts": at(minutes).isoformat(), **fields}


def history(*events: dict) -> list[HistoryEvent]:
    return [
        HistoryEvent(seq=index + 1, event=item, ts=datetime.fromisoformat(item["ts"]))
        for index, item in enumerate(events)
    ]


def transfer(minutes: float, amount: int = 100, **fields) -> dict:
    base = {
        "account_id": "A-1",
        "amount": amount,
        "customer": {"id": "C-1"},
        "counterparty": {"account_id": "X-9", "first_seen": None},
    }
    base.update(fields)
    return event("TRANSFER", minutes, **base)


def current_transfer(**fields) -> dict:
    return transfer(0, **fields)


def test_out_count_window_is_inclusive_and_excludes_current():
    past = history(
        transfer(-5),
        transfer(-10),
        transfer(-11),
        transfer(-5, account_id="A-2"),
    )
    current = current_transfer()
    assert feature_value("f.out_count_10m", current, past, BASE) == 2
    assert feature_value("f.out_cnt_60m", current, past, BASE) == 3


def test_out_sum_includes_current_only_when_defined():
    past = history(transfer(-30, amount=100), transfer(-31, amount=200))
    current = current_transfer(amount=300)
    assert feature_value("f.out_sum_30m", current, past, BASE) == 100
    assert feature_value("f.out_sum_30m_inc", current, past, BASE) == 400
    assert feature_value("f.out_sum_60m", current, past, BASE) == 300


def test_agents_counts_distinct_values_including_current():
    past = history(
        event("MFS_CASHOUT", -10, account_id="A-1", agent_id="AG-1", amount=10),
        event("MFS_CASHOUT", -20, account_id="A-1", agent_id="AG-2", amount=10),
        event("MFS_CASHOUT", -30, account_id="A-1", agent_id="AG-1", amount=10),
        event("MFS_CASHOUT", -10, account_id="A-2", agent_id="AG-3", amount=10),
    )
    current = event("MFS_CASHOUT", 0, account_id="A-1", agent_id="AG-3", amount=10)
    assert feature_value("f.agents_90m", current, past, BASE) == 3


def test_card_features():
    past = history(
        event("CARD_TXN", -5, account_id="A-1", card_id="CARD-1", amount=500),
        event("CARD_TXN", -10, account_id="A-1", card_id="CARD-1", amount=100),
        event("CARD_TXN", -999, account_id="A-1", card_id="CARD-1", amount=900),
        event("CARD_TXN", -5, account_id="A-1", card_id="CARD-2", amount=800),
    )
    current = event("CARD_TXN", 0, account_id="A-1", card_id="CARD-1", amount=2000)
    assert feature_value("f.card_count_10m", current, past, BASE) == 2
    assert feature_value("f.card_cnt_5m", current, past, BASE) == 1
    assert feature_value("f.card_txn_15m", current, past, BASE) == 2
    assert feature_value("f.card_30m", current, past, BASE) == 2
    assert feature_value("f.card_max_30m", current, past, BASE) == 500
    assert feature_value("f.card_max_120m", current, past, BASE) == 2000
    assert feature_value("f.small_card_10m", current, past, BASE) == 1


def test_cash_and_bill_features_use_their_own_keys():
    past = history(
        event("MFS_CASHOUT", -5, account_id="A-1", customer={"id": "C-1"}, amount=700),
        event("MFS_CASHOUT", -8, account_id="A-1", customer={"id": "C-1"}, amount=300),
        event("MFS_CASHOUT", -5, account_id="A-2", customer={"id": "C-1"}, amount=50),
        event("MFS_CASHOUT", -5, account_id="A-2", customer={"id": "C-2"}, amount=50),
        event("BILL_PAY", -5, account_id="A-1", amount=80),
        event("BILL_PAY", -25, account_id="A-1", amount=80),
    )
    current = customer_event = {
        "type": "TRANSFER",
        "ts": at(0).isoformat(),
        "account_id": "A-1",
        "amount": 100,
        "customer": {"id": "C-1"},
        "counterparty": {"account_id": "X-9"},
    }
    assert feature_value("f.cashouts_10m", current, past, BASE) == 2
    assert feature_value("f.cash_count_60m", current, past, BASE) == 3
    assert feature_value("f.cash_max_45m", current, past, BASE) == 700
    assert feature_value("f.bills_20m", current, past, BASE) == 1
    del customer_event


def test_failed_logins_windows_and_mins_since():
    past = history(
        event("LOGIN", -46, customer={"id": "C-1"}, success=False),
        event("LOGIN", -40, customer={"id": "C-1"}, success=False),
        event("LOGIN", -5, customer={"id": "C-1"}, success=True),
        event("SIM_SWAP", -15, customer={"id": "C-1"}),
    )
    current = transfer(0)
    assert feature_value("f.failed_logins_45m", current, past, BASE) == 1
    assert feature_value("f.failed_logins_20m", current, past, BASE) == 0
    assert feature_value("f.failed_logins_60m", current, past, BASE) == 2
    assert feature_value("f.mins_since_sim_swap", current, past, BASE) == 15
    assert feature_value("f.mins_since_fail", current, past, BASE) == 40
    assert feature_value("f.mins_since_login", current, past, BASE) == 5


def test_mins_since_out_uses_latest_outgoing_event():
    past = history(
        transfer(-20, amount=10),
        event("BILL_PAY", -7, account_id="A-1", amount=10),
        event("LOGIN", -1, customer={"id": "C-1"}, success=True),
    )
    assert feature_value("f.mins_since_out", current_transfer(), past, BASE) == 7


def test_latest_value_features():
    past = history(
        transfer(-30, memo="first"),
        transfer(-10),
        event("PASSWORD_RESET", -5, customer={"id": "C-1"}, method="SMS_OTP"),
        event("DEVICE_CHANGE", -3, customer={"id": "C-1"}, new_device_id="D-9"),
    )
    current = current_transfer()
    assert feature_value("f.last_memo", current, past, BASE) is MISSING
    assert feature_value("f.last_out_memo", current, past, BASE) is MISSING
    assert feature_value("f.last_reset_method", current, past, BASE) == "SMS_OTP"
    assert feature_value("f.new_device", current, past, BASE) == "D-9"


def test_device_features():
    past = history(
        event("LOGIN", -10, customer={"id": "C-1"}, device_id="D-1", success=False),
        event("LOGIN", -20, customer={"id": "C-2"}, device_id="D-1", success=True),
        event("LOGIN", -30, customer={"id": "C-1"}, device_id="D-2", success=True),
        transfer(-5, device_id="D-1", amount=10000),
        transfer(-5, device_id="D-1", amount=9999),
        transfer(-70, device_id="D-1", amount=99999),
    )
    current = transfer(0, device_id="D-1", amount=10, customer={"id": "C-3"})
    assert feature_value("f.dev_fail_30m", current, past, BASE) == 1
    assert feature_value("f.dev_big_60m", current, past, BASE) == 1
    assert feature_value("f.dev_people_60m", current, past, BASE) == 2

    same_customer = event(
        "LOGIN", 0, customer={"id": "C-1"}, device_id="D-1", success=True
    )
    assert feature_value("f.devices_60m", same_customer, past, BASE) == 2


def test_customer_amount_and_payee_senders():
    past = history(
        transfer(-5, account_id="A-1", amount=100),
        transfer(-10, account_id="A-2", amount=200),
        event("LOGIN", -3, customer={"id": "C-1"}, success=True),
    )
    current = transfer(0, account_id="A-1", amount=50)
    assert feature_value("f.cust_amt_60m", current, past, BASE) == 300
    assert feature_value("f.cp_senders_30m", current, past, BASE) == 2
    assert feature_value("f.payers_60m", current, past, BASE) == 2
    assert feature_value("f.senders_15m", current, past, BASE) == 2


def test_new_payee_sum_and_transfer_max():
    past = history(
        transfer(-5, amount=100, counterparty={"account_id": "X-1", "first_seen": None}),
        transfer(-5, amount=200, counterparty={"account_id": "X-2", "first_seen": "2026-01-01"}),
        transfer(-5, amount=300, counterparty={"account_id": "X-3", "first_seen": None}),
    )
    current = transfer(0, amount=10)
    assert feature_value("f.out_new_sum_90m", current, past, BASE) == 400
    assert feature_value("f.tr_max_60m", current, past, BASE) == 300


def test_feature_missing_when_current_event_lacks_the_key():
    past = history(transfer(-5))
    login = event("LOGIN", 0, customer={"id": "C-1"}, device_id="D-1", success=True)
    assert feature_value("f.out_count_10m", login, past, BASE) is MISSING
    card_rule = feature_value("f.card_count_10m", current_transfer(), past, BASE)
    assert card_rule is MISSING


def test_builtins():
    session = SessionState("S-1")
    session.accounts["A-1"] = Account("A-1", "C-1", 100000, 60000)
    session.fraudsters.add("X-9")
    session.history = history(
        event(
            "BENEFICIARY_ADD",
            -20,
            customer={"id": "C-1"},
            beneficiary={"account_id": "X-9"},
        )
    )

    transfer_event = {
        "type": "TRANSFER",
        "ts": at(0).isoformat(),
        "account_id": "A-1",
        "amount": 1000,
        "geo": "Dhaka",
        "customer": {
            "id": "C-1",
            "home_geo": "Dhaka",
            "avg_monthly_out": 30000,
        },
        "counterparty": {
            "account_id": "X-9",
            "first_seen": "2026-12-01",
        },
    }
    context = FactContext(transfer_event, session, BASE)
    assert context.get("account.balance") == 60000
    assert context.get("txn.hour") == 22
    assert context.get("txn.geo_is_home") is True
    assert context.get("txn.amount_pct_of_monthly_avg") == 3
    assert context.get("counterparty.is_new") is False
    assert context.get("counterparty.first_seen_days") == 9
    assert context.get("counterparty.confirmed_fraud") is True
    assert context.get("counterparty.mins_since_beneficiary_add") == 20
    assert context.as_json(["account.balance", "unknown.fact"]) == {
        "account.balance": 60000,
        "unknown.fact": None,
    }


def test_builtins_are_missing_where_they_do_not_apply():
    session = SessionState("S-1")
    session.accounts["A-1"] = Account("A-1", "C-1", 100000, 100000)
    login = {
        "type": "LOGIN",
        "ts": at(0).isoformat(),
        "customer": {"id": "C-1", "home_geo": "Dhaka"},
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": True,
    }
    context = FactContext(login, session, BASE)
    for key in (
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    ):
        assert context.get(key) is MISSING, key


def test_events_do_not_need_decisions_to_count_in_history():
    past = history(transfer(-5, amount=1000))
    current = current_transfer(amount=100)
    assert feature_value("f.out_count_10m", current, past, BASE) == 1
