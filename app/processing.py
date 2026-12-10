"""Ordered event processor: decision pipeline, ledger effects, verdicts.

Only money-out events (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) go through
the rule pipeline. Money-in is credited unconditionally without rules. Every
other event follows its event-specific ACK behaviour.
"""

from __future__ import annotations

import logging
from datetime import datetime

from .constants import MONEY_IN, MONEY_OUT
from .errors import CompilationError
from .features import FactContext, dhaka, dig
from .rules.ast import read_non_event_facts
from .rules.combine import combine_rule_outcomes
from .rules.compiler import compile_ruleset
from .rules.engine import MISSING, evaluate_condition
from .state import Hold, SessionState

logger = logging.getLogger("owlguard.pipeline")


# ---------------------------------------------------------------------------
# response helpers
# ---------------------------------------------------------------------------
def acknowledge() -> tuple[int, dict]:
    return 200, {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _fmt_fact(value) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    return str(value)


def explain(decision: str, matched: list[str], reason: str, facts: dict) -> str:
    if matched:
        head = f"{decision} by {', '.join(matched)} ({reason})"
    else:
        head = f"{decision} ({reason})"
    if facts:
        body = ", ".join(f"{key}={_fmt_fact(value)}" for key, value in facts.items())
        return f"{head}; facts: {body}."
    return f"{head}."


def _money_response(
    decision: str,
    reasons: list[str],
    matched: list[str],
    actions: list[dict],
    balance_after: int,
    facts: dict,
    explanation: str,
) -> tuple[int, dict]:
    return 200, {
        "decision": decision,
        "reason_codes": reasons,
        "matched_rules": matched,
        "actions": actions,
        "balance_after": balance_after,
        "facts": facts,
        "explanation": explanation,
    }


# ---------------------------------------------------------------------------
# rule evaluation
# ---------------------------------------------------------------------------
def evaluate_rules(session: SessionState, context: FactContext):
    """Evaluate the live ruleset and combine the matches.

    The combination rule itself lives in ``app/rules/combine.py`` because the
    official documents do not specify it.
    """
    default_decision = session.default_decision or "APPROVE"
    default_reason = session.default_reason or "NONE"
    rules = session.rules.enabled_rules_in_order() if session.rules else ()
    outcome = combine_rule_outcomes(
        rules,
        lambda rule: evaluate_condition(rule.when, context.get),
        default_decision,
        default_reason,
    )
    return (
        outcome.decision,
        outcome.reason_codes,
        outcome.matched_ids,
        outcome.matched_rules,
    )


# ---------------------------------------------------------------------------
# event handlers
# ---------------------------------------------------------------------------
async def process_event(session: SessionState, event: dict, seq: int) -> tuple[int, dict]:
    event_type = event["type"]

    if event_type == "SESSION_START":
        await _apply_ruleset(session, event["config"]["rules"])
        return acknowledge()

    if event_type == "RULES_UPDATE":
        await _apply_ruleset(session, event["rules"])
        return acknowledge()

    if event_type == "SESSION_END":
        return acknowledge()

    if event_type == "ANALYST_VERDICT":
        _apply_verdict(session, event)
        return acknowledge()

    if event_type in MONEY_IN:
        return _money_in(session, event)

    if event_type in MONEY_OUT:
        return _money_out(session, event, seq)

    return acknowledge()


async def _apply_ruleset(session: SessionState, ruleset_payload: dict) -> None:
    """Compile a ruleset and make it live.

    A compilation failure keeps the previous ruleset in force (or leaves the
    session without rules after a failed SESSION_START) and propagates so the
    sequencer answers 422 COMPILATION_FAILED while still consuming the seq.
    """
    try:
        compiled = await compile_ruleset(
            ruleset_payload, session_id=session.session_id
        )
    except CompilationError:
        logger.error(
            "session=%s ruleset=%s failed to compile",
            session.session_id,
            ruleset_payload.get("version"),
        )
        raise
    session.rules = compiled
    session.default_decision = compiled.default_decision
    session.default_reason = compiled.default_reason
    session.facts_read = tuple(read_non_event_facts(compiled.rules))
    logger.info(
        "session=%s ruleset=%s compiled (%d rules)",
        session.session_id,
        compiled.version,
        len(compiled.rules),
    )


def _money_in(session: SessionState, event: dict) -> tuple[int, dict]:
    account = session.accounts[event["account_id"]]
    amount = event["amount"]
    account.available += amount
    explanation = (
        f"APPROVE: {event['type']} of {amount} Taka credited to {account.account_id}; "
        "money coming in is always credited and needs no rule check."
    )
    return _money_response(
        "APPROVE", ["NONE"], [], [], account.available, {}, explanation
    )


def _money_out(session: SessionState, event: dict, seq: int) -> tuple[int, dict]:
    account = session.accounts[event["account_id"]]
    amount = event["amount"]
    ts = _ts(event)
    hour_key = (dhaka(ts).date().isoformat(), dhaka(ts).hour)

    # 2. Frozen account.
    if account.account_id in session.frozen:
        explanation = (
            f"DECLINE: account {account.account_id} is frozen; "
            "every money-out event from a frozen account is declined."
        )
        return _money_response(
            "DECLINE",
            ["ACCOUNT_FROZEN"],
            [],
            [],
            account.available,
            {},
            explanation,
        )

    # 3. Funds.
    if account.available < amount:
        explanation = (
            f"DECLINE: available balance {account.available} is lower than "
            f"the amount {amount}."
        )
        return _money_response(
            "DECLINE",
            ["INSUFFICIENT_FUNDS"],
            [],
            [],
            account.available,
            {},
            explanation,
        )

    # 4. Rule engine.
    context = FactContext(event, session, ts)
    decision, reasons, matched, matched_rules = evaluate_rules(session, context)
    facts = context.as_json(session.facts_read)

    # 5. HOLD capacity (per Dhaka hour of the event).
    used = session.hold_usage.get(hour_key, 0)
    if decision == "HOLD" and used >= session.hold_capacity_per_hour:
        decision = "APPROVE"
        reasons = ["HOLD_CAPACITY_EXCEEDED"]
        logger.info(
            "session=%s seq=%s hold capacity exhausted for %s",
            session.session_id,
            seq,
            hour_key,
        )

    # 6. Freeze on a matched DECLINE rule that asks for it.
    actions: list[dict] = []
    if decision == "DECLINE" and any(
        rule.then.decision == "DECLINE" and rule.then.freeze
        for rule in matched_rules
    ):
        actions.append({"type": "FREEZE", "account_id": account.account_id})
        session.frozen.add(account.account_id)
        logger.info(
            "session=%s seq=%s froze account=%s",
            session.session_id,
            seq,
            account.account_id,
        )

    # 7. Apply the money effect.
    receiver = _receiver_account(session, event)
    internal = receiver is not None

    if decision == "APPROVE":
        account.available -= amount
        if receiver is not None:
            receiver.available += amount
    elif decision == "HOLD":
        account.available -= amount
        session.holds[seq] = Hold(
            seq=seq,
            account_id=account.account_id,
            amount=amount,
            receiver_account_id=receiver.account_id if receiver else None,
            status="OPEN",
            event_type=event["type"],
            hour_key=hour_key,
        )
        session.hold_usage[hour_key] = used + 1
    # DECLINE changes no balance.

    effective_reason = reasons[-1] if reasons else "NONE"
    explanation = explain(decision, matched, effective_reason, facts)
    return _money_response(
        decision,
        reasons,
        matched,
        actions,
        account.available,
        facts,
        explanation,
    )


def _receiver_account(session: SessionState, event: dict):
    if event["type"] != "TRANSFER" or event.get("rail") != "INTERNAL":
        return None
    return session.accounts.get(event["counterparty"]["account_id"])


def _apply_verdict(session: SessionState, event: dict) -> None:
    ref_seq = event["ref_seq"]
    verdict = event["verdict"]

    hold = session.holds.get(ref_seq)
    if hold is not None and hold.status == "OPEN":
        if verdict == "FRAUD":
            session.accounts[hold.account_id].available += hold.amount
            hold.status = "RELEASED"
        else:
            hold.status = "CAPTURED"
            if hold.receiver_account_id:
                receiver = session.accounts.get(hold.receiver_account_id)
                if receiver is not None:
                    receiver.available += hold.amount

    if verdict == "FRAUD":
        referenced = session.history_by_seq.get(ref_seq)
        if referenced is not None and referenced.event.get("type") == "TRANSFER":
            payee = dig(referenced.event, "counterparty.account_id")
            if payee is not MISSING:
                session.fraudsters.add(payee)


def _ts(event: dict) -> datetime:
    return datetime.fromisoformat(event["ts"])
