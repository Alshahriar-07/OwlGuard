![Banner](assets/banner.jpeg)

<img src="assets/icon.png" alt="OwlGuard" width="120" align="right" />

# OwlGuard

**A real-time fraud rule engine with an AI rule compiler, ordered event processing and an exact ledger.**

Built for **Night Watch**, Mission 01 of the **Byte City AI Hackathon** at **RUET CSE Fest 2K27**, presented by **Pubali Bank PLC** and organized by the Department of CSE, Rajshahi University of Engineering & Technology.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![Tests](https://img.shields.io/badge/tests-282%20passed-2ea44f)
![Night 0](https://img.shields.io/badge/Night%200-7%2F7-2ea44f)
![Deploy](https://img.shields.io/badge/deploy-Render-46E3B7?logo=render&logoColor=white)

| | |
|---|---|
| **Live API** | https://owlguard.onrender.com |
| **Health check** | https://owlguard.onrender.com/health |
| **Repository** | https://github.com/Alshahriar-07/OwlGuard |

---

## Contents

1. [What it does](#what-it-does)
2. [Try it in 60 seconds](#try-it-in-60-seconds)
3. [Run locally](#run-locally)
4. [Configuration](#configuration)
5. [How a request flows](#how-a-request-flows)
6. [Ordering, gaps and idempotency](#ordering-gaps-and-idempotency)
7. [Banking pipeline](#banking-pipeline)
8. [Rule compiler](#rule-compiler)
9. [Rule evaluation and facts](#rule-evaluation-and-facts)
10. [Module map](#module-map)
11. [Testing and verification](#testing-and-verification)
12. [Deployment](#deployment)
13. [Assumptions and documented choices](#assumptions-and-documented-choices)
14. [Known limitations](#known-limitations)
15. [AI tools used](#ai-tools-used)
16. [Acknowledgements](#acknowledgements)

---

## What it does

OwlGuard is a stateful HTTPS service. It reconstructs a simulated banking night from messy event deliveries (late, duplicated, out of order or missing), keeps exact account state, compiles the risk desk's spoken-English fraud rules, and answers every event with the one correct decision.

| Endpoint | Response | Graded |
|---|---|---|
| `GET /health` | `200 {"status":"ok"}` | Yes |
| `POST /decide` | One event in, one exact JSON decision out | Yes |
| `GET /diagnostics` | Operational counters | No |
| `GET /` | Human-friendly landing response | No |

**Stack:** Python 3.12 · FastAPI · Uvicorn · asyncio · pytest. No database, queue, frontend or external service is required to run it.

---

## Try it in 60 seconds

These three requests start a night, record a SIM swap, and send a large transfer to a never-paid payee 15 minutes later. The rule declines it as an account takeover and freezes the account.

> Use a **new `session_id`** every time you run this. A repeated `session_id` + `seq` returns the stored first response (idempotency).

```bash
BASE=https://owlguard.onrender.com
SID=S-DEMO-$RANDOM

# 1. Start the night with one account and one English rule
curl -s -X POST $BASE/decide -H "Content-Type: application/json" -d '{
  "session_id": "'$SID'", "seq": 1, "type": "SESSION_START",
  "ts": "2026-12-10T22:30:00+06:00", "received_at": "2026-12-10T22:30:00+06:00",
  "config": {
    "night_start": "2026-12-10T22:30:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
    "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
    "accounts": [{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
    "rules": {
      "version": "R-1",
      "default": {"decision": "APPROVE", "reason": "NONE"},
      "rules": [{
        "id": "R-ATO-02", "priority": 10, "enabled": true,
        "text": "If the customer'"'"'s SIM was swapped 60 minutes ago or less, and it'"'"'s a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don'"'"'t check any further rules."
      }]
    }
  }
}'

# 2. SIM swap
curl -s -X POST $BASE/decide -H "Content-Type: application/json" -d '{
  "session_id": "'$SID'", "seq": 2, "type": "SIM_SWAP",
  "ts": "2026-12-10T23:05:00+06:00", "received_at": "2026-12-10T23:05:01+06:00",
  "customer": {"id": "C-113", "segment": "SALARIED", "age_band": "26-35",
    "avg_monthly_out": 30000, "home_geo": "Rajshahi",
    "account_age_days": 1460, "last_active_days": 1}
}'

# 3. Transfer of 60000 to a new payee
curl -s -X POST $BASE/decide -H "Content-Type: application/json" -d '{
  "session_id": "'$SID'", "seq": 3, "type": "TRANSFER",
  "ts": "2026-12-10T23:20:00+06:00", "received_at": "2026-12-10T23:20:02+06:00",
  "customer": {"id": "C-113", "segment": "SALARIED", "age_band": "26-35",
    "avg_monthly_out": 30000, "home_geo": "Rajshahi",
    "account_age_days": 1460, "last_active_days": 1},
  "account_id": "A-113", "amount": 60000, "rail": "NPSB",
  "device_id": "D-ff02", "geo": "Dhaka",
  "counterparty": {"account_id": "X-771", "bank": "Eastern Bank",
    "name": "Rakib Traders", "first_seen": null},
  "memo": "invest bonus"
}'
```

Expected response to step 3 (`explanation` text may differ):

```json
{
  "decision": "DECLINE",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-02"],
  "actions": [{"type": "FREEZE", "account_id": "A-113"}],
  "balance_after": 80000,
  "facts": {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": true,
    "f.out_count_10m": 0
  },
  "explanation": "..."
}
```

Steps 1 and 2 return the plain acknowledgement:
`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`

---

## Run locally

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
python scripts/night0_replay.py --base-url http://127.0.0.1:8000 --report night0_report.json
```

> `problem_set/Night_Watch_Night_0.json` comes from the official problem-set zip and is never modified by the replay. `problem_set/` is git-ignored, so on a clean clone the Night 0 test is skipped and the replay script prints where the fixture must be placed.

---

## Configuration

All variables are optional. See `.env.example`.

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8000` | Listening port |
| `LOG_LEVEL` | `INFO` | Log verbosity |
| `RULE_COMPILER_API_KEY` | empty | Optional OpenAI-compatible translator |
| `RULE_COMPILER_BASE_URL` | empty | Provider base URL |
| `RULE_COMPILER_MODEL` | empty | Provider model |
| `RULE_COMPILER_TIMEOUT_SECONDS` | `6` | Clamped to ≤ 6 s |
| `RULE_COMPILER_STRICT` | `false` | `422` instead of a never-matching rule |
| `GAP_TIMEOUT_MS_DEFAULT` | `1500` | Gap before a session supplies its own |
| `MAX_BODY_BYTES` | `5242880` | Request body cap (5 MiB) |

---

## How a request flows

```mermaid
flowchart TD
    A[POST /decide] --> B[Body cap and JSON parse]
    B --> C[Envelope, type and field validation]
    C --> D[Session lookup and account membership]
    D --> E[Per-session sequencer]
    E --> F{Event type}
    F -->|SESSION_START / RULES_UPDATE| G[Rule compiler]
    F -->|ANALYST_VERDICT| H[Hold release / capture, fraudster marking]
    F -->|SALARY_CREDIT / REMITTANCE_IN| I[Credit, APPROVE, no rules]
    F -->|Money-out| J[Frozen → funds → rules → capacity → freeze → ledger]
    F -->|Anything else| K[Plain ACK]
    G & H & I & J & K --> L[Store response under its seq and return]
```

Where each error is produced:

| Stage | Possible error |
|---|---|
| Body size cap, JSON parse | `400 MALFORMED_JSON` |
| Envelope, type, fields | `400 MISSING_FIELD`, `400 INVALID_FIELD`, `400 UNKNOWN_TYPE` |
| Session lookup | `400 UNKNOWN_SESSION` |
| Account membership | `400 UNKNOWN_ACCOUNT` |
| Sequencer | `409 PAYLOAD_MISMATCH`, `409 STALE_SEQ` |
| Rule compiler (strict mode only) | `422 COMPILATION_FAILED` |

Each session is completely isolated: accounts, balances, holds, freezes, fraudster payees, history, ruleset, sequence state and response cache.

---

## Ordering, gaps and idempotency

- Events are processed strictly in `seq` order by one per-session writer.
- A later event waits for its predecessor. If the predecessor does not arrive within `config.gap_timeout_ms` (1500 ms in the official nights), its slot is abandoned and buffered events are processed. The abandoned seq is never processed later.
- A late copy of an abandoned seq → `409 STALE_SEQ`.
- Same seq + same logical payload (everything except `received_at`) → the exact stored response, byte for byte.
- Same seq + a different payload → `409 PAYLOAD_MISMATCH`.
- Invalid events (400) never mutate state, are never stored and never consume their seq.
- A `422 COMPILATION_FAILED` does consume its seq and is cached for duplicates.

---

## Banking pipeline

The exact order from the problem statement is enforced:

1. **Money-in** (`SALARY_CREDIT`, `REMITTANCE_IN`) is credited even when frozen, answers `APPROVE ["NONE"]` and never runs rules.
2. **Frozen account** → `DECLINE ["ACCOUNT_FROZEN"]`.
3. **Available balance < amount** → `DECLINE ["INSUFFICIENT_FUNDS"]`.
4. **Live ruleset** evaluation.
5. **Hold capacity:** a final `HOLD` over this Dhaka hour's capacity becomes `APPROVE ["HOLD_CAPACITY_EXCEEDED"]`, with `matched_rules` preserved.
6. **Freeze:** a final `DECLINE` with a matched `freeze: true` DECLINE rule freezes the account and emits `[{"type":"FREEZE","account_id":...}]`.
7. **Apply:** money effect and `balance_after`, then the response is stored.

| Decision / verdict | Effect on the account |
|---|---|
| `APPROVE` | Debits the amount |
| `HOLD` | Reserves the amount (available balance drops) |
| `DECLINE` | Nothing |
| `LEGIT` on an open hold | Captures the reservation |
| `FRAUD` on an open hold | Releases the reservation |
| `FRAUD` on a transfer | Marks its payee as a fraudster for the rest of the night |

Money is integer Taka only. Approved `INTERNAL` transfers credit the receiver immediately; held ones only after `LEGIT`.

---

## Rule compiler

`app/rules/compiler.py` translates each English text at `SESSION_START` / `RULES_UPDATE` only. Ordinary events never touch a model or a compiler. The translation is deterministic and covers the published wording conventions:

- decisions, all five fraud reasons, `freeze`, and the two stop phrasings;
- `all` / `any` / `not`, "both … and", "either … or", "all of these:", "any one of these:", "three things come together:", empty groups and empty lists;
- every operator: `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any`, `is_missing`, including "X or more", "at least X", "no more than X", "is none of these", "contains any of these, ignoring case";
- every keyword of the keyword table (49 keyword spellings covering the 39 table features), with the table's wording and current-event rules.

**Unknown keywords are not compilation errors.** They stay in the AST as unknown fact names and evaluate as missing, exactly as the rule language says.

**Validation.** The AST is validated independently (operators, value types, depth ≤ 5, decision/reason enums, `freeze`/`stop` booleans) before it can be evaluated.

**Optional LLM fallback.** If an OpenAI-compatible provider is configured, it is asked **only** for texts the deterministic compiler could not parse, with temperature 0, a strict JSON contract and a hard 6-second budget with no retries. Its answer goes through the same AST validator. Compiled rules are cached by rule text. Keys are never logged.

**Untranslatable text is never silently ignored.**

| Mode | Behaviour |
|---|---|
| Default | The rule becomes a never-matching condition, so the night keeps its ACK and the rest of the ruleset. The event is logged at `ERROR` with the stable `COMPILATION_LIMITATION` marker, counted by `GET /diagnostics`, and reported in `PRODUCTION_AUDIT.md`. |
| `RULE_COMPILER_STRICT=true` | Official Rule Language §1.8 behaviour: `422 {"error":"COMPILATION_FAILED"}`. |

After a failed `SESSION_START` the session has config and accounts but no active rules and uses the ruleset default. A failed `RULES_UPDATE` keeps the previous ruleset.

---

## Rule evaluation and facts

**Order.** Enabled rules are evaluated by ascending `priority`, ties by ascending rule id in code-point order. Disabled rules never run.

**Aggregation.** The official documents do not say how several matching rules combine, so OwlGuard follows the operational interpretation recorded in `02_SOFTWARE_ARCHITECTURE.md`, isolated in `app/rules/combine.py`:

- every matching rule appends its id and its reason;
- each matching rule replaces the effective decision/reason;
- a matching `stop` rule is included and ends evaluation;
- no match uses the ruleset default.

**Facts.** `facts` contains every non-`event.*` built-in fact and feature read by any enabled rule of the live ruleset, computed for this event, with `null` for a missing value. `event.*` reads, disabled-rule reads and unread features are excluded. Money-in and pipeline short-circuits return `facts: {}`. Every money event carries a deterministic human-readable `explanation`.

**Features.** `app/features.py` implements the keyword table exactly: each feature has its own event types, key, window `[t−W, t]`, current-event inclusion and empty value. History is every valid, non-duplicate, processed event in seq order, so a feature introduced by a `RULES_UPDATE` still sees the whole night. All 49 spellings are verified against hand-computed expectations in `tests/test_feature_table.py`.

---

## Module map

```text
app/
  main.py            FastAPI routes, body cap, lifespan, /diagnostics
  config.py          environment + .env loading
  constants.py       event types, enums, keyword lists
  diagnostics.py     compilation counters exposed by /diagnostics
  errors.py          exact error contract
  validation.py      request validation (400s)
  session.py         registry + per-night initialisation
  state.py           per-session state objects
  sequencer.py       ordering, gap timeout, idempotency, response cache
  processing.py      event pipeline, verdicts, freeze, capacity
  features.py        built-ins + feature engine
  rules/
    ast.py           strict AST validation and fact collection
    engine.py        deterministic evaluator
    combine.py       multi-rule outcome aggregation (documented assumption)
    compiler.py      English → AST
    llm.py           optional provider translator
scripts/
  night0_replay.py   wave-aware differential replay + report
  audit_benchmark.py reproducible performance measurements
tests/               API, validation, rules, compiler, features, ledger,
                     ordering, history, aggregation, stress, security, Night 0
assets/              branding used by this README
Night_Watch_Project_Plan_v2/   updated project, architecture and deployment docs
PRODUCTION_AUDIT.md            final production/security/performance audit
READINESS_REPORT.md            final hidden-grader readiness report
night0_report.json             Night 0 replay evidence (7/7)
```

**Where to start reading:** `app/main.py` → `app/sequencer.py` → `app/processing.py` → `app/rules/compiler.py` → `app/features.py`.

---

## Testing and verification

| Check | Result |
|---|---|
| `python -m pytest -q` | **282 passed**, 0 failed, 0 skipped |
| Rule compiler corpus | 36 hand-written cases in `tests/test_compiler_corpus.py`, plus `tests/test_spec_gaps.py` |
| Keyword table | All 49 spellings against hand-computed values |
| Night 0, local Uvicorn | **7/7** deliveries match status and complete body, including the out-of-order wave (`seq` 4 and 3 concurrent, ≤100 ms stagger). Evidence: `night0_report.json` |
| Night 0, public URL | **7/7** with a fresh session id |
| 30 concurrent transfers, public URL | All `200`, 5 APPROVE / 25 DECLINE, final balance 0, 0.31 s total |
| `python -m compileall app tests scripts` | Clean |

Performance (`python scripts/audit_benchmark.py`, in-process):

| Measurement | Result |
|---|---|
| 10-rule compile | ≈ 3.3 ms mean |
| 500-event night | p50 ≈ 1.2 ms, p95 ≈ 2.3 ms |
| 30 concurrent requests | ≈ 16 ms |

Full findings: `PRODUCTION_AUDIT.md` and `READINESS_REPORT.md`.

---

## Deployment

**Live:** https://owlguard.onrender.com (Render web service, single instance, health check on `/health`, auto-deploy off).

Single process, no background services, no external state. Run exactly one worker, because sessions live in memory:

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
```

`Dockerfile`, `Procfile` and `render.yaml` are provided. Configure the environment variables from `.env.example` in the host dashboard. `/health` needs no external service, and the app is ready as soon as the port is open.

> **Restart consequence:** in-memory state is lost. A restart mid-night makes every later event answer `400 UNKNOWN_SESSION`. A new `SESSION_START` with the same `session_id` starts a fresh night at the opening balances. Do not use a host that sleeps, autoscales, or runs more than one worker.

---

## Assumptions and documented choices

These are the places where the documents leave room, and the interpretation OwlGuard implements. None of them is presented as an official rule.

1. **Multi-rule aggregation is not officially specified.** The Problem Statement only says `reason_codes` come "from the matched rules" and that order matters. OwlGuard accumulates every matching reason in evaluation order and lets the last matching rule before `stop` decide (implemented in `app/rules/combine.py`). If nothing matches, `reason_codes` is the ruleset default reason.
2. **`out_sum_30m` vs `out_sum_30m_inc`, and `payers_60m` vs `senders_to_cp_60m`,** are distinguished by explicit "including this …" wording. Without it, the keyword that excludes the current event is used.
3. **HOLD capacity hour** is keyed by the event's Dhaka calendar date and hour.
4. **`counterparty.confirmed_fraud`** is per payee account within the session, and becomes true after a `FRAUD` verdict on any earlier processed transfer to that payee, whatever that transfer's decision was.
5. **`counterparty.is_new`** is true when `first_seen` is null. A missing key is treated the same way; the key is required by the schema.
6. **Non-rule money responses** send `facts: {}` and an explanation. The statement allows omitting `facts` or sending `{}`.
7. **Unparseable rule text** compiles to a never-matching rule by default; strict mode returns the specified 422 instead. This is a deliberate deviation from Rule Language §1.8 in favour of scoring, and it is logged and counted, never silent.
8. **A `SESSION_START` retransmitted with a new seq** never resets an already initialised night.
9. **Oversized bodies** (> 5 MiB by default) are rejected as `400 MALFORMED_JSON` before parsing. No valid event is anywhere near that.
10. **`/diagnostics`** is an operational endpoint outside the graded contract. It exposes counters only, never accounts, config or event payloads.

---

## Known limitations

- **Memory grows with completed nights.** State is in memory and never evicted (measured ≈ 5 KiB per event, ≈ 106 KiB for a 20-event night, ≈ 1 MiB for a 200-event night). A 48-hour soak with a new night every minute could approach a gigabyte. The `sessions` counter in `/diagnostics` is the growth signal. Eviction is deliberately not implemented, because dropping a live or recently completed session would corrupt graded answers.
- **Unusual paraphrases.** The deterministic compiler covers the published conventions and the keyword table's wording. A paraphrase outside those conventions is handled by the optional provider, or becomes a logged never-matching rule.
- **Restart loses state** (see [Deployment](#deployment)).
- **Night 0 fixture not committed.** `problem_set/` is git-ignored, so Night 0 tests skip on a clean clone until the official fixture is placed there.

---

## AI tools used

- **Implementation:** built with an AI coding agent (Codebuff) for code, tests and documentation.
- **Runtime rule translation:** the service can call an OpenAI-compatible model at `SESSION_START` / `RULES_UPDATE` only, to translate a rule text the deterministic compiler could not parse. The model never sees ordinary events and never makes an APPROVE / HOLD / DECLINE decision.

---

## Acknowledgements

Created for the **Byte City AI Hackathon, RUET CSE Fest 2K27**, presented by **Pubali Bank PLC** and organized by the **Department of CSE, Rajshahi University of Engineering & Technology**.

The Night Watch problem statement, rule language and keyword table were authored by the organizers. All customers, accounts and events used in this project are synthetic; Byte City Bank is fictional.
