"""Process-wide audit counters for rule compilation.

OwlGuard never silently drops a rule. When the deterministic compiler cannot
translate a rule and no provider is configured (or the provider also fails),
the rule is compiled as never-matching *and* the limitation is:

* logged at ERROR with the stable ``COMPILATION_LIMITATION`` marker, and
* recorded here, then exposed by ``GET /diagnostics`` as aggregates.

The endpoint carries no event payloads and no configuration, only counts and
the rule ids/reasons of recent limitations. Counters are process-local and
reset on restart, like the night state itself.
"""

from __future__ import annotations

import threading
import time
from collections import deque


class Diagnostics:
    def __init__(self, max_limitations: int = 25) -> None:
        self._lock = threading.Lock()
        self._started_at = time.time()
        self.rules_compiled = 0
        self.rulesets_compiled = 0
        self.provider_translations = 0
        self.compile_limitations = 0
        self._limitations: deque[dict] = deque(maxlen=max_limitations)

    def record_ruleset(self, rules: int, provider_rules: int = 0) -> None:
        with self._lock:
            self.rulesets_compiled += 1
            self.rules_compiled += rules
            self.provider_translations += provider_rules

    def record_limitation(
        self, session_id: str | None, rule_id: str | None, reason: str
    ) -> None:
        with self._lock:
            self.compile_limitations += 1
            self._limitations.append(
                {
                    "session_id": session_id,
                    "rule_id": rule_id,
                    "reason": reason[:300],
                }
            )

    def snapshot(self, sessions: int) -> dict:
        with self._lock:
            return {
                "service": "OwlGuard",
                "sessions": sessions,
                "uptime_seconds": round(time.time() - self._started_at, 1),
                "rulesets_compiled": self.rulesets_compiled,
                "rules_compiled": self.rules_compiled,
                "provider_translations": self.provider_translations,
                "compile_limitations": self.compile_limitations,
                "recent_limitations": list(self._limitations),
            }

    def reset(self) -> None:
        """Test helper: start from empty counters."""
        with self._lock:
            self._started_at = time.time()
            self.rules_compiled = 0
            self.rulesets_compiled = 0
            self.provider_translations = 0
            self.compile_limitations = 0
            self._limitations.clear()


diagnostics = Diagnostics()
