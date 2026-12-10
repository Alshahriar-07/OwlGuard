"""English -> rule AST compiler.

The desk follows the published wording conventions (Rule Language 1.7), so the
text is a controlled subset of English. This module translates it with a
deterministic grammar:

* the outcome is found by its fixed words (decision / reason / freeze / stop);
* the remaining condition text is parsed as nested ``all`` / ``any`` / ``not``
  groups with explicit group markers;
* leaves are matched by a keyword lexicon derived from the keyword table.

A deterministic compiler is preferred over a model call: it is exact, fast and
cannot drift between nights. When a text cannot be parsed, the optional
LLM provider (configured through the environment) is asked to translate it,
and its answer is validated with the same strict AST validator. Only when both
fail does a rule fall back to a never-matching condition (default scoring) or,
in strict mode, the ruleset fails with COMPILATION_FAILED.

Nothing here is called for ordinary transactions: compilation happens only at
SESSION_START and RULES_UPDATE.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from ..config import get_settings
from ..diagnostics import diagnostics
from ..errors import CompilationError
from .ast import (
    AstError,
    CompiledRule,
    CompiledRuleset,
    RuleOutcome,
    validate_condition,
    validate_rule_outcome,
)

logger = logging.getLogger("owlguard.compiler")

MAX_TEXT_LENGTH = 4000


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _leaf(fact: str, op: str, value=None) -> dict:
    node = {"fact": fact, "op": op}
    if op != "is_missing":
        node["value"] = value
    return node


def _normalise(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2013", "-").replace("\u2014", "-")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _includes_current(text: str) -> bool:
    return bool(
        re.search(
            r"including\s+this|counting\s+this|this\s+(?:one|event|payment|transfer|transaction)\s+(?:also\s+)?counts|this\s+one\s+included",
            text,
            re.I,
        )
    )


# ---------------------------------------------------------------------------
# outcome extraction
# ---------------------------------------------------------------------------
_DECISION_RE = re.compile(
    r"\b(?P<verb>approve[sd]?|hold[s]?|decline[sd]?)\s+it\b", re.I
)
_REASON_RE = re.compile(
    r"\bas\s+(?:an?\s+)?(?P<reason>account\s+takeover|mule\s+activity|social\s+engineering\s+scam|card\s+testing|dormant\s+reactivation)\b"
    r"|\bwith\s+no\s+fraud\s+reason\b",
    re.I,
)
_FREEZE_RE = re.compile(r"\bfreez(?:e|es|ing)\s+the\s+account\b", re.I)
_STOP_TRUE_RE = re.compile(
    r"\b(?:don'?t|do\s+not)\s+check\s+any\s+(?:further|more)\s+rules?\b", re.I
)
_STOP_FALSE_RE = re.compile(r"\bkeep\s+checking\s+the\s+rest\b", re.I)

_REASON_MAP = {
    "account takeover": "ACCOUNT_TAKEOVER",
    "mule activity": "MULE_ACTIVITY",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "card testing": "CARD_TESTING",
    "dormant reactivation": "DORMANT_REACTIVATION",
}


def _extract_outcome(text: str):
    match = _DECISION_RE.search(text)
    if not match:
        raise ParseError("no decision phrase found")
    verb = match.group("verb").lower()
    if verb.startswith("approve"):
        decision = "APPROVE"
    elif verb.startswith("hold"):
        decision = "HOLD"
    elif verb.startswith("decline"):
        decision = "DECLINE"
    else:  # pragma: no cover - regex guarantees one of the three
        raise ParseError("unsupported decision")

    reason = "NONE"
    reason_match = _REASON_RE.search(text)
    if reason_match:
        phrase = reason_match.group("reason")
        if phrase:
            reason = _REASON_MAP[" ".join(phrase.lower().split())]

    freeze = bool(_FREEZE_RE.search(text))

    if _STOP_TRUE_RE.search(text):
        stop = True
    elif _STOP_FALSE_RE.search(text):
        stop = False
    else:
        stop = False

    condition = text
    condition = _DECISION_RE.sub(" ", condition, count=1)
    condition = re.sub(r"\bfor\s+the\s+analysts\b", " ", condition, flags=re.I)
    condition = _REASON_RE.sub(" ", condition)
    condition = _FREEZE_RE.sub(" ", condition)
    condition = _STOP_TRUE_RE.sub(" ", condition)
    condition = _STOP_FALSE_RE.sub(" ", condition)
    condition = re.sub(
        r"\b(?:once|when)\s+that\s+matches\b[,]?", " ", condition, flags=re.I
    )
    condition = _clean_condition(condition)

    return decision, reason, freeze, stop, condition


# ---------------------------------------------------------------------------
# condition text cleanup
# ---------------------------------------------------------------------------
_LEADING_CONNECTIVES = re.compile(
    r"^(?:if|when|whenever|then|and|that|once|so|also|but)\b\s*[,:;]?\s*",
    re.I,
)
_LEADING_GROUPS = re.compile(
    r"^(?:on\s+top\s+of\s+both\s+of\s+those|on\s+top\s+of\s+that|on\s+top\s+of\s+both|and\s+also)\b\s*[,:;]?\s*",
    re.I,
)


def _strip_wrapping_parens(text: str) -> str:
    if not (text.startswith("(") and text.endswith(")")):
        return text
    depth = 0
    in_quote = False
    for index, char in enumerate(text):
        if char == '"':
            in_quote = not in_quote
        elif not in_quote:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0 and index != len(text) - 1:
                    return text
    return text[1:-1].strip()


def _clean_condition(text: str) -> str:
    text = _normalise(text)
    for _ in range(6):
        stripped = _strip_wrapping_parens(text)
        if stripped != text:
            text = stripped
        before = text
        text = _LEADING_GROUPS.sub("", text)
        text = _LEADING_CONNECTIVES.sub("", text)
        text = text.strip(" ,;:.")
        text = re.sub(r",\s*,", ",", text)
        text = re.sub(r"\s+", " ", text)
        if text == before:
            break
    for _ in range(4):
        before = text
        text = re.sub(r"[,;:.\s]+$", "", text)
        text = re.sub(r"\b(?:then|and|once|that)\s*$", "", text, flags=re.I)
        text = text.strip(" ,;:.")
        if text == before:
            break
    return text.strip()


# ---------------------------------------------------------------------------
# splitting helpers (respect parentheses and double quotes)
# ---------------------------------------------------------------------------
_OR_RE = re.compile(r"\s+or\s+", re.I)
_AND_RE = re.compile(r"\s+and\s+", re.I)


def _top_level_spans(text: str, pattern: re.Pattern) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    depth = 0
    in_quote = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == '"':
            in_quote = not in_quote
        elif not in_quote:
            if char == "(":
                depth += 1
            elif char == ")":
                depth = max(0, depth - 1)
            elif depth == 0:
                match = pattern.match(text, index)
                if match and match.end() > match.start():
                    spans.append((match.start(), match.end()))
                    index = match.end()
                    continue
        index += 1
    return spans


_AFTER_QUOTED_ITEM = re.compile(r'^(?:and|or)?\s*"')


_LIST_INTRO_TAIL = re.compile(
    r"(?:one|any|none)\s+of\s+(?:these|them|the\s+following)$"
    r"|\bcontains?\s+any\s+of\s+(?:these|them)$"
    r"|ignoring\s+case$",
    re.I,
)


def _merge_list_intro_parts(parts: list[str]) -> list[str]:
    """A comma inside a spoken list belongs to the list, not to the group.

    "contains any of these, ignoring case: "cash", "loan"" is one clause even
    though it contains commas.
    """
    merged: list[str] = []
    index = 0
    while index < len(parts):
        current = parts[index]
        while index + 1 < len(parts) and _LIST_INTRO_TAIL.search(
            current.strip(" ,;:")
        ):
            index += 1
            current = f"{current}, {parts[index]}"
        merged.append(current)
        index += 1
    return merged


def _split_on_commas(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    in_quote = False
    for index, char in enumerate(text):
        if char == '"':
            in_quote = not in_quote
        elif not in_quote:
            if char == "(":
                depth += 1
            elif char == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and char in ",;":
                # A comma between two quoted items belongs to a spoken list of
                # open-text values ("cash", "loan"), not to a group of clauses.
                if (
                    char == ","
                    and text[start:index].rstrip().endswith('"')
                    and _AFTER_QUOTED_ITEM.match(text[index + 1 :].lstrip())
                ):
                    continue
                parts.append(text[start:index])
                start = index + 1
    parts.append(text[start:])
    parts = _merge_list_intro_parts(parts)
    cleaned = []
    for part in parts:
        part = re.sub(r"^(?:and|or)\b\s*", "", part.strip(), flags=re.I)
        part = part.strip(" ,;:")
        if part:
            cleaned.append(part)
    return cleaned


# ---------------------------------------------------------------------------
# comparison parsing
# ---------------------------------------------------------------------------
_NUM = r"-?\d+"
_UNIT = r"(?:\s*(?:taka|tk|minutes?|mins?|days?|hours?|times?|percent|%))?"
_VALUE_TOKEN = r'(?:"[^"]*"|-?\d+|true|false|null|[A-Za-z0-9_.+\-]+)'

_GTE = re.compile(
    rf"^(?:is\s+|was\s+|were\s+|are\s+)?(?:at\s+least|no\s+less\s+than|not\s+less\s+than)\s+(?P<v>{_NUM}){_UNIT}$",
    re.I,
)
_LTE = re.compile(
    rf"^(?:is\s+|was\s+|were\s+|are\s+)?(?:at\s+most|no\s+more\s+than|not\s+more\s+than)\s+(?P<v>{_NUM}){_UNIT}$",
    re.I,
)
_GT = re.compile(
    rf"^(?:is\s+|was\s+|were\s+|are\s+)?(?:more\s+than|greater\s+than|larger\s+than|higher\s+than)\s+(?P<v>{_NUM}){_UNIT}$",
    re.I,
)
_LT = re.compile(
    rf"^(?:is\s+|was\s+|were\s+|are\s+)?(?:less\s+than|fewer\s+than|smaller\s+than|lower\s+than)\s+(?P<v>{_NUM}){_UNIT}$",
    re.I,
)
_NUM_OR_MORE = re.compile(
    rf"^(?:is\s+|was\s+|were\s+)?(?P<v>{_NUM}){_UNIT}\s*,?\s+or\s+(?:more|greater|above|higher)$",
    re.I,
)
_NUM_OR_LESS = re.compile(
    rf"^(?:is\s+|was\s+|were\s+)?(?P<v>{_NUM}){_UNIT}\s*,?\s+or\s+(?:less|fewer|below|lower)$",
    re.I,
)
_MIN_AGO_LESS = re.compile(
    rf"^(?:is\s+|was\s+)?(?P<v>{_NUM})\s*(?:minutes?|mins?|days?|hours?)\s+ago\s+or\s+(?:less|fewer)$",
    re.I,
)
_MIN_AGO_MORE = re.compile(
    rf"^(?:is\s+|was\s+)?(?P<v>{_NUM})\s*(?:minutes?|mins?|days?|hours?)\s+ago\s+or\s+(?:more|greater)$",
    re.I,
)
_MORE_THAN_AGO = re.compile(
    rf"^(?:is\s+|was\s+)?more\s+than\s+(?P<v>{_NUM})\s*(?:minutes?|mins?|days?|hours?)\s+ago$",
    re.I,
)
_MIN_AGO_PREFIXED = re.compile(
    rf"^(?:is\s+|was\s+)?(?P<mode>no\s+more\s+than|at\s+most|less\s+than|"
    rf"fewer\s+than|more\s+than|greater\s+than|at\s+least|no\s+less\s+than)\s+"
    rf"(?P<v>{_NUM})\s*(?:minutes?|mins?|days?|hours?)\s+ago$",
    re.I,
)
_MIN_AGO_BARE = re.compile(
    rf"^(?:is\s+|was\s+)?(?P<v>{_NUM})\s*(?:minutes?|mins?|days?|hours?)\s+ago$",
    re.I,
)
_IN_INTERVAL = re.compile(rf"^(?:is\s+|was\s+)?(?P<v>{_NUM}){_UNIT}$", re.I)

_MISSING = re.compile(
    r"^(?:is\s+|was\s+|are\s+)?(?:missing|absent)\s+or\s+null$", re.I
)
_IN_LIST = re.compile(
    r"^(?:is\s+|was\s+)?one\s+of\s+(?:these|them|the\s+following)?\s*:?\s*(?P<list>.+)$",
    re.I,
)
_NOT_IN_LIST = re.compile(
    r"^(?:is\s+|was\s+)?none\s+of\s+(?:these|them|the\s+following)?\s*:?\s*(?P<list>.+)$",
    re.I,
)
_CONTAINS = re.compile(
    r"^contains?\s+any\s+of\s+(?:these|them|the\s+following)(?:\s*,?\s*ignoring\s+case)?\s*:?\s*(?P<list>.+)$",
    re.I,
)
_NEQ = re.compile(
    rf"^(?:is\s+|was\s+)?(?:not\s+equal\s+to|something\s+other\s+than)\s+(?P<v>{_VALUE_TOKEN})$",
    re.I,
)
_EQ_EXPLICIT = re.compile(
    rf"^(?:is\s+|was\s+|were\s+|are\s+|equals?\s+|equal\s+to\s+|of\s+)?(?:exactly\s+)?(?:the\s+)?(?:number|string|boolean)\s+(?P<v>{_VALUE_TOKEN})$",
    re.I,
)
_EQ = re.compile(
    rf"^(?:is\s+|was\s+|were\s+|are\s+|equals?\s+|equal\s+to\s+|of\s+)?(?:exactly\s+)?(?P<v>{_VALUE_TOKEN})$",
    re.I,
)

_EMPTY_LIST_RE = re.compile(
    r"an\s+empty\s+list\s+of\s+values?\s*,?\s*which\s+is\s+(?:never|always)\s+true",
    re.I,
)


def _parse_scalar(token: str):
    token = token.strip().strip(".,;:").strip()
    if not token:
        raise ParseError("empty value")
    if token.startswith('"') and token.endswith('"') and len(token) >= 2:
        return token[1:-1]
    lowered = token.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered == "null":
        return None
    if re.fullmatch(_NUM, token):
        return int(token)
    return token


def _split_list_items(raw: str) -> list[str]:
    """Split a spoken list, keeping quoted values whole.

    An open-text value is in double quotes and may itself contain a comma or
    the words "and" / "or"; neither separates list elements.
    """
    parts: list[str] = []
    buffer: list[str] = []
    in_quote = False
    index = 0
    while index < len(raw):
        char = raw[index]
        if char == '"':
            in_quote = not in_quote
            buffer.append(char)
            index += 1
            continue
        if not in_quote:
            if char in ",;":
                parts.append("".join(buffer))
                buffer = []
                index += 1
                continue
            separator = re.match(r"\s+(?:and|or)\s+", raw[index:], re.I)
            if separator:
                parts.append("".join(buffer))
                buffer = []
                index += separator.end()
                continue
        buffer.append(char)
        index += 1
    parts.append("".join(buffer))
    return [part for part in parts if part.strip()]


def _parse_list_values(raw: str) -> list:
    if _EMPTY_LIST_RE.search(raw):
        return []
    items = _split_list_items(raw.strip())
    values = []
    for item in items:
        item = item.strip().strip(".,;:")
        if not item:
            continue
        if item.lower().startswith("which "):
            continue
        # Open text values are always quoted by the desk. An unquoted item
        # with spaces is prose that follows the list, not a list element.
        if not item.startswith('"') and len(item.split()) > 1:
            raise ParseError("list contains an unquoted multi-word item")
        values.append(_parse_scalar(item))
    return values


def _parse_comparison(text: str):
    """Parse the comparison remainder of a clause. Returns (op, value)."""
    text = text.strip().strip(".,;:").strip()
    text = re.sub(
        r",?\s*(?:including|counting)\s+this\s+(?:one|event|payment|transfer|transaction)\b,?",
        " ",
        text,
        flags=re.I,
    )
    text = re.sub(
        r",?\s*this\s+(?:one|event|payment|transfer|transaction)\s+(?:also\s+)?(?:included|counts)\b,?",
        " ",
        text,
        flags=re.I,
    )
    text = re.sub(r"\s+", " ", text).strip(" ,;:")
    text = re.sub(r"^(?:the\s+fact\s+that|that|it|its)\s+", "", text, flags=re.I)
    if not text:
        return None

    if _MISSING.fullmatch(text):
        return ("is_missing", None)
    try:
        if _CONTAINS.fullmatch(text):
            return (
                "contains_any",
                _parse_list_values(_CONTAINS.fullmatch(text).group("list")),
            )
        if _NOT_IN_LIST.fullmatch(text):
            return (
                "not_in",
                _parse_list_values(_NOT_IN_LIST.fullmatch(text).group("list")),
            )
        if _IN_LIST.fullmatch(text):
            return ("in", _parse_list_values(_IN_LIST.fullmatch(text).group("list")))
    except ParseError:
        return None
    if _NEQ.fullmatch(text):
        return ("neq", _parse_scalar(_NEQ.fullmatch(text).group("v")))
    prefixed = _MIN_AGO_PREFIXED.fullmatch(text)
    if prefixed:
        mode = " ".join(prefixed.group("mode").lower().split())
        value = int(prefixed.group("v"))
        if mode in {"no more than", "at most"}:
            return ("lte", value)
        if mode in {"less than", "fewer than"}:
            return ("lt", value)
        if mode in {"more than", "greater than"}:
            return ("gt", value)
        return ("gte", value)  # at least / no less than
    if _MIN_AGO_BARE.fullmatch(text):
        return ("eq", int(_MIN_AGO_BARE.fullmatch(text).group("v")))
    if _MIN_AGO_LESS.fullmatch(text):
        return ("lte", int(_MIN_AGO_LESS.fullmatch(text).group("v")))
    if _MIN_AGO_MORE.fullmatch(text):
        return ("gte", int(_MIN_AGO_MORE.fullmatch(text).group("v")))
    if _MORE_THAN_AGO.fullmatch(text):
        return ("gt", int(_MORE_THAN_AGO.fullmatch(text).group("v")))
    if _GTE.fullmatch(text):
        return ("gte", int(_GTE.fullmatch(text).group("v")))
    if _LTE.fullmatch(text):
        return ("lte", int(_LTE.fullmatch(text).group("v")))
    if _GT.fullmatch(text):
        return ("gt", int(_GT.fullmatch(text).group("v")))
    if _LT.fullmatch(text):
        return ("lt", int(_LT.fullmatch(text).group("v")))
    if _NUM_OR_MORE.fullmatch(text):
        return ("gte", int(_NUM_OR_MORE.fullmatch(text).group("v")))
    if _NUM_OR_LESS.fullmatch(text):
        return ("lte", int(_NUM_OR_LESS.fullmatch(text).group("v")))
    if _EQ_EXPLICIT.fullmatch(text):
        return ("eq", _parse_scalar(_EQ_EXPLICIT.fullmatch(text).group("v")))
    if _EQ.fullmatch(text):
        return ("eq", _parse_scalar(_EQ.fullmatch(text).group("v")))
    if _IN_INTERVAL.fullmatch(text):
        return ("eq", int(_IN_INTERVAL.fullmatch(text).group("v")))
    return None


# ---------------------------------------------------------------------------
# special (whole-clause) leaves
# ---------------------------------------------------------------------------
_SEGMENT_WORDS = {
    "student": "STUDENT",
    "salaried": "SALARIED",
    "business": "BUSINESS",
    "elderly": "ELDERLY",
    "expat family": "EXPAT_FAMILY",
    "expat": "EXPAT_FAMILY",
    "general": "GENERAL",
}

_AGE_BANDS_BY_FLOOR = [
    (60, "60+"),
    (46, "46-59"),
    (36, "36-45"),
    (26, "26-35"),
    (18, "18-25"),
]


def _age_band_for(value: int) -> str | None:
    for floor, band in _AGE_BANDS_BY_FLOOR:
        if value >= floor:
            return band
    return None


def _age_band_exact(low: int, high: int) -> str | None:
    for band in ("18-25", "26-35", "36-45", "46-59", "60+"):
        if band == "60+":
            if low >= 60:
                return band
            continue
        band_low, band_high = band.split("-")
        if int(band_low) <= low and high <= int(band_high):
            return band
    return None


def _special_leaf_fact(fact: str, op: str, value=None):
    return _leaf(fact, op, value)


def _build_specials():
    entries: list[tuple[re.Pattern, callable]] = []

    def add(pattern: str, builder):
        entries.append((re.compile(pattern, re.I), builder))

    add(
        r"(?:it\s+is|it's)\s+a\s+transfer\s+to\s+(?:a\s+)?payee\s+(?:that\s+|which\s+)?(?:this\s+customer|they|the\s+customer)\s+(?:has|have)\s+never\s+paid\s+before",
        lambda m, c: _leaf("counterparty.is_new", "eq", True),
    )
    add(
        r"(?:a\s+)?payee\s+(?:that\s+|which\s+)?(?:this\s+customer|they|the\s+customer)\s+(?:has|have)\s+never\s+paid\s+before",
        lambda m, c: _leaf("counterparty.is_new", "eq", True),
    )
    add(
        r"(?:the\s+)?payee\s+is\s+(?:brand\s+)?new",
        lambda m, c: _leaf("counterparty.is_new", "eq", True),
    )
    add(
        r"(?:the\s+)?payee\s+is\s+not\s+(?:brand\s+)?new",
        lambda m, c: _leaf("counterparty.is_new", "eq", False),
    )
    add(
        r"(?:the\s+)?payee\s+(?:has\s+been\s+|was\s+)?confirmed\s+(?:as\s+)?a\s+fraudster",
        lambda m, c: _leaf("counterparty.confirmed_fraud", "eq", True),
    )
    add(
        r"(?:the\s+)?payee\s+is\s+a\s+confirmed\s+fraudster",
        lambda m, c: _leaf("counterparty.confirmed_fraud", "eq", True),
    )
    add(
        r"(?:the\s+)?payee\s+is\s+not\s+a\s+confirmed\s+fraudster",
        lambda m, c: _leaf("counterparty.confirmed_fraud", "eq", False),
    )
    add(
        r"(?:the\s+)?(?:event|transaction|payment|transfer)\s+(?:was\s+)?made\s+(?:from|in)\s+the\s+(?:customer'?s?\s+)?home\s+(?:city|geo|district|town)",
        lambda m, c: _leaf("txn.geo_is_home", "eq", True),
    )
    add(
        r"(?:the\s+)?(?:event|transaction|payment|transfer)\s+was\s+not\s+made\s+(?:from|in)\s+the\s+(?:customer'?s?\s+)?home\s+(?:city|geo|district|town)",
        lambda m, c: _leaf("txn.geo_is_home", "eq", False),
    )
    add(
        r"(?:the\s+)?login\s+(?:succeeded|was\s+successful|worked|was\s+a\s+success)",
        lambda m, c: _leaf("event.success", "eq", True),
    )
    add(
        r"(?:the\s+)?login\s+(?:failed|was\s+unsuccessful|did\s+not\s+succeed)",
        lambda m, c: _leaf("event.success", "eq", False),
    )
    add(
        r"(?:it\s+was\s+|it\s+is\s+|the\s+transfer\s+was\s+)?sent\s+(?:by|over|via|through)\s+(?:the\s+)?(?:rail\s+)?(?P<rail>NPSB|BEFTN|RTGS|INTERNAL)",
        lambda m, c: _leaf("event.rail", "eq", m.group("rail").upper()),
    )
    add(
        r"(?:the\s+)?customer\s+is\s+in\s+the\s+(?P<seg>student|salaried|business|elderly|expat\s+family|general)\s+segment",
        lambda m, c: _leaf(
            "event.customer.segment",
            "eq",
            _SEGMENT_WORDS[" ".join(m.group("seg").lower().split())],
        ),
    )
    add(
        r"(?:the\s+)?customer\s+is\s+(?:an?\s+)?(?P<seg>student|salaried|business|elderly|expat\s+family|general)(?:\s+customer)?",
        lambda m, c: _leaf(
            "event.customer.segment",
            "eq",
            _SEGMENT_WORDS[" ".join(m.group("seg").lower().split())],
        ),
    )
    add(
        r"(?P<seg>student|salaried|business|elderly|expat\s+family|general)\s+customers?",
        lambda m, c: _leaf(
            "event.customer.segment",
            "eq",
            _SEGMENT_WORDS[" ".join(m.group("seg").lower().split())],
        ),
    )
    add(
        r"(?:the\s+)?customer\s+is\s+aged\s+(?P<age>\d+)\s+or\s+(?:more|older|above)",
        lambda m, c: _leaf(
            "event.customer.age_band", "eq", _age_band_for(int(m.group("age")))
        ),
    )
    add(
        r"aged\s+(?P<age>\d+)\s+or\s+(?:more|older|above)",
        lambda m, c: _leaf(
            "event.customer.age_band", "eq", _age_band_for(int(m.group("age")))
        ),
    )
    add(
        r"(?:the\s+customer\s+is\s+)?aged\s+(?P<low>\d+)\s*(?:to|-)\s*(?P<high>\d+)",
        lambda m, c: _leaf(
            "event.customer.age_band",
            "eq",
            _age_band_exact(int(m.group("low")), int(m.group("high"))),
        ),
    )
    add(
        r"(?:the\s+)?card\s+was\s+used\s+(?P<mode>online|at\s+a\s+point\s+of\s+sale|in\s+person)",
        lambda m, c: _leaf("event.entry_mode", "eq", _entry_mode(m.group("mode"))),
    )
    add(
        r"(?:paid|used)\s+(?P<mode>online|at\s+a\s+point\s+of\s+sale|in\s+person)",
        lambda m, c: _leaf("event.entry_mode", "eq", _entry_mode(m.group("mode"))),
    )
    return entries


def _entry_mode(word: str) -> str:
    return "ONLINE" if word.lower() == "online" else "POS"


_SPECIALS = _build_specials()

_UNKNOWN_LEAF = re.compile(
    r"^(?:the\s+|a\s+|an\s+|this\s+|their\s+|its\s+)?"
    r"(?P<fact>[A-Za-z][A-Za-z0-9 _'\-]*?)\s+"
    r"(?:is|was|were|are|equals?)\s+(?P<cmp>.+)$",
    re.I,
)

# "whether the payee is new equals the number 1" (Rule Language 1.4: types are
# strict, so this must stay eq with the number 1 and never match a boolean).
_TYPED_EQUALS = re.compile(
    r"^(?P<subject>.+?)\s+(?:equals|equal\s+to)\s+"
    r"(?P<cmp>the\s+(?:number|string|boolean)\s+.+|true|false|null)$",
    re.I,
)


# ---------------------------------------------------------------------------
# inline-value clauses (fact + comparison fused into one phrase)
# ---------------------------------------------------------------------------
_W = (
    r"(?:in|within|over|during)\s+the\s+(?:last|past|previous)?\s*"
    r"(?P<w>\d+)\s+minutes?(?:\s+(?:before|prior\s+to)\s+(?:this|now)(?:\s+(?:one|event))?)?"
)
_KINDS = r"(?:\s*\([^)]*\))?"
_KINDS_LIST = (
    r"(?:\()?\s*(?:transfers?|mfs\s+cash[-\s]?outs?|card\s+payments?|bill\s+payments?)"
    r"(?:\s*,\s*(?:transfers?|mfs\s+cash[-\s]?outs?|card\s+payments?|bill\s+payments?))*"
    r"(?:\s*,?\s*(?:or|and)\s+(?:transfers?|mfs\s+cash[-\s]?outs?|card\s+payments?|bill\s+payments?))?"
    r"(?:\s*\))?"
)


def _undefined_window(window: int, family: str) -> str:
    """The table defines no feature for this window: the rule reads a fact that
    is missing (Rule Language 1.6 item 5), so the rule can never match."""
    return f"f.{family}_{window}m"


def _failed_logins_keyword(window: int) -> str:
    if window == 25:
        return "f.failed_25m"
    if window in (20, 30, 45, 60):
        return f"f.failed_logins_{window}m"
    return _undefined_window(window, "failed_logins")


def _out_count_keyword(window: int) -> str:
    if window == 60:
        return "f.out_cnt_60m"
    if window in (10, 15, 20, 25, 30):
        return f"f.out_count_{window}m"
    return _undefined_window(window, "out_count")


def _out_sum_keyword(window: int, clause: str) -> str:
    if window not in (15, 30, 60, 90):
        return _undefined_window(window, "out_sum")
    if window == 30 and _includes_current(clause):
        return "f.out_sum_30m_inc"
    return f"f.out_sum_{window}m"


def _senders_keyword(window: int, clause: str) -> str:
    if window == 15:
        return "f.senders_15m"
    if window == 30:
        return "f.cp_senders_30m"
    if window == 60:
        return (
            "f.senders_to_cp_60m"
            if _includes_current(clause)
            else "f.payers_60m"
        )
    return _undefined_window(window, "senders")


def _card_count_keyword(window: int) -> str:
    mapping = {
        5: "f.card_cnt_5m",
        10: "f.card_count_10m",
        15: "f.card_txn_15m",
        30: "f.card_30m",
    }
    if window not in mapping:
        return _undefined_window(window, "card")
    return mapping[window]


def _card_max_keyword(window: int) -> str:
    if window == 30:
        return "f.card_max_30m"
    if window == 120:
        return "f.card_max_120m"
    return _undefined_window(window, "card_max")


def _cash_count_keyword(window: int) -> str:
    if window == 10:
        return "f.cashouts_10m"
    return _undefined_window(window, "cashouts")


def _build_inline_clauses():
    entries: list[tuple[re.Pattern, callable]] = []

    def add(pattern: str, builder):
        entries.append((re.compile(pattern, re.I), builder))

    # --- failed logins: "<n> or more times in the last <w> minutes" --------
    add(
        rf"^(?:the\s+)?(?:customer\s+)?(?:has\s+|had\s+)?(?:failed\s+(?:to\s+)?log\s*ins?|failed\s+logins?|failures?\s+to\s+log\s*in)\s+(?:at\s+least\s+)?(?P<val>\d+)\s*(?:or\s+more\s+)?times?\s+{_W}$",
        lambda m, c: _leaf(
            _failed_logins_keyword(int(m.group("w"))), "gte", int(m.group("val"))
        ),
    )
    add(
        rf"^(?:the\s+)?(?:customer\s+)?(?:has\s+|had\s+)?(?P<val>\d+)\s*(?:or\s+more\s+)?failed\s+(?:log\s*ins?|login\s+attempts?)\s+{_W}$",
        lambda m, c: _leaf(
            _failed_logins_keyword(int(m.group("w"))), "gte", int(m.group("val"))
        ),
    )
    # --- outgoing payments sent inline ------------------------------------
    add(
        rf"^(?:the|this|their|same)?\s*account\s+(?:has\s+)?(?:already\s+)?(?:sent|made)\s+(?:at\s+least\s+)?(?P<val>\d+)\s*(?:or\s+more\s+)?(?:outgoing\s+)?(?:payments?|transactions?|transfers?){_KINDS}\s+{_W}$",
        lambda m, c: _leaf(
            _out_count_keyword(int(m.group("w"))), "gte", int(m.group("val"))
        ),
    )
    add(
        rf"^(?:the\s+)?(?:customer|account)\s+(?:has\s+)?(?:already\s+)?sent\s+(?:at\s+least\s+)?(?P<val>\d+)\s*(?:or\s+more\s+)?(?:outgoing\s+)?(?:payments?|transactions?|transfers?){_KINDS}\s+{_W}$",
        lambda m, c: _leaf(
            _out_count_keyword(int(m.group("w"))), "gte", int(m.group("val"))
        ),
    )
    add(
        rf"^(?:the\s+)?account\s+(?:has\s+)?(?:already\s+)?sent\s+(?:at\s+least\s+|more\s+than\s+)?(?P<val>\d+)\s*(?:taka)?\s*(?:or\s+more\s+)?in\s+total\s+{_W}$",
        lambda m, c: _leaf(
            _out_sum_keyword(int(m.group("w")), c), "gte", int(m.group("val"))
        ),
    )
    # --- minutes since a milestone, inline --------------------------------
    add(
        r"^(?:(?:the|their|its)\s+)?(?:customer'?s?\s+)?(?:latest\s+|last\s+|most\s+recent\s+)?sim\s+(?:was\s+)?swapped\s+(?P<val>\d+)\s+minutes?\s+ago\s+or\s+less$",
        lambda m, c: _leaf("f.mins_since_sim_swap", "lte", int(m.group("val"))),
    )
    add(
        r"^(?:(?:the|their|its)\s+)?(?:customer'?s?\s+)?(?:latest\s+|last\s+|most\s+recent\s+)?sim\s+(?:was\s+)?swapped\s+more\s+than\s+(?P<val>\d+)\s+minutes?\s+ago$",
        lambda m, c: _leaf("f.mins_since_sim_swap", "gt", int(m.group("val"))),
    )
    add(
        r"^(?:(?:the|their|its)\s+)?(?:customer'?s?\s+)?(?:latest\s+|last\s+|most\s+recent\s+)?sim\s+swap\s+(?:was\s+|happened\s+)?(?P<val>\d+)\s+minutes?\s+ago\s+or\s+less$",
        lambda m, c: _leaf("f.mins_since_sim_swap", "lte", int(m.group("val"))),
    )
    add(
        r"^(?:the\s+)?(?:latest\s+|last\s+|most\s+recent\s+)?(?:successful\s+)?login\s+(?:was\s+)?more\s+than\s+(?P<val>\d+)\s+minutes?\s+ago$",
        lambda m, c: _leaf("f.mins_since_login", "gt", int(m.group("val"))),
    )
    return entries


_INLINE_CLAUSES = _build_inline_clauses()


# ---------------------------------------------------------------------------
# fact phrase lexicon
# ---------------------------------------------------------------------------
def _entries():
    entries: list[tuple[re.Pattern, callable]] = []

    def add(pattern: str, keyword):
        builder = keyword if callable(keyword) else (lambda m, c, k=keyword: k)
        entries.append((re.compile(pattern, re.I), builder))

    # --- event fields -----------------------------------------------------
    add(r"\bthe\s+event\s+amount\b|\bthe\s+amount\b|\bhow\s+much\s+(?:money\s+)?(?:is|was)\s+(?:being\s+)?(?:sent|paid|withdrawn|transferred)\b", "event.amount")
    add(r"\bthe\s+payee'?s?\s+first_seen\b|\bthe\s+counterparty'?s?\s+first_seen\b|\bthe\s+date\s+this\s+customer\s+first\s+paid\s+this\s+payee\b", "event.counterparty.first_seen")
    add(r"\bthe\s+payee'?s?\s+account(?:\s+id)?\b|\bthe\s+recipient'?s?\s+account(?:\s+id)?\b|\bthe\s+counterparty'?s?\s+account(?:\s+id)?\b|\bthe\s+beneficiary'?s?\s+account(?:\s+id)?\b", "event.counterparty.account_id")
    add(r"\bthe\s+payee'?s?\s+bank\b|\bthe\s+recipient'?s?\s+bank\b", "event.counterparty.bank")
    add(r"\bthe\s+payee'?s?\s+name\b|\bthe\s+recipient'?s?\s+name\b", "event.counterparty.name")
    add(r"\bthe\s+customer'?s?\s+account(?:\s+id)?\b|\bthe\s+account\s+being\s+(?:debited|charged)\b|\bthis\s+account'?s?\s+id\b", "event.account_id")
    add(r"\bthe\s+device\s+id\b|\bthe\s+device\s+used\b|\bthis\s+device\b|\bthe\s+device\b", "event.device_id")
    add(r"\bthe\s+transfer\s+rail\b|\bthe\s+rail\b", "event.rail")
    add(r"\bthe\s+memo\b|\bwhat\s+the\s+customer\s+wrote\s+on\s+the\s+transfer\b", "event.memo")
    add(r"\bwhere\s+the\s+event\s+was\s+made\b|\bthe\s+geo\b|\bthe\s+location\s+of\s+the\s+event\b|\bthe\s+place\s+where\s+the\s+event\s+was\s+made\b", "event.geo")
    add(r"\bthe\s+mfs\s+agent\b|\bthe\s+agent(?:\s+id)?\b", "event.agent_id")
    add(r"\bthe\s+card\s+id\b|\bthe\s+card\s+used\b|\bthis\s+card\b|\bthe\s+card\b", "event.card_id")
    add(r"\bthe\s+merchant'?s?\s+category\b|\bthe\s+merchant\s+category\b|\bwhat\s+the\s+merchant\s+sells\b", "event.merchant.category")
    add(r"\bthe\s+merchant'?s?\s+country\b|\bthe\s+merchant\s+country\b", "event.merchant.country")
    add(r"\bthe\s+merchant\s+id\b|\bthe\s+merchant\b", "event.merchant.id")
    add(r"\bthe\s+entry\s+mode\b|\bhow\s+the\s+card\s+was\s+used\b", "event.entry_mode")
    add(r"\bthe\s+biller\s+category\b|\bwhat\s+kind\s+of\s+bill\b", "event.biller_category")
    add(r"\bwho\s+paid\s+the\s+salary\b|\bthe\s+salary\s+source\b", "event.source")
    add(r"\bwhere\s+the\s+remittance\s+came\s+from\b|\bthe\s+remittance\s+source\s+country\b|\bthe\s+source\s+country\b", "event.source_country")
    add(r"\bthe\s+old\s+device(?:\s+id)?\b|\bthe\s+device\s+before\s+the\s+change\b", "event.old_device_id")
    add(r"\bthe\s+new\s+device(?:\s+id)?\b|\bthe\s+device\s+after\s+the\s+change\b", "event.new_device_id")
    add(r"\bthe\s+reset\s+method\b|\bhow\s+the\s+password\s+was\s+reset\b", "event.method")
    add(r"\bthe\s+customer'?s?\s+segment\b|\bthe\s+segment\b", "event.customer.segment")
    add(r"\bthe\s+customer'?s?\s+age\s+band\b|\bthe\s+age\s+band\b", "event.customer.age_band")
    add(r"\bthe\s+age\s+of\s+the\s+account\b|\bthe\s+account\s+age(?:\s+in\s+days)?\b|\bdays\s+since\s+the\s+(?:customer'?s?\s+)?account\s+was\s+opened\b", "event.customer.account_age_days")
    add(r"\bdays\s+since\s+the\s+customer\s+was\s+last\s+active\b|\bthe\s+last\s+active\s+days\b", "event.customer.last_active_days")
    add(r"\bthe\s+customer'?s?\s+average\s+monthly\s+(?:outgoing\s+(?:amount|payments?)|out)\b|\bthe\s+average\s+monthly\s+outgoing\b|\bthe\s+average\s+monthly\s+out\b", "event.customer.avg_monthly_out")
    add(r"\bthe\s+customer'?s?\s+home\s+(?:city|geo|district|town)\b|\bthe\s+home\s+geo\b", "event.customer.home_geo")
    add(r"\bthe\s+verdict\b", "event.verdict")
    add(r"\bthe\s+customer'?s?\s+id\b|\bthe\s+customer\s+id\b", "event.customer.id")

    # --- built-in facts ---------------------------------------------------
    add(r"\bthe\s+available\s+balance\b|\bthe\s+account\s+balance\b|\bthe\s+current\s+balance\b|\bthe\s+balance\b|\bwhat\s+the\s+customer\s+could\s+still\s+spend\b|\bhow\s+much\s+(?:money\s+)?(?:is\s+)?(?:still\s+)?available\b", "account.balance")
    add(r"\bthe\s+hour\s+a\s+clock\s+in\s+dhaka\s+showed\b|\bthe\s+dhaka\s+hour\b|\bthe\s+hour\s+of\s+the\s+day\b|\bthe\s+hour\b", "txn.hour")
    add(r"\bthe\s+amount\s+as\s+a\s+percentage\s+of\s+(?:the\s+)?(?:customer'?s?\s+)?(?:average\s+monthly\s+(?:outgoing|out)|usual\s+monthly\s+(?:spend|outgoing))\b|\bthe\s+percentage\s+of\s+(?:their|the)\s+(?:usual|average)\s+monthly\s+(?:spend|outgoing)\b", "txn.amount_pct_of_monthly_avg")
    add(r"\bhow\s+many\s+days\s+ago\s+the\s+customer\s+first\s+paid\s+(?:this\s+payee|the\s+payee)\b|\bdays\s+since\s+the\s+customer\s+first\s+paid\s+(?:this\s+payee|the\s+payee)\b", "counterparty.first_seen_days")
    add(r"\bhow\s+many\s+minutes\s+(?:ago\s+)?(?:since\s+)?(?:the\s+customer\s+|they\s+)?(?:last\s+)?added\s+(?:this\s+payee|the\s+payee)\s+as\s+a\s+beneficiary\b|\bminutes\s+since\s+(?:this\s+payee|the\s+payee)\s+was\s+added\s+as\s+a\s+beneficiary\b", "counterparty.mins_since_beneficiary_add")

    # --- minutes since milestones ----------------------------------------
    add(r"\bthe\s+customer'?s?\s+(?:latest\s+|last\s+|most\s+recent\s+)?sim\s+swap\b|\bthe\s+(?:latest|last|most\s+recent)\s+sim\s+swap\b|\b(?:the|this)\s+sim\s+swap\b|\bhow\s+many\s+minutes\s+since\s+the\s+(?:customer'?s?\s+)?(?:latest\s+|last\s+)?sim\s+swap\b", "f.mins_since_sim_swap")
    add(r"\bthe\s+customer'?s?\s+(?:latest\s+|last\s+|most\s+recent\s+)?(?:successful\s+)?login\b|\bthe\s+(?:latest|last|most\s+recent)\s+(?:successful\s+)?login\b|\bhow\s+many\s+minutes\s+since\s+the\s+(?:customer'?s?\s+)?(?:latest\s+|last\s+)?(?:successful\s+)?login\b", "f.mins_since_login")
    add(r"\bthe\s+customer'?s?\s+(?:latest\s+|last\s+|most\s+recent\s+)?failed\s+login\b|\bthe\s+(?:latest|last|most\s+recent)\s+failed\s+login\b|\bhow\s+many\s+minutes\s+since\s+the\s+(?:customer'?s?\s+)?(?:latest\s+|last\s+)?failed\s+login\b", "f.mins_since_fail")
    add(r"\bthe\s+customer'?s?\s+(?:latest\s+|last\s+|most\s+recent\s+)?password\s+reset\b|\bthe\s+(?:latest|last|most\s+recent)\s+password\s+reset\b|\bhow\s+many\s+minutes\s+since\s+the\s+(?:customer'?s?\s+)?(?:latest\s+|last\s+)?password\s+reset\b", "f.mins_since_reset")
    add(r"\bthe\s+customer'?s?\s+(?:latest\s+|last\s+|most\s+recent\s+)?device\s+change\b|\bthe\s+(?:latest|last|most\s+recent)\s+device\s+change\b|\bhow\s+many\s+minutes\s+since\s+the\s+(?:customer'?s?\s+)?(?:latest\s+|last\s+)?device\s+change\b", "f.mins_since_device_change")
    add(r"\bthe\s+(?:latest|last|most\s+recent)\s+outgoing\s+payment\b|\bhow\s+many\s+minutes\s+since\s+(?:the\s+)?(?:account'?s?\s+)?(?:latest\s+|last\s+)?outgoing\s+payment\b", "f.mins_since_out")
    add(r"\bthe\s+new\s+device(?:\s+id)?\s+(?:of|from|in)\s+the\s+(?:latest|last|most\s+recent)\s+device\s+change\b", "f.new_device")
    add(r"\bthe\s+(?:method|way)\s+(?:of|used\s+in)\s+the\s+(?:latest|last|most\s+recent)\s+password\s+reset\b", "f.last_reset_method")
    add(r"\bthe\s+memo\s+(?:on|of)\s+the\s+(?:latest|last|most\s+recent)\s+transfer\s+(?:from|out\s+of)\s+(?:this|the\s+same|the)\s+account\b", "f.last_memo")
    add(r"\bthe\s+memo\s+(?:on|of)\s+the\s+(?:latest|last|most\s+recent)\s+(?:transfer|mfs\s+cash[-\s]?out|outgoing\s+payment)(?:\s+or\s+(?:transfer|mfs\s+cash[-\s]?out|outgoing\s+payment))?\s+(?:from|out\s+of)\s+(?:this|the\s+same|the)\s+account\b", "f.last_out_memo")

    # --- outgoing payments counts/sums -----------------------------------
    add(
        rf"\b(?:the\s+)?(?:number|count|total\s+number)\s+of\s+(?:outgoing\s+(?:payments?|transactions?)|payments?\s+out|debits?){_KINDS}\s+(?:from|by|made\s+from|sent\s+from|on|of)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: _out_count_keyword(int(m.group("w"))),
    )
    add(
        rf"\b(?:outgoing\s+(?:payments?|transactions?)|payments?\s+out){_KINDS}\s+(?:from|by|sent\s+from|made\s+from)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: _out_count_keyword(int(m.group("w"))),
    )
    add(
        rf"\b(?:the\s+)?(?:total\s+)?(?:amount|sum|value)\s+(?:of\s+)?(?:money\s+)?(?:sent|paid\s+out|moved|transferred)\s+(?:from|by|out\s+of)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: _out_sum_keyword(int(m.group("w")), c),
    )
    add(
        rf"\b(?:the\s+)?(?:total|sum)\s+of\s+(?:the\s+)?(?:outgoing\s+)?(?:payments?|transfers?|debits?)\s+(?:from|by|made\s+from)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: _out_sum_keyword(int(m.group("w")), c),
    )
    add(
        rf"\b(?:the\s+)?(?:total|sum)\s+(?:of\s+)?(?:(?:amount|value)\s+of\s+)?transfers?\s+to\s+payees?\s+(?:that\s+|which\s+)?(?:this\s+customer|the\s+customer)\s+(?:has\s+)?(?:never\s+paid|not\s+paid)\s+(?:before\s+)?(?:from|by)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: "f.out_new_sum_90m"
        if int(m.group("w")) == 90
        else (_ for _ in ()).throw(ParseError("out_new_sum_90m needs 90 minutes")),
    )

    # --- card features ----------------------------------------------------
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+card\s+payments?\s+(?:made\s+)?(?:with|on|using)\s+(?:the\s+)?(?:same|this|their|the)\s+card\s+{_W}",
        lambda m, c: _card_count_keyword(int(m.group("w"))),
    )
    add(
        rf"\b(?:the\s+)?(?:largest|biggest|highest|maximum)\s+(?:card\s+payment\s+)?amount\s+(?:of\s+|on\s+|for\s+)?(?:card\s+payments?\s+)?(?:made\s+)?(?:with|on|using)?\s*(?:the\s+)?(?:same|this|their|the)\s+card\s+{_W}",
        lambda m, c: _card_max_keyword(int(m.group("w"))),
    )
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+card\s+payments?\s+(?:of|for|at)\s+(?:at\s+most\s+)?100(?:\s*taka)?(?:\s*or\s+less)?\s*(?:made\s+)?(?:with|on|using)\s+(?:the\s+)?(?:same|this|their|the)\s+card\s+{_W}",
        lambda m, c: "f.small_card_10m"
        if int(m.group("w")) == 10
        else (_ for _ in ()).throw(ParseError("small card feature needs 10 minutes")),
    )

    # --- cash features ----------------------------------------------------
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+mfs\s+cash[-\s]?outs?\s+(?:from|by|made\s+from|on)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: _cash_count_keyword(int(m.group("w"))),
    )
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+mfs\s+cash[-\s]?outs?\s+(?:from|by|made\s+by|of)\s+(?:the\s+)?(?:same|this|their|the)\s+customer\s+{_W}",
        lambda m, c: "f.cash_count_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("cash_count needs 60 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:largest|biggest|highest|maximum)\s+(?:mfs\s+)?cash[-\s]?out\s+amount\s+(?:from|by|on|of)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: "f.cash_max_45m"
        if int(m.group("w")) == 45
        else (_ for _ in ()).throw(ParseError("cash_max needs 45 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:number\s+of\s+)?(?:different|distinct|unique)\s+(?:mfs\s+)?agents?(?:\s+ids?)?\s+(?:who\s+)?(?:paid\s+(?:out\s+)?cash|paid\s+out|among\s+the\s+mfs\s+cash[-\s]?outs?)\s+(?:from|for|on)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: "f.agents_90m"
        if int(m.group("w")) == 90
        else (_ for _ in ()).throw(ParseError("agents feature needs 90 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+bill\s+payments?\s+(?:from|by|made\s+from)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: "f.bills_20m"
        if int(m.group("w")) == 20
        else (_ for _ in ()).throw(ParseError("bills feature needs 20 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:largest|biggest|highest|maximum)\s+transfer\s+amount\s+(?:from|by|made\s+from)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: "f.tr_max_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("tr_max needs 60 minutes")),
    )

    # --- payee senders ----------------------------------------------------
    add(
        rf"\b(?:the\s+)?(?:number\s+of\s+)?(?:different|distinct|unique)\s+(?:accounts?|senders?|payers?)\s+(?:that\s+|who\s+)?(?:sent|paid)\s+(?:money\s+)?to\s+(?:this|the\s+same|the)\s+payee\s+{_W}",
        lambda m, c: _senders_keyword(int(m.group("w")), c),
    )

    # --- customer / device ------------------------------------------------
    add(
        rf"\b(?:the\s+)?(?:total|sum)\s+(?:amount\s+)?of\s+(?:the\s+)?(?:transfers?\s+and\s+logins?|logins?\s+and\s+transfers?)\s+(?:by|of|from)\s+(?:the\s+)?(?:same|this|their|the)\s+customer\s+{_W}",
        lambda m, c: "f.cust_amt_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("cust_amt needs 60 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+(?:transfers?\s+or\s+mfs\s+cash[-\s]?outs?|mfs\s+cash[-\s]?outs?\s+or\s+transfers?)\s+(?:from|on|made\s+from)\s+(?:the\s+)?(?:same|this|their|the)\s+device\s+(?:of\s+at\s+least\s+10000(?:\s*taka)?\s+)?{_W}",
        lambda m, c: "f.dev_big_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("dev_big needs 60 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+(?:failed\s+logins?|logins?\s+that\s+failed)\s+(?:from|on|made\s+from)\s+(?:the\s+)?(?:same|this|their|the)\s+device\s+{_W}",
        lambda m, c: "f.dev_fail_30m"
        if int(m.group("w")) == 30
        else (_ for _ in ()).throw(ParseError("dev_fail needs 30 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:number\s+of\s+)?(?:different|distinct|unique)\s+(?:customers?|people)\s+(?:who\s+)?(?:logged\s+in\s+or\s+transferred|transferred\s+or\s+logged\s+in)\s+(?:from|on|using)\s+(?:the\s+)?(?:same|this|their|the)\s+device\s+{_W}",
        lambda m, c: "f.dev_people_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("dev_people needs 60 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:number\s+of\s+)?(?:different|distinct|unique)\s+devices?\s+(?:that\s+)?(?:this\s+customer|the\s+customer)\s+(?:has\s+)?logged\s+in\s+(?:from|on|with)\s+{_W}",
        lambda m, c: "f.devices_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("devices needs 60 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+failed\s+logins?\s+(?:by|of|from)\s+(?:the\s+)?(?:same|this|their|the)\s+customer\s+{_W}",
        lambda m, c: _failed_logins_keyword(int(m.group("w"))),
    )

    # --- four-kind payment list variants ---------------------------------
    add(
        rf"\b(?:the\s+)?(?:number|count)\s+of\s+{_KINDS_LIST}\s+(?:made\s+)?(?:from|by|out\s+of|on)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: _out_count_keyword(int(m.group("w"))),
    )
    add(
        rf"\b(?:the\s+)?(?:total|sum)\s+(?:of\s+)?(?:the\s+)?(?:amount|value)?\s*(?:of\s+)?{_KINDS_LIST}\s+(?:made\s+)?(?:from|by|out\s+of)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: _out_sum_keyword(int(m.group("w")), c),
    )
    add(
        rf"\bhow\s+many\s+(?:different|distinct|unique)\s+(?:mfs\s+)?agents?(?:\s+ids?)?\s+(?:paid\s+(?:out\s+)?cash|paid\s+out)\s+(?:from|for|on)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: "f.agents_90m"
        if int(m.group("w")) == 90
        else (_ for _ in ()).throw(ParseError("agents feature needs 90 minutes")),
    )
    add(
        rf"\bhow\s+many\s+(?:different|distinct|unique)\s+(?:customers?|people)\s+(?:have\s+)?(?:logged\s+in\s+or\s+transferred|transferred\s+or\s+logged\s+in)\s+(?:from|on|using)\s+(?:the\s+)?(?:same|this|their|the)\s+device\s+{_W}",
        lambda m, c: "f.dev_people_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("dev_people needs 60 minutes")),
    )
    add(
        rf"\bhow\s+many\s+failed\s+logins?\s+(?:came\s+)?(?:from|on)\s+(?:the\s+)?(?:same|this|their|the)\s+device\s+{_W}",
        lambda m, c: "f.dev_fail_30m"
        if int(m.group("w")) == 30
        else (_ for _ in ()).throw(ParseError("dev_fail needs 30 minutes")),
    )

    # --- alternate wordings ----------------------------------------------
    add(
        rf"\bhow\s+many\s+(?:outgoing\s+)?(?:payments?|transactions?|debits?)\s+(?:has|had|did)\s+(?:the\s+|this\s+|their\s+)?account\s+(?:send|sent|make|made|do)\s+{_W}",
        lambda m, c: _out_count_keyword(int(m.group("w"))),
    )
    add(
        rf"\bhow\s+many\s+failed\s+logins?\s+(?:has|had|did)\s+(?:the\s+|this\s+|their\s+)?customer\s+(?:have|had|make|made)\s+{_W}",
        lambda m, c: _failed_logins_keyword(int(m.group("w"))),
    )
    add(
        rf"\bhow\s+many\s+mfs\s+cash[-\s]?outs?\s+(?:has|had|did)\s+(?:the\s+|this\s+|their\s+)?account\s+(?:make|made|do)\s+{_W}",
        lambda m, c: _cash_count_keyword(int(m.group("w"))),
    )
    add(
        rf"\bhow\s+many\s+bill\s+payments?\s+(?:has|had|did)\s+(?:the\s+|this\s+|their\s+)?account\s+(?:make|made|do)\s+{_W}",
        lambda m, c: "f.bills_20m"
        if int(m.group("w")) == 20
        else (_ for _ in ()).throw(ParseError("bills feature needs 20 minutes")),
    )
    add(
        rf"\bhow\s+many\s+card\s+payments?\s+(?:were\s+|are\s+)?(?:made\s+)?(?:with|on|using)\s+(?:the\s+)?(?:same|this|their|the)\s+card\s+{_W}",
        lambda m, c: _card_count_keyword(int(m.group("w"))),
    )
    add(
        rf"\b(?:the\s+)?(?:largest|biggest|highest|maximum)\s+(?:card\s+)?payment\s+(?:amount\s+)?(?:on|with|using)\s+(?:the\s+)?(?:same|this|their|the)\s+card\s+{_W}",
        lambda m, c: _card_max_keyword(int(m.group("w"))),
    )
    add(
        rf"\b(?:the\s+)?(?:largest|biggest|highest|maximum)\s+mfs\s+cash[-\s]?out\s+(?:amount\s+)?(?:from|by|on|of)\s+(?:the\s+)?(?:same|this|their|the)\s+account\s+{_W}",
        lambda m, c: "f.cash_max_45m"
        if int(m.group("w")) == 45
        else (_ for _ in ()).throw(ParseError("cash_max needs 45 minutes")),
    )
    add(
        rf"\b(?:the\s+)?(?:total\s+)?amount\s+(?:of\s+money\s+)?(?:that\s+)?(?:the\s+|this\s+|their\s+)?account\s+(?:has\s+)?sent\s+{_W}",
        lambda m, c: _out_sum_keyword(int(m.group("w")), c),
    )
    add(
        rf"\b(?:the\s+)?(?:total|sum)\s+(?:amount\s+)?of\s+(?:the\s+)?(?:this\s+)?customer'?s?\s+(?:transfers?\s+and\s+logins?|logins?\s+and\s+transfers?)\s+{_W}",
        lambda m, c: "f.cust_amt_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("cust_amt needs 60 minutes")),
    )
    add(
        rf"\bhow\s+many\s+(?:different|distinct|unique)\s+accounts?\s+(?:have\s+|has\s+)?(?:sent|paid)\s+(?:money\s+)?to\s+(?:this|the\s+same|the)\s+payee\s+{_W}",
        lambda m, c: _senders_keyword(int(m.group("w")), c),
    )
    add(
        rf"\bhow\s+many\s+(?:different|distinct|unique)\s+devices?\s+(?:has|had|did)\s+(?:the\s+|this\s+|their\s+)?customer\s+(?:log\s+in|logged\s+in|use|used)\s+(?:from|on)?\s*{_W}",
        lambda m, c: "f.devices_60m"
        if int(m.group("w")) == 60
        else (_ for _ in ()).throw(ParseError("devices needs 60 minutes")),
    )
    add(
        rf"\b(?:the\s+)?time\s+since\s+the\s+(?:customer'?s?\s+)?(?:latest\s+|last\s+|most\s+recent\s+)?(?P<kind>sim\s+swap|password\s+reset|device\s+change|successful\s+login|failed\s+login|login)\b",
        lambda m, c: _mins_since_keyword(m.group("kind")),
    )
    add(
        rf"\bthe\s+customer\s+last\s+(?P<kind>logged\s+in|failed\s+to\s+log\s+in|reset\s+the\s+password|changed\s+the\s+device|swapped\s+the\s+sim)\s+{_W}",
        lambda m, c: _mins_since_keyword(m.group("kind"), verb_form=True),
    )

    return entries


def _mins_since_keyword(kind: str, verb_form: bool = False) -> str:
    kind = " ".join(kind.lower().split())
    if "sim" in kind:
        return "f.mins_since_sim_swap"
    if "password" in kind or "reset" in kind:
        return "f.mins_since_reset"
    if "device" in kind:
        return "f.mins_since_device_change"
    if "fail" in kind:
        return "f.mins_since_fail"
    if "success" in kind:
        return "f.mins_since_login"
    if "log" in kind:
        return "f.mins_since_login"
    raise ParseError("unknown minutes-since milestone")


_FACT_PHRASES = _entries()


# ---------------------------------------------------------------------------
# leaf parsing
# ---------------------------------------------------------------------------
def _strip_connectors(text: str) -> str:
    return re.sub(r"^(?:and|or|that|the\s+fact\s+that|it\s+is|it's)\b\s*", "", text.strip(), flags=re.I)


def _candidate_leftovers(match: re.Match, text: str) -> list[str]:
    """Comparison text for a fact phrase.

    The desk names the fact first and compares after it (or, rarely, puts the
    comparison in front). Unparsed prose on the *other* side of the fact is a
    sign that this match is only a fragment of a larger condition, so it is
    rejected instead of silently swallowing the rest of the clause.
    """
    before = _strip_connectors(text[: match.start()].strip(" ,;:"))
    # "the number of days since ..." / "the total number of ..." name the same
    # fact as "days since ...": the count prefix is not extra prose.
    before = re.sub(
        r"^(?:the\s+)?(?:total\s+)?(?:number|count)\s+of\b\s*", "", before, flags=re.I
    )
    after = _strip_connectors(text[match.end() :].strip(" ,;:"))
    if before and after:
        return []
    if after:
        return [after]
    if before:
        return [before]
    return []


def _parse_leaf(text: str, clause: str) -> dict | None:
    for pattern, builder in _INLINE_CLAUSES:
        match = pattern.fullmatch(text)
        if match:
            try:
                node = builder(match, clause)
            except ParseError:
                continue
            if node and node.get("value") is not None or node and node.get("op") == "is_missing":
                return node
    for pattern, builder in _SPECIALS:
        match = pattern.fullmatch(text)
        if match:
            node = builder(match, clause)
            if node and (node.get("value") is not None or node.get("op") == "is_missing"):
                return node

    matches = []
    for pattern, builder in _FACT_PHRASES:
        for match in pattern.finditer(text):
            if match.end() > match.start():
                matches.append((match.end() - match.start(), match, builder))
    matches.sort(key=lambda item: (-item[0], item[1].start()))

    for _length, match, builder in matches:
        try:
            fact = builder(match, clause)
        except (ParseError, KeyError):
            continue
        for leftover in _candidate_leftovers(match, text):
            comparison = _parse_comparison(leftover)
            if comparison is None:
                continue
            op, value = comparison
            return _leaf(fact, op, value)

    # A typed comparison said after a named fact ("whether the payee is new
    # equals the number 1"): the fact keeps its keyword, the value keeps its
    # published JSON type.
    typed = _TYPED_EQUALS.fullmatch(text)
    if typed:
        subject = re.sub(r"^whether\s+", "", typed.group("subject").strip(), flags=re.I)
        comparison = _parse_comparison(typed.group("cmp"))
        if comparison is not None and comparison[0] == "eq":
            subject_node = _parse_leaf(subject, clause)
            if subject_node and "fact" in subject_node:
                return _leaf(subject_node["fact"], "eq", comparison[1])

    # Unknown keywords are not a compilation error: the table says anything it
    # does not define counts as a missing fact. Keep the phrase as the fact
    # name so it evaluates as missing instead of losing the whole rule. Only
    # do this for a single comparison, never for a compound clause.
    unknown = None if _has_compound_connector(text) else _UNKNOWN_LEAF.fullmatch(text)
    if unknown:
        comparison = _parse_comparison(unknown.group("cmp"))
        if comparison is not None:
            op, value = comparison
            fact = " ".join(unknown.group("fact").lower().split())
            return _leaf(fact, op, value)
    return None


# ---------------------------------------------------------------------------
# condition parsing
# ---------------------------------------------------------------------------
_ALL_PREFIX = re.compile(
    r"^(?:all\s+of\s+(?:these|them|the\s+following)|all\s+three\s+of\s+these|all\s+of\s+those)\s*:?\s*",
    re.I,
)
_ANY_PREFIX = re.compile(
    r"^(?:any\s+one\s+of\s+(?:these|them|the\s+following)|any\s+of\s+these|any\s+one\s+of\s+them|either\s+(?:one\s+)?of\s+(?:these|them)|either)\s*:?\s*",
    re.I,
)
_BOTH_PREFIX = re.compile(r"^both\s+", re.I)
_THINGS_PREFIX = re.compile(
    r"^(?:one|two|three|four|five|six|\d+)\s+things?(?:\s+(?:come|are)\s+together|\s+must\s+all\s+(?:hold|be\s+true))?\s*:?\s*",
    re.I,
)
_NOT_PREFIX = re.compile(
    r"^(?:it\s+is\s+not\s+the\s+case\s+that|it's\s+not\s+the\s+case\s+that)\s+",
    re.I,
)
_EMPTY_ALL = re.compile(
    r"^all\s+of\s+an\s+empty\s+list\s+of\s+conditions\s+are\s+met\s*,?\s*which\s+is\s+always\s+true$",
    re.I,
)
_EMPTY_ANY = re.compile(
    r"^any\s+(?:one\s+)?of\s+an\s+empty\s+list\s+of\s+conditions\s+(?:is\s+met\s*,?\s*)?which\s+is\s+never\s+true$",
    re.I,
)
_EMPTY_LIST_VALUES = re.compile(
    r"^(?:is\s+)?(?:one|any)\s+(?:one\s+)?of\s+an\s+empty\s+list\s+of\s+values?"
    r"\s*,?\s*(?:which\s+is\s+never\s+true)?$",
    re.I,
)


def _parse_children(text: str, depth: int) -> list[dict]:
    parts = _split_on_commas(text)
    if len(parts) <= 1:
        return [_parse_condition(text, depth + 1)]
    children = []
    for part in parts:
        children.append(_parse_condition(part, depth + 1))
    return children


_COMPARISON_CONTINUATIONS = re.compile(
    r"^(?:null|more|less|fewer|greater|above|below|equal|older|younger)\b", re.I
)


def _has_compound_connector(text: str) -> bool:
    if _top_level_spans(text, _AND_RE):
        return True
    for _start, end in _top_level_spans(text, _OR_RE):
        if not _COMPARISON_CONTINUATIONS.match(text[end:].strip()):
            return True
    return False


def _try_split(text: str, pattern: re.Pattern, combinator: str, depth: int):
    for start, end in reversed(_top_level_spans(text, pattern)):
        left = text[:start].strip(" ,;:")
        right = text[end:].strip(" ,;:")
        if not left or not right:
            continue
        if pattern is _OR_RE and _COMPARISON_CONTINUATIONS.match(right):
            # "missing or null", "X or more", "X or less": part of a leaf.
            continue
        try:
            left_node = _parse_condition(left, depth + 1)
            right_node = _parse_condition(right, depth + 1)
        except ParseError:
            continue
        return {combinator: [left_node, right_node]}
    return None


def _parse_condition(text: str, depth: int = 0) -> dict:
    if depth > 40:
        raise ParseError("condition too deep")
    text = _clean_condition(text)
    if not text:
        return {"all": []}

    if _EMPTY_ALL.match(text):
        return {"all": []}
    if _EMPTY_ANY.match(text):
        return {"any": []}
    if _EMPTY_LIST_VALUES.match(text):
        return {"any": []}

    match = _NOT_PREFIX.match(text)
    if match:
        inner = _parse_condition(text[match.end() :], depth + 1)
        return {"not": inner}

    match = _ALL_PREFIX.match(text)
    if match:
        children = _parse_children(text[match.end() :], depth)
        return children[0] if len(children) == 1 else {"all": children}

    match = _ANY_PREFIX.match(text)
    if match:
        children = _parse_children(text[match.end() :], depth)
        return children[0] if len(children) == 1 else {"any": children}

    match = _THINGS_PREFIX.match(text)
    if match:
        remainder = text[match.end() :]
        if remainder:
            children = _parse_children(remainder, depth)
            return children[0] if len(children) == 1 else {"all": children}

    match = _BOTH_PREFIX.match(text)
    if match:
        node = _try_split(text[match.end() :], _AND_RE, "all", depth)
        if node:
            return node

    leaf = _parse_leaf(text, text)
    if leaf:
        return leaf

    node = _try_split(text, _OR_RE, "any", depth)
    if node:
        return node

    node = _try_split(text, _AND_RE, "all", depth)
    if node:
        return node

    parts = _split_on_commas(text)
    if len(parts) > 1:
        children = []
        for part in parts:
            children.append(_parse_condition(part, depth + 1))
        return {"all": children}

    raise ParseError(f"cannot parse condition: {text!r}")


# ---------------------------------------------------------------------------
# ruleset compilation
# ---------------------------------------------------------------------------
_success_cache: dict[str, dict] = {}


def _cache_key(rule: dict) -> str:
    return f"{rule.get('id')}|{rule.get('priority')}|{rule.get('enabled')}|{rule.get('text')}"


def parse_rule_text(text: str):
    """Translate one English rule into (condition, outcome, stop)."""
    text = _normalise(text)
    if len(text) > MAX_TEXT_LENGTH:
        raise ParseError("rule text too long")
    decision, reason, freeze, stop, condition_text = _extract_outcome(text)
    when = _parse_condition(condition_text)
    outcome = RuleOutcome(decision=decision, reason=reason, freeze=freeze)
    validate_condition(when)
    validate_rule_outcome(outcome)
    return when, outcome, stop


def _build_rule(rule: dict, when: dict, outcome: RuleOutcome, stop: bool) -> CompiledRule:
    validate_condition(when)
    validate_rule_outcome(outcome)
    trial = CompiledRule(
        id=rule["id"],
        priority=rule["priority"],
        enabled=rule["enabled"],
        when=when,
        then=outcome,
        stop=bool(stop),
        source_text=rule.get("text", ""),
    )
    # Collect the facts this rule reads (imported lazily to avoid cycles).
    from .ast import collect_read_facts

    return CompiledRule(
        id=trial.id,
        priority=trial.priority,
        enabled=trial.enabled,
        when=trial.when,
        then=trial.then,
        stop=trial.stop,
        source_text=trial.source_text,
        read_facts=tuple(collect_read_facts(when)),
    )


def _never_rule(rule: dict) -> CompiledRule:
    # An empty `any` is false, so the rule never matches and the ruleset
    # default applies. This keeps the night running instead of failing the
    # whole ruleset over one unparsed sentence.
    from .ast import collect_read_facts

    when = {"any": []}
    return CompiledRule(
        id=rule["id"],
        priority=rule["priority"],
        enabled=rule["enabled"],
        when=when,
        then=RuleOutcome(decision="APPROVE", reason="NONE", freeze=False),
        stop=False,
        source_text=rule.get("text", ""),
        read_facts=tuple(collect_read_facts(when)),
    )


async def _translate_with_provider(rule: dict):
    from .llm import translate_rule

    return await translate_rule(rule)


async def compile_ruleset(
    ruleset: dict,
    *,
    strict: bool | None = None,
    session_id: str | None = None,
) -> CompiledRuleset:
    """Compile a complete ruleset. Only called for SESSION_START/RULES_UPDATE.

    A rule that cannot be translated is never silently dropped: it is compiled
    as never-matching, logged at ERROR with the COMPILATION_LIMITATION marker,
    and recorded in ``app.diagnostics`` (exposed by ``GET /diagnostics``).
    ``RULE_COMPILER_STRICT=true`` turns the limitation into 422 instead.
    """
    settings = get_settings()
    if strict is None:
        strict = settings.rule_compiler_strict

    compiled: list[CompiledRule] = []
    unparsed: list[tuple[dict, str]] = []
    provider_ok = 0

    for rule in ruleset["rules"]:
        key = _cache_key(rule)
        if key in _success_cache:
            cached = _success_cache[key]
            compiled.append(
                _build_rule(
                    rule,
                    cached["when"],
                    RuleOutcome(**cached["then"]),
                    cached["stop"],
                )
            )
            continue
        try:
            when, outcome, stop = parse_rule_text(rule["text"])
        except (ParseError, AstError, ValueError) as exc:
            unparsed.append((rule, str(exc)))
            continue
        record = {
            "when": when,
            "then": {
                "decision": outcome.decision,
                "reason": outcome.reason,
                "freeze": outcome.freeze,
            },
            "stop": stop,
        }
        _success_cache[key] = record
        compiled.append(_build_rule(rule, when, outcome, stop))

    for rule, reason in unparsed:
        logger.info(
            "deterministic parse failed for rule %s: %s", rule.get("id"), reason
        )
        translated = await _translate_with_provider(rule)
        if translated is not None:
            try:
                when, outcome, stop = translated
                validate_condition(when)
                validate_rule_outcome(outcome)
                compiled.append(_build_rule(rule, when, outcome, stop))
                provider_ok += 1
                logger.info("rule %s compiled by provider", rule.get("id"))
                continue
            except (AstError, ValueError) as exc:
                logger.warning(
                    "provider produced an invalid rule %s: %s", rule.get("id"), exc
                )
        if strict:
            raise CompilationError(
                f"rule {rule.get('id')} could not be compiled: {reason}"
            )
        logger.error(
            "COMPILATION_LIMITATION session=%s rule=%s reason=%s; the rule is "
            "compiled as never-matching (set RULE_COMPILER_STRICT=true to "
            "answer 422 instead)",
            session_id,
            rule.get("id"),
            reason,
        )
        diagnostics.record_limitation(session_id, rule.get("id"), reason)
        compiled.append(_never_rule(rule))

    diagnostics.record_ruleset(
        rules=len(ruleset["rules"]), provider_rules=provider_ok
    )

    return CompiledRuleset(
        version=ruleset["version"],
        default_decision=ruleset["default"]["decision"],
        default_reason=ruleset["default"]["reason"],
        rules=tuple(compiled),
    )
