"""Optional LLM rule translator.

The model is asked only to translate one English rule into the documented
structure; it never decides a transaction. This module is used only when the
deterministic compiler cannot parse a text AND the environment configures an
OpenAI-compatible provider (RULE_COMPILER_API_KEY / _BASE_URL / _MODEL).

Hard requirements from the plan:
* total budget of 6 seconds, no unbounded retries;
* temperature 0, JSON-only answer;
* output is validated by the AST validator before use;
* keys are never logged.
"""

from __future__ import annotations

import json
import logging

from ..config import get_settings
from .ast import AstError, RuleOutcome, validate_condition, validate_rule_outcome

logger = logging.getLogger("owlguard.compiler.llm")

SYSTEM_PROMPT = """You translate one bank fraud rule written in English into a JSON condition AST.
Output JSON only. Never explain. Never decide a transaction.

AST grammar:
  condition := {"fact": keyword, "op": operator, "value": value}
             | {"all": [condition, ...]}
             | {"any": [condition, ...]}
             | {"not": condition}
  rule := {"when": condition,
           "then": {"decision": "APPROVE"|"HOLD"|"DECLINE",
                    "reason": "ACCOUNT_TAKEOVER"|"MULE_ACTIVITY"|"SOCIAL_ENGINEERING_SCAM"|"CARD_TESTING"|"DORMANT_REACTIVATION"|"NONE",
                    "freeze": true|false},
           "stop": true|false}
Operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.
The fact keyword must be exactly one of: event.<path>, the built-in facts, or f.<feature>.
Use the published keyword table. Missing facts evaluate as false; unknown keywords stay unknown.
Depth at most 5. Numbers are whole Taka / whole minutes. Strings are exact.
"stop" is true only when the text says not to check further rules.
"freeze" is true only when the text says to freeze the account.
Answer with the rule object only."""


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        lines = [line for line in text.splitlines() if not line.startswith("```")]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("no JSON object in provider answer")
    return json.loads(text[start : end + 1])


async def translate_rule(rule: dict):
    """Return (when, outcome, stop) or None when no provider is available."""
    settings = get_settings()
    if not settings.llm_available:
        return None

    import asyncio

    import httpx

    base_url = settings.rule_compiler_base_url.rstrip("/")
    url = base_url
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"

    payload = {
        "model": settings.rule_compiler_model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {"rule_id": rule.get("id"), "text": rule.get("text")},
                    ensure_ascii=False,
                ),
            },
        ],
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {settings.rule_compiler_api_key}",
        "Content-Type": "application/json",
    }

    async def _call():
        async with httpx.AsyncClient(timeout=settings.rule_compiler_timeout_seconds) as client:
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            return response.json()

    try:
        data = await asyncio.wait_for(
            _call(), timeout=settings.rule_compiler_timeout_seconds
        )
    except Exception as exc:  # provider/network/timeout: no retry
        logger.warning("provider translation failed: %s", type(exc).__name__)
        return None

    try:
        content = data["choices"][0]["message"]["content"]
        body = _extract_json(content)
        when = body["when"]
        then = body["then"]
        validate_condition(when)
        outcome = RuleOutcome(
            decision=then["decision"],
            reason=then["reason"],
            freeze=bool(then.get("freeze", False)),
        )
        validate_rule_outcome(outcome)
        stop = bool(body.get("stop", False))
        return when, outcome, stop
    except (KeyError, TypeError, ValueError, AstError, json.JSONDecodeError) as exc:
        logger.warning("provider answer was not a valid rule: %s", type(exc).__name__)
        return None
