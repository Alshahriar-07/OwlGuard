"""Security audit tests: input limits, error leakage, secret hygiene."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.main as main
from tests.helpers import Night, make_client, post, run


def test_oversized_body_is_refused_before_parsing(monkeypatch):
    monkeypatch.setattr(main, "MAX_BODY_BYTES", 1024)

    async def scenario():
        async with make_client() as client:
            payload = {"session_id": "S-1", "seq": 1, "pad": "x" * 4000}
            response = await client.post("/decide", json=payload)
            return response.status_code, response.json()

    assert run(scenario()) == (400, {"error": "MALFORMED_JSON"})


@pytest.mark.parametrize(
    "raw",
    [b"", b"<html>", b"[]", b'"text"', b"null", b"{" * 5000, b"\xff\xfe\x00"],
)
def test_non_object_and_broken_bodies_are_malformed(raw):
    async def scenario():
        async with make_client() as client:
            response = await client.post(
                "/decide", content=raw, headers={"content-type": "application/json"}
            )
            return response.status_code, response.json()

    assert run(scenario()) == (400, {"error": "MALFORMED_JSON"})


def test_internal_errors_do_not_leak_details(monkeypatch):
    async def boom(*_args, **_kwargs):
        raise RuntimeError("secret internal detail: /srv/app/db.py line 12")

    monkeypatch.setattr(main, "submit", boom)

    async def scenario():
        async with make_client() as client:
            night = Night()
            response = await client.post("/decide", json=night.start_event())
            return response.status_code, response.json()

    status, body = run(scenario())
    assert status == 500
    assert body == {"error": "INTERNAL_ERROR"}
    assert "detail" not in body and "traceback" not in json.dumps(body).lower()


def test_every_error_body_has_exactly_the_error_key():
    async def scenario():
        async with make_client() as client:
            cases = [
                await client.post("/decide", content=b"{", headers={"content-type": "application/json"}),
                await client.post("/decide", json={"session_id": "nope", "seq": 1, "type": "LOGIN"}),
                await client.post("/decide", json={"type": "NOPE", "session_id": "S", "seq": 1}),
            ]
            return [(r.status_code, r.json()) for r in cases]

    for status, body in run(scenario()):
        assert status in {400, 409, 422}
        assert set(body) == {"error"}


def test_health_contract():
    async def scenario():
        async with make_client() as client:
            response = await client.get("/health")
            return response.status_code, response.json()

    assert run(scenario()) == (200, {"status": "ok"})


def test_diagnostics_exposes_no_configuration_or_payloads():
    async def scenario():
        async with make_client() as client:
            night = Night()
            await post(client, night.start_event())
            await post(client, night.login())
            response = await client.get("/diagnostics")
            return response.json()

    body = run(scenario())
    assert set(body) == {
        "service",
        "sessions",
        "uptime_seconds",
        "rulesets_compiled",
        "rules_compiled",
        "provider_translations",
        "compile_limitations",
        "recent_limitations",
    }
    serialized = json.dumps(body)
    for forbidden in ("api_key", "accounts", "memo", "RULE_COMPILER", "ghp_", "sk-"):
        assert forbidden not in serialized


def test_env_example_contains_no_real_secret_values():
    text = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if "KEY" in key.upper() or "TOKEN" in key.upper() or "SECRET" in key.upper():
            assert value.strip() == "", f"{key} must be empty in .env.example"


def test_unknown_session_creates_no_state():
    from app.main import registry

    async def scenario():
        async with make_client() as client:
            before = (await client.get("/diagnostics")).json()["sessions"]
            status, body = await post(
                client,
                {
                    "session_id": "S-NOPE",
                    "seq": 1,
                    "type": "SESSION_END",
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:01+06:00",
                },
            )
            after = (await client.get("/diagnostics")).json()["sessions"]
            return status, body, before, after

    status, body, before, after = run(scenario())
    assert (status, body) == (400, {"error": "UNKNOWN_SESSION"})
    assert before == after


def test_invalid_event_does_not_consume_its_seq(monkeypatch):
    async def scenario():
        async with make_client() as client:
            night = Night(rules=None)
            await post(client, night.start_event())
            bad = night.transfer(1000)
            bad["amount"] = 0  # INVALID_FIELD
            rejected = await post(client, bad)
            # The same seq is still free for a valid event.
            good = dict(bad)
            good["amount"] = 1000
            accepted = await post(client, good)
            return rejected, accepted

    rejected, accepted = run(scenario())
    assert rejected == (400, {"error": "INVALID_FIELD"})
    assert accepted[0] == 200
    assert accepted[1]["decision"] == "APPROVE"
