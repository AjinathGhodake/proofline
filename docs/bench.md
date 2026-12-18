# Benchmark

One row per run, added by `scripts/bench.sh <config> <sha> <label>` (or `python -m proofline benchrow <config> --label <text>`).

| Run | Tasks passed | Prompt tokens | Completion tokens | Cache read | Cost (USD) | Unpriced calls | Wall time | Median time per passed task | Strong calls |
|---|---|---|---|---|---|---|---|---|---|
| Baseline 1 (15 Dec, pre-3e06c7b) | 1/12 | 5,143,759 | n/a | n/a | $21.34 | n/a | 6m 07s | n/a | n/a |
| Baseline 2a (agent worker on this branch incl. Task 8 loop changes, Claude only,  cap) ([details](bench/baseline-2a-agent-worker-on-this-branch-incl-task-8-loop-changes-claude-only-cap.json)) | 5/14 | 5,550,000 | 374,287 | 8,040 | $5.07 | 0 | 40m 35s | 2m 46s | 223 |
| Ladder weak (Haiku only for every role, USD5 cap) ([details](bench/ladder-weak-haiku-only-for-every-role-usd5-cap.json)) | 5/15 | 9,362,897 | 731,889 | 6,332,579 | $1.04 | 0 | 77m 59s | 1m 19s | 400 |
| Ladder weak b (Haiku only for every role, after find/check/feedback fixes, USD5 cap) ([details](bench/ladder-weak-b-haiku-only-for-every-role-after-find-check-feedback-fixes-usd5-cap.json)) | 2/12 | 9,930,945 | 761,758 | 7,070,335 | $1.02 | 0 | 94m 41s | 2m 07s | 435 |
| Ladder weak c (Haiku only, analysis + priorities + design + names + dependency hold, USD5 cap) ([details](bench/ladder-weak-c-haiku-only-analysis-priorities-design-names-dependency-hold-usd5-cap.json)) | 4/16 | 5,381,383 | 697,284 | 3,701,974 | $0.72 | 0 | 74m 13s | 8m 37s | 221 |

## Verdict, weak-model tools (2026-12-17)

Target: with weak models only, pass at least as many tasks as Baseline 2a, at a fifth of the cost and prompt tokens per passed task, and faster.

| Run | Passed | Cost per passed task | Prompt tokens per passed task |
|---|---|---|---|
| Baseline 2a (Claude agent worker) | 5/14 | $1.01 | 1.11M |
| Ladder weak (Haiku only) | 5/15 | $0.21 | 1.87M |
| Ladder weak b (Haiku only, after find/check/feedback) | 2/12 | $0.51 | 4.97M |

- **Cost target met by Ladder weak, not by b.** Haiku-only costs a fifth of Baseline 2a per passed task, because about 70% of prompt tokens are cache reads. Prompt tokens per passed task are higher than the baseline in both weak runs; the 5x token target is not met.
- **Run b is worse, and the tools are not the cause.** The planner (also Haiku) produced a chain: T01, the core algorithm with no dependencies, blocked, and T02, T03, T05, T07, T08 and later tasks depended on it. Each spent a full step budget finding that what it needs does not exist. In Ladder weak, T01 passed and the chain held. Haiku called `find` 0 times and `check` 6 times, so the new tools were barely used.
- **What follows:** the analyse-prioritise plan adds a shared design, exact interface names per task, must-first ordering and holding tasks whose dependency is blocked (Task 9). Its benchmark (Task 6) is the next measurement against these runs.

## Verdict, analyse-prioritise (2026-12-17, Ladder weak c)

| Run | Passed | Cost per passed task | Prompt tokens per passed task | Not attempted |
|---|---|---|---|---|
| Baseline 2a (Claude agent worker) | 5/14 | $1.01 | 1.11M | n/a |
| Ladder weak (Haiku only) | 5/15 | $0.21 | 1.87M | n/a |
| Ladder weak b (Haiku only) | 2/12 | $0.51 | 4.97M | 0 (all attempted) |
| Ladder weak c (Haiku only, analysis + priorities + design + names + hold) | 4/16 | $0.18 | 1.35M | 10 |
| Ladder weak d (Haiku only, scouts first, hooks, must budget, migrations gate, USD5 cap) ([details](bench/ladder-weak-d-haiku-only-scouts-first-hooks-must-budget-migrations-gate-usd5-cap.json)) | 3/13 | 5,291,535 | 410,295 | 3,502,300 | $0.60 | 0 | 41m 28s | 2m 12s | 211 |

- **Cheapest per passed task so far**, in money and in tokens: $0.18 and 1.35M prompt tokens, against $0.21 and 1.87M for Ladder weak. Total spend $0.72 and 5.38M prompt tokens, about half of run b, because the 10 tasks behind a blocked foundation were held instead of each burning a step budget.
- **Passed count is not up.** 4 passed against 5. The chain is the limit: T02 (the plan generator) was split, two of its parts passed (T13, T14), and the third (T15, the generate endpoint) blocked, holding T03 to T06 and T08 to T12. T07 was also split; T16 passed, T17 blocked, holding T18.
- **T01 passed** this time (it blocked in run b), and the must foundation retry fired as designed (T07).
- **Priorities did not separate anything:** Haiku marked 13 of 14 requirements must. The report counts a requirement delivered only when all its tasks pass, so it shows MUST 0/13.
- **Next levers:** make the planner mark only the true core as must (a cap, e.g. at most a third), and retry a blocked task that holds back many others with more budget or a split before giving up on its dependants.


## Verdict, scouts + hooks + must budget + migrations gate (2026-12-18, Ladder weak d)

Same base (928c323), Haiku only, 20 steps, USD5 cap as run c. 3/13 tasks passed for $0.60 in 41 min (run c: 4/16, $0.72, 74 min). The run ended early: every remaining task was blocked or waited on a blocked one.

- **Must budget worked:** 13 musts cut to 5, and the plan shrank to 10 tasks.
- **Migration tools worked:** Haiku ran `db:generate` and `git rm` on the broken `0001_voyage_plans.sql` by itself (run c could not). The base already held that broken file from an earlier run.
- **New blocker, migration file names:** the plan, and later the split tasks, named exact files (`0002_voyage_plans_columns.sql`, `0002_voyage_plans_v2.sql`). Drizzle names files from its journal, so no agent could produce them; the reviewer also asked for "0002 after an unchanged 0001". Fixed for the planner, reviewer and test writers in 304c5e1; splits are not covered yet.
- **Splits made impossible tasks:** T02's split T11 asked to journal the hand-written 0001 "with drizzle-kit commands only", which drizzle-kit cannot do.
- **T05 ran out of steps** on a large endpoint change; scouts and step hints did not save it, the split then inherited the file-name problem.
- **Next levers:** scrub migration names in split tasks too and stop splits asking for journal repairs; split large endpoint tasks before the first attempt.
| Self recovery 1/7 (Haiku only, USD5 cap) ([details](bench/self-recovery-1-7-haiku-only-usd5-cap.json)) | 8/11 | 640,629 | 85,190 | 211,452 | $0.13 | 0 | 72m 01s | 1m 14s | 56 |
| Self faster checks (Haiku only, USD5 cap) ([details](bench/self-faster-checks-haiku-only-usd5-cap.json)) | 10/10 | 946,846 | 74,301 | 388,602 | $0.15 | 0 | 29m 09s | 0m 31s | 46 |
| Self recovery 1b/7 (Haiku only, USD5 cap) ([details](bench/self-recovery-1b-7-haiku-only-usd5-cap.json)) | 0/10 | 1,707,611 | 207,081 | 947,152 | $0.27 | 0 | 58m 00s | n/a | 128 |
