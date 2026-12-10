from __future__ import annotations

import json

from tests.helpers import CUSTOMER, Night, make_client, post, run


def test_health_returns_exact_body():
    async def scenario():
        async with make_client() as client:
            response = await client.get("/health")
            assert response.status_code == 200
            assert response.json() == {"status": "ok"}

    run(scenario())


def test_malformed_json():
    async def scenario():
        async with make_client() as client:
            response = await client.post(
                "/decide", content=b"{not json", headers={"content-type": "application/json"}
            )
            assert response.status_code == 400
            assert response.json() == {"error": "MALFORMED_JSON"}

            response = await client.post("/decide", content=b"[1,2,3]")
            assert response.status_code == 400
            assert response.json() == {"error": "MALFORMED_JSON"}

    run(scenario())


def test_missing_and_null_fields():
    async def scenario():
        async with make_client() as client:
            night = Night()
            start = night.start_event()
            assert (await post(client, start))[0] == 200

            event = night.login()
            for field in ("session_id", "seq", "type", "ts", "received_at"):
                broken = dict(event)
                broken.pop(field)
                status, body = await post(client, broken)
                assert (status, body) == (400, {"error": "MISSING_FIELD"}), field

                broken = dict(event)
                broken[field] = None
                status, body = await post(client, broken)
                assert (status, body) == (400, {"error": "MISSING_FIELD"}), field

    run(scenario())


def test_invalid_field_types():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())

            cases = []
            event = night.transfer()
            bad = json.loads(json.dumps(event))
            bad["amount"] = "1000"
            cases.append(bad)

            bad = json.loads(json.dumps(event))
            bad["amount"] = 0
            cases.append(bad)

            bad = json.loads(json.dumps(event))
            bad["amount"] = -5
            cases.append(bad)

            bad = json.loads(json.dumps(event))
            bad["amount"] = 12.5
            cases.append(bad)

            bad = json.loads(json.dumps(event))
            bad["rail"] = "SWIFT"
            cases.append(bad)

            bad = json.loads(json.dumps(event))
            bad["ts"] = "yesterday"
            cases.append(bad)

            bad = json.loads(json.dumps(event))
            bad["seq"] = "2"
            cases.append(bad)

            bad = json.loads(json.dumps(event))
            bad["customer"]["segment"] = "ROYAL"
            cases.append(bad)

            for case in cases:
                status, body = await post(client, case)
                assert (status, body) == (400, {"error": "INVALID_FIELD"}), case

    run(scenario())


def test_unknown_type_and_session():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())

            event = night.login()
            event["type"] = "WITHDRAWAL"
            assert (await post(client, event)) == (400, {"error": "UNKNOWN_TYPE"})

            stranger = Night(session_id="S-OTHER")
            event = stranger.login()
            assert (await post(client, event)) == (400, {"error": "UNKNOWN_SESSION"})

    run(scenario())


def test_unknown_account():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())

            event = night.transfer()
            event["account_id"] = "A-999"
            assert (await post(client, event)) == (400, {"error": "UNKNOWN_ACCOUNT"})

            event = night.transfer(rail="INTERNAL")
            event["counterparty"]["account_id"] = "A-999"
            assert (await post(client, event)) == (400, {"error": "UNKNOWN_ACCOUNT"})

    run(scenario())


def test_invalid_event_does_not_consume_seq():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())

            bad = night.login(success="yes")
            assert (await post(client, bad)) == (400, {"error": "INVALID_FIELD"})

            # A later valid event with the same seq must still be accepted.
            good = dict(bad)
            good["success"] = True
            status, body = await post(client, good)
            assert status == 200
            assert body["decision"] == "ACK"

    run(scenario())


def test_non_money_events_are_plain_ack():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())

            events = [
                night.login(),
                night.sim_swap(),
                night.event(
                    "DEVICE_CHANGE",
                    customer=CUSTOMER,
                    old_device_id="D-1",
                    new_device_id="D-2",
                ),
                night.event(
                    "PASSWORD_RESET",
                    customer=CUSTOMER,
                    device_id="D-2",
                    method="SMS_OTP",
                ),
                night.event(
                    "BENEFICIARY_ADD",
                    customer=CUSTOMER,
                    beneficiary={"account_id": "X-9", "bank": "Other", "name": "Payee"},
                ),
                night.end(),
            ]
            for event in events:
                status, body = await post(client, event)
                assert status == 200
                assert body == {
                    "decision": "ACK",
                    "reason_codes": ["NONE"],
                    "matched_rules": [],
                    "actions": [],
                }

    run(scenario())

