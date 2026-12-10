"""Concurrency, 30-request bursts, sequencing under load, and restart loss."""

from __future__ import annotations

import asyncio

from app.main import registry
from tests.helpers import Night, make_client, post, run


def balanced(account_id="A-1", balance=15000) -> list[dict]:
    return [{"account_id": account_id, "customer_id": "C-1", "balance": balance}]


def test_30_concurrent_transfers_on_one_account_never_overspend():
    async def scenario():
        async with make_client() as client:
            night = Night(accounts=balanced())
            await post(client, night.start_event())
            events = [night.transfer(1000) for _ in range(30)]
            responses = await asyncio.gather(*(post(client, e) for e in events))
            final = await post(client, night.transfer(1))
            return responses, final

    responses, final = run(scenario())
    assert all(status == 200 for status, _body in responses)
    approved = [body for _status, body in responses if body["decision"] == "APPROVE"]
    declined = [
        body for _status, body in responses if body["decision"] == "DECLINE"
    ]
    assert len(approved) == 15
    assert len(declined) == 15
    assert all(body["reason_codes"] == ["INSUFFICIENT_FUNDS"] for body in declined)
    # Every approval took exactly one 1000 sub, in ledger order.
    balances = sorted(body["balance_after"] for body in approved)
    assert balances == [n * 1000 for n in range(15)]
    assert final[1]["decision"] == "DECLINE"  # balance is exactly 0


def test_30_concurrent_duplicates_debit_once_and_repeat_the_same_answer():
    async def scenario():
        async with make_client() as client:
            night = Night(accounts=balanced(balance=100000))
            await post(client, night.start_event())
            event = night.transfer(1000)
            responses = await asyncio.gather(*(post(client, dict(event)) for _ in range(30)))
            too_much = await post(client, night.transfer(99001))
            exact = await post(client, night.transfer(99000))
            return responses, too_much, exact

    responses, too_much, exact = run(scenario())
    assert all(status == 200 for status, _body in responses)
    bodies = [body for _status, body in responses]
    assert all(body == bodies[0] for body in bodies)
    assert too_much[1]["decision"] == "DECLINE"   # only one debit happened
    assert exact[1]["decision"] == "APPROVE"


def test_30_concurrent_requests_across_three_sessions_stay_isolated():
    async def scenario():
        async with make_client() as client:
            nights = [Night(session_id=f"S-{n}", accounts=balanced(balance=5000)) for n in range(3)]
            for night in nights:
                await post(client, night.start_event())
            events = [(night, night.transfer(1000)) for night in nights for _ in range(10)]
            responses = await asyncio.gather(*(post(client, event) for _night, event in events))
            return responses

    responses = run(scenario())
    assert all(status == 200 for status, _body in responses)
    assert sum(1 for _status, body in responses if body["decision"] == "APPROVE") == 15
    assert sum(1 for _status, body in responses if body["decision"] == "DECLINE") == 15


def test_30_concurrent_events_arriving_in_reverse_order_are_sequenced():
    async def scenario():
        async with make_client() as client:
            night = Night(accounts=balanced())
            await post(client, night.start_event())
            events = [night.transfer(1000) for _ in range(30)]
            responses = await asyncio.gather(*(post(client, e) for e in reversed(events)))
            return responses

    responses = run(scenario())
    assert all(status == 200 for status, _body in responses)
    by_seq = {body["balance_after"] for _status, body in responses}
    assert by_seq == {n * 1000 for n in range(15)}  # 14000 down to 0
    assert sum(1 for _status, body in responses if body["decision"] == "APPROVE") == 15


def test_mixed_money_in_and_out_under_concurrency_keeps_the_ledger_consistent():
    async def scenario():
        async with make_client() as client:
            night = Night(accounts=balanced(balance=10000))
            await post(client, night.start_event())
            events = [
                night.salary(1000) if index % 2 else night.transfer(1000)
                for index in range(30)
            ]
            responses = await asyncio.gather(*(post(client, e) for e in events))
            probe = await post(client, night.transfer(19999))
            return responses, probe

    responses, probe = run(scenario())
    assert all(status == 200 for status, _body in responses)
    assert all(body["decision"] == "APPROVE" for _status, body in responses)
    # 15 credits of 1000 and 15 debits of 1000 from 10000 leave exactly 10000.
    assert probe[1]["decision"] == "DECLINE"


def test_restart_loses_every_session_and_that_is_observable():
    async def scenario():
        async with make_client() as client:
            night = Night(accounts=balanced(balance=100000))
            assert (await post(client, night.start_event()))[0] == 200
            first = await post(client, night.transfer(1000))
            assert first[1]["decision"] == "APPROVE"
            # Simulate a process restart: the registry is the process memory.
            registry.clear()
            after_restart = await post(client, night.transfer(1000))
            replayed_start = await post(
                client,
                Night(
                    session_id=night.session_id, accounts=balanced(balance=100000)
                ).start_event(),
            )
            return first, after_restart, replayed_start

    first, after_restart, replayed_start = run(scenario())
    assert first[1]["balance_after"] == 99000
    assert after_restart == (400, {"error": "UNKNOWN_SESSION"})
    # A fresh SESSION_START recreates the night from its opening balance; the
    # pre-restart ledger and history are gone and cannot be recovered.
    assert replayed_start[0] == 200
