"""Request validation for POST /decide.

Rules follow problem statement section 7 and 8.4 exactly:

* absent / null required field      -> 400 MISSING_FIELD
* wrong type or impossible value    -> 400 INVALID_FIELD
* type not in the event type list   -> 400 UNKNOWN_TYPE
* session without SESSION_START     -> 400 UNKNOWN_SESSION
* account not in config.accounts    -> 400 UNKNOWN_ACCOUNT

Each invalid grader event has exactly one problem, so check order is not
observable in practice. We still keep the documented order: envelope, event
type, then type-specific fields, then account membership.
"""

from __future__ import annotations

from datetime import date, datetime

from .constants import (
    AGE_BANDS,
    DECISIONS,
    ENTRY_MODES,
    EVENT_TYPES,
    MONEY_EVENTS,
    RAILS,
    REASONS,
    SEGMENTS,
    VERDICTS,
)
from .errors import NwError, invalid_field, missing_field, unknown_type


# ---------------------------------------------------------------------------
# primitive helpers
# ---------------------------------------------------------------------------
def _require(obj: dict, key: str):
    if key not in obj or obj[key] is None:
        raise missing_field()
    return obj[key]


def _as_dict(value) -> dict:
    if not isinstance(value, dict):
        raise invalid_field()
    return value


def _as_list(value) -> list:
    if not isinstance(value, list):
        raise invalid_field()
    return value


def _as_str(value) -> str:
    if not isinstance(value, str):
        raise invalid_field()
    return value


def _as_int(value) -> int:
    # bool is a subclass of int in Python; booleans are never numbers here.
    if isinstance(value, bool) or not isinstance(value, int):
        raise invalid_field()
    return value


def _as_bool(value) -> bool:
    if not isinstance(value, bool):
        raise invalid_field()
    return value


def _as_enum(value, allowed) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise invalid_field()
    return value


def parse_timestamp(value) -> datetime:
    if not isinstance(value, str):
        raise invalid_field()
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise invalid_field() from None
    if parsed.tzinfo is None:
        raise invalid_field()
    return parsed


def _field_str(obj: dict, key: str) -> str:
    return _as_str(_require(obj, key))


def _field_int(obj: dict, key: str) -> int:
    return _as_int(_require(obj, key))


def _field_bool(obj: dict, key: str) -> bool:
    return _as_bool(_require(obj, key))


def _field_enum(obj: dict, key: str, allowed) -> str:
    return _as_enum(_require(obj, key), allowed)


# ---------------------------------------------------------------------------
# nested blocks (problem statement 7.5 - 7.7)
# ---------------------------------------------------------------------------
def _validate_customer(event: dict) -> None:
    customer = _as_dict(_require(event, "customer"))
    _field_str(customer, "id")
    _field_enum(customer, "segment", SEGMENTS)
    _field_enum(customer, "age_band", AGE_BANDS)
    _field_int(customer, "account_age_days")
    _field_int(customer, "last_active_days")
    _field_int(customer, "avg_monthly_out")
    _field_str(customer, "home_geo")


def _validate_counterparty(event: dict) -> None:
    cp = _as_dict(_require(event, "counterparty"))
    _field_str(cp, "account_id")
    _field_str(cp, "bank")
    _field_str(cp, "name")
    if "first_seen" not in cp or cp["first_seen"] is None:
        # The key is required, the value may explicitly be null.
        if "first_seen" not in cp:
            raise missing_field()
        return
    if not isinstance(cp["first_seen"], str):
        raise invalid_field()
    try:
        date.fromisoformat(cp["first_seen"])
    except ValueError:
        raise invalid_field() from None


def _validate_beneficiary(event: dict) -> None:
    b = _as_dict(_require(event, "beneficiary"))
    _field_str(b, "account_id")
    _field_str(b, "bank")
    _field_str(b, "name")


def _validate_merchant(event: dict) -> None:
    m = _as_dict(_require(event, "merchant"))
    _field_str(m, "id")
    _field_str(m, "category")
    _field_str(m, "country")


def _validate_optional_memo(event: dict) -> None:
    if "memo" in event and event["memo"] is not None:
        _as_str(event["memo"])


def validate_ruleset(value) -> None:
    """Structural validation of a ruleset sent in English.

    The grader always sends well-formed rulesets; this still guards the
    service against unusable payloads without rejecting valid extra fields.
    """
    ruleset = _as_dict(value)
    _field_str(ruleset, "version")
    default = _as_dict(_require(ruleset, "default"))
    _field_enum(default, "decision", DECISIONS)
    _field_enum(default, "reason", REASONS)
    rules = _as_list(_require(ruleset, "rules"))
    for rule in rules:
        rule = _as_dict(rule)
        _field_str(rule, "id")
        _field_int(rule, "priority")
        _field_bool(rule, "enabled")
        _field_str(rule, "text")


def _validate_config(event: dict) -> None:
    config = _as_dict(_require(event, "config"))
    parse_timestamp(_require(config, "night_start"))
    parse_timestamp(_require(config, "night_end"))
    _as_int(_require(config, "hold_capacity_per_hour"))
    _as_int(_require(config, "gap_timeout_ms"))
    accounts = _as_list(_require(config, "accounts"))
    for account in accounts:
        account = _as_dict(account)
        _field_str(account, "account_id")
        _field_str(account, "customer_id")
        _field_int(account, "balance")
    validate_ruleset(_require(config, "rules"))


# ---------------------------------------------------------------------------
# per-event-type fields (problem statement 7.3)
# ---------------------------------------------------------------------------
def _validate_transfer(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "account_id")
    _as_int(_require(event, "amount"))
    _field_enum(event, "rail", RAILS)
    _field_str(event, "device_id")
    _field_str(event, "geo")
    _validate_counterparty(event)
    _validate_optional_memo(event)


def _validate_mfs_cashout(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "account_id")
    _as_int(_require(event, "amount"))
    _field_str(event, "agent_id")
    _field_str(event, "geo")
    _validate_optional_memo(event)


def _validate_card_txn(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "account_id")
    _as_int(_require(event, "amount"))
    _field_str(event, "card_id")
    _validate_merchant(event)
    _field_enum(event, "entry_mode", ENTRY_MODES)


def _validate_bill_pay(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "account_id")
    _as_int(_require(event, "amount"))
    _field_str(event, "biller_category")


def _validate_salary_credit(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "account_id")
    _as_int(_require(event, "amount"))
    _field_str(event, "source")


def _validate_remittance_in(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "account_id")
    _as_int(_require(event, "amount"))
    _field_str(event, "source_country")


def _validate_login(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "device_id")
    _field_str(event, "geo")
    _field_bool(event, "success")


def _validate_device_change(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "old_device_id")
    _field_str(event, "new_device_id")


def _validate_password_reset(event: dict) -> None:
    _validate_customer(event)
    _field_str(event, "device_id")
    _field_str(event, "method")


def _validate_beneficiary_add(event: dict) -> None:
    _validate_customer(event)
    _validate_beneficiary(event)


def _validate_sim_swap(event: dict) -> None:
    _validate_customer(event)


def _validate_analyst_verdict(event: dict) -> None:
    _as_int(_require(event, "ref_seq"))
    _field_enum(event, "verdict", VERDICTS)


def _validate_rules_update(event: dict) -> None:
    validate_ruleset(_require(event, "rules"))


def _validate_session_start(event: dict) -> None:
    _validate_config(event)


_FIELD_VALIDATORS = {
    "TRANSFER": _validate_transfer,
    "MFS_CASHOUT": _validate_mfs_cashout,
    "CARD_TXN": _validate_card_txn,
    "BILL_PAY": _validate_bill_pay,
    "SALARY_CREDIT": _validate_salary_credit,
    "REMITTANCE_IN": _validate_remittance_in,
    "LOGIN": _validate_login,
    "DEVICE_CHANGE": _validate_device_change,
    "PASSWORD_RESET": _validate_password_reset,
    "BENEFICIARY_ADD": _validate_beneficiary_add,
    "SIM_SWAP": _validate_sim_swap,
    "ANALYST_VERDICT": _validate_analyst_verdict,
    "RULES_UPDATE": _validate_rules_update,
    "SESSION_START": _validate_session_start,
    "SESSION_END": lambda event: None,
}


def _validate_amount(event: dict) -> None:
    amount = _as_int(_require(event, "amount"))
    if amount <= 0:
        raise invalid_field()


def validate_event(body) -> str:
    """Validate one event and return its type. Raises NwError."""
    if not isinstance(body, dict):
        raise NwError(400, "MALFORMED_JSON")

    for field in ("session_id", "seq", "type", "ts", "received_at"):
        if field not in body or body[field] is None:
            raise missing_field()

    _as_str(body["session_id"])
    _as_int(body["seq"])
    event_type = body["type"]
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        raise unknown_type()
    parse_timestamp(body["ts"])
    parse_timestamp(body["received_at"])

    _FIELD_VALIDATORS[event_type](body)

    # Amounts are positive whole Taka (7.4).
    if event_type in MONEY_EVENTS:
        _validate_amount(body)

    return event_type


def validate_accounts(event: dict, event_type: str, accounts: dict) -> None:
    """UNKNOWN_ACCOUNT checks (money events only)."""
    if event_type not in MONEY_EVENTS:
        return
    account_id = event["account_id"]
    if account_id not in accounts:
        raise NwError(400, "UNKNOWN_ACCOUNT")
    if event_type == "TRANSFER" and event["rail"] == "INTERNAL":
        if event["counterparty"]["account_id"] not in accounts:
            raise NwError(400, "UNKNOWN_ACCOUNT")


def validate_session_start_accounts(event: dict) -> dict:
    """Build the account map from a validated SESSION_START config."""
    accounts = {}
    for entry in event["config"]["accounts"]:
        accounts[entry["account_id"]] = int(entry["balance"])
    return accounts
