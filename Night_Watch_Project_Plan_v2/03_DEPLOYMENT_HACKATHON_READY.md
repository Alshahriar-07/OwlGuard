# OWLGUARD — Deployment & Hackathon Readiness (audited)

## 1. Deployment objective

The grader needs a public, stable HTTPS base URL that stays up and unchanged
for the evaluation window:

- `GET /health` → HTTP 200, exactly `{"status":"ok"}`
- `POST /decide` → the exact decision/error contract, synchronously, within 8 s

Localhost and expiring tunnels are not acceptable. The service keeps all night
state in process memory, so the deployment must be **one long-lived process**.

## 2. Current status — not deployed

**No public URL exists.** This workspace had no hosting account, API token or
GitHub push authorization, so nothing was deployed and no deployment is
claimed anywhere in this repository.

What does exist and is verified:

| Item | State |
|---|---|
| Production start command | verified locally with Uvicorn |
| `Dockerfile` (python:3.12-slim, one worker) | present, `pip install --dry-run` resolves |
| `render.yaml` (single instance, health check, autoDeploy off) | present, not applied |
| `Procfile` | present |
| `.env.example` | complete, no real secrets |
| `GET /health` readiness | immediate; no external dependency |
| Night 0 replay against a local Uvicorn | 7/7 |
| HTTPS | available from the host once deployed; no TLS code needed here |

What remains: create the host service, set environment variables, deploy a
frozen commit, run the smoke tests in §8, record the commit hash.

## 3. Hosting strategy

Requirements: public HTTPS, a continuously running process (no scale-to-zero),
one instance, one worker, environment variables, logs and a health check.

`render.yaml` encodes exactly that: `numInstances: 1`, `plan: starter` (a paid
plan; the free plan sleeps after inactivity and would lose all session state),
`autoDeploy: false`, `healthCheckPath: /health`, and a start command with
`--workers 1`. The Dockerfile and Procfile make the same choice explicit.

If the host offers a free tier that sleeps, do **not** use it: a sleeping
process loses every night, and a wake-up mid-night answers `UNKNOWN_SESSION`
for every later event.

Never run multiple replicas or workers. Two processes would each hold half the
sessions and every night would fail unpredictably. The app logs a warning at
startup if `WEB_CONCURRENCY` is greater than 1.

## 4. Start command

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
```

- Bind `0.0.0.0`, read `PORT` from the environment.
- One worker, no `--reload`, no development server.
- The app is ready when the port is open; `/health` needs no database, cache or
  provider.
- `main.py`'s lifespan hook logs a single-process warning and a ready line.

## 5. Environment variables

Copy `.env.example`. All variables are optional; the service runs with none.

```env
PORT=8000
LOG_LEVEL=INFO
RULE_COMPILER_API_KEY=
RULE_COMPILER_BASE_URL=
RULE_COMPILER_MODEL=
RULE_COMPILER_TIMEOUT_SECONDS=6
RULE_COMPILER_STRICT=false
GAP_TIMEOUT_MS_DEFAULT=1500
MAX_BODY_BYTES=5242880
```

- `RULE_COMPILER_*` configure the optional translator. Leave them empty unless
  you want the fallback for paraphrases outside the deterministic compiler.
- `RULE_COMPILER_TIMEOUT_SECONDS` is clamped to ≤ 6 s in code, leaving margin
  under the grader's 8 s request limit.
- `RULE_COMPILER_STRICT=true` returns `422 COMPILATION_FAILED` for an
  untranslatable rule (official §1.8). The default keeps the night running and
  reports the limitation through ERROR logs and `/diagnostics`.
- `MAX_BODY_BYTES` caps request bodies (5 MiB default).

Secrets: set `RULE_COMPILER_API_KEY` in the host dashboard only. Never commit
`.env` (git-ignored). The key is never logged; `httpx`/`httpcore` logs are
pinned to WARNING so headers cannot leak.

## 6. Pre-deployment checks

Run from a clean checkout:

```bash
python --version                  # 3.12+
python -m pip install -r requirements.txt
python -m pytest -q               # 242 passed
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

In another terminal:

```bash
curl -i http://127.0.0.1:8000/health
curl -s http://127.0.0.1:8000/diagnostics
python scripts/night0_replay.py --base-url http://127.0.0.1:8000 \
    --report night0_report.json
```

The replay must print `ALL PASSED` (7/7) and write the report. It keeps the
official wave structure and compares full bodies. `problem_set/` is
git-ignored; place the official fixture there before running it.

Also confirm:

- `git status` contains no `.env`, key, log or scratch file;
- `requirements.txt` resolves (verified with `pip install --dry-run`);
- the start command above works with `PORT` unset (falls back to 8000).

## 7. Deployment steps (Render, the prepared path)

1. Push the frozen commit to the repository the host can see (this workspace
   has no push authorization; do this from an authorized checkout).
2. In Render, **New → Blueprint**, select the repository, and apply
   `render.yaml`. Or create a Web Service manually with:
   - runtime: Python 3.12
   - build: `pip install -r requirements.txt`
   - start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`
   - instances: 1, autoscaling off, auto-deploy off
   - health check path: `/health`
3. Set `RULE_COMPILER_*` only if the provider fallback is wanted. Leave
   `RULE_COMPILER_STRICT` at `false` unless the organizer requires §1.8 422s.
4. Deploy and wait for the health check to go green (typically < 90 s).
5. Record the deployed commit hash and keep it frozen for the whole evaluation.

Docker alternative:

```bash
docker build -t owlguard .
docker run -p 8000:8000 -e PORT=8000 owlguard
```

## 8. Post-deployment smoke tests

```bash
BASE=https://YOUR-SERVICE.onrender.com
curl -i "$BASE/health"                 # 200 {"status":"ok"}
curl -s "$BASE/diagnostics"            # counters, sessions: 0
python scripts/night0_replay.py --base-url "$BASE" --report night0_public.json
```

Expected replay output: `ALL PASSED`, 7/7, including the out-of-order wave.
Then check:

- a second request reaches the same stateful instance (start a session, send a
  second event, see it accepted);
- 30 concurrent requests keep the ledger exact (the local suite covers the
  algorithm; on the host, watch response times and logs);
- the service is still up after 15 minutes of inactivity (no sleep);
- HTTPS certificate is valid and no authentication is required on
  `/health`/`/decide`.

`/diagnostics` after a replay should show `compile_limitations: 0`.

## 9. Restart, sleep and state-loss consequences

State is in memory: accounts, balances, holds, freezes, fraudster payees,
history, rulesets, sequence state and cached responses.

- A restart (deploy, crash, host recycle, sleep/wake) **loses every session**.
- Any later event for a lost session gets `400 {"error":"UNKNOWN_SESSION"}`.
- A new `SESSION_START` with the same `session_id` starts a fresh night at the
  opening balances; earlier history cannot be recovered.
- There is no shared store and no replay log, by design (a database was not
  required and would add failure modes).

Therefore: one instance, one worker, no sleeping plan, no auto-deploy during
evaluation, and do not restart between the freeze and the end of the window.

## 10. 48-hour operating guidance

- Keep the process running; check `/health` every few minutes externally.
- Watch `/diagnostics`: `sessions` (memory growth), `compile_limitations`
  (should stay 0 with the deterministic compiler), `uptime_seconds` (a reset
  means a restart happened).
- Memory grows with completed nights (≈5 KiB/event measured; ≈1 MiB for a
  200-event night). Size the instance for the expected number of nights; a
  restart clears memory but also loses live sessions.
- If a restart is unavoidable between nights (never during one), a new
  `SESSION_START` recreates the night; start the replay/smoke tests again.
- Keep logs; ERROR lines with `COMPILATION_LIMITATION` are the first thing to
  inspect if a ruleset behaves unexpectedly.

## 11. Secrets checklist

- `.env` is git-ignored; only `.env.example` (empty values) is committed.
- The provider key exists only in the host dashboard.
- Nothing logs headers, keys or full request payloads.
- `/diagnostics` exposes counters only — no tokens, accounts or config.
- `GET /` returns service/version/status only.

## 12. Submission checklist

- [x] Source, tests, replay script, requirements, `.env.example`,
      `.gitignore`, README, Dockerfile, Procfile, `render.yaml`.
- [x] `GET /health` and `POST /decide` verified locally.
- [x] Night 0 replay 7/7 against a live Uvicorn.
- [x] 242-test suite passing.
- [ ] Public HTTPS base URL — **blocked: no hosting credentials**.
- [ ] Deployed commit hash — exists only after deployment.
- [ ] Repository pushed — no push authorization in this workspace.
- [ ] Explanation video — not produced here.
- [ ] Deployment frozen after submission — n/a until deployed.

## 13. What is blocked and why

Only account access is missing. The code, configuration, commands, smoke
tests and documentation are ready; the remaining steps require a Render (or
other host) account and a push to the GitHub repository. Nothing in this
repository claims those steps happened.

Once credentials exist, the work is: push → apply `render.yaml` → set env vars
→ deploy → run §8 → record the commit hash. That is roughly ten minutes.
