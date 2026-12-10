# NIGHT WATCH — Project Plan (audited)
**BYTE CITY AI Hackathon · RUET CSE Fest 2K27**
**Mission 01: Online Preliminary · 10 December 2026**
**Application: OwlGuard**

This document is the plan of record for the implementation that exists in this
repository. It was updated after the production audit; every claim below was
checked against the code and the test runs described in
`../PRODUCTION_AUDIT.md`. Where the official PDFs leave room, the choice is
labelled as an implementation assumption, never as an official rule.

## 1. Mission

Build a reliable, deterministic, public HTTPS API that reconstructs each
simulated banking night from messy event deliveries, maintains exact account
state, compiles the bank's spoken-English fraud rules, and returns the exact
required decision response synchronously.

The grader only interacts with:

- `GET /health`
- `POST /decide`

There is no frontend requirement. OwlGuard adds two operational routes that
are outside the graded contract: `GET /` (landing) and `GET /diagnostics`
(compilation counters). Neither is required by the grader and neither exposes
configuration or event payloads.

## 2. Status at a glance

| Area | State | Evidence |
|---|---|---|
| `/health` + `/decide` contracts | implemented | `tests/test_api.py`, `tests/test_security.py` |
| Session isolation, sequencing, gap, duplicates | implemented | `tests/test_ordering.py`, `tests/test_stress.py` |
| Rule compiler, AST validation, evaluator | implemented | `tests/test_compiler.py`, `tests/test_compiler_conventions.py`, `tests/test_rules.py` |
| All 39 keyword-table features (49 spellings) | verified | `tests/test_feature_table.py` |
| Ledger, holds, verdicts, freeze, capacity | implemented | `tests/test_ledger.py` |
| Multi-rule aggregation | implemented as a documented assumption | `app/rules/combine.py`, `tests/test_aggregation.py` |
| 30-request concurrency | verified | `tests/test_stress.py` |
| Restart behaviour | tested and documented | `tests/test_stress.py` |
| Night 0 replay | 7/7 deliveries match | `night0_report.json` |
| Public HTTPS deployment | **not performed** | no hosting credentials; see `03_DEPLOYMENT_HACKATHON_READY.md` |
| Full test suite | **242 passed, 0 failed** | `python -m pytest -q` |

## 3. Official requirements vs implementation choices

Official, taken from the PDFs without reinterpretation:

- the two endpoints and the exact JSON fields and enums;
- the 400/409/422 error contract and the rule that an invalid event changes no
  state and does not take its seq;
- sequencing by `seq`, the configurable gap timeout, duplicate handling;
- the seven-step money pipeline, integer Taka, HOLD reservation, verdicts,
  freeze, per-Dhaka-hour HOLD capacity;
- the rule AST shape, operators, strict typing, missing semantics, keyword
  table, and the wording conventions of Rule Language §1.7;
- `facts` containing every non-`event.*` fact read by an enabled rule.

Implementation assumptions (not specified, or deliberately chosen):

1. **Multi-rule aggregation** — the PDFs do not define how two matching rules
   combine. OwlGuard accumulates reasons in evaluation order and lets the last
   matching rule before `stop` decide. Isolated in `app/rules/combine.py`.
2. **Untranslatable rule text** — Rule Language §1.8 offers 422. The default
   here compiles such a rule as never-matching so the ruleset ACK and the rest
   of the ruleset survive; the limitation is logged at ERROR, counted in
   `/diagnostics` and documented. `RULE_COMPILER_STRICT=true` restores §1.8.
3. **HOLD capacity hour** keyed by Dhaka calendar date + hour.
4. **`out_sum_30m` vs `out_sum_30m_inc`**, **`payers_60m` vs
   `senders_to_cp_60m`** — explicit "including this …" wording selects the
   including variant; otherwise the excluding keyword is used.
5. **Non-rule money responses** send `facts: {}` (allowed by §8.2).
6. **Body cap** of 5 MiB returning `400 MALFORMED_JSON`; no valid event is
   close to that size.
7. **Retransmitted `SESSION_START`** with a new seq never resets a night.

## 4. Success priorities (and how each was met)

1. **Exact validation and schema.** Errors are exactly `{"error": CODE}` with
   the specified status; success bodies carry exactly the specified fields.
2. **Session isolation and idempotency.** One `SessionState` per `session_id`;
   a canonical fingerprint excluding only `received_at`; stored responses are
   replayed verbatim, including 422s.
3. **Ordering and gap timeout.** One per-session writer; future events buffer;
   a hole is abandoned after `gap_timeout_ms`; late copies get `STALE_SEQ`.
4. **Balances, holds, verdicts, transfers, freezes.** Integer Taka only; the
   pipeline order is enforced and covered by ledger tests.
5. **English compilation and deterministic evaluation.** Deterministic
   grammar + phrase lexicon first; optional provider only for unparsed text
   with a hard 6 s budget; AST validated before use.
6. **Feature/history calculations.** 49 keyword spellings verified against
   hand-computed expectations, including window edges and current-event rules.
7. **Concurrency and latency.** Per-session lock; 30-request bursts measured
   and tested; p95 ≈ 2.3 ms in-process on a 500-event night.
8. **Deployment and documentation.** Configuration and docs are complete;
   deployment itself is not done and is reported as not done.

## 5. Technology actually used

- Python 3.12, FastAPI, Uvicorn (single worker), Pydantic (installed and
  available; request validation is hand-written for exact error codes)
- `asyncio` per-session lock, background gap reaper task
- In-memory session state for the single-process deployment
- `httpx` for tests and the replay; `pytest` for all test layers
- Optional OpenAI-compatible provider only for rule translation
- No Redis, Kafka, database, frontend, microservice or container orchestrator

Runtime dependencies are pinned in `requirements.txt`. `pytest` is included in
that single file so an evaluator can install and run the suite with one
command; it is not imported by the service.

## 6. Implemented architecture

```text
HTTP POST /decide
      |
      v
body cap -> JSON parse -> validation (400s) -> session lookup/creation
      |
      v
per-session sequencer (fingerprint, buffer, gap timeout, response cache)
      |
      v
ordered event processor
      |
      +--> SESSION_START / RULES_UPDATE --> deterministic compiler
      |                                     -> AST validation -> cache
      |                                     -> optional provider fallback
      |                                     -> limitation log + diagnostics
      |
      +--> ANALYST_VERDICT --> hold release/capture, fraudster marking
      |
      +--> SALARY_CREDIT / REMITTANCE_IN --> credit, APPROVE, no rules
      |
      +--> money-out --> frozen -> funds -> feature engine -> evaluator
      |                 -> combine -> capacity -> freeze -> ledger
      |
      +--> other events --> ACK
      |
      v
store exact response by seq -> return HTTP response
```

Actual module layout:

```text
app/
  main.py          FastAPI routes, body cap, lifespan warning, /diagnostics
  config.py        env + .env loading, clamped compiler timeout
  constants.py     event types, enums, keyword spellings
  diagnostics.py   process-wide compilation counters
  errors.py        NwError + exact error codes
  validation.py    request validation and account membership
  session.py       SessionRegistry, per-night initialisation
  state.py         SessionState, Account, Hold, HistoryEvent
  sequencer.py     fingerprint, submit/drain, gap reaper, response cache
  processing.py    pipeline, verdicts, freeze, capacity, explanation
  features.py      built-ins and the 49-spelling feature engine
  rules/
    ast.py         AST validation, depth, fact collection
    engine.py      deterministic operators and missing semantics
    combine.py     multi-rule aggregation (assumption)
    compiler.py    English -> AST
    llm.py         optional provider translator
scripts/
  night0_replay.py    wave-aware replay and report
  audit_benchmark.py  reproducible performance measurements
tests/               242 tests across 13 modules
```

## 7. Build sequence and what actually exists

### Step A — API skeleton
`GET /health` returns exactly `{"status":"ok"}`. `POST /decide` parses JSON,
enforces a 5 MiB body cap, validates the envelope, and returns the exact
response or `{"error": CODE}`. Errors never include stack traces or debug
fields. `pytest` covers the contract.

### Step B — Session and sequencing
One state object per session. `SESSION_START` initialises config and accounts;
rules are compiled when its turn is processed. The sequencer tracks
`next_seq`, buffered futures, hole deadlines, fingerprints (canonical JSON
minus `received_at`), and stored responses. Invalid events are rejected before
the sequencer and never take their seq. `422` consumes the seq and is cached.

### Step C — State and ledger
Accounts (opening/available), open holds with receiver references, frozen
accounts, fraudster payees, full processed history, live ruleset and read-fact
list, per-Dhaka-hour hold usage, and response cache. Money is integer only.

### Step D — Rule compiler
Compiles only at `SESSION_START`/`RULES_UPDATE`. Deterministic parsing first
(outcomes, bounded groups, every operator, the full phrase lexicon), then the
optional provider for unparsed texts (temperature 0, JSON only, 6 s hard
budget, no retries), then independent AST validation. The compiler never calls
a model for ordinary transactions; a test asserts this.

### Step E — Rule evaluator and features
Enabled rules run in `(priority, id)` order. The combination is isolated in
`combine.py` and documented as an assumption. Operators implement strict types
(booleans are not numbers, no coercion), `contains_any` applies NFC + case
folding, missing facts make comparisons false except `is_missing`/`not`.
`facts` is built from the live ruleset's enabled non-`event.*` reads.

### Step F — Decision and money pipeline
Exact order 1–7 from the problem statement, including the capacity conversion
that preserves `matched_rules`, the freeze action, internal-transfer credit on
`LEGIT`, and fraudster marking on `FRAUD`.

## 8. Testing plan and results

| Layer | File(s) | Result |
|---|---|---|
| Operators, types, missing, nesting | `test_rules.py` | pass |
| Compiler, published AST, phrasing | `test_compiler.py` | pass |
| Every convention in Rule Language §1.7 | `test_compiler_conventions.py` | pass |
| All 49 keyword spellings vs hand-computed values | `test_feature_table.py` | pass |
| Built-ins and real-time fact context | `test_features.py` | pass |
| Ledger, holds, verdicts, freeze, capacity | `test_ledger.py` | pass |
| Ordering, gap, duplicates, isolation | `test_ordering.py`, `test_history.py` | pass |
| Aggregation assumption | `test_aggregation.py` | pass |
| 30-request bursts, restart | `test_stress.py` | pass |
| Body cap, error leakage, secrets | `test_security.py` | pass |
| API and validation contract | `test_api.py` | pass |
| Night 0 differential replay | `test_night0.py`, `night0_report.json` | 7/7 |

Night 0 is a fixture, never a source of hardcoded answers. The replay keeps
the official wave structure: `seq` waves one at a time; each `ooo` wave
dispatched concurrently in listed order with ≤100 ms stagger; all responses
collected before the next wave; full body compared.

## 9. Definition of done

- [x] `GET /health` returns HTTP 200 and the exact body.
- [x] `POST /decide` matches the exact request/response contract.
- [x] Every session is isolated.
- [x] Duplicate delivery returns the exact original response.
- [x] Out-of-order delivery and the 1500 ms gap are implemented and tested.
- [x] Money is integer-only and same-account updates are atomic.
- [x] Holds, verdicts, internal transfers, freezes and fraudster tracking work.
- [x] Rules compile only at ruleset updates; no model call per transaction.
- [x] Evaluation matches documented operators/types/missing semantics.
- [x] All 39 features verified; `facts` includes exactly the required reads.
- [x] Every money response has a deterministic, faithful `explanation`.
- [x] Night 0 differential replay passes (7/7).
- [x] 30-request concurrency test passes with no overspend.
- [ ] Public HTTPS endpoint — **not done** (no hosting credentials).
- [ ] Deployed commit hash — cannot exist before deployment.
- [x] Repository has setup instructions, stack and AI tools in `README.md`.
- [ ] Explanation video — not produced here.
- [ ] Deployment frozen after the deadline — n/a until deployed.

## 10. Engineering guardrails (still in force)

- The model never makes a live APPROVE/HOLD/DECLINE decision.
- No undocumented decisions, reasons, response keys or facts.
- No floating-point money.
- No two events for one session out of order.
- No global lock held across a slow provider call.
- No cross-session state leakage.
- No claim of completion without an executed check.
- No secret in code, logs, README or git.
- No deployment success claimed without a public URL.

## 11. Remaining work

1. Create the host service from `03_DEPLOYMENT_HACKATHON_READY.md`, set the
   environment variables, deploy the frozen commit.
2. Smoke-test `/health`, `/decide` and the Night 0 replay against the public
   URL; record the commit hash.
3. Keep exactly one instance and one worker for the whole evaluation window.
4. Monitor `/diagnostics` (`compile_limitations`, `sessions`) during the soak.
5. If the organizer asks for stricter §1.8 behaviour, set
   `RULE_COMPILER_STRICT=true` — no code change is needed.
