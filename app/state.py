"""In-memory per-night state objects.

One SessionState per session_id. Nothing is shared between sessions: balances,
holds, freezes, fraudsters, history, rules and response caches all live here.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime

from .rules.ast import CompiledRule, CompiledRuleset


@dataclass
class Account:
    account_id: str
    customer_id: str
    opening_balance: int
    available: int


@dataclass
class Hold:
    seq: int
    account_id: str
    amount: int
    receiver_account_id: str | None
    status: str = "OPEN"  # OPEN | CAPTURED | RELEASED
    event_type: str = ""
    hour_key: tuple | None = None


@dataclass
class HistoryEvent:
    seq: int
    event: dict
    ts: datetime


@dataclass
class StoredResponse:
    status: int
    body: dict


@dataclass
class PendingEvent:
    seq: int
    event: dict
    fingerprint: str
    future: asyncio.Future


@dataclass
class SessionState:
    session_id: str
    gap_timeout_ms: int = 1500
    initialized: bool = False

    # night configuration
    night_start: datetime | None = None
    night_end: datetime | None = None
    hold_capacity_per_hour: int = 0
    accounts: dict[str, Account] = field(default_factory=dict)

    # bank state
    frozen: set[str] = field(default_factory=set)
    fraudsters: set[str] = field(default_factory=set)
    holds: dict[int, Hold] = field(default_factory=dict)
    hold_usage: dict[tuple, int] = field(default_factory=dict)
    history: list[HistoryEvent] = field(default_factory=list)
    history_by_seq: dict[int, HistoryEvent] = field(default_factory=dict)

    # rules
    default_decision: str = "APPROVE"
    default_reason: str = "NONE"
    rules: CompiledRuleset | None = None
    facts_read: tuple[str, ...] = ()

    # sequencing
    next_seq: int = 1
    pending: dict[int, PendingEvent] = field(default_factory=dict)
    abandoned: set[int] = field(default_factory=set)
    responses: dict[int, StoredResponse] = field(default_factory=dict)
    fingerprints: dict[int, str] = field(default_factory=dict)
    hole_seq: int | None = None
    hole_deadline: float | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    reaper: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def matched_rule_objects(self, ids: list[str]) -> list[CompiledRule]:
        if self.rules is None:
            return []
        by_id = {rule.id: rule for rule in self.rules.rules}
        return [by_id[rule_id] for rule_id in ids if rule_id in by_id]
