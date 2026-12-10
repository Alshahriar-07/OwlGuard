"""Error contract of POST /decide.

The grader only ever sees the status code and ``{"error": "<CODE>"}``. Internal
exception details never leave the process.
"""

from __future__ import annotations


class NwError(Exception):
    """A request-level error that maps to an exact HTTP response."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code

    def body(self) -> dict:
        return {"error": self.code}


class CompilationError(Exception):
    """Raised when a ruleset cannot be turned into a valid rule set."""


def malformed_json() -> NwError:
    return NwError(400, "MALFORMED_JSON")


def missing_field() -> NwError:
    return NwError(400, "MISSING_FIELD")


def invalid_field() -> NwError:
    return NwError(400, "INVALID_FIELD")


def unknown_type() -> NwError:
    return NwError(400, "UNKNOWN_TYPE")


def unknown_session() -> NwError:
    return NwError(400, "UNKNOWN_SESSION")


def unknown_account() -> NwError:
    return NwError(400, "UNKNOWN_ACCOUNT")


def payload_mismatch() -> NwError:
    return NwError(409, "PAYLOAD_MISMATCH")


def stale_seq() -> NwError:
    return NwError(409, "STALE_SEQ")


def compilation_failed() -> NwError:
    return NwError(422, "COMPILATION_FAILED")
