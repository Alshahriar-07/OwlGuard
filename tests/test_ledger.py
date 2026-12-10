from __future__ import annotations

from datetime import timedelta

from app.main import registry
from tests.helpers import CUSTOMER, Night, empty_ruleset, make_client, post, rule, ruleset, run

HOLD_RULE = rule(
    "R-HOLD",
    "If the amount is 500 Taka or more, hold it for the analysts as mule activity, "
    "and keep checking the rest.",
)
FREEZE_RULE = rule(
    "R-FREEZE",
    "If the amount is 1000 Taka or more, decline it as card testing and freeze "
    "the account, and don't check any further rules.",
)
DECLINE_RULE = rule(
    "R-DECLINE",
    "If the amount is 1000 Taka or more, decline it as a dormant reactivation, "
    "and keep checking the rest.",
)
FRAUDSTER_RULE = rule(
    "R-FRAUDSTER",
    "If the payee has been confirmed as a fraudster, decline it as mule activity, "
    "and keep checking the rest.",
)


def test_salary_and_remittance_are_money_in():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())

            status, body = await post(client, night.salary(5000))
            assert status == 200
            assert body["decision"] == "APPROVE"
            assert body["reason_codes"] == ["NONE"]
            assert body["matched_rules"] == []
            assert body["actions"] == []
            assert body["balance_after"] == 105000
            assert body["facts"] == {}
            assert body["explanation"]

            remittance = night.event(
                "REMITTANCE_IN",
                customer=dict(CUSTOMER),
                account_id="A-1",
                amount=2500,
                source_country="UAE",
            )
            status, body = await post(client, remittance)
            assert status == 200
            assert body["decision"] == "APPROVE"
            assert body["balance_after"] == 107500

    run(scenario())


def test_approve_debits_and_decline_changes_nothing():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())

            approved = await post(client, night.transfer(1000))
            assert approved[1]["decision"] == "APPROVE"
            assert approved[1]["balance_after"] == 99000

            night.rules = ruleset(DECLINE_RULE)
            update = night.event("RULES_UPDATE", rules=ruleset(DECLINE_RULE, version="R-2"))
            await post(client, update)
            declined = await post(client, night.transfer(2000))
            assert declined[1]["decision"] == "DECLINE"
            assert declined[1]["reason_codes"] == ["DORMANT_REACTIVATION"]
            assert declined[1]["balance_after"] == 99000

    run(scenario())


def test_insufficient_funds():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())

            status, body = await post(client, night.transfer(200000))
            assert status == 200
            assert body["decision"] == "DECLINE"
            assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert body["matched_rules"] == []
            assert body["actions"] == []
            assert body["balance_after"] == 100000
            assert body["facts"] == {}

    run(scenario())


def test_hold_reserves_and_legit_captures():
    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(HOLD_RULE))
            await post(client, night.start_event())

            held = await post(client, night.transfer(1000))
            assert held[1]["decision"] == "HOLD"
            assert held[1]["balance_after"] == 99000
            assert held[1]["matched_rules"] == ["R-HOLD"]

            session = registry.get(night.session_id)
            hold = session.holds[2]
            assert (hold.account_id, hold.amount, hold.status) == ("A-1", 1000, "OPEN")

            verdict = night.verdict(2, "LEGIT")
            assert (await post(client, verdict))[0] == 200
            assert session.holds[2].status == "CAPTURED"
            assert session.accounts["A-1"].available == 99000

    run(scenario())


def test_fraud_verdict_releases_the_hold():
    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(HOLD_RULE))
            await post(client, night.start_event())

            await post(client, night.transfer(1000))
            session = registry.get(night.session_id)
            assert session.accounts["A-1"].available == 99000

            await post(client, night.verdict(2, "FRAUD"))
            assert session.holds[2].status == "RELEASED"
            assert session.accounts["A-1"].available == 100000

            # A repeated verdict changes nothing more.
            await post(client, night.verdict(2, "FRAUD"))
            assert session.accounts["A-1"].available == 100000

    run(scenario())


def test_verdict_on_non_hold_event_has_no_money_effect():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())
            await post(client, night.transfer(1000))

            await post(client, night.verdict(2, "LEGIT"))
            session = registry.get(night.session_id)
            assert session.accounts["A-1"].available == 99000

    run(scenario())


def test_internal_transfer_approved_credits_receiver_immediately():
    async def scenario():
        async with make_client() as client:
            accounts = [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
            ]
            night = Night(accounts=accounts)
            await post(client, night.start_event())

            event = night.transfer(
                1000, rail="INTERNAL", counterparty={
                    "account_id": "A-2", "bank": "Byte City", "name": "Second",
                    "first_seen": None,
                }
            )
            status, body = await post(client, event)
            assert status == 200
            assert body["decision"] == "APPROVE"
            session = registry.get(night.session_id)
            assert session.accounts["A-1"].available == 99000
            assert session.accounts["A-2"].available == 1000

    run(scenario())


def test_internal_hold_credits_receiver_only_on_legit():
    async def scenario():
        async with make_client() as client:
            accounts = [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
            ]
            night = Night(accounts=accounts, rules=ruleset(HOLD_RULE))
            await post(client, night.start_event())

            event = night.transfer(
                1000, rail="INTERNAL", counterparty={
                    "account_id": "A-2", "bank": "Byte City", "name": "Second",
                    "first_seen": None,
                }
            )
            await post(client, event)
            session = registry.get(night.session_id)
            assert session.accounts["A-2"].available == 0

            await post(client, night.verdict(2, "LEGIT"))
            assert session.accounts["A-1"].available == 99000
            assert session.accounts["A-2"].available == 1000

    run(scenario())


def test_internal_hold_fraud_releases_and_never_credits_receiver():
    async def scenario():
        async with make_client() as client:
            accounts = [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
            ]
            night = Night(accounts=accounts, rules=ruleset(HOLD_RULE))
            await post(client, night.start_event())
            await post(
                client,
                night.transfer(
                    1000, rail="INTERNAL", counterparty={
                        "account_id": "A-2", "bank": "Byte City", "name": "Second",
                        "first_seen": None,
                    },
                ),
            )

            await post(client, night.verdict(2, "FRAUD"))
            session = registry.get(night.session_id)
            assert session.accounts["A-1"].available == 100000
            assert session.accounts["A-2"].available == 0

    run(scenario())


def test_freeze_declines_later_money_out_but_still_credits_income():
    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(FREEZE_RULE))
            await post(client, night.start_event())

            status, body = await post(client, night.transfer(1000))
            assert status == 200
            assert body["decision"] == "DECLINE"
            assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
            assert body["balance_after"] == 100000

            frozen = await post(client, night.transfer(100))
            assert frozen[1]["decision"] == "DECLINE"
            assert frozen[1]["reason_codes"] == ["ACCOUNT_FROZEN"]
            assert frozen[1]["matched_rules"] == []
            assert frozen[1]["balance_after"] == 100000

            income = await post(client, night.salary(5000))
            assert income[1]["decision"] == "APPROVE"
            assert income[1]["balance_after"] == 105000

    run(scenario())


def test_hold_capacity_is_per_dhaka_hour_and_not_refunded():
    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(HOLD_RULE), capacity=1)
            await post(client, night.start_event())

            first = await post(client, night.transfer(600))
            assert first[1]["decision"] == "HOLD"
            assert first[1]["matched_rules"] == ["R-HOLD"]

            converted = await post(client, night.transfer(600))
            assert converted[1]["decision"] == "APPROVE"
            assert converted[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert converted[1]["matched_rules"] == ["R-HOLD"]

            session = registry.get(night.session_id)
            assert session.hold_usage[("2026-12-10", 22)] == 1

            # A resolved hold does not return capacity in the same hour.
            await post(client, night.verdict(2, "FRAUD"))
            again = await post(client, night.transfer(600))
            assert again[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]

            night.clock += timedelta(minutes=61)
            next_hour = await post(client, night.transfer(600))
            assert next_hour[1]["decision"] == "HOLD"

    run(scenario())


def test_fraud_verdict_marks_payee_for_later_transfers():
    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(FRAUDSTER_RULE, DECLINE_RULE))
            await post(client, night.start_event())

            first = await post(client, night.transfer(1000))
            assert first[1]["decision"] == "DECLINE"

            await post(client, night.verdict(2, "FRAUD"))

            second = await post(client, night.transfer(200))
            assert second[1]["facts"]["counterparty.confirmed_fraud"] is True
            assert second[1]["decision"] == "DECLINE"
            assert second[1]["matched_rules"] == ["R-FRAUDSTER"]
            assert second[1]["reason_codes"] == ["MULE_ACTIVITY"]

    run(scenario())


def test_money_out_rules_are_skipped_when_frozen_before_rules():
    async def scenario():
        async with make_client() as client:
            night = Night(rules=ruleset(FREEZE_RULE))
            await post(client, night.start_event())
            await post(client, night.transfer(1000))
            session = registry.get(night.session_id)
            assert "A-1" in session.frozen
            assert session.accounts["A-1"].available == 100000

    run(scenario())
