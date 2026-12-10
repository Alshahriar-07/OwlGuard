# OwlGuard — Architecture

> How the service is put together, how a request flows, and exactly what state exists where.

**Last updated:** 2026-12-10

**Related:** [API Reference](API_REFERENCE.md) · [Rule Engine](RULE_ENGINE.md) · [Tech Stack and Operations](TECH_STACK_AND_OPERATIONS.md) · [Project Overview](PROJECT_OVERVIEW.md)

---

## 1. Architectural style

OwlGuard is a single-process, in-memory, asynchronous HTTP service:

- **One ASGI application** (`app.main:app`) built with FastAPI.
- **No database, queue, cache, worker or external service** is required to run it (`README.md`, `requirements.txt`).
- **One worker** is mandatory. Sessions live in Python memory; more than one worker process would split a night across processes. The deployment files pin one worker, and `app/main.py` logs a warning when `WEB_CONCURRENCY > 1`.
- **Per-session serialisation**: one `asyncio.Lock` per `SessionState` (`app/state.py`) ensures ordered processing of that night only. Different sessions proceed independently.
- **Optional outbound HTTP** only for the rule-translation fallback (`app/rules/llm.py`).

---

## 2. Components and responsibilities

| Component | File | Responsibility |
|---|---|---|
| HTTP surface | `app/main.py` | Routes, body-size cap, JSON parsing, session lookup, error mapping, lifespan warning, `/diagnostics` and `/` |
| Configuration | `app/config.py` | Environment variables, optional `.env` loading, immutable `Settings`, logging setup |
| Shared contract constants | `app/constants.py` | Event types, enums, reason codes, 49 feature keywords, built-in facts, outgoing event set |
| Error contract | `app/errors.py` | `NwError` with exact HTTP status and error code; `CompilationError` |
| Request validation | `app/validation.py` | Envelope, per-event fields, nested blocks, timestamps, amounts, ruleset structure, account membership |
| Session registry and initialisation | `app/session.py` | Maps `session_id` to `SessionState`; creates accounts and night configuration from `SESSION_START` |
| Session state objects | `app/state.py` | `Account`, `Hold`, `HistoryEvent`, `StoredResponse`, `PendingEvent`, `SessionState` |
| Sequencer | `app/sequencer.py` | Per-session lock, `seq` ordering, buffering, gap timeout, duplicates, response cache, fingerprints |
| Decision pipeline | `app/processing.py` | Event dispatch, money-in credit, frozen/funds checks, rule evaluation, hold capacity, freeze, ledger effects, verdict handling |
| Feature and fact engine | `app/features.py` | Built-in facts, all 49 keyword-table features, `FactContext` cache |
| AST model and validation | `app/rules/ast.py` | `CompiledRule`, `CompiledRuleset`, `RuleOutcome`, operators, depth limit, fact collection |
| English compiler | `app/rules/compiler.py` | Deterministic text → outcome + condition + stop; optional provider fallback; ruleset compilation |
| Evaluator | `app/rules/engine.py` | `evaluate_condition`, strict operators, missing/type semantics |
| Aggregation | `app/rules/combine.py` | Turns multiple matching rules into one decision/reason list (documented assumption) |
| Optional LLM translator | `app/rules/llm.py` | One-rule translation against an OpenAI-compatible endpoint; AST-validated |
| Diagnostics | `app/diagnostics.py` | Process-local compilation counters and recent limitations |

---

## 3. Component diagram

```mermaid
flowchart LR
    Client["Grader / HTTP client"] --> API["app/main.py<br/>FastAPI routes"]
    API --> Validation["app/validation.py<br/>request validation"]
    API --> Registry["app/session.py<br/>SessionRegistry"]
    Registry --> State["app/state.py<br/>SessionState"]
    API --> Sequencer["app/sequencer.py<br/>ordering + idempotency"]
    Sequencer --> Pipeline["app/processing.py<br/>decision pipeline"]
    Pipeline --> Features["app/features.py<br/>facts + features"]
    Pipeline --> Evaluator["app/rules/engine.py<br/>deterministic evaluator"]
    Pipeline --> Combine["app/rules/combine.py<br/>multi-rule outcome"]
    Pipeline --> State
    Pipeline --> Compiler["app/rules/compiler.py<br/>English to AST"]
    Compiler --> AST["app/rules/ast.py<br/>validation + model"]
    Compiler -.->|optional fallback| LLM["app/rules/llm.py<br/>provider translator"]
    API --> Diagnostics["app/diagnostics.py<br/>counters"]
    Config["app/config.py<br/>environment"] --- API
    Config --- Compiler
    Config --- Pipeline
```

---

## 4. Request flow: `POST /decide`

The route stays thin. Parsing, validation, sequencing and processing are separate modules; internal exceptions are logged and never returned to the client (`app/main.py`).

```mermaid
sequenceDiagram
    participant C as Client
    participant R as main.decide
    participant V as validation.py
    participant G as SessionRegistry
    participant S as sequencer.submit
    participant P as processing.process_event
    participant E as rules/engine.py

    C->>R: POST /decide (JSON event)
    R->>R: check content-length and body size
    R->>R: json.loads + object check
    R->>V: validate_event(payload)
    alt type == SESSION_START
        R->>G: obtain_start(payload)
        G->>G: create SessionState + initialize_session
    else any other type
        R->>G: get(session_id)
        G-->>R: session or None
        R->>R: None -> 400 UNKNOWN_SESSION
    end
    R->>V: validate_accounts(payload, type, session.accounts)
    R->>S: submit(session, payload)
    S->>S: fingerprint + buffer under seq
    alt seq already answered
        S-->>R: stored response (or 409 PAYLOAD_MISMATCH)
    else seq abandoned or older than next_seq
        S-->>R: 409 STALE_SEQ
    else next expected seq
        S->>P: process_event(session, event, seq)
        P->>P: money-in / frozen / funds
        P->>E: evaluate_condition per enabled rule
        E-->>P: true or false per rule
        P->>P: combine, capacity, freeze, ledger
        P-->>S: (status, body)
        S->>S: cache response + fingerprint + history
        S-->>R: (status, body)
    end
    R-->>C: JSONResponse(status, body)
```

### What the route does, in order

1. If a `Content-Length` header exists and exceeds `MAX_BODY_BYTES`, return `400 MALFORMED_JSON` before reading the body.
2. Read the body; reject it if larger than the cap.
3. Parse JSON; reject invalid JSON, invalid UTF-8, pathological nesting (`RecursionError`) and non-object bodies as `400 MALFORMED_JSON`.
4. `validate_event` returns the event type or raises an `NwError` (`app/validation.py`).
5. For `SESSION_START`, `registry.obtain_start` creates or returns the session. For any other type, `registry.get` must find it or the answer is `400 UNKNOWN_SESSION`. Note that the session exists before its ruleset is compiled; compilation happens in sequence order.
6. `validate_accounts` enforces `UNKNOWN_ACCOUNT` for money events and for the counterparty of an `INTERNAL` transfer.
7. `submit` handles ordering and idempotency; `process_event` produces the response.
8. Any unexpected exception is logged with session and seq and answered as `500 INTERNAL_ERROR`; no stack trace or internal detail is returned (`app/main.py`, `tests/test_security.py`).

### Where errors come from

| Error | Raised in | Condition |
|---|---|---|
| `MALFORMED_JSON` | `app/main.py` | Oversized body, invalid JSON, non-object JSON, invalid UTF-8, deep recursion |
| `MISSING_FIELD` | `app/validation.py` | Required field absent or null |
| `INVALID_FIELD` | `app/validation.py` | Wrong type, bad timestamp, non-positive amount, unknown enum value |
| `UNKNOWN_TYPE` | `app/validation.py` | `type` not in the 15 event types |
| `UNKNOWN_SESSION` | `app/main.py` | No `SESSION_START` for that `session_id` |
| `UNKNOWN_ACCOUNT` | `app/validation.py` | Money account (or INTERNAL counterparty) absent from config |
| `PAYLOAD_MISMATCH` | `app/sequencer.py` | Same `seq`, different canonical payload |
| `STALE_SEQ` | `app/sequencer.py` | Seq already abandoned, or below `next_seq` |
| `COMPILATION_FAILED` | `app/sequencer.py` / `app/processing.py` | Strict mode: ruleset cannot be compiled; consumes the seq |

---

## 5. State model

### What state exists

`SessionState` in `app/state.py` holds everything for one night:

| Group | Fields | Meaning |
|---|---|---|
| Night configuration | `night_start`, `night_end`, `gap_timeout_ms`, `hold_capacity_per_hour` | From `SESSION_START.config` |
| Accounts | `accounts: dict[str, Account]` | `opening_balance` and mutable `available` per `account_id` |
| Bank state | `frozen`, `fraudsters`, `holds`, `hold_usage` | Frozen accounts, confirmed-fraud payees, holds by seq, HOLDs used per Dhaka hour |
| History | `history: list[HistoryEvent]`, `history_by_seq` | Every valid, non-duplicate processed event, in seq order |
| Rules | `rules`, `default_decision`, `default_reason`, `facts_read` | Live compiled ruleset and the non-`event.*` facts it reads |
| Sequencing | `next_seq`, `pending`, `abandoned`, `responses`, `fingerprints`, `hole_seq`, `hole_deadline` | Ordering, buffering, stale detection, duplicate replay |
| Concurrency primitives | `lock`, `wake`, `reaper` | Per-session serialisation and gap timeout machinery |
| Dynamic attributes | `initialized` | Set by `initialize_session` |

Mutable banking objects:

- `Account(account_id, customer_id, opening_balance, available)`.
- `Hold(seq, account_id, amount, receiver_account_id, status, event_type, hour_key)` with `status` in `OPEN | CAPTURED | RELEASED`.
- `HistoryEvent(seq, event, ts)`.
- `StoredResponse(status, body)` — the exact response replayed for duplicates.
- `PendingEvent(seq, event, fingerprint, future)`.

### Where it lives

- One module-level `SessionRegistry` in `app/main.py` (`registry = SessionRegistry()`).
- `SessionRegistry._sessions: dict[str, SessionState]` in `app/session.py`.
- No file, database, Redis or other external store is used. `/diagnostics` reports `sessions` as the number of registry entries.
- Compilation counters live in a module-level `Diagnostics` instance in `app/diagnostics.py`.
- The compiled-rule cache `_success_cache` lives in `app/rules/compiler.py` and is process-local.

### How sessions are isolated

- The registry key is the client-supplied `session_id`.
- Every balance, hold, freeze, fraudster, history, rule, sequence and response cache entry is stored inside that session's `SessionState`.
- Creation is serialised by the registry lock (`SessionRegistry.obtain_start`).
- Processing is serialised by the per-session `asyncio.Lock`; there is no global processing lock.
- There is **no authenticated ownership** of a session: any caller who knows or guesses a `session_id` can post events to it. Isolation is a data-structure property, not an authorization boundary. See [Security](SECURITY_AND_RISKS.md).

### What is lost on restart

Everything. On process exit:

- all sessions, balances, holds, freezes, fraudster marks and histories;
- all response caches, so duplicate replay after a restart is impossible;
- all compilation diagnostics;
- the compiled-rule cache.

A restart mid-night makes every later event for that night answer `400 UNKNOWN_SESSION`. A new `SESSION_START` with the same `session_id` starts from the new config's opening balances, not from the previous night's state (`README.md`). There is no recovery path in the code.

### Retention

Sessions are never evicted, including on `SESSION_END`. `process_event` returns a plain ACK for `SESSION_END` and does not delete state or free memory (`app/processing.py`). Memory therefore grows with the number of nights served; the measured estimate in `PRODUCTION_AUDIT.md` is roughly 5 KiB per event, but that number is an old measurement and should be re-run before sizing anything. The `sessions` counter is the only growth signal.

---

## 6. Event lifecycle: startup to `SESSION_END`

### Startup

1. `configure_logging()` runs at import (`app/main.py`) using `LOG_LEVEL` (`app/config.py`). HTTP client libraries are pinned to WARNING so headers are not logged.
2. FastAPI starts; the lifespan hook logs the version and the single-process warning, and warns if `WEB_CONCURRENCY > 1`.
3. The registry is empty. `/health` is ready immediately; no external dependency is checked because there is none.
4. No rules exist for any session until a `SESSION_START` is processed.

### `SESSION_START` (seq 1)

1. The route validates the full config: timestamps, capacity, gap timeout, accounts, and the structural ruleset (`validate_ruleset` in `app/validation.py`).
2. `registry.obtain_start` creates `SessionState` and calls `initialize_session`, which sets the night window, capacity, gap timeout, accounts (opening = available), default decision/reason and `initialized = True`. Rules are **not** compiled here.
3. The event enters the sequencer as seq 1. Because a new session has `next_seq = 1`, it processes immediately.
4. `process_event` sees `SESSION_START` and calls `_apply_ruleset` → `compile_ruleset` (`app/rules/compiler.py`).
5. On success, the ruleset becomes live and the response is a plain ACK. On `CompilationError` (strict mode, or provider failure under strict), the response is `422 COMPILATION_FAILED`, the seq is consumed and cached, and the session keeps its config/accounts but has no rules (or keeps the previous ruleset after a failed `RULES_UPDATE`).

### Ordinary events

- `RULES_UPDATE`: compiles a complete replacement ruleset and ACKs. A failure keeps the previous ruleset live and, in strict mode, returns 422. The event consumes its seq.
- `LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`: validated, sequenced, stored in history, ACK. They feed features for later events.
- `ANALYST_VERDICT`: sequenced; resolves an open HOLD (`FRAUD` releases, `LEGIT` captures and credits an internal receiver); a `FRAUD` verdict on a transfer also adds the payee to `fraudsters`; ACK.
- `SALARY_CREDIT`, `REMITTANCE_IN`: credited unconditionally, including into a frozen account; response `APPROVE`, reason `NONE`, `facts: {}`.
- `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`: the seven-step money-out pipeline below.
- `SESSION_END`: ACK only. No cleanup, no balance report, no state deletion.

### Money-out pipeline

`app/processing.py::_money_out` implements the order in the Problem Statement §10.2:

1. Compute the Dhaka hour key from the event `ts`.
2. **Frozen account** → `DECLINE ["ACCOUNT_FROZEN"]`, no balance change.
3. **Insufficient funds** (`available < amount`) → `DECLINE ["INSUFFICIENT_FUNDS"]`, no balance change.
4. **Rules** → `evaluate_rules` evaluates enabled rules in order and combines them.
5. **HOLD capacity** → if the decision is HOLD and the Dhaka hour is full, change to `APPROVE` with `["HOLD_CAPACITY_EXCEEDED"]`, preserving `matched_rules`.
6. **Freeze** → if the final decision is `DECLINE` and any matched DECLINE rule has `freeze: true`, add a `FREEZE` action and add the account to `frozen`.
7. **Apply and store**:
   - `APPROVE`: debit the sender; credit the receiver if it is an `INTERNAL` transfer to a known account.
   - `HOLD`: debit available and create an `OPEN` hold; increment that hour's hold usage.
   - `DECLINE`: no money effect.
   Then `balance_after` and the response are stored.

### End of night

`SESSION_END` is acknowledged and retained in history like any other valid event. The session remains in memory indefinitely.

---

## 7. Sequencing, idempotency and the gap timeout

All of this lives in `app/sequencer.py`.

### Fingerprint

`fingerprint_event` removes only `received_at`, serialises the rest with sorted keys and compact separators, and hashes it with SHA-256. `received_at` is excluded because it is transport metadata with no logical meaning.

### `submit(session, event)`

Under the session lock:

1. If `seq` is in `responses`:
   - same fingerprint → return the stored status and body exactly;
   - different fingerprint → `409 PAYLOAD_MISMATCH`.
2. If `seq` is in `abandoned` or `seq < next_seq` → `409 STALE_SEQ`.
3. If the seq is already pending:
   - same fingerprint → wait on the existing future;
   - different fingerprint → `409 PAYLOAD_MISMATCH`.
4. Otherwise create a `PendingEvent`, run `_drain`, start the reaper if the future is still unresolved, and signal `wake`.

### Draining

`_drain` pops consecutive pending events starting at `next_seq`. Each event is processed, its response and fingerprint cached, its history recorded, `next_seq` incremented, and its future resolved. A hole (pending events exist but `next_seq` is absent) starts a deadline of `gap_timeout_ms`.

### Reaper

`_reaper_loop` waits until the hole deadline. On timeout, if the hole is unchanged, it adds `next_seq` to `abandoned`, increments `next_seq`, clears the hole and drains again. A late copy of an abandoned seq then answers `409 STALE_SEQ`. If `gap_timeout_ms` comes from `SESSION_START.config`; before that, the default is `GAP_TIMEOUT_MS_DEFAULT` (1500 ms).

### Invalid events

A 400-level validation failure happens before `submit`, so it changes no state, is not stored, and does **not** consume its seq. A 422 or 500 produced during processing does consume the seq and is cached for duplicate replay (`_safe_process`).

---

## 8. Rule execution

Rule compilation happens only for `SESSION_START` and `RULES_UPDATE`; ordinary transactions never call the compiler or a model. See [Rule Engine](RULE_ENGINE.md) for the language and semantics.

- Enabled rules are ordered by ascending `priority`, then ascending `id` (code-point order) in `CompiledRuleset.enabled_rules_in_order` (`app/rules/ast.py`).
- The evaluator is deterministic and returns exactly true/false (`app/rules/engine.py`).
- Multiple matches are combined in `app/rules/combine.py`. This combination is **not specified by the official documents**; the module documents the interpretation.
- `facts` in the response contains every non-`event.*` fact/feature read by any enabled rule of the live ruleset, computed for the current event, with `null` for missing (`read_non_event_facts` in `app/rules/ast.py`, `FactContext.as_json` in `app/features.py`).
- A rule that cannot be compiled becomes a never-matching rule (`{"any": []}`) by default, is logged at ERROR with `COMPILATION_LIMITATION`, and is counted in `/diagnostics`; `RULE_COMPILER_STRICT=true` turns it into a 422 (`app/rules/compiler.py`).

---

## 9. Diagnostics

`GET /diagnostics` (`app/main.py`) returns a snapshot from `app/diagnostics.py`:

- `service`, `sessions`, `uptime_seconds`;
- `rulesets_compiled`, `rules_compiled`, `provider_translations`, `compile_limitations`;
- `recent_limitations[]` with `session_id`, `rule_id`, `reason` (reason truncated to 300 characters).

It exposes no accounts, config, rule text or event payloads (`tests/test_security.py`). It is public and unauthenticated, and its counters reset on restart.

---

## 10. Design properties and their limits

| Property | Why it holds | Limit |
|---|---|---|
| Deterministic decisions | Explicit rules and a pure evaluator | Only as correct as the text→AST translation |
| Exact duplicate replay | Stored response body per seq | Cache is process-local and lost on restart |
| Ordered processing | Per-session lock and buffer | A gap stalls that session until the timeout |
| Session isolation | All mutable data inside `SessionState` | No authenticated ownership |
| Single-writer ledger | One asyncio lock per session | Does not scale across processes |
| Explainability | `matched_rules`, `facts`, `explanation` | Explanation text is generated, not an audit record |
| Simplicity of deployment | No external dependencies | No durability, HA or horizontal scale |
