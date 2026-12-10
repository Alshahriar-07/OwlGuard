from __future__ import annotations

import asyncio

from app.main import registry
from tests.helpers import Night, make_client, post, rule, ruleset, run


def test_out_of_order_wave_is_processed_in_seq_order():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())
            first = night.transfer(1000)
            second = night.transfer(2000)

            # Dispatch the later event first, like an ooo wave.
            later_task = asyncio.create_task(post(client, second))
            await asyncio.sleep(0.05)
            earlier_task = asyncio.create_task(post(client, first))
            later = await later_task
            earlier = await earlier_task

            assert later[0] == 200 and earlier[0] == 200
            assert earlier[1]["balance_after"] == 99000
            assert later[1]["balance_after"] == 97000

    run(scenario())


def test_duplicate_returns_original_response_and_does_not_redebit():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())
            transfer = night.transfer(1000)
            status, body = await post(client, transfer)
            assert status == 200
            assert body["balance_after"] == 99000

            duplicate = dict(transfer)
            duplicate["received_at"] = "2026-12-10T23:59:59+06:00"
            status2, body2 = await post(client, duplicate)
            assert (status2, body2) == (status, body)

            session = registry.get(night.session_id)
            assert session.accounts["A-1"].available == 99000

    run(scenario())


def test_duplicate_after_ruleset_change_returns_original_response():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-HOLD",
                        "If the amount is 500 Taka or more, hold it for the analysts "
                        "as mule activity, and keep checking the rest.",
                    )
                )
            )
            await post(client, night.start_event())
            transfer = night.transfer(1000)
            _, original = await post(client, transfer)
            assert original["decision"] == "HOLD"

            update = night.event("RULES_UPDATE", rules=ruleset(version="R-2"))
            assert (await post(client, update))[0] == 200

            status, again = await post(client, transfer)
            assert status == 200
            assert again == original

    run(scenario())


def test_payload_mismatch():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())
            transfer = night.transfer(1000)
            await post(client, transfer)

            conflicting = dict(transfer)
            conflicting["amount"] = 9000
            assert (await post(client, conflicting)) == (
                409,
                {"error": "PAYLOAD_MISMATCH"},
            )

    run(scenario())


def test_gap_resolved_before_timeout():
    async def scenario():
        async with make_client() as client:
            night = Night(gap=2000)
            await post(client, night.start_event())
            second = night.transfer(1000)
            third = night.transfer(2000)

            later = asyncio.create_task(post(client, third))
            await asyncio.sleep(0.1)
            earlier = asyncio.create_task(post(client, second))
            assert (await earlier)[0] == 200
            assert (await later)[0] == 200

    run(scenario())


def test_gap_timeout_abandons_missing_seq_and_late_copy_is_stale():
    async def scenario():
        async with make_client() as client:
            night = Night(gap=250)
            await post(client, night.start_event())
            missing = night.transfer(1000)
            third = night.transfer(2000)

            loop = asyncio.get_running_loop()
            began = loop.time()
            status, body = await post(client, third)
            elapsed = loop.time() - began
            assert status == 200
            assert body["balance_after"] == 98000
            assert elapsed >= 0.2

            assert (await post(client, missing)) == (409, {"error": "STALE_SEQ"})

    run(scenario())


def test_late_duplicate_of_processed_seq_still_returns_response():
    async def scenario():
        async with make_client() as client:
            night = Night(gap=250)
            await post(client, night.start_event())
            missing = night.transfer(1000)
            third = night.transfer(2000)
            await post(client, third)
            await post(client, missing)

            assert (await post(client, third))[0] == 200

    run(scenario())


def test_sessions_are_isolated():
    async def scenario():
        async with make_client() as client:
            one = Night(session_id="S-1")
            two = Night(session_id="S-2")
            await post(client, one.start_event())
            await post(client, two.start_event())

            assert (await post(client, one.transfer(1000)))[0] == 200
            second = await post(client, two.transfer(5000))
            assert second[1]["balance_after"] == 95000

            freeze = rule(
                "R-FREEZE",
                "If the amount is 1000 Taka or more, decline it as card testing and "
                "freeze the account, and don't check any further rules.",
            )
            update_one = one.event("RULES_UPDATE", rules=ruleset(freeze, version="R-2"))
            await post(client, update_one)

            await post(client, one.transfer(1000))
            assert registry.get("S-1").frozen == {"A-1"}
            assert registry.get("S-2").frozen == set()

    run(scenario())


def test_concurrent_requests_do_not_overspend():
    async def scenario():
        async with make_client() as client:
            night = Night(
                accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 500}],
                gap=500,
            )
            await post(client, night.start_event())
            events = [night.transfer(100) for _ in range(10)]

            results = await asyncio.gather(*(post(client, event) for event in events))
            assert all(status == 200 for status, _ in results)
            decisions = [body["decision"] for _, body in results]
            assert decisions.count("APPROVE") == 5
            assert decisions.count("DECLINE") == 5

            session = registry.get(night.session_id)
            assert session.accounts["A-1"].available == 0
            balances = [body["balance_after"] for _, body in results]
            assert balances == sorted(balances, reverse=True)

    run(scenario())


def test_processing_waits_for_missing_earlier_event():
    async def scenario():
        async with make_client() as client:
            night = Night(gap=2000)
            await post(client, night.start_event())
            second = night.transfer(1000)
            third = night.transfer(2000)

            later = asyncio.create_task(post(client, third))
            await asyncio.sleep(0.15)
            assert not later.done()

            earlier = asyncio.create_task(post(client, second))
            assert (await earlier)[1]["balance_after"] == 99000
            assert (await later)[1]["balance_after"] == 97000

    run(scenario())
