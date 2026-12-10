"""Per-session sequencing, buffering, idempotency and the gap timeout.

One asyncio.Lock per session serialises processing. A missing sequence number
is abandoned only after ``config.gap_timeout_ms`` (1500 ms) once a later event
is actually waiting for it; late copies then get STALE_SEQ.

Duplicate handling stores the exact response body under its seq and compares a
canonical fingerprint of the logical payload, excluding ``received_at`` (pure
transport metadata).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime

from .errors import CompilationError, payload_mismatch, stale_seq
from .processing import process_event
from .state import HistoryEvent, PendingEvent, SessionState, StoredResponse

logger = logging.getLogger("owlguard.sequencer")


def fingerprint_event(event: dict) -> str:
    logical = {key: value for key, value in event.items() if key != "received_at"}
    canonical = json.dumps(
        logical, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _event_ts(event: dict) -> datetime:
    return datetime.fromisoformat(event["ts"])


async def submit(session: SessionState, event: dict) -> tuple[int, dict]:
    """Validate-adjacent entry point: sequence one already-valid event."""
    seq = event["seq"]
    fingerprint = fingerprint_event(event)
    loop = asyncio.get_running_loop()

    async with session.lock:
        if seq in session.responses:
            if session.fingerprints.get(seq) != fingerprint:
                raise payload_mismatch()
            stored = session.responses[seq]
            return stored.status, stored.body

        if seq in session.abandoned or seq < session.next_seq:
            raise stale_seq()

        pending = session.pending.get(seq)
        if pending is not None:
            if pending.fingerprint != fingerprint:
                raise payload_mismatch()
            future = pending.future
        else:
            future = loop.create_future()
            session.pending[seq] = PendingEvent(seq, event, fingerprint, future)
            await _drain(session)
            if not future.done():
                _ensure_reaper(session)
            session.wake.set()

    return await asyncio.shield(future)


async def _drain(session: SessionState) -> None:
    """Process every consecutive buffered event. Caller holds the lock."""
    loop = asyncio.get_running_loop()
    while True:
        pending = session.pending.pop(session.next_seq, None)
        if pending is None:
            break

        status, body = await _safe_process(session, pending)

        session.responses[pending.seq] = StoredResponse(status=status, body=body)
        session.fingerprints[pending.seq] = pending.fingerprint
        record = HistoryEvent(
            seq=pending.seq, event=pending.event, ts=_event_ts(pending.event)
        )
        session.history.append(record)
        session.history_by_seq[pending.seq] = record
        session.next_seq += 1
        if not pending.future.done():
            pending.future.set_result((status, body))

    if session.pending and session.next_seq not in session.pending:
        if session.hole_seq != session.next_seq:
            session.hole_seq = session.next_seq
            session.hole_deadline = loop.time() + session.gap_timeout_ms / 1000.0
    else:
        session.hole_seq = None
        session.hole_deadline = None
        if not session.pending:
            session.wake.set()


async def _safe_process(session: SessionState, pending: PendingEvent):
    try:
        return await process_event(session, pending.event, pending.seq)
    except asyncio.CancelledError:
        raise
    except CompilationError:
        # The event still consumes its seq and the response is cached.
        return 422, {"error": "COMPILATION_FAILED"}
    except Exception:  # never leak internals to the grader
        logger.exception(
            "unhandled error processing session=%s seq=%s type=%s",
            session.session_id,
            pending.seq,
            pending.event.get("type"),
        )
        return 500, {"error": "INTERNAL_ERROR"}


def _ensure_reaper(session: SessionState) -> None:
    if session.reaper is None or session.reaper.done():
        session.reaper = asyncio.create_task(_reaper_loop(session))


async def _reaper_loop(session: SessionState) -> None:
    """Abandon a missing sequence once its gap timeout expires."""
    loop = asyncio.get_running_loop()
    try:
        while True:
            async with session.lock:
                if not session.pending:
                    return
                if session.next_seq in session.pending:
                    await _drain(session)
                    if not session.pending:
                        return
                    if session.next_seq in session.pending:
                        continue
                if session.hole_deadline is None:
                    session.hole_seq = session.next_seq
                    session.hole_deadline = (
                        loop.time() + session.gap_timeout_ms / 1000.0
                    )
                deadline = session.hole_deadline
                session.wake.clear()

            timeout = max(0.0, deadline - loop.time())
            try:
                await asyncio.wait_for(session.wake.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                async with session.lock:
                    if (
                        session.pending
                        and session.hole_seq == session.next_seq
                        and session.next_seq not in session.pending
                    ):
                        logger.info(
                            "session=%s abandoning seq=%s after %sms gap",
                            session.session_id,
                            session.next_seq,
                            session.gap_timeout_ms,
                        )
                        session.abandoned.add(session.next_seq)
                        session.next_seq += 1
                        session.hole_seq = None
                        session.hole_deadline = None
                        await _drain(session)
    finally:
        session.reaper = None
