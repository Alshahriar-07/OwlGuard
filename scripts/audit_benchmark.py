"""Reproducible performance measurements for the production audit.

Run from the repository root:

    python scripts/audit_benchmark.py

Everything is in-process (httpx ASGI transport), so the numbers describe the
service's own work and exclude network/host overhead. They are measurements,
not promises: re-run on the deployment host before drawing conclusions about
that host.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import sys
import time
import tracemalloc
from datetime import datetime, timedelta
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import app, registry  # noqa: E402
from app.rules.compiler import _success_cache, compile_ruleset

BASE = datetime.fromisoformat("2026-12-10T22:00:00+06:00")
CUSTOMER = {
    "id": "C-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 1000,
    "last_active_days": 1,
    "avg_monthly_out": 30000,
    "home_geo": "Dhaka",
}


def ruleset(rules: int) -> dict:
    templates = [
        "If the amount is 500 Taka or more, hold it as mule activity, and keep checking the rest.",
        "If the customer's latest SIM swap was 60 minutes ago or less, decline it as an account takeover, and keep checking the rest.",
        "If the payee has been confirmed as a fraudster, decline it as mule activity, and don't check any further rules.",
        "If the number of outgoing payments from this account in the last 10 minutes is 3 or more, hold it as account takeover, and keep checking the rest.",
        "If the amount as a percentage of the customer's average monthly outgoing is 300 or more, hold it as a dormant reactivation, and keep checking the rest.",
        "If the customer has 2 or more failed logins in the last 45 minutes, hold it as an account takeover, and keep checking the rest.",
        "If the number of different devices this customer logged in from in the last 60 minutes is 3 or more, decline it as an account takeover, and keep checking the rest.",
        "If the memo of the latest transfer from this account contains any of these, ignoring case: \"loan\", decline it as a social engineering scam, and keep checking the rest.",
        "If the customer's account is 30 days old or less and the payee is new, hold it as mule activity, and keep checking the rest.",
        "If the card was used online and the merchant's country is none of these: \"BD\", decline it as card testing, and keep checking the rest.",
    ]
    return {
        "version": "B-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": f"R-{index}",
                "priority": index,
                "enabled": True,
                "text": templates[index % len(templates)],
            }
            for index in range(rules)
        ],
    }


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bench.test"
    )


class Night:
    def __init__(self, session_id: str, rules: dict) -> None:
        self.session_id = session_id
        self.rules = rules
        self.clock = BASE
        self.seq = 0

    def event(self, event_type: str, **fields) -> dict:
        self.seq += 1
        self.clock += timedelta(seconds=1)
        payload = {
            "session_id": self.session_id,
            "seq": self.seq,
            "ts": self.clock.isoformat(),
            "received_at": self.clock.isoformat(),
            "type": event_type,
        }
        payload.update(fields)
        return payload

    def start(self) -> dict:
        return self.event(
            "SESSION_START",
            config={
                "night_start": BASE.isoformat(),
                "night_end": (BASE + timedelta(hours=6)).isoformat(),
                "hold_capacity_per_hour": 1000,
                "gap_timeout_ms": 1500,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 10**9}
                ],
                "rules": self.rules,
            },
        )

    def transfer(self, amount: int = 1000) -> dict:
        return self.event(
            "TRANSFER",
            customer=dict(CUSTOMER),
            account_id="A-1",
            amount=amount,
            rail="NPSB",
            device_id="D-1",
            geo="Dhaka",
            counterparty={
                "account_id": "X-9",
                "bank": "Other Bank",
                "name": "Payee",
                "first_seen": None,
            },
        )


def pct(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


async def measure_compile() -> dict:
    durations = []
    for _ in range(30):
        _success_cache.clear()
        started = time.perf_counter()
        await compile_ruleset(ruleset(10))
        durations.append((time.perf_counter() - started) * 1000)
    return {
        "rules_per_ruleset": 10,
        "runs": len(durations),
        "mean_ms": round(statistics.mean(durations), 2),
        "p95_ms": round(pct(durations, 0.95), 2),
    }


async def measure_night(events: int) -> dict:
    registry.clear()
    async with client() as http:
        night = Night("S-BENCH", ruleset(10))
        await http.post("/decide", json=night.start())
        latex = []
        for _ in range(events):
            event = night.transfer()
            started = time.perf_counter()
            response = await http.post("/decide", json=event)
            latex.append((time.perf_counter() - started) * 1000)
            assert response.status_code == 200, response.text
    return {
        "events": events,
        "p50_ms": round(pct(latex, 0.50), 3),
        "p95_ms": round(pct(latex, 0.95), 3),
        "max_ms": round(max(latex), 3),
    }


async def measure_burst(concurrent: int) -> dict:
    registry.clear()
    async with client() as http:
        night = Night("S-BURST", ruleset(10))
        await http.post("/decide", json=night.start())
        events = [night.transfer() for _ in range(concurrent)]
        started = time.perf_counter()
        responses = await asyncio.gather(
            *(http.post("/decide", json=event) for event in events)
        )
        wall = time.perf_counter() - started
    return {
        "concurrent_requests": concurrent,
        "wall_ms": round(wall * 1000, 1),
        "all_200": all(response.status_code == 200 for response in responses),
        "throughput_req_s": round(concurrent / wall, 1),
    }


async def measure_memory(sessions: int, events_per_session: int) -> dict:
    registry.clear()
    tracemalloc.start()
    before = tracemalloc.take_snapshot()
    async with client() as http:
        for index in range(sessions):
            night = Night(f"S-MEM-{index}", ruleset(10))
            await http.post("/decide", json=night.start())
            for _ in range(events_per_session):
                await http.post("/decide", json=night.transfer())
    after = tracemalloc.take_snapshot()
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    growth = sum(
        stat.size_diff for stat in after.compare_to(before, "filename")
    )
    return {
        "sessions": sessions,
        "events_per_session": events_per_session,
        "retained_kib": round(growth / 1024, 1),
        "retained_kib_per_session": round(growth / 1024 / sessions, 2),
        "traced_peak_kib": round(peak / 1024, 1),
    }


async def main() -> None:
    report = {
        "compile": await measure_compile(),
        "night": await measure_night(500),
        "burst": await measure_burst(30),
        "memory": await measure_memory(50, 20),
    }
    registry.clear()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
