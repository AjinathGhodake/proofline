# Parallel Tasks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **For this plan:** by Aj's rule of 2026-12-18, Proofline itself builds it with Haiku only, after the recovery-decisions parts. Each task below is one Proofline run, with the task text as the brief, on a separate clone of this repo on Anvil.

**Goal:** Up to `tasks.workers` tasks run at once, each in its own git worktree. Test runs and installs take turns behind one lock, and finished tasks merge into the run branch in the order they started.

**Architecture:** A new module `proofline/workers.py` holds:
- `WorkerCtx`, the per-worker view of the run context;
- worktree set-up and refresh;
- the start check;
- the merge step.

`orchestrator.phase_tasks` keeps today's path for `workers: 1`, and gets a pool loop for `workers > 1`. `gates`, `repo`, `toolchain`, `worker` and `report` get small, local changes.

**Tech Stack:** Python 3.12, `threading` and `concurrent.futures`, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-18-parallel-tasks-design.md` (approved 2026-12-18). Its "Settled after the builder check" section is binding.

## Global Constraints

- Config under `tasks`:
  - `workers: 1` (1 = today's in-place path, unchanged);
  - `merge_retry: 1`.
- Worktrees live at `<repo>/.proofline/wt/w1..wN`, and `.proofline/wt/` is added through `Git.ensure_excludes`.
- In docker mode a worker's commands run in the run's container with `-w /w/.proofline/wt/wN`.
- One run-wide `ctx.test_lock` (`threading.Lock`) is held by every test run, every install and every checkpoint suite.
- Tasks merge in **the order they started**. After the merge, the full suite runs only on the main checkout, never inside a worker, when `workers > 1`.
- With more than one worker, events from a worker carry `worker: "wN"`. With one worker the field is absent.
- A rebase conflict, or a red test after the merge, gets one fresh `run_task` from the new head. That retry is recorded as `retry` in `t["recovery_used"]`. A second failure leaves the task blocked, for recovery.
- No new dependencies. Match the existing style. Commits are by the repo's git user only, with no Co-Authored-By or Claude/Anthropic attribution.

## Review Focus

1. **A stale `index.lock` in a worktree** is cleared, because `.git` is a file there. Test: `test_clear_lock_in_worktree` (Task 2).
2. **Two workers both want to run tests:** the runs never overlap in time. Test: `test_test_runs_never_overlap` (Task 1).
3. **A rebase conflict:** the run branch is left exactly as it was, and the task gets its one retry. Test: `test_conflict_leaves_run_branch_and_retries_once` (Task 6).
4. **A message targets a running task:** the action is applied when the task finishes, and the result is not merged. Test: `test_skip_of_running_task_discards_result` (Task 8).
5. **`workers: 1`:** the event sequence for a scripted two-task run is identical to today's. Test: `test_single_worker_path_unchanged` (Task 7).

---

### Task 1: Config and the run-wide test lock

**Files:**
- Modify: `proofline/config.py`, `proofline/orchestrator.py` (`Ctx.__init__`: `self.test_lock = threading.Lock()`), `proofline/gates.py` (`run_tests` holds `ctx.test_lock` when the ctx has one)
- Test: `tests/test_workers.py` (new)

**Interfaces:**
- Produces: `ctx.test_lock`; the config keys `tasks.workers` (1) and `tasks.merge_retry` (1). `gates.run_tests` wraps its `ctx.sh` calls, including the `fix_missing` re-run, in `with getattr(ctx, "test_lock", nullcontext())`.

- [ ] **Step 1: Write the failing tests:**
  - `test_workers_defaults`: `DEFAULTS["tasks"]["workers"] == 1` and `merge_retry == 1`.
  - `test_test_runs_never_overlap`: two threads each call `gates.run_tests` on a stub ctx whose `sh` records start and end times and sleeps 0.2 s. The two intervals don't overlap.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest -q tests/test_workers.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Also wrap the baseline's install `ctx.sh` call and `checkpoint`'s suite in `ctx.test_lock`.
- [ ] **Step 4:** Run the focused tests, then the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message `Workers: config and a run-wide test lock`.

### Task 2: Git works inside worktrees

**Files:**
- Modify: `proofline/repo.py`, `proofline/worker.py` (`_safe_restore` uses `ctx.git.git_dir()`)
- Test: `tests/test_workers.py`

**Interfaces:**
- Produces, as methods on `Git`:
  - `git_dir() -> Path`: from `rev-parse --git-dir`, resolved against the root.
  - `clear_lock()`: uses `git_dir()`.
  - `add_worktree(path: Path, sha: str)`: `worktree add --detach <path> <sha>`, replacing a stale registration with `worktree prune` first.
  - `remove_worktree(path: Path)`
  - `rebase_onto(sha: str) -> bool`: True when clean. On a conflict it runs `rebase --abort` and returns False.
  - `ff_to(sha: str)`: `merge --ff-only <sha>`.

- [ ] **Step 1: Write the failing tests** (real git in tmp_path):
  - `test_clear_lock_in_worktree`
  - `test_add_and_remove_worktree`
  - `test_rebase_onto_clean_and_conflict`: on a conflict it returns False, the worktree HEAD is unchanged, and there is no rebase in progress.
  - `test_ff_to_moves_main_checkout`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Git: worktrees, rebase and fast-forward; lock clearing works in a worktree`.

### Task 3: The worker context

**Files:**
- Create: `proofline/workers.py`
- Modify: `proofline/toolchain.py` (`wrap(cmd, root, ex, container, workdir: str = "/w")`; the docker command uses `-w {workdir}`)
- Test: `tests/test_workers.py`

**Interfaces:**
- Consumes: `Git` (Task 2).
- Produces:
  - `class WorkerCtx` built as `WorkerCtx(ctx, name: str, path: Path)`.
  - Its own attributes are `root=path`, `git=Git(path, ...)` with the run's author settings, and `name`.
  - `sh(cmd, timeout)` runs in `path`; in docker mode it uses `workdir=f"/w/{path.relative_to(ctx.root)}"`.
  - `files()` lists the worktree.
  - `full_suite_now()` returns False.
  - `ev` wraps `ctx.ev` and adds `worker=name` to each event.
  - Every other attribute (`state`, `cfg`, `llm`, `lock`, `test_lock`, `run_dir`, `hooks`, `save`, `beat`, `stop_new_at`, ...) is passed through to `ctx` with `__getattr__`.

- [ ] **Step 1: Write the failing tests:**
  - `test_worker_ctx_uses_own_root_and_shares_state`
  - `test_worker_events_carry_worker_name`
  - `test_docker_wrap_uses_worktree_workdir`: `wrap(..., workdir="/w/.proofline/wt/w2")` contains `-w /w/.proofline/wt/w2`.
  - `test_worker_never_runs_full_suite`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Workers: a per-worker context over its own worktree`.

### Task 4: Make and refresh worktrees

**Files:**
- Modify: `proofline/workers.py`
- Test: `tests/test_workers.py`

**Interfaces:**
- Consumes: `WorkerCtx` (Task 3), `Git.add_worktree` (Task 2), `ctx.test_lock` (Task 1).
- Produces:
  - `make_worktrees(ctx, n: int) -> list[WorkerCtx]`: makes `w1..wN` at `ctx.git.head()`. It adds `.proofline/wt/` to the excludes. It runs `ctx.tc["install"]` (when set) in each worktree, one at a time under `test_lock`, and records `installed_at_sha`.
  - `refresh(wctx, head: str) -> None`: resets the worktree to `head` (`reset --hard` and `clean -fd`, keeping ignored dependency folders). It re-runs install under the lock only when, between `installed_at_sha` and `head`, a lockfile (`package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `uv.lock`, `poetry.lock`, `requirements*.txt`) or a migrations folder (`ctx.tc["migrations"][*]["out"]`) changed.
  - `remove_worktrees(ctx, workers)`

- [ ] **Step 1: Write the failing tests:**
  - `test_make_worktrees_installs_one_at_a_time`: the install intervals don't overlap.
  - `test_refresh_reinstalls_only_after_lockfile_or_migration_change`
  - `test_worktrees_are_excluded_from_git`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Workers: make, refresh and remove worktrees`.

### Task 5: Which task may start

**Files:**
- Modify: `proofline/workers.py`
- Test: `tests/test_workers.py`

**Interfaces:**
- Produces: `can_start(t: dict, running: list[dict], tasks: list[dict]) -> bool`. It returns True only when both hold:
  - every id in `t["dep_ids"]` belongs to a task with status `passed` or `already-satisfied` that has `merged_at` (with one worker, `merged_at` isn't required);
  - `set(t.files + t.new_files)` doesn't intersect any running task's `files + new_files + changed_so_far`, where `changed_so_far` is `r.get("changed") or []`, kept up to date by the worker.

- [ ] **Step 1: Write the failing tests:**
  - `test_dependency_must_be_merged`
  - `test_file_overlap_blocks_start`
  - `test_changed_so_far_counts_as_overlap`
  - `test_independent_tasks_may_start_together`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Workers: start a task only when its dependencies merged and no running task shares a file`.

### Task 6: Merge a finished task

**Files:**
- Modify: `proofline/workers.py`, `proofline/orchestrator.py` (`checkpoint` blames by `merged_at` when it is present, else by `finished_at`)
- Test: `tests/test_workers.py`

**Interfaces:**
- Consumes: `Git.rebase_onto`, `Git.ff_to` (Task 2); `gates.run_tests`; `ctx.full_suite_now()` on the main ctx.
- Produces: `merge_task(ctx, wctx, t: dict) -> str`, which returns `"merged"`, `"retry"` or `"blocked"`.
  - It rebases the worktree's commit onto `ctx.git.head()`. Then, under `test_lock`:
    - if the rebase was not a fast-forward, it re-runs the task's acceptance test (`t["test_file"]`) in the worktree;
    - if `ctx.full_suite_now()`, it runs the full suite in the worktree.
  - On success it calls `ctx.git.ff_to(worktree head)`, sets `t["merged_at"]` and `t["commit"]` to the new sha, and increments `st["passed_since_cp"]` under `ctx.lock`.
  - On a conflict or a red test, the run branch is untouched:
    - if `"retry"` is not yet in `t["recovery_used"]` and `merge_retry > 0`, it appends `"retry"`, sets the task back to `pending` with `recovery_front: True` and the note `merge: <reason>`, and returns `"retry"`;
    - otherwise it sets the task to `blocked` with the note `merge: <reason>` and returns `"blocked"`.
  - It emits `task.merged` or `task.merge_failed`, with `reason`.

- [ ] **Step 1: Write the failing tests** (real git, scripted test runs):
  - `test_clean_merge_fast_forwards_and_sets_merged_at`
  - `test_conflict_leaves_run_branch_and_retries_once`
  - `test_red_after_rebase_retries_then_blocks`
  - `test_checkpoint_blames_by_merged_at`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Workers: merge in start order, one retry after a conflict or red test`.

### Task 7: The pool loop

**Files:**
- Modify: `proofline/orchestrator.py` (`phase_tasks`: `if workers <= 1:` keeps today's loop exactly; else calls `workers.run_pool(ctx, watcher)`), `proofline/workers.py`
- Test: `tests/test_workers.py`

**Interfaces:**
- Consumes: Tasks 3–6, `next_task`, `give_up_held`, `checkpoint`, `apply_message`/`apply_cr`, and `recovery.on_blocked` (when present).
- Produces: `run_pool(ctx, watcher) -> None`, with this behaviour:
  - Uses a `ThreadPoolExecutor(max_workers=n)`. Each submitted job is `refresh(wctx, ctx.git.head())`, then `run_task(wctx, t)`, with the task's deadline cut to `ctx.final_gate_at()` (or the equivalent margin).
  - The main thread loops:
    - it applies messages, then picks tasks with `next_task` plus `can_start` while there is a free worker and `time < stop_new_at`;
    - it waits on `FIRST_COMPLETED`, and merges finished tasks in start order through `merge_task`;
    - it runs `recovery.on_blocked` for blocked ones (if recovery is on), and `checkpoint` only while nothing is waiting to merge;
    - it calls `give_up_held` when nothing can start and nothing is running.
  - After `stop_new_at` it starts nothing new and waits for the running tasks.
  - At the end it calls `remove_worktrees`.
  - It records `st["peak_workers"]`.

- [ ] **Step 1: Write the failing tests** (scripted `run_task` that sleeps and commits a file):
  - `test_two_independent_tasks_run_at_once`: their run intervals overlap, and both merge in start order.
  - `test_dependant_waits_for_merge`
  - `test_no_new_task_after_stop_time`
  - `test_single_worker_path_unchanged`: with `workers: 1`, the scripted run's event kinds equal the sequence recorded before this change.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Workers: run up to N tasks at once with a merge queue`.

### Task 8: Actions on a running task wait for it to finish

**Files:**
- Modify: `proofline/orchestrator.py` (`apply_message` and `apply_cr`: when a target task's status is `running`, store the action as `t["after_run"] = {"kind", "command", "guidance"}` instead of applying it), `proofline/workers.py` (`run_pool`: after a worker finishes, if `after_run` is set, throw away the worktree result, pop the action and apply it, and don't merge)
- Test: `tests/test_workers.py`

**Interfaces:**
- Produces: `t["after_run"]`, and `apply_after_run(ctx, t) -> None` in `workers.py`.

- [ ] **Step 1: Write the failing tests:**
  - `test_skip_of_running_task_discards_result`: the run branch has no commit from it, and its status is `skipped`.
  - `test_retry_of_running_task_requeues_after_finish`
  - `test_stale_cr_on_running_task_applies_after_finish`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Workers: messages and change requests for a running task apply when it finishes`.

### Task 9: Report, docs and the benchmark config

**Files:**
- Modify: `proofline/report.py` (summary line: `workers: N, peak at once: M`, shown only when N > 1), `factory.ladder.example.yaml` and `docs/design.md` (describe `workers` and `merge_retry`)
- Test: `tests/test_report.py` (or the existing report test file)

**Interfaces:**
- Consumes: `st["peak_workers"]` and `cfg.tasks.workers`.

- [ ] **Step 1: Write the failing tests:**
  - `test_report_shows_workers_when_parallel`
  - `test_report_silent_for_one_worker`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the full suite.
- [ ] **Step 5: Commit** with the message `Report and docs: parallel workers`.
