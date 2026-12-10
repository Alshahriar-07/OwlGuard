"""Built-in facts and the keyword-table feature engine.

Every definition below is transcribed from the Rule Language keyword table.
Nothing is approximated with a generic event count; each feature has its own
event types, key, window, current-event inclusion and empty value.

History is the list of valid, non-duplicate events already processed this
night, in seq order. ``ts`` increases strictly with seq, so "latest earlier"
is the last matching history entry.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .constants import FEATURE_KEYWORDS, MONEY_OUT, OUTGOING_TYPES
from .rules.engine import MISSING

try:  # Windows images may not ship the IANA database.
    from zoneinfo import ZoneInfo

    DHAKA = ZoneInfo("Asia/Dhaka")
except Exception:  # pragma: no cover - fixed UTC+6 is exact for Dhaka
    DHAKA = timezone(timedelta(hours=6))


def dig(obj, path: str):
    """Dotted-path lookup. Absent or null values are missing."""
    current = obj
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return MISSING
        current = current[part]
    return MISSING if current is None else current


def dhaka(ts: datetime) -> datetime:
    return ts.astimezone(DHAKA)


def minutes_since(later: datetime, earlier: datetime) -> int:
    return int(math.floor((later - earlier).total_seconds() / 60.0))


# ---------------------------------------------------------------------------
# Feature specifications
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FeatureSpec:
    types: tuple[str, ...]
    key: str
    window: int | None  # minutes; None means whole history
    include_current: bool
    metric: str  # count | distinct | sum | max | latest | minutes_since
    value_path: str | None = None
    min_amount: int | None = None
    max_amount: int | None = None
    require_success: bool | None = None
    require_new_payee: bool = False

    @property
    def default(self):
        if self.metric in {"count", "distinct", "sum"}:
            return 0
        return MISSING


CARD = "CARD_TXN"
CASH = "MFS_CASHOUT"
TRANSFER = "TRANSFER"
OUT = OUTGOING_TYPES

_FEATURES: dict[str, FeatureSpec] = {
    # --- agents / bills / cards -------------------------------------------
    "f.agents_90m": FeatureSpec((CASH,), "account_id", 90, True, "distinct", "agent_id"),
    "f.bills_20m": FeatureSpec(("BILL_PAY",), "account_id", 20, False, "count"),
    "f.card_30m": FeatureSpec((CARD,), "card_id", 30, False, "count"),
    "f.card_cnt_5m": FeatureSpec((CARD,), "card_id", 5, False, "count"),
    "f.card_count_10m": FeatureSpec((CARD,), "card_id", 10, False, "count"),
    "f.card_max_120m": FeatureSpec((CARD,), "card_id", 120, True, "max", "amount"),
    "f.card_max_30m": FeatureSpec((CARD,), "card_id", 30, False, "max", "amount"),
    "f.card_txn_15m": FeatureSpec((CARD,), "card_id", 15, False, "count"),
    "f.cash_count_60m": FeatureSpec((CASH,), "customer.id", 60, False, "count"),
    "f.cash_max_45m": FeatureSpec((CASH,), "account_id", 45, False, "max", "amount"),
    "f.cashouts_10m": FeatureSpec((CASH,), "account_id", 10, False, "count"),
    "f.cp_senders_30m": FeatureSpec(
        (TRANSFER,), "counterparty.account_id", 30, True, "distinct", "account_id"
    ),
    "f.cust_amt_60m": FeatureSpec(
        (TRANSFER, "LOGIN"), "customer.id", 60, False, "sum", "amount"
    ),
    "f.dev_big_60m": FeatureSpec(
        (TRANSFER, CASH), "device_id", 60, False, "count", min_amount=10000
    ),
    "f.dev_fail_30m": FeatureSpec(
        ("LOGIN",), "device_id", 30, False, "count", require_success=False
    ),
    "f.dev_people_60m": FeatureSpec(
        ("LOGIN", TRANSFER), "device_id", 60, False, "distinct", "customer.id"
    ),
    "f.devices_60m": FeatureSpec(
        ("LOGIN",), "customer.id", 60, False, "distinct", "device_id"
    ),
    # --- failed logins / minutes since -----------------------------------
    "f.failed_25m": FeatureSpec(
        ("LOGIN",), "customer.id", 25, False, "count", require_success=False
    ),
    "f.failed_logins_20m": FeatureSpec(
        ("LOGIN",), "customer.id", 20, False, "count", require_success=False
    ),
    "f.failed_logins_30m": FeatureSpec(
        ("LOGIN",), "customer.id", 30, False, "count", require_success=False
    ),
    "f.failed_logins_45m": FeatureSpec(
        ("LOGIN",), "customer.id", 45, False, "count", require_success=False
    ),
    "f.failed_logins_60m": FeatureSpec(
        ("LOGIN",), "customer.id", 60, False, "count", require_success=False
    ),
    "f.last_memo": FeatureSpec((TRANSFER,), "account_id", None, False, "latest", "memo"),
    "f.last_out_memo": FeatureSpec(
        (TRANSFER, CASH), "account_id", None, False, "latest", "memo"
    ),
    "f.last_reset_method": FeatureSpec(
        ("PASSWORD_RESET",), "customer.id", None, False, "latest", "method"
    ),
    "f.mins_since_device_change": FeatureSpec(
        ("DEVICE_CHANGE",), "customer.id", None, False, "minutes_since"
    ),
    "f.mins_since_fail": FeatureSpec(
        ("LOGIN",), "customer.id", None, False, "minutes_since", require_success=False
    ),
    "f.mins_since_login": FeatureSpec(
        ("LOGIN",), "customer.id", None, False, "minutes_since", require_success=True
    ),
    "f.mins_since_out": FeatureSpec(
        OUT, "account_id", None, False, "minutes_since"
    ),
    "f.mins_since_reset": FeatureSpec(
        ("PASSWORD_RESET",), "customer.id", None, False, "minutes_since"
    ),
    "f.mins_since_sim_swap": FeatureSpec(
        ("SIM_SWAP",), "customer.id", None, False, "minutes_since"
    ),
    "f.new_device": FeatureSpec(
        ("DEVICE_CHANGE",), "customer.id", None, False, "latest", "new_device_id"
    ),
    # --- outgoing payments ------------------------------------------------
    "f.out_cnt_60m": FeatureSpec(OUT, "account_id", 60, False, "count"),
    "f.out_count_10m": FeatureSpec(OUT, "account_id", 10, False, "count"),
    "f.out_count_15m": FeatureSpec(OUT, "account_id", 15, False, "count"),
    "f.out_count_20m": FeatureSpec(OUT, "account_id", 20, False, "count"),
    "f.out_count_25m": FeatureSpec(OUT, "account_id", 25, False, "count"),
    "f.out_count_30m": FeatureSpec(OUT, "account_id", 30, False, "count"),
    "f.out_new_sum_90m": FeatureSpec(
        (TRANSFER,), "account_id", 90, False, "sum", "amount", require_new_payee=True
    ),
    "f.out_sum_15m": FeatureSpec(OUT, "account_id", 15, False, "sum", "amount"),
    "f.out_sum_30m": FeatureSpec(OUT, "account_id", 30, False, "sum", "amount"),
    "f.out_sum_30m_inc": FeatureSpec(OUT, "account_id", 30, True, "sum", "amount"),
    "f.out_sum_60m": FeatureSpec(OUT, "account_id", 60, False, "sum", "amount"),
    "f.out_sum_90m": FeatureSpec(OUT, "account_id", 90, False, "sum", "amount"),
    # --- payee senders ----------------------------------------------------
    "f.payers_60m": FeatureSpec(
        (TRANSFER,), "counterparty.account_id", 60, False, "distinct", "account_id"
    ),
    "f.senders_15m": FeatureSpec(
        (TRANSFER,), "counterparty.account_id", 15, True, "distinct", "account_id"
    ),
    "f.senders_to_cp_60m": FeatureSpec(
        (TRANSFER,), "counterparty.account_id", 60, True, "distinct", "account_id"
    ),
    "f.small_card_10m": FeatureSpec(
        (CARD,), "card_id", 10, False, "count", max_amount=100
    ),
    "f.tr_max_60m": FeatureSpec((TRANSFER,), "account_id", 60, False, "max", "amount"),
}

assert set(_FEATURES) == set(FEATURE_KEYWORDS), (
    "feature table is out of sync with the keyword table"
)


def feature_keywords() -> frozenset[str]:
    return frozenset(_FEATURES)


# ---------------------------------------------------------------------------
# Feature evaluation
# ---------------------------------------------------------------------------
def _event_qualifies(spec: FeatureSpec, event: dict) -> bool:
    if event.get("type") not in spec.types:
        return False
    if spec.min_amount is not None:
        amount = dig(event, "amount")
        if amount is MISSING or amount < spec.min_amount:
            return False
    if spec.max_amount is not None:
        amount = dig(event, "amount")
        if amount is MISSING or amount > spec.max_amount:
            return False
    if spec.require_success is not None:
        success = dig(event, "success")
        if success is MISSING or success is not spec.require_success:
            return False
    if spec.require_new_payee:
        first_seen = dig(event, "counterparty.first_seen")
        if first_seen is not MISSING:
            return False
    return True


def _in_window(current_ts: datetime, event_ts: datetime, minutes: int) -> bool:
    delta = (current_ts - event_ts).total_seconds()
    return 0.0 <= delta <= minutes * 60.0


def feature_value(
    keyword: str,
    event: dict,
    history,
    current_ts: datetime,
):
    """Compute one feature for the current event.

    Returns the value, or MISSING when the feature does not apply because the
    current event has no value at the feature's key.
    """
    spec = _FEATURES.get(keyword)
    if spec is None:
        return MISSING

    current_key = dig(event, spec.key)
    if current_key is MISSING:
        return MISSING

    matches = []
    for record in history:
        past = record.event
        if not _event_qualifies(spec, past):
            continue
        past_key = dig(past, spec.key)
        if past_key is MISSING:
            continue
        if not _same_key(past_key, current_key):
            continue
        if spec.window is not None and not _in_window(
            current_ts, record.ts, spec.window
        ):
            continue
        matches.append(record)

    current_qualifies = spec.include_current and _event_qualifies(spec, event)
    if current_qualifies:
        matches.append(_CurrentEvent(event, current_ts))

    if spec.metric == "count":
        return len(matches)
    if spec.metric == "distinct":
        seen = set()
        for record in matches:
            value = dig(record.event, spec.value_path)
            if value is MISSING:
                continue
            seen.add(_typed(value))
        return len(seen)
    if spec.metric == "sum":
        total = 0
        for record in matches:
            value = dig(record.event, spec.value_path)
            if value is MISSING:
                continue
            total += value
        return total
    if spec.metric == "max":
        values = []
        for record in matches:
            value = dig(record.event, spec.value_path)
            if value is not MISSING:
                values.append(value)
        return max(values) if values else MISSING
    if spec.metric == "latest":
        if not matches:
            return MISSING
        return dig(matches[-1].event, spec.value_path)
    if spec.metric == "minutes_since":
        if not matches:
            return MISSING
        return minutes_since(current_ts, matches[-1].ts)
    return MISSING


def _typed(value):
    """Distinct counting treats values of different types as different."""
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, str):
        return ("str", value)
    return ("other", repr(value))


def _same_key(left, right) -> bool:
    return _typed(left) == _typed(right)


class _CurrentEvent:
    """Minimal history-record adapter for the current event."""

    __slots__ = ("event", "ts")

    def __init__(self, event: dict, ts: datetime) -> None:
        self.event = event
        self.ts = ts


# ---------------------------------------------------------------------------
# Built-in facts
# ---------------------------------------------------------------------------
def builtin_value(key: str, event: dict, session, current_ts: datetime):
    event_type = event.get("type")

    if key == "account.balance":
        if event_type not in MONEY_OUT:
            return MISSING
        account = session.accounts.get(event.get("account_id"))
        if account is None:
            return MISSING
        return account.available

    if key == "txn.hour":
        if event_type not in MONEY_OUT:
            return MISSING
        return dhaka(current_ts).hour

    if key == "txn.geo_is_home":
        if event_type not in MONEY_OUT:
            return MISSING
        geo = dig(event, "geo")
        home = dig(event, "customer.home_geo")
        if geo is MISSING or home is MISSING:
            return MISSING
        return geo == home

    if key == "txn.amount_pct_of_monthly_avg":
        if event_type not in MONEY_OUT:
            return MISSING
        amount = dig(event, "amount")
        average = dig(event, "customer.avg_monthly_out")
        if amount is MISSING or average is MISSING:
            return MISSING
        return (amount * 100) // max(1, average)

    if key.startswith("counterparty."):
        if event_type != "TRANSFER":
            return MISSING
        if key == "counterparty.is_new":
            first_seen = dig(event, "counterparty.first_seen")
            # The key is required, so missing is treated exactly like null.
            return first_seen is MISSING
        if key == "counterparty.first_seen_days":
            first_seen = dig(event, "counterparty.first_seen")
            if first_seen is MISSING:
                return MISSING
            try:
                seen_date = datetime.strptime(str(first_seen), "%Y-%m-%d").date()
            except ValueError:
                return MISSING
            return (dhaka(current_ts).date() - seen_date).days
        if key == "counterparty.confirmed_fraud":
            payee = dig(event, "counterparty.account_id")
            if payee is MISSING:
                return MISSING
            return payee in session.fraudsters
        if key == "counterparty.mins_since_beneficiary_add":
            return _mins_since_beneficiary_add(event, session, current_ts)

    return MISSING


def _mins_since_beneficiary_add(event: dict, session, current_ts: datetime):
    payee = dig(event, "counterparty.account_id")
    customer = dig(event, "customer.id")
    if payee is MISSING or customer is MISSING:
        return MISSING
    latest = None
    for record in session.history:
        past = record.event
        if past.get("type") != "BENEFICIARY_ADD":
            continue
        if dig(past, "customer.id") != customer:
            continue
        if dig(past, "beneficiary.account_id") != payee:
            continue
        latest = record
    if latest is None:
        return MISSING
    return minutes_since(current_ts, latest.ts)


# ---------------------------------------------------------------------------
# Fact context used by the evaluator and by the response builder
# ---------------------------------------------------------------------------
class FactContext:
    """Lazily computes and caches every fact for one event."""

    def __init__(self, event: dict, session, current_ts: datetime) -> None:
        self.event = event
        self.session = session
        self.current_ts = current_ts
        self._cache: dict[str, object] = {}

    def get(self, key: str):
        if key in self._cache:
            return self._cache[key]
        if key.startswith("event."):
            value = dig(self.event, key[len("event.") :])
        elif key in _FEATURES:
            value = feature_value(
                key, self.event, self.session.history, self.current_ts
            )
        else:
            value = builtin_value(key, self.event, self.session, self.current_ts)
        self._cache[key] = value
        return value

    def as_json(self, keys) -> dict:
        result = {}
        for key in keys:
            value = self.get(key)
            result[key] = None if value is MISSING else value
        return result
