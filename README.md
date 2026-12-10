![Banner](assets/banner.jpeg)
<img src="assets/icon.png" alt="OwlGuard" width="120" align="right" />

# OwlGuard

OwlGuard is our implementation of **Night Watch**, the BYTE CITY AI Hackathon
(RUET CSE Fest 2K27) banking fraud-detection challenge. It is a stateful HTTPS
service that reconstructs a simulated banking night from messy event
deliveries, keeps exact account state, compiles the risk desk's spoken-English
rules, and answers every event with the one correct decision.

- `GET /health` → `200 {"status":"ok"}`
- `POST /decide` → one event in, one exact JSON decision out
- `GET /diagnostics` → operational counters (not part of the graded contract)
- `GET /` → human-friendly landing response

Python 3.12 · FastAPI · Uvicorn · asyncio · pytest. No database, queue,
frontend or external service is required to run it.

---

## Quick start

```bash
python -m pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

```bash
curl -i http://127.0.0.1:8000/health
# HTTP/1.1 200 OK
# {"status":"ok"}
```

Tests and the Night 0 differential replay:

```bash
python -m pytest -q
python scripts/night0_replay.py --base-url http://127.0.0.1:8000 \
    --report night0_report.json
```

`problem_set/Night_Watch_Night_0.json` comes from the official problem-set zip
and is never modified by the replay. `problem_set/` is git-ignored, so a clean
clone skips the Night 0 test and the replay script prints where the fixture
must be placed.

Environment variables (all optional; see `.env.example`):

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8000` | listening port |
| `LOG_LEVEL` | `INFO` | log verbosity |
| `RULE_COMPILER_API_KEY` | empty | optional OpenAI-compatible translator |
| `RULE_COMPILER_BASE_URL` | empty | provider base URL |
| `RULE_COMPILER_MODEL` | empty | provider model |
| `RULE_COMPILER_TIMEOUT_SECONDS` | `6` | clamped to ≤ 6 s |
| `RULE_COMPILER_STRICT` | `false` | `422` instead of a never-matching rule |
| `GAP_TIMEOUT_MS_DEFAULT` | `1500` | gap before a session supplies its own |
| `MAX_BODY_BYTES` | `5242880` | request body cap (5 MiB) |

---

## What the service guarantees

### Event lifecycle

```text
POST /decide
  → body size cap                     400 MALFORMED_JSON
  → parse JSON                       400 MALFORMED_JSON
  → envelope / type / fields         400 MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE
  → session lookup                   400 UNKNOWN_SESSION
  → account membership               400 UNKNOWN_ACCOUNT
  → per-session sequencer            buffer / duplicate / 409 PAYLOAD_MISMATCH, STALE_SEQ
  → ordered event processor
       SESSION_START / RULES_UPDATE  → rule compiler (422 COMPILATION_FAILED in strict mode)
       ANALYST_VERDICT               → hold release/capture, fraudster marking
       SALARY_CREDIT / REMITTANCE_IN → credit, APPROVE, no rules
       money-out                     → frozen → funds → rules → capacity → freeze → ledger
       everything else               → plain ACK
  → response stored under its seq and returned
```

Each session is completely isolated: accounts, balances, holds, freezes,
fraudster payees, history, ruleset, sequence state and response cache.

### Ordering, gaps and idempotency

- Events are processed strictly in `seq` order by one per-session writer.
- A later event waits for its predecessor. If the predecessor does not arrive
  within `config.gap_timeout_ms` (1500 ms in the official nights), its slot is
  abandoned and buffered events are processed; the abandoned seq is never
  processed later.
- A late copy of an abandoned seq → `409 STALE_SEQ`.
- Same seq + same logical payload (everything except `received_at`) → the exact
  stored response, byte for byte. Same seq + a different payload →
  `409 PAYLOAD_MISMATCH`.
- Invalid events (400) never mutate state, are never stored and never consume
  their seq. A `422 COMPILATION_FAILED` does consume its seq and is cached for
  duplicates.

### Banking pipeline

The exact order from the problem statement is enforced:

1. money-in (`SALARY_CREDIT`, `REMITTANCE_IN`) is credited even when frozen,
   answers `APPROVE ["NONE"]` and never runs rules;
2. frozen account → `DECLINE ["ACCOUNT_FROZEN"]`;
3. available balance < amount → `DECLINE ["INSUFFICIENT_FUNDS"]`;
4. live ruleset evaluation;
5. a final `HOLD` over this Dhaka hour's capacity becomes `APPROVE
   ["HOLD_CAPACITY_EXCEEDED"]` with `matched_rules` preserved;
6. a final `DECLINE` with a matched `freeze: true` DECLINE rule freezes the
   account and emits `[{"type":"FREEZE","account_id":...}]`;
7. money effect and `balance_after`, then the response is stored.

Money is integer Taka only. `HOLD` reserves (available balance drops);
`APPROVE` debits; `DECLINE` does nothing. Approved `INTERNAL` transfers credit
the receiver immediately; held ones only after `LEGIT`. `FRAUD` releases the
reservation; `LEGIT` captures it. A `FRAUD` verdict on a transfer marks its
payee as a fraudster for the rest of the night.

### Rules

`app/rules/compiler.py` translates each English text at `SESSION_START` /
`RULES_UPDATE` only — ordinary events never touch a model or a compiler. The
translation is deterministic and covers the published wording conventions:

- decisions, all five fraud reasons, `freeze`, and the two stop phrasings;
- `all` / `any` / `not`, `both … and`, `either … or`, `all of these:`, `any one
  of these:`, “three things come together:”, empty groups and empty lists;
- every operator: `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`,
  `contains_any`, `is_missing`, including "X or more", "at least X", "no more
  than X", "is none of these", "contains any of these, ignoring case";
- every keyword of the keyword table (49 keyword spellings covering the 39
  table features), with the table's wording and current-event rules.

Unknown keywords are **not** compilation errors: they stay in the AST as
unknown fact names and evaluate as missing, exactly as the rule language says.

The AST is validated independently (operators, value types, depth ≤ 5,
decision/reason enums, `freeze`/`stop` booleans) before it can be evaluated.

If an optional OpenAI-compatible provider is configured, it is asked **only**
for texts the deterministic compiler could not parse, with temperature 0, a
strict JSON contract and a hard 6-second budget with no retries. Its answer is
validated by the same AST validator. Compiled rules are cached by rule text.
Keys are never logged.

**Untranslatable text is never silently ignored.** By default the rule becomes
a never-matching condition so the night keeps its ACK and the rest of the
ruleset; the event is logged at `ERROR` with the stable
`COMPILATION_LIMITATION` marker, counted by `GET /diagnostics`, and reported in
`PRODUCTION_AUDIT.md`. `RULE_COMPILER_STRICT=true` implements the official
Rule Language §1.8 behaviour instead (`422 {"error":"COMPILATION_FAILED"}`).
After a failed `SESSION_START` the session has config and accounts but no
active rules and uses the ruleset default; a failed `RULES_UPDATE` keeps the
previous ruleset.

### Rule evaluation and facts

Enabled rules are evaluated by ascending `priority`, ties by ascending rule id
in code-point order. The official documents do not say how several matching
rules combine, so OwlGuard follows the operational interpretation recorded in
`02_SOFTWARE_ARCHITECTURE.md`, isolated in `app/rules/combine.py`: every
matching rule appends its id and its reason; each matching rule replaces the
effective decision/reason; a matching `stop` rule is included and ends
evaluation; no match uses the ruleset default. Disabled rules never run.

`facts` contains every non-`event.*` built-in fact and feature read by any
enabled rule of the live ruleset, computed for this event, with `null` for a
missing value. `event.*` reads, disabled-rule reads and unread features are
excluded. Money-in and pipeline short-circuits return `facts: {}`; every money
event carries a deterministic human-readable `explanation`.

The feature engine (`app/features.py`) implements the keyword table exactly:
each feature has its own event types, key, window `[t−W, t]`, current-event
inclusion and empty value. History is every valid, non-duplicate, processed
event in seq order, so a feature introduced by a `RULES_UPDATE` still sees the
whole night. All 49 spellings are verified against hand-computed expectations
in `tests/test_feature_table.py`.

---

## Module map

```text
app/
  main.py          FastAPI routes, body cap, lifespan, /diagnostics
  config.py        environment + .env loading
  constants.py     event types, enums, keyword lists
  diagnostics.py   compilation counters exposed by /diagnostics
  errors.py        exact error contract
  validation.py    request validation (400s)
  session.py       registry + per-night initialisation
  state.py         per-session state objects
  sequencer.py     ordering, gap timeout, idempotency, response cache
  processing.py    event pipeline, verdicts, freeze, capacity
  features.py      built-ins + feature engine
  rules/
    ast.py         strict AST validation and fact collection
    engine.py      deterministic evaluator
    combine.py     multi-rule outcome aggregation (documented assumption)
    compiler.py    English → AST
    llm.py         optional provider translator
scripts/
  night0_replay.py   wave-aware differential replay + report
  audit_benchmark.py reproducible performance measurements
tests/               API, validation, rules, compiler, features, ledger,
                     ordering, history, aggregation, stress, security, Night 0
assets/              branding used by this README
Night_Watch_Project_Plan_v2/   updated project, architecture and deployment docs
PRODUCTION_AUDIT.md            final production/security/performance audit
night0_report.json             Night 0 replay evidence (7/7)
```

## Deployment

Single process, no background services, no external state. The app is a plain
ASGI service; run exactly one worker because sessions live in memory.

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
```

`Dockerfile`, `Procfile` and `render.yaml` (single instance, health check,
auto-deploy off) are provided. Configure the same environment variables from
`.env.example` in the host dashboard. `/health` needs no external service and
the app is ready as soon as the port is open.

**Public deployment is not completed.** No hosting credentials or account
access were available, so no public HTTPS URL exists. The exact next steps are
in `Night_Watch_Project_Plan_v2/03_DEPLOYMENT_HACKATHON_READY.md`: create the
service from `render.yaml` (or the Dockerfile), set the environment variables,
deploy the frozen commit, then run `/health` and the Night 0 replay against the
public URL. Nothing here claims a deployment that did not happen.

**Restart consequence:** in-memory state is lost. A restart mid-night makes
every later event answer `400 UNKNOWN_SESSION`; a new `SESSION_START` with the
same `session_id` starts a fresh night at the opening balances. Do not use a
host that sleeps, autoscales, or runs more than one worker.

## Assumptions and documented choices

These are the places where the documents leave room, and the interpretation
OwlGuard implements. None of them is presented as an official rule.

1. **Multi-rule aggregation is not officially specified.** The Problem
   Statement only says `reason_codes` come "from the matched rules" and that
   order matters. OwlGuard accumulates every matching reason in evaluation
   order and lets the last matching rule before `stop` decide (the
   interpretation in `02_SOFTWARE_ARCHITECTURE.md`, implemented in
   `app/rules/combine.py`). If nothing matches, `reason_codes` is the ruleset
   default reason.
2. **`out_sum_30m` vs `out_sum_30m_inc` and `payers_60m` vs
   `senders_to_cp_60m`** are distinguished by explicit "including this …"
   wording. Without it the keyword that excludes the current event is used.
3. **HOLD capacity hour** is keyed by the event's Dhaka calendar date and hour.
4. **`counterparty.confirmed_fraud`** is per payee account within the session
   and becomes true after a `FRAUD` verdict on any earlier processed transfer
   to that payee, whatever that transfer's decision was.
5. **`counterparty.is_new`** is true when `first_seen` is null (a missing key
   is treated the same way; the key is required by the schema).
6. **Non-rule money responses** send `facts: {}` and an explanation; the
   statement allows omitting `facts` or sending `{}`.
7. **Unparseable rule text** compiles to a never-matching rule by default (see
   above); strict mode returns the specified 422 instead. This is a deliberate
   deviation from Rule Language §1.8 in favour of scoring, and it is logged
   and counted, never silent.
8. **A SESSION_START that is retransmitted with a new seq** never resets an
   already initialised night.
9. **Oversized bodies** (> 5 MiB by default) are rejected as
   `400 MALFORMED_JSON` before parsing. No valid event is anywhere near that.
10. **`/diagnostics`** is an operational endpoint outside the graded contract.
    It exposes counters only, never accounts, config or event payloads.

## Known limitations

- State is in memory and never evicted, so memory grows with the number of
  completed nights (measured ≈ 5 KiB per event, ≈ 106 KiB for a 20-event
  night, ≈ 1 MiB for a 200-event night). A 48-hour soak with a new night every
  minute could approach a gigabyte; restart-free capacity should be sized
  accordingly, and the `sessions` counter in `/diagnostics` is the growth
  signal. Eviction is deliberately not implemented because dropping a live or
  recently completed session would corrupt graded answers.
- The deterministic compiler covers the published conventions and the keyword
  table's wording; an unusual paraphrase outside those conventions is handled
  by the optional provider or becomes a logged never-matching rule.
- No public HTTPS deployment was performed (see above).
- `problem_set/` is not committed, so Night 0 tests skip on a clean clone until
  the official fixture is placed there.

## Verification evidence

- `python -m pytest -q` → **242 passed, 0 failed** (~2.3 s), including
  30-request concurrency bursts, restart behaviour, security checks and all
  49 keyword spellings.
- Night 0 live replay against Uvicorn: **7/7 deliveries match**, status and
  complete body, including the out-of-order wave (`seq` 4 and 3 concurrent with
  ≤100 ms stagger). Evidence: `night0_report.json`.
- `python scripts/audit_benchmark.py` → 10-rule compile ≈ 3.3 ms mean,
  500-event night p50 ≈ 1.2 ms / p95 ≈ 2.3 ms, 30 concurrent requests in
  ≈ 16 ms in-process.
- Full audit, scorecard, security and performance findings: `PRODUCTION_AUDIT.md`.

## AI tools used

- **OwlGuard implementation:** built with an AI coding agent (Codebuff) for
  code, tests and documentation.
- **Runtime rule translation:** the service itself can call an
  OpenAI-compatible model at `SESSION_START` / `RULES_UPDATE` only, to
  translate a rule text the deterministic compiler could not parse. The model
  never sees ordinary events and never makes an APPROVE/HOLD/DECLINE decision.

## Implementation status

- `GET /health` and `POST /decide` implemented with the exact contracts.
- Session isolation, sequencing, gap behaviour, duplicates and payload
  mismatches implemented.
- Complete rule compiler, AST validation, evaluator, aggregation module and
  fact/feature engine.
- Ledger, holds, verdicts, internal transfers, freezes and HOLD capacity
  implemented.
- Tests: **242 passed**; Night 0: **7/7**; deployment: **not performed**.
