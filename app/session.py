"""Session registry and per-night initialisation."""

from __future__ import annotations

import asyncio
from datetime import datetime

from .config import get_settings
from .state import Account, SessionState


def initialize_session(session: SessionState, event: dict) -> None:
    """Create accounts and configuration from a SESSION_START event.

    Rules are compiled later, in sequence order, so a failed compilation never
    leaves an active invalid ruleset.
    """
    config = event["config"]
    session.night_start = datetime.fromisoformat(config["night_start"])
    session.night_end = datetime.fromisoformat(config["night_end"])
    session.hold_capacity_per_hour = config["hold_capacity_per_hour"]
    session.gap_timeout_ms = config["gap_timeout_ms"]
    session.accounts = {
        entry["account_id"]: Account(
            account_id=entry["account_id"],
            customer_id=entry["customer_id"],
            opening_balance=entry["balance"],
            available=entry["balance"],
        )
        for entry in config["accounts"]
    }
    ruleset = config["rules"]
    session.default_decision = ruleset["default"]["decision"]
    session.default_reason = ruleset["default"]["reason"]
    session.initialized = True


class SessionRegistry:
    """Maps session_id to isolated SessionState. Creation is serialised."""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionState] = {}
        self._lock = asyncio.Lock()

    def get(self, session_id: str) -> SessionState | None:
        return self._sessions.get(session_id)

    async def obtain_start(self, event: dict) -> SessionState:
        session_id = event["session_id"]
        async with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                session = SessionState(
                    session_id=session_id,
                    gap_timeout_ms=get_settings().gap_timeout_ms_default,
                )
                initialize_session(session, event)
                self._sessions[session_id] = session
            return session

    def clear(self) -> None:
        """Test helper: drop all sessions."""
        self._sessions.clear()

    def __len__(self) -> int:
        return len(self._sessions)
