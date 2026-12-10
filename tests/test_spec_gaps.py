"""End-to-end checks of the response contract that the other suites do not pin.

* the ``facts`` object is exactly what the ENABLED rules of the live ruleset
  read, with null for a missing value and no ``event.*`` keys;
* a verdict on an event that was never processed has no money effect.
"""

from __future__ import annotations

from app.main import registry
from tests.helpers import Night, make_client, post, rule, ruleset, run


FACTS_RULES = ruleset(
    rule(
        "R-PAYEE",
        "If the amount is 500 Taka or more and the payee is new, hold it as mule "
        "activity, and keep checking the rest.",
        priority=10,
    ),
    rule(
        "R-HOUR",
        "If the hour a clock in Dhaka showed is 3, decline it as card testing, "
        "and keep checking the rest.",
        priority=20,
    ),
    rule(
        "R-DISABLED",
        "If the customer's latest SIM swap was 60 minutes ago or less, decline it "
        "as an account takeover, and keep checking the rest.",
        priority=30,
        enabled=False,
    ),
)


def test_facts_object_is_exactly_the_enabled_rules_non_event_reads():
    async def scenario():
        async with make_client() as client:
            night = Night(rules=FACTS_RULES)
            await post(client, night.start_event())

            status, body = await post(client, night.transfer(1000))
            assert status == 200
            # counterparty.is_new is computed; txn.hour is 22 for this event;
            # f.mins_since_sim_swap belongs to a disabled rule and event.amount
            # is an event field, so neither is echoed.
            assert body["facts"] == {
                "counterparty.is_new": True,
                "txn.hour": 22,
            }
            assert body["matched_rules"] == ["R-PAYEE"]
            assert body["decision"] == "HOLD"

    run(scenario())


def test_facts_object_reports_null_for_a_missing_value():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-SIM",
                        "If the customer's latest SIM swap was 60 minutes ago or "
                        "less, decline it as an account takeover, and keep "
                        "checking the rest.",
                    )
                )
            )
            await post(client, night.start_event())

            _, body = await post(client, night.transfer(1000))
            # No SIM swap happened tonight: the fact is present and null.
            assert body["facts"] == {"f.mins_since_sim_swap": None}
            assert body["decision"] == "APPROVE"

    run(scenario())


def test_verdict_on_a_never_processed_seq_has_no_money_effect():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())
            await post(client, night.transfer(1000))

            # ref_seq 99 was never processed (still in the future of this night).
            assert (await post(client, night.verdict(99, "FRAUD")))[0] == 200
            session = registry.get(night.session_id)
            assert session.accounts["A-1"].available == 99000
            assert session.holds == {}

    run(scenario())


def test_verdict_on_an_abandoned_seq_has_no_money_effect():
    async def scenario():
        async with make_client() as client:
            night = Night(gap=100)
            await post(client, night.start_event())
            skipped = night.transfer(1000)  # seq 2, will be abandoned
            later = night.transfer(2000)  # seq 3
            assert (await post(client, later))[0] == 200
            session = registry.get(night.session_id)
            balance = session.accounts["A-1"].available

            assert (await post(client, night.verdict(2, "LEGIT")))[0] == 200
            assert session.accounts["A-1"].available == balance
            assert (await post(client, skipped))[0] == 409

    run(scenario())
