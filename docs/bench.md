# Benchmark

One row per run, added by `scripts/bench.sh <config> <sha> <label>` (or `python -m proofline benchrow <config> --label <text>`).

| Run | Tasks passed | Prompt tokens | Completion tokens | Cache read | Cost (USD) | Unpriced calls | Wall time | Median time per passed task | Strong calls |
|---|---|---|---|---|---|---|---|---|---|
| Baseline 1 (15 Dec, pre-3e06c7b) | 1/12 | 5,143,759 | n/a | n/a | $21.34 | n/a | 6m 07s | n/a | n/a |
| Baseline 2a (agent worker on this branch incl. Task 8 loop changes, Claude only,  cap) ([details](bench/baseline-2a-agent-worker-on-this-branch-incl-task-8-loop-changes-claude-only-cap.json)) | 5/14 | 5,550,000 | 374,287 | 8,040 | $5.07 | 0 | 40m 35s | 2m 46s | 223 |
| Ladder weak (Haiku only for every role, USD5 cap) ([details](bench/ladder-weak-haiku-only-for-every-role-usd5-cap.json)) | 5/15 | 9,362,897 | 731,889 | 6,332,579 | $1.04 | 0 | 77m 59s | 1m 19s | 400 |
| Ladder weak b (Haiku only for every role, after find/check/feedback fixes, USD5 cap) ([details](bench/ladder-weak-b-haiku-only-for-every-role-after-find-check-feedback-fixes-usd5-cap.json)) | 2/12 | 9,930,945 | 761,758 | 7,070,335 | $1.02 | 0 | 94m 41s | 2m 07s | 435 |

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
