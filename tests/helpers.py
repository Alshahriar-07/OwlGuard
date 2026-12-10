from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import httpx

from app.main import app


def run(coro):
    return asyncio.run(coro)


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://owlguard.test",
    )


async def post(client: httpx.AsyncClient, event: dict) -> tuple[int, dict]:
    response = await client.post("/decide", json=event)
    return response.status_code, response.json()


CUSTOMER = {
    "id": "C-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 1000,
    "last_active_days": 1,
    "avg_monthly_out": 30000,
    "home_geo": "Dhaka",
}


def empty_ruleset(version: str = "R-0") -> dict:
    return {
        "version": version,
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [],
    }


def ruleset(*rules: dict, version: str = "R-1", default=None) -> dict:
    return {
        "version": version,
        "default": default or {"decision": "APPROVE", "reason": "NONE"},
        "rules": list(rules),
    }


def rule(rule_id: str, text: str, priority: int = 10, enabled: bool = True) -> dict:
    return {"id": rule_id, "priority": priority, "enabled": enabled, "text": text}


class Night:
    """Builds a night's events with strictly increasing ts and seq."""

    def __init__(
        self,
        session_id: str = "S-TEST",
        accounts: list[dict] | None = None,
        rules: dict | None = None,
        capacity: int = 5,
        gap: int = 200,
        start: str = "2026-12-10T22:00:00+06:00",
    ) -> None:
        self.session_id = session_id
        self.accounts = accounts or [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100000}
        ]
        self.rules = rules or empty_ruleset()
        self.capacity = capacity
        self.gap = gap
        self.clock = datetime.fromisoformat(start)
        self.seq = 0

    def tick(self, minutes: int = 1) -> str:
        self.clock += timedelta(minutes=minutes)
        return self.clock.isoformat()

    def event(self, event_type: str, **fields) -> dict:
        self.seq += 1
        event = {
            "session_id": self.session_id,
            "seq": self.seq,
            "received_at": self.tick(1),
            "ts": self.clock.isoformat(),
            "type": event_type,
        }
        event.update(fields)
        return event

    def start_event(self) -> dict:
        return self.event(
            "SESSION_START",
            config={
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": self.capacity,
                "gap_timeout_ms": self.gap,
                "accounts": self.accounts,
                "rules": self.rules,
            },
        )

    def transfer(self, amount: int = 1000, **overrides) -> dict:
        fields = {
            "customer": dict(CUSTOMER),
            "account_id": "A-1",
            "amount": amount,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {
                "account_id": "X-9",
                "bank": "Other Bank",
                "name": "Payee",
                "first_seen": None,
            },
        }
        fields.update(overrides)
        return self.event("TRANSFER", **fields)

    def salary(self, amount: int = 5000, **overrides) -> dict:
        fields = {
            "customer": dict(CUSTOMER),
            "account_id": "A-1",
            "amount": amount,
            "source": "Employer",
        }
        fields.update(overrides)
        return self.event("SALARY_CREDIT", **fields)

    def login(self, success: bool = True, **overrides) -> dict:
        fields = {
            "customer": dict(CUSTOMER),
            "device_id": "D-1",
            "geo": "Dhaka",
            "success": success,
        }
        fields.update(overrides)
        return self.event("LOGIN", **fields)

    def sim_swap(self) -> dict:
        return self.event("SIM_SWAP", customer=dict(CUSTOMER))

    def verdict(self, ref_seq: int, verdict: str) -> dict:
        return self.event("ANALYST_VERDICT", ref_seq=ref_seq, verdict=verdict)

    def end(self) -> dict:
        return self.event("SESSION_END")
