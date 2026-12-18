# Parallel tasks: up to 3 tasks at once, each in its own worktree

**Date:** 2026-12-18. **Status:** draft for Aj's approval.

## Why

Aj's target is **a Tankwise-sized feature in under 30 minutes**, from brief to report, with weak models only.

Today Proofline runs tasks one after another, in one checkout. Here is where the time went on Tankwise:
- the baseline, analysis, spec and plan take about 3 minutes;
- an easy task takes 2–4 minutes;
- a hard task takes 5–13 minutes, almost all of it model steps (a Tankwise test run takes about 30 seconds).

Even when everything passes, 12 tasks in a row take 40 minutes or more. To get under 30, about 3 tasks have to run at once. Recovery decisions (spec 2026-12-18-recovery-decisions) are also needed, so that blocked tasks don't sit idle. The faster test checks are being built separately.

## Goals

1. **Workers.** Up to `tasks.workers` tasks run at once (default 1, which is today's behaviour; 3 for benchmark runs). Each worker uses its own git worktree of the target repo.
2. **Safe picking.** A task can start only when every task it depends on has passed and been merged. It must also share no file with a running task: its `files` and `new_files` are checked against the running tasks' lists and against what they have changed so far.
3. **Merging in start order.** A finished task merges into the run branch in the order tasks started (see point 8 under "Settled after the builder check").
4. **Conflict handling.** If the merge conflicts, or the task's acceptance test or the full suite fails after the merge, the task gets one more attempt, rebased onto the new run branch. If that fails too, it goes to recovery like any other blocked task.
5. **Tests take turns.** Every test run, install and full suite holds one run-wide lock, so all workers can share one database (Tankwise resets its single Postgres). Model calls, scouts, edits and reviews run fully in parallel.
6. **Same limits as today.** The cost cap (`max_usd`), the deadline and the model limiter (`models.max_concurrency`) apply across all workers. The run's evidence (events, state, report) stays one coherent record.

## Non-goals

- **A database per worker** (approach 2). It can be added later as a per-worker env option, if tests turn out to be the bottleneck.
- **Parallel planning or spec phases.** They are already short.
- **Changing how a single task is built.** The ladder, gates and review are unchanged.

## Anti-goals: it fails, even if it technically works, when

- **Committed work is wrong.** For example, a task is merged on top of a change it never saw and breaks it, or two tasks' edits interleave in one checkout.
- **Evidence gets confused.** Events or state from two workers garble each other, or the report credits work to the wrong task.
- **It costs more for the same result.** For example, duplicate work, or repeated rebases that keep burning attempts.
- **`workers: 1` stops behaving exactly like today.**

## Approaches considered

| Approach | Verdict |
|---|---|
| **1. A worktree per worker, one test lock, merge in plan order** | **Chosen by Aj (2026-12-18).** Generic and needs no setup per repo. Model time, which is most of the time, overlaps fully. |
| 2. A worktree and a database per worker | Faster only when tests are slow, and needs per-repo config. Deferred. |
| 3. Parallel thinking only (scouts and planning), edits one at a time | Saves little: edits and tests are most of the time. |

## Design

- **Worktrees.** At the start of the task phase, the orchestrator makes `tasks.workers` worktrees under `<repo>/.proofline/wt/w1..wN`. That folder is added to `.git/info/exclude`.
  - Because they live inside the repo folder, docker mode needs no new mount. A worker's commands run in the same long-lived container, with `-w /w/.proofline/wt/wN`.
  - Each worktree runs the install command once, when created and before any lock is taken, in parallel with the others.
  - Builder's call: whether a Python editable install in the main checkout is good enough, given that cwd goes first on `sys.path`.
- **The worker context.** `WorkerCtx` wraps the run's `Ctx`. It uses its own `root`, `git` and working directory for `sh`, and shares `state`, `ev`, `llm`, `cfg`, `lock`, `run_dir` and `hooks`.
  - Every change to shared state goes through `ctx.lock`, as `save()` does today. `run_task` and the ladder take the worker context where they take `ctx` today.
- **Scheduler.** `phase_tasks` becomes a loop over a small thread pool. It does the following:
  - Picks with today's `next_task` rules, plus the two checks in goal 2.
  - Runs each picked task's `run_task` on a worker thread, in that worker's worktree, branched from the current run branch head.
  - Keeps a merge queue in plan order (goal 3). The merge is a rebase of the worker's commit onto the run branch, then a fast-forward. Then, holding the test lock, it runs the task's acceptance test and, when `full_suite_now()`, the full suite on the run branch.
  - Handles a failure there as goal 4 describes.
  - Still handles messages, the stop deadline, `give_up_held`, recovery decisions and checkpoints between picks, on the main thread.
- **The test lock.** `gates.run_tests`, the baseline, `checkpoint` and install all take `ctx.test_lock`, one run-wide `threading.Lock`. While a worker waits for it, its deadline keeps running: the wait counts as task time, as a slow test does today.
- **Events.** Each event from a worker carries `worker: "wN"`. The dashboard and the report group by task as today, and the report adds `workers` and the peak number of tasks running at once.
- **Config.** All under `tasks`:
  - `workers: 1`;
  - `merge_retry: 1`, the extra attempts after a merge conflict or a red test after the merge.

  Benchmark configs set `workers: 3` and `models.max_concurrency: 4`, so the model limiter doesn't serialize them.

## Constraints

- Weak models only. The task and model logic don't change.
- Python 3.12 and the standard library: `threading` and `concurrent.futures`. No new dependencies.
- `workers: 1` must pass the whole existing suite unchanged, and behave as today: same events, apart from the new `worker` field, which is absent when there is one worker.
- Commits are by Aj only, with no attribution.
- **Who builds it.** Per Aj's rule, Proofline itself builds this with Haiku, so the plan must come in small tasks.

## Done looks like

- A Tankwise run (base 928c323, Haiku, $5, `workers: 3`) reaches its report in under 30 minutes, with at least as many tasks passed as the same config with `workers: 1`.
- Tests that use real worktrees and scripted models show:
  - two independent tasks run at once and merge in plan order;
  - a file overlap keeps them apart;
  - a merge conflict gets one rebased retry, then goes to recovery;
  - tests never run at the same time (the lock is checked by timestamps);
  - `workers: 1` matches today's event sequence.

## Left to the builder

- The thread-pool shape and how the main loop waits (futures and `wait(FIRST_COMPLETED)`).
- How a worker's per-task fields are kept apart from shared state while it runs.
- Worktree clean-up at the end of the run, and on resume after a crash. A resumed run rebuilds the worktrees and re-runs any task that was `running`.

## Settled after the builder check (my calls, Aj to check)

1. **Checkpoints.** A checkpoint runs on the main thread, only while no task is waiting to merge. Running tasks keep going, and they rebase onto whatever the run branch head is when they merge, including a head that was reverted. Blame uses a new `merged_at` field, not `finished_at`.
2. **The retry after a merge.**
   - First, the task is rebased and its tests run again, with no model call. Most non-overlapping work merges this way.
   - If the rebase conflicts or a test goes red, the task gets **one fresh `run_task`** from the new run-branch head, with the whole ladder. This counts as `retry` in its `recovery_used`, so it shares the recovery budget. After that, the task goes to recovery.
3. **Messages, change requests and decisions aimed at a running task.** No cancelling. The action is stored on the task as `t["after_run"]` and applied when the worker finishes, instead of merging:
   - skip, stale or drop: the result is thrown away;
   - retry, split or rewrite: the result is thrown away, then the action is applied.

   Python threads can't be killed, and a cancel flag would touch the whole ladder.
4. **`workers: 1` keeps today's path,** in place, with no worktree and no merge queue. The "same as today" test covers exactly that path.
5. **Test checks.**
   - A worker still runs its acceptance test in its worktree. The agent loop needs that.
   - With more than one worker, the full suite never runs inside a worker. It runs only after the merge, under the lock, and the acceptance test is re-run there only if the rebase was not a fast-forward.
   - `passed_since_cp` is counted at merge time, under the run lock.
6. **Deadlines.**
   - At `stop_new_at`, no new task starts. Running tasks finish and merge.
   - Each worker's task deadline is cut to `final_gate_at`. A task still running then ends as `blocked` ("run deadline"), exactly as a deadline ends a task today.
   - A finished task never waits past `final_gate_at` for a task ahead of it. It merges once that task has been given up.
7. **Installs.**
   - Every install takes the test lock, because Tankwise's install resets the database. Initial installs therefore run one at a time, about 10–40 seconds each.
   - After a merge that changes a lockfile or a migrations folder, each worktree re-installs, under the lock, before its next task.
   - Tankwise's test setup resets and migrates the database at the start of every test run, so a worker's unmerged migration is seen only by its own test runs.
8. **Merge order.** Tasks merge in **the order they started**, not plan order. Then tasks created mid-run (split pieces, recovery follow-ups, change requests) never need a place "above" a running task, and dependencies already decide what can start.
9. **No limit on what a task may edit.** An overlap that the start-time check missed shows up as a rebase conflict and is handled by point 2.
   - Code fact for the builder: inside a worktree, `.git` is a file, not a folder. `Git.clear_lock()` and `worker._safe_restore` must find the worktree's own lock file (with `git rev-parse --git-dir`).
