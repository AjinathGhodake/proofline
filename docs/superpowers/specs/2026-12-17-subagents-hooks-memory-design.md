# Subagents, pre/post hooks and memory management: design

**Date:** 2026-12-17
**Status:** approved by Aj through the `/superpowers:writing-plans` request ("include subagents, also hooks pre and post, it will make it robust and happen the memory management also"). The calls marked *my call* below are open for him to correct.

## Why

Run c (2026-12-17) passed 4 of 16 tasks. The root blocker, T15, failed because Haiku spent its 20 steps exploring: it read and edited `orders.ts` and `planning.ts` and only wrote `routes/plans.ts` at step 20. Two things went wrong:

- **Exploring and editing share one budget and one context.** Every read costs a step, and the read results crowd the conversation until compaction clears them. Once they are cleared, the agent reads the same files again.
- **Nothing reacts while a task goes wrong.** The loop's only checks run when the agent calls `done`. Nobody notices "half the steps are gone and no code has changed", and an operator has no way to plug in checks without editing Proofline.

Today Proofline has no subagents, no hooks, and only two kinds of memory: run notes (`notes.md`, one run) and compaction (`compact()`, which forgets).

## Goals

1. **Subagents:** the task agent can hand a read-only question to a scout. The scout explores in its own context and with its own step budget, and returns a short answer that stays in the task's memory.
2. **Pre and post hooks** around every task and every agent action:
   - Built-in hooks that make the loop robust.
   - Shell hooks an operator configures in `factory.yaml`, with Claude Code semantics (JSON on stdin; exit 2 blocks).
3. **Memory management** at three levels:
   - **Working memory within a task:** findings survive compaction.
   - **Run memory:** the existing notes.
   - **Repo memory across runs:** notes that proved useful are carried into the next run on the same repo.

## Non-goals

- Parallel tasks. They are still one at a time, because tasks share one git working tree.
- Subagents that edit code. Scouts only read.
- Strong-model fallback. Scouts use the weak `fast` role.
- Changing the ladder rungs, gates or review.

## Anti-goals: what would count as failure even if it works

- **Scouts cost more than they save.** Check this with a bench run against run c: cost per passed task must not rise.
- **A broken hook kills a run.** A hook error is logged and ignored. Only an explicit exit 2 from a `pre_action` hook blocks an action.
- **Repo memory poisons later runs with wrong lessons.** Only notes used at least twice are promoted, memory is capped, and `memory.enabled: false` turns it off.

## Constraints

- **Weak models only** (Haiku stands in for open-weight models). Scouts run on role `fast`.
- **The token cap still holds.** Scout prompt tokens count toward the task's `max_task_tokens`.
- **Everything is on by config and testable offline** with the existing `FakeLLM` loop tests.

## Approaches considered

| Approach | Verdict |
|---|---|
| **A. Scout as an agent action and an optional pre-task hook; hooks as an in-process registry plus config shell hooks; memory by pinning messages in `compact()` and by promoting notes to a per-repo notes file** | **Chosen.** Small seams in code that already exists (`run_agent`, `run_task`, `compact`, `notes`). Each piece can be tested alone. |
| B. Planner/worker split, where a scout plans every task and a worker edits | Doubles the calls on easy tasks, and run c shows the planner already exists (design + names). |
| C. Hooks only as shell commands | Built-in robustness hooks would then need a shell per action, which is slow and fragile. |

## Design

### Subagent: `scout` (*my call*: the name, and the limits below)

- **The action:** `{"action": "scout", "question": "..."}`.
  - It runs a child loop on role `fast` with the read-only actions `read`, `grep`, `ls` and `find`, using the parent's `Toolbox`.
  - The child finishes by replying `{"action": "answer", "text": "..."}`.
- **Limits:**

  | Setting | Default | Meaning |
  |---|---|---|
  | `tasks.scout_steps` | 8 | Child steps per scout. These do not count toward the parent's `max_steps`. |
  | `tasks.scouts_per_attempt` | 3 | Scouts allowed per attempt. 0 turns the action off. |
  | Answer length | 1,500 characters | Longer answers are cut. |

- **Failure is not fatal.** If the scout runs out of steps without answering, the parent gets a `[scout: no answer …]` observation with ok=False, and the loop continues.
- **Pre-task scout:** with `tasks.scout_first: true` (default false; the bench config turns it on), a built-in pre-task hook runs one scout before the loop. Its question is fixed: which files, functions and line ranges to change, and which exact names to use.
  - The answer is stored in `t["scout_brief"]`.
  - It is shown in the loop's opening message under `WHAT A SCOUT FOUND`.
- **Records:** each scout writes a transcript, `transcripts/<tid>-a<n>-scout<k>.json`, and emits an event `agent.scout` with its steps, tokens and whether it answered.

### Hooks (`proofline/hooks.py`)

- **Events:** `pre_task(t)`, `post_task(t, status)`, `pre_action(t, action)` and `post_action(t, action, obs)`.
- **Built-in hooks** are Python callables registered in code. They run first.
- **Shell hooks** come from config, as a list of `{event, match, cmd, timeout_s}`:
  - `match` is a regex on the action name for action events, or on the task id for task events.
  - The hook gets JSON on stdin, with `event`, `task`, `action`, `args`, `ok`, `text` (≤2,000 characters) and `status`.
  - **Exit 0:** stdout (≤1,000 characters), if any, is appended to a `post_action` observation.
  - **Exit 2:** on `pre_action`, the action does not run, and stderr becomes the observation (ok=False). On other events, exit 2 is treated like any other non-zero exit.
  - **Any other non-zero exit or a timeout:** a `hook.error` event, and the run carries on.
- **Built-in action hooks** (always on):
  - **`budget_hint`** (post_action): once 5 or fewer steps are left, it appends `[N steps left: finish the change and call done, or call stuck with a split]`.
  - **`wander_guard`** (post_action): fires once per attempt, when half of `max_steps` is used and no file other than the acceptance test has changed. It appends a nudge to stop exploring, edit now, and use `scout` for open questions.

### Memory

- **Working memory:**
  - A message carrying `"pin": True` is never cleared by `compact()`.
  - `compact()` strips the `pin` key from what it returns, so providers never see it.
  - Scout answers are pinned.
- **Run memory:** `notes.md`, unchanged, plus `notes.prune(dir, keep)`.
- **Repo memory:**
  - It lives at `<memory.dir>/<memory.key or repo dir name>/notes.md`. The default `memory.dir` is `~/.proofline/memory`.
  - It is read through the existing `notes.read` with a cap of `memory.tokens` (default 800).
  - It is shown in the pack prefix and the agent opening as `PROJECT MEMORY (lessons from earlier runs on this repo)`.
  - At the start of the report phase, `memory.promote` adds each run note with a count of 2 or more, then prunes the file to the 60 most-used notes.
  - `memory.enabled` defaults to true.

## Left to the builder

The wording of the prompts, the event field names beyond those listed here, and the test fixtures.

## Follow-up (not in the plan)

A weak bench (run d) on Anvil with `scout_first: true`, compared with run c, as a row in `docs/bench.md`.
