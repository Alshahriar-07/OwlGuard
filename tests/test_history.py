from __future__ import annotations

import asyncio

from tests.helpers import Night, empty_ruleset, make_client, post, rule, ruleset, run


def test_rules_update_sees_history_from_before_the_update():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())
            await post(client, night.login(success=False))
            await post(client, night.login(success=False))

            update = night.event(
                "RULES_UPDATE",
                rules=ruleset(
                    rule(
                        "R-FAIL",
                        "If the customer has failed to log in 2 or more times in the "
                        "45 minutes before this event, hold it as an account "
                        "takeover, and keep checking the rest.",
                    ),
                    version="R-2",
                ),
            )
            assert (await post(client, update))[0] == 200

            status, body = await post(client, night.transfer(1000))
            assert status == 200
            assert body["decision"] == "HOLD"
            assert body["matched_rules"] == ["R-FAIL"]
            assert body["facts"]["f.failed_logins_45m"] == 2

    run(scenario())


def test_duplicate_payload_with_reordered_keys_is_same_event():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())
            event = night.transfer(1000)
            first = await post(client, event)

            reordered = {key: event[key] for key in reversed(list(event))}
            second = await post(client, reordered)
            assert second == first

    run(scenario())


def test_sessions_do_not_block_each_other():
    async def scenario():
        async with make_client() as client:
            slow = Night(session_id="S-SLOW", gap=3000)
            fast = Night(session_id="S-FAST", gap=3000)
            await post(client, slow.start_event())
            await post(client, fast.start_event())

            # Slow session waits for a missing seq.
            slow_third = slow.transfer(1000)
            slow_second = slow.transfer(1000)
            pending = asyncio.create_task(post(client, slow_third))
            await asyncio.sleep(0.1)

            loop = asyncio.get_running_loop()
            began = loop.time()
            status, _ = await post(client, fast.transfer(1000))
            elapsed = loop.time() - began
            assert status == 200
            assert elapsed < 0.5

            await post(client, slow_second)
            assert (await pending)[0] == 200

    run(scenario())


def test_history_ignores_invalid_and_abandoned_events():
    async def scenario():
        async with make_client() as client:
            night = Night(
                rules=ruleset(
                    rule(
                        "R-COUNT",
                        "If the number of outgoing payments from this account in the "
                        "last 10 minutes is 1 or more, hold it as mule activity, "
                        "and keep checking the rest.",
                    )
                )
            )
            await post(client, night.start_event())

            invalid = night.transfer(1000)
            invalid["amount"] = -1
            assert (await post(client, invalid))[0] == 400

            # The invalid event's seq is reused by a valid one later, so the
            # count must see only processed events.
            status, body = await post(client, night.transfer(1000))
            assert status == 200
            assert body["facts"]["f.out_count_10m"] == 0
            assert body["decision"] == "APPROVE"

    run(scenario())
