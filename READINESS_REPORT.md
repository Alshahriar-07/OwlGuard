# OwlGuard — Readiness Report

Date: 10 December 2026, ~21:10 BST
Repo: https://github.com/Alshahriar-07/OwlGuard
Production (checked): https://owlguard.onrender.com

## Verdict

**CONDITIONALLY READY.** The service answers the graded contract correctly in every
executed local test and in the public check, but **the deployed instance still runs
the previous commit** (`41411ff`). Render auto-deploy is OFF: redeploy commit
**`e82092d`** and rerun the public check before submitting.

| Area | Status | Evidence |
|---|---|---|
| English rule compiler | GREEN (locally) | 36 hand-written corpus cases + full suite, executed |
| Features & built-in facts | GREEN | 49/49 keyword spellings hand-computed, executed |
| `facts` object | GREEN | End-to-end test with 2 enabled + 1 disabled rule, executed |
| Multiple-match aggregation | YELLOW | Not specified by either PDF; behaviour unchanged (see below) |
| Ledger & pipeline | GREEN | Hand-calculated balances, holds, freeze, INTERNAL, verdicts |
| Sequencing / idempotency / validation | GREEN | All 6 × 400 codes and both 409 codes executed end-to-end |
| Concurrency & isolation | GREEN | Local suite + 30 concurrent requests against production |
| Public deployment | YELLOW | PASS on `41411ff`; code changed since → redeploy + rerun |
| Optional stress / memory / audit | NOT TESTED | Out of time |

## What was tested, what failed, what was fixed

Baseline: 242 passed. Final: **282 passed, 0 failed, 0 skipped** (`python -m pytest`),
`python -m compileall app tests scripts` exit 0.

Four genuine defects were found by writing a new corpus of 36 rule texts with
hand-derived ASTs (expected values taken from the two PDFs, never from the
compiler). All are fixed in one commit, **`e82092d`**, because they share the
leaf/list parsing path:

1. **A comma between two quoted list values split a group.**
   `Any one of these: the memo contains any of these, ignoring case: "cash", "loan"; …`
   became `any( the memo contains any of these , ... )` and failed; a comma after a
   list intro (`these, ignoring case:`) was split the same way. Fixed in
   `_split_on_commas` / `_merge_list_intro_parts`.
2. **Quoted list values containing " and " were split into two values.**
   `"Cash and Carry", "loan"` compiled to `['"cash', 'carry"', 'loan']`. Fixed by a
   quote-aware `_split_list_items`.
3. **The count prefix "the number of …" was treated as extra prose.**
   `the number of days since the customer was last active is 180 or more` was
   rejected instead of `{fact: event.customer.last_active_days, op: gte, value: 180}`.
   Fixed in `_candidate_leftovers`.
4. **Type-strictness wording and age-band range wording were rejected.**
   `whether the payee is new equals the number 1` (the example of Rule Language
   §1.4) and `the customer is aged 46 to 59` did not compile. Fixed with
   `_TYPED_EQUALS` and an optional clause prefix.
5. **A feature window the table does not define now compiles to a missing fact.**
   `failed to log in … in the 40 minutes before this event` previously failed the
   rule; per Rule Language §1.6 item 5 it now reads a fact that is missing
   (`f.failed_logins_40m`), so the rule never matches, and no 422 is produced.

No expected value was ever adjusted to make a test pass. New regression tests:
`tests/test_compiler_corpus.py` (36 cases: outcome first/last, one and two
sentences, both/and, either/or, all-of-these, any-one-of-these, spoken
"three things", "not the case that" over a group, `is one of` / `is none of`
including one-element lists, `contains any of these, ignoring case` with Bangla
and with "and" inside a value, `is missing or null`, `is not equal to` /
`something other than`, every boundary form, typed number/string/boolean,
empty list, empty group, quoted open text, plain enum words, every reason,
freeze and stop phrase, an unknown concept, and an undefined feature window) and
`tests/test_spec_gaps.py` (facts object with a disabled rule; null for a missing
fact; verdicts on unprocessed/abandoned seqs).

## Multiple-match aggregation (step 4 finding)

Both PDFs were searched. **No sentence defines how several matching rules
combine into one decision.** The only related wording is:

- Problem Statement §8.2, p. 11: *"reason_codes — From the matched rules, or one
  system code from the pipeline. Order matters."* and *"matched_rules — Rule ids
  in evaluation order."*
- Rule Language §1.2, p. 4: *"stop — If this rule matches, no later rule is
  evaluated. A stop rule that does not match has no effect."*

Neither document states precedence, a strongest-decision merge, or which reason
survives. Per the brief, the current behaviour is **unchanged**: rules run by
priority then id, each match appends its id and reason, the last match sets the
effective decision, a `stop` match ends evaluation, and the default applies when
nothing matches.

## Public deployment results

Executed against `https://owlguard.onrender.com` with fresh session ids only:

- `GET /health` → `200 {"status":"ok"}` in 311 ms.
- Night 0 (P-03) replay, fresh session `S-PUB-16a6e264`: **7/7 deliveries matched**
  status and full body in 0.59 s.
- 30 concurrent money-out requests on one account (opening 500, 30 × 100):
  all HTTP 200, **5 APPROVE / 25 DECLINE**, final `balance_after` 0, in 0.31 s —
  no overspending, no 8 s timeouts.
- Report saved locally as `night0_public.json` (untracked).

**Caveat:** this run hit commit `41411ff`, not `e82092d`. The compiler change does
not alter Night 0 (the published rules compile identically — `tests/test_night0.py`
passes), but the brief requires the check to run after the new deploy, so the
post-deploy rerun is **NOT TESTED**.

## Remaining risks and NOT TESTED items

- **Redeploy not done.** Until `e82092d` is deployed, production does not contain
  the four compiler fixes. Rerun `/health`, the Night 0 replay and the 30-request
  concurrency check afterwards.
- **Aggregation is unspecified** (above). A hidden night with two matching rules
  of different decisions could disagree with the grader if it uses another
  convention. No change was made.
- **Unparseable rules do not 422.** `RULE_COMPILER_STRICT` is not set in
  production (default false) and the LLM provider keys are empty, so a text
  outside the deterministic grammar compiles to a never-matching rule (with a
  logged `COMPILATION_LIMITATION`) rather than 422. This is deliberate: a 422
  fails the event and, for SESSION_START, every later rule-engine answer.
- **Unknown concepts** compile to a missing fact (permitted by Rule Language
  §1.6/§1.7) instead of 422.
- **State is in one process.** A Render restart mid-night loses that night's
  balances and history. Unavoidable under the "no database / one process"
  constraint.
- NOT TESTED: 50-request stress, 500-event replay timing, memory growth over a
  48-hour window, dependency audit, and the post-deploy public rerun.

## Final commit

`e82092d` — fix(compiler): quoted lists, count prefixes, typed comparisons,
undefined windows.

**Action required:** trigger a manual Render deploy of `e82092d`, then rerun the
public check (health, Night 0 replay with a fresh session id, 30-request
concurrency) and update the "Public deployment" row above from the new run.
