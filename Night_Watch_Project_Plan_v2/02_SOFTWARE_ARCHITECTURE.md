# OWLGUARD — How the Software Actually Works

This is the architecture of the implementation in this repository, not a
proposal. It was rewritten after the production audit. Official requirements
are marked **[official]**; choices the PDFs do not define are marked
**[assumption]**.

## 1. Runtime overview

OwlGuard is a single-process, stateful HTTP decision engine. Each request
belongs to a simulated night identified by `session_id`. There are two paths:

- **Control path** — `SESSION_START` / `RULES_UPDATE` compile English rule
  text into a validated AST. The deterministic compiler is the primary path;
  an optional OpenAI-compatible provider is consulted only for text the
  deterministic compiler could not parse.
- **Event path** — every other event is handled by deterministic Python.
  No model or compiler is consulted while processing transactions; a test
  asserts this.

```text
                     CONTROL PATH (ruleset arrival only)
SESSION_START / RULES_UPDATE
        |
        v
deterministic English compiler  --(unparsed)-->  optional provider (6 s max)
        |                                             |
        v                                             v
   AST validation (operators, types, depth, enums) <--+
        |
        v
live CompiledRuleset + read-fact list (+ diagnostics on any limitation)

                     EVENT PATH (every /decide)
POST /decide -> body cap -> JSON -> validation -> session registry
        |
        v
per-session sequencer (order, gap, duplicates, response cache)
        |
        v
ordered processor -> non-money ACK / money pipeline -> ledger -> stored response
```

## 2. Module responsibilities

| Module | Responsibility |
|---|---|
| `app/main.py` | Routes, body cap, lifespan worker warning, `/diagnostics` |
| `app/config.py` | Env + optional `.env`; clamps the compiler timeout to ≤ 6 s |
| `app/constants.py` | Event types, enums, money-in/out sets, keyword spellings |
| `app/diagnostics.py` | Process-wide counters for compiled rules and limitations |
| `app/errors.py` | `NwError(status, code)` with the exact codes |
| `app/validation.py` | Envelope, per-type required fields, nested blocks, accounts |
| `app/session.py` | `SessionRegistry`, `initialize_session` |
| `app/state.py` | `SessionState`, `Account`, `Hold`, `HistoryEvent` |
| `app/sequencer.py` | Fingerprints, buffering, gap reaper, response cache |
| `app/processing.py` | Pipeline, verdicts, freeze, capacity, explanation |
| `app/features.py` | Built-in facts and the 49-spelling feature engine |
| `app/rules/ast.py` | `validate_condition`, depth ≤ 5, read-fact collection |
| `app/rules/engine.py` | Deterministic operators, `MISSING`, strict types |
| `app/rules/combine.py` | Multi-rule aggregation (documented assumption) |
| `app/rules/compiler.py` | Outcome extraction, condition grammar, lexicon, cache |
| `app/rules/llm.py` | Optional provider call, 6 s `asyncio.wait_for`, no retries |
| `scripts/night0_replay.py` | Wave-aware replay and full-body diff report |
| `scripts/audit_benchmark.py` | Reproducible latency/memory measurements |

## 3. Request lifecycle

1. `main.decide` checks `Content-Length` and the actual body against
   `MAX_BODY_BYTES` (5 MiB default), then parses JSON. Failure →
   `400 MALFORMED_JSON` (also for non-object JSON and pathological nesting).
2. `validation.validate_event` returns the event type or raises the exact 400:
   `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`.
3. `SESSION_START` uses `registry.obtain_start`, which creates the session and
   copies config/accounts under the registry lock. Other events look the
   session up → `UNKNOWN_SESSION`.
4. `validate_accounts` checks the money-event account and the INTERNAL
   counterparty → `UNKNOWN_ACCOUNT`.
5. `sequencer.submit` returns `(status, body)` or raises the 409s.
6. Internal failures are logged with the stack trace server-side and return
   `500 {"error":"INTERNAL_ERROR"}` without details.

## 4. Session state and registry

`SessionState` owns: `session_id`, night start/end, `accounts`, `rounded`
sequence state (`next_seq`, `pending`, `responses`, `fingerprints`,
`abandoned`), `history` (processed events in seq order), `holds`,
`frozen`, `fraudsters`, `hold_usage`, `rules`/defaults/`facts_read`,
`gap_timeout_ms`, and `ended`.

Registry creation is serialised with one `asyncio.Lock`; after creation, only
that session's own lock is used, so different nights never block each other.
Nothing is shared between sessions.

## 5. Sequencer and idempotency **[official]**

State per session: `next_seq`, `pending[seq] → Future`, `responses[seq]`,
`fingerprints[seq]`, `abandoned`.

- **Fingerprint**: canonical JSON of the event with `received_at` removed and
  keys sorted. Everything else, including `ts`, is compared.
- `seq < next_seq`:
  - known fingerprint → return the stored response (including 422);
  - otherwise → `409 PAYLOAD_MISMATCH` if the seq was stored, else
    `409 STALE_SEQ` (abandoned slot).
- `seq > next_seq`: register a pending future and ensure the background reaper
  is running. A hole that persists for `gap_timeout_ms` abandons the slot
  (`next_seq += 1`) and drains any buffered events that are now consecutive.
- `seq == next_seq`: process immediately, then drain consecutive pending
  events. Processing happens while holding the session lock.
- A concurrent duplicate of a pending seq awaits the same future; a concurrent
  *different* payload for a pending seq is rejected with `PAYLOAD_MISMATCH`.
- Invalid events never reach the sequencer. A 422 consumes the seq and is
  stored like any response.

The first response for a seq is produced exactly once; duplicates never touch
the ledger.

## 6. Validation and the error contract **[official]**

`400 MALFORMED_JSON` — unparseable body, non-object JSON, oversized body.
`400 MISSING_FIELD` — required key absent or null (except
`counterparty.first_seen`, which may be null by design).
`400 INVALID_FIELD` — wrong type, non-positive/non-integer amount, unknown
rail, malformed timestamp, invalid nested block, non-positive `ref_seq`.
`400 UNKNOWN_TYPE` — unknown event `type`.
`400 UNKNOWN_SESSION` / `400 UNKNOWN_ACCOUNT`.
`409 PAYLOAD_MISMATCH` / `409 STALE_SEQ`.
`422 COMPILATION_FAILED` (strict mode only).
Errors are always exactly `{"error": CODE}`. Extra request fields are ignored.

## 7. Ruleset compilation

Input: `{version, default{decision,reason}, rules[{id,priority,enabled,text}]}`.

Deterministic compiler (`compiler.py`):

1. Normalise, strip the shared preamble ("If", …), extract the outcome
   (decision, reason, freeze, stop) from the outcome words in §1.7.
2. Split the condition with a bounded grammar: `not` prefix, `both … and`,
   `either … or`, `all of these:`, `any one of these:`, "N things come
   together:", comma lists, empty groups/lists. Splitting is aware of quoted
   strings and comparison continuations ("or more", "or less", "or null").
3. Match leaves against ~120 phrase patterns covering every keyword spelling
   and convention form, then a comparison grammar (eq/neq/gt/gte/lt/lte/in/
   not_in/contains_any/is_missing, typed values, enum words, "N minutes ago").
4. Unknown single comparisons are preserved as an unknown fact name and
   evaluate as missing — the rule language explicitly allows undefined
   keywords. Unknown text that cannot even be parsed as a comparison raises
   `ParseError`.
5. Results are validated (`ast.validate_condition`, `validate_rule_outcome`)
   and cached by `(id, priority, enabled, text)`.

Unparsed text: if a provider is configured, `llm.py` asks it once with a JSON
contract, temperature 0 and a hard 6 s `asyncio.wait_for`; the answer goes
through the same validator. In **strict mode** a still-unparsed rule raises
`CompilationError` → `422 COMPILATION_FAILED`. In the default mode it becomes
a never-matching rule (`{"any": []}`), is logged at ERROR with the
`COMPILATION_LIMITATION` marker, and is counted by `/diagnostics`. It is never
silently dropped. **[assumption: default mode deviates from §1.8, documented]**

## 8. AST validation and evaluation

`validate_condition` enforces group shape (`all`/`any`/`not`, exactly one key),
leaf shape (`fact`, `op`, `value`), the operator set, integer values for
numeric operators, arrays for `in`/`not_in`, string arrays for `contains_any`,
scalars for `eq`/`neq`, and depth ≤ 5. `validate_rule_outcome` enforces the
decision/reason enums and boolean `freeze`/`stop`.

Evaluator (`engine.py`), **[official]** semantics:

- missing fact → every comparison false except `is_missing`; `not` inverts;
- types are strict: booleans are not numbers, strings are not coerced;
- `eq`/`neq` are exact (case-sensitive for strings);
- numeric operators require both sides to be integers;
- `in`/`not_in` use JSON equality; `not_in` is false when the fact is missing;
- `contains_any`: NFC normalise + lowercase both sides, substring test;
- empty `all` is true, empty `any` is false.

## 9. Combining several matches **[assumption]**

**Not specified by the official documents.** The Problem Statement §8.2 says
only that `reason_codes` come "from the matched rules", that order matters,
and that `matched_rules` is in evaluation order. It does not define
combination. OwlGuard therefore implements the interpretation documented in
`01_PROJECT_PLAN.md` §3, isolated in `app/rules/combine.py`:

```python
for rule in enabled_rules_in_order:
    if not matches(rule): continue
    matched_ids.append(rule.id)
    reasons.append(rule.then.reason)      # every match contributes
    decision, reason = rule.then.decision, rule.then.reason  # last match wins
    if rule.stop: break                    # included, then evaluation ends
if not matched_ids: decision, reasons = default.decision, [default.reason]
```

Tests in `tests/test_aggregation.py` pin this behaviour, including the stop and
no-match cases. If an official clarification ever appears, only this module
changes.

## 10. Features, history and `facts` **[official]**

`features.py` defines each of the 39 keyword-table features with: event types,
key path, window (minutes or whole history), current-event inclusion, metric
(count / distinct / sum / max / latest / minutes-since), value path and any
amount/success/new-payee condition. The 49 official spellings (`out_count_*`,
`out_sum_*`, `failed_logins_*`, both `card_max_*`) map into those definitions.

History is every valid, non-duplicate, processed event in seq order. Each
feature:

1. keeps only history events of its types that satisfy their extra condition
   and have a value at the key;
2. keeps only events whose key equals the current event's key (typed
   comparison, so `1` and `true` differ);
3. applies the window `[t−W, t]` (both ends included);
4. adds the current event only where the feature says so;
5. returns the metric's empty value: `0` for count/distinct/sum, missing for
   max/latest/minutes-since.

If the current event has no value at the feature's key, the feature is
missing — this also makes card features missing on non-card events, which is
the literal reading of Rule Language §1.6 item 5 and is covered by tests.

`facts` is built from the live ruleset's enabled non-`event.*` reads in
`(priority, id)` order, deduplicated; each value is computed for this event and
emitted as `null` when missing. Money-in and pipeline short-circuits return
`{}`. `explanation` is a deterministic human-readable string; it is not an
input to any decision.

## 11. Decision pipeline and ledger **[official]**

Order for a valid new money event:

1. money-in → credit, `APPROVE ["NONE"]`, no rules;
2. frozen → `DECLINE ["ACCOUNT_FROZEN"]`;
3. `available < amount` → `DECLINE ["INSUFFICIENT_FUNDS"]`;
4. rule engine;
5. final HOLD over this Dhaka hour's capacity → `APPROVE
   ["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules` unchanged;
6. final DECLINE with a matched DECLINE `freeze:true` rule → freeze + FREEZE
   action;
7. apply the money effect, set `balance_after`, store the response.

| Decision | Effect |
|---|---|
| APPROVE | debit; for INTERNAL, credit the receiver |
| HOLD | reserve (available drops); receiver credited only on LEGIT |
| DECLINE | none |

Verdicts: `LEGIT` captures the reservation (and credits an INTERNAL receiver);
`FRAUD` releases it and marks the transfer's payee as a fraudster for the
session. Holds are keyed by the event's `seq`; only final HOLDs consume the
per-hour capacity, and capacity is never refunded.

## 12. Concurrency

One `asyncio.Lock` per session protects the sequencer state and the pipeline,
including the compile call for a ruleset event. That makes same-session
operations atomic and blocks only that night. A background reaper task per
session with a gap waits on an `asyncio.Event`; it is cancelled naturally when
no pending events remain and cannot leave a lost wake-up (verified by review of
the lock/wake ordering and by the stress tests).

Measured: 30 concurrent `/decide` requests (same session and account) complete
in ≈16 ms in-process with exact ledger results; 500 sequential events show
p50 ≈1.2 ms and p95 ≈2.3 ms per request. See `PRODUCTION_AUDIT.md` §Performance.

## 13. Failure handling

- Provider timeout/failure → fall back to the deterministic result or the
  logged never-matching rule; never guess a rule.
- Invalid event → exact 400, no state change, no seq consumed.
- Compilation failure in strict mode → 422, seq consumed, duplicate returns
  the same 422; failed start leaves config/accounts with no active rules and
  the ruleset default; failed update keeps the previous ruleset.
- Missing sequence → gap timeout, abandonment, later stale copies rejected.
- Restart → all sessions are lost. Later events answer `UNKNOWN_SESSION`; a new
  `SESSION_START` recreates the night at its opening balances. This is why the
  deployment must be a single, stable process.
- Internal error → logged with a traceback server-side, `500
  {"error":"INTERNAL_ERROR"}` to the client.

## 14. Observability

`GET /diagnostics` (outside the graded contract) returns counters only:
`service`, `sessions`, `uptime_seconds`, `rulesets_compiled`, `rules_compiled`,
`provider_translations`, `compile_limitations`, `recent_limitations[]`
(session id, rule id, reason). No configuration, accounts or event payloads.

Logs use the `owlguard.*` namespaces. Compilation limitations are ERROR with a
stable marker; capacity exhaustion, freezes, unhandled errors and
multi-worker warnings are logged. API keys and request headers are never
logged; `httpx`/`httpcore` logging is pinned to WARNING.

## 15. Performance (measured on the development host)

| Measurement | Result |
|---|---|
| Cold compile, 10 rules | 3.34 ms mean, 3.87 ms p95 |
| 500-event night, per request | p50 1.24 ms, p95 2.30 ms, max 4.40 ms |
| 30 concurrent requests | 15.9 ms wall, all 200 |
| Retained memory | ≈106 KiB per 20-event session (≈5 KiB/event) |

No optimization was applied: the profile shows the cost is the expected
O(R·F·H) rule/feature scan, which is far below the 8 s budget at realistic
sizes. History scanning is intentionally not indexed until a measurement
requires it.

## 16. Known limitations

- In-memory state, no eviction: memory grows with completed nights (≈1 MiB per
  200-event night). The `sessions` counter is the growth signal; sizing is
  documented in the deployment document.
- The deterministic compiler is broad but finite; out-of-convention phrasing
  relies on the optional provider or becomes a logged never-matching rule.
- `/diagnostics` is public and unauthenticated by design; it exposes counters
  only.
- Deployment is not performed in this workspace.
