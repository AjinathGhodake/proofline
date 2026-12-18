# Recovery decisions: when a task gets stuck, Proofline decides how to go on

**Date:** 2026-12-18. **Status:** draft for Aj's approval.

## Why

Runs c and d with Haiku show that most lost work isn't the agent failing to code. It is the factory not acting on what the agent told it:

- **Impossible tasks.** The planner and the splitter wrote tasks that no agent can finish: a named migration file Drizzle cannot produce (T02, T14), or "journal this file with drizzle-kit only" (T11). Haiku explained why each time. The factory then retried, or split, with the same flaw.
- **One block stops the run.** Run d ended after 41 of 100 minutes, with $4.40 of $5 unspent. 10 of 13 tasks were blocked, or waited on a blocked task.
- **Big tasks run out of steps** (T05, T15), and are split only after every rung has failed.
- **Damage carries over.** A broken file from an earlier run sat in run d's starting commit.

Today's recovery is a fixed sequence in `orchestrator.requeue_blocked`: retry on the next model, then split. A blocked "must" task that other tasks wait on gets one early retry (`_foundation_retry`). Sub-tasks of a split are never retried. None of this reads *why* the task failed.

Aj's goal, in his words: when a run hits a problem, Proofline should find the recommended way forward and take that decision itself most of the time. It should ask a human only about some problems, and give options with a recommendation when it does. It must keep working with weak models only (Haiku stands in for open-weight models).

## Goals

1. **Decide.** Whenever a task ends blocked, Proofline picks a way forward from a fixed menu. The decision uses evidence: the agent's stuck reason, the last failed check, review objections, the attempt history, how many tasks wait on it, and its priority.
2. **Record.** Every decision is written down: the options it considered, the one it chose, why, and what it cost. Decisions appear in the run report and on the dashboard.
3. **Ask without stopping.** Only two kinds of decision ask a human: dropping a "must" task, and changing what a requirement means. The run never waits for the answer. It goes ahead with its recommendation, and a person can overrule it later through the existing message inbox.
4. **Stay bounded.** The same way forward is tried at most once per task (counting the task's split pieces). Recovery spends from the run's normal cost and time caps, and never beyond them.
5. **Stay generic.** Nothing here is specific to Tankwise or Drizzle.

## Non-goals

- Making the agent itself smarter: prompts, step budgets per rung, scouts. Those are separate levers.
- Recovering from failures outside a task: install failure, a red baseline, a model outage. Those keep today's handling.
- Fixing the reported migration-name bug in splits on its own. `split_task` goes through `_plan`, so it already gets the scrub from 304c5e1. The general "rewrite the impossible part" covers the rest.

## Anti-goals: it fails, even if it technically works, when

- It loops: retrying, splitting and rewriting the same task until the time runs out.
- It hides lost scope. A dropped requirement must show as **not delivered** in the report, never as done.
- It weakens a requirement silently. Changing what a requirement means is always asked about and recorded.
- It costs more than the work it saves. The decision call must stay small: one structured call on the plan role, with no tools.

## The menu (approved by Aj 2026-12-18)

| Way forward | Fits when | Action | Asks a human? |
|---|---|---|---|
| `rewrite` | Part of the task is impossible as written (the agent says so, and the reason is about the task, not the code) | New steps without that part, same goal and requirements; one retry | No |
| `split` | Out of steps with real progress, or the stuck reason lists several separate pieces | Today's `split_task`, with the decision's reason as guidance | No |
| `more_steps` | Close: the acceptance test exists and was nearly green, or the agent says it needs N more steps | One retry with `max_steps` raised (cap: 2× the configured value) | No |
| `fix_base` | The cause is in the starting repo, not in this task (a broken file from before the run) | Insert a small repair task first; the blocked task depends on it and is retried after | No |
| `replan_later` | The task finished differently than later tasks assume (a name or shape changed), or a blocked task's dependants can proceed with a changed plan | Rewrite the steps of named pending dependants | No |
| `defer` | A should/could task that others wait on, when they can proceed without it | Remove it from its dependants' `deps`, move it to the end | No |
| `drop` | Impossible as asked, or one more try costs too much | Status `dropped`; the requirement is reported not delivered, with the reason | **Yes, if must** |
| `reinterpret` | The only way through changes the behaviour asked for | Pick the nearest workable meaning, rewrite the steps, record the old and new meaning | **Yes** |

## Approaches considered

| Approach | Verdict |
|---|---|
| **A. One decision call, fenced by code** | **Recommended.** Code works out which options are allowed: the menu minus options already used, options the budget can't pay for, and options whose preconditions fail. One small JSON call on the `plan` role picks one, given the evidence and the allowed list. Code validates the answer, falls back to a deterministic default if the call fails, and applies it. The model handles what rules can't read ("this file name can't be produced"). Code keeps it bounded and cheap. |
| B. Rules only | Cheap and predictable, but it can't read the meaning of a stuck reason, which is exactly where runs c and d failed. |
| C. The agent picks its own way forward in its `stuck` action | Free, since no extra call is needed. But the agent sees only its own task: not dependants, priorities, budget or earlier decisions. It would also make the stuck action harder for a weak model to use. Its reason and split proposal stay as evidence for A. |

I chose A. Aj handed over the how, so this is my call, which he can change.

## Design (approach A)

- **Where it runs.** Wherever a task ends `blocked` and the run has time left (more than `tasks.max_minutes × 0.5` before `stop_new_at`, as today). That covers the end of the ladder in the main loop and the moments where `_foundation_retry` and `requeue_blocked` act now. The decision replaces both: they become the deterministic fallback when the call fails.
- **Evidence pack** (capped at about 3k tokens): task title, steps, files, priority and requirements; the last 2 history entries (ended, last_gate); the agent's last stuck reason and split proposal; the last review problems; the ids, titles and priorities of tasks that depend on it; the options already used on this line of work; time and USD left.
- **The call.** The new prompt `prompts/recover.md` asks for `{"choice": "<option>", "why": "...", "options": [{"option", "fits", "cost"}], "params": {...}}`, where `params` depends on the option:
  - `rewrite`/`reinterpret`: new `steps`;
  - `more_steps`: `steps_needed`;
  - `fix_base`: `title`, `steps`, `files`;
  - `replan_later`: `{task_id: new_steps}`;
  - `split`: optional `guidance`.

  It uses `ask_json` on the `plan` role with tries=2.
- **The fence (code).**
  - The choice must be in the allowed list.
  - Planned text goes through `gates.scrub_migration_names`.
  - `replan_later` may only touch pending tasks that depend on this one.
  - `fix_base` files must exist in the repo.
  - `more_steps` is capped at 2× `max_steps`.
  - Anything invalid falls back to the deterministic default: today's order of retry on the next model, then split, then leave it blocked.
- **Once per way.** `t["recovery_used"]` is a list of option names. A split's pieces inherit their parent's list. Today sub-tasks are never retried; with the fence they may be, but never with an option already used on that line of work.
- **Asking without stopping.** For `drop` of a must, and for every `reinterpret`, Proofline writes a question to the existing human-question channel: the options, the recommendation and how to overrule it. It does not wait. A reply routed by `messages.route` can overrule it: `retry T05`, `restore T11`, or plain words that the router reads as a task command. New command: `restore` re-queues a dropped task.
- **Record.** Each decision appends to `run_dir/decisions.md` and emits `task.decision` with `{task, choice, why, options, asked, fallback}`. The run report gets a "Decisions" section and lists dropped requirements as not delivered. The dashboard's task view shows the latest decision.
- **Config.** All under `tasks`:
  - `recovery: auto` (default; `off` restores today's fixed sequence);
  - `recovery_ask: [drop_must, reinterpret]`;
  - `recovery_max_per_task: 3`, the total number of decisions on a line of work. After that the task stays blocked for good.

## Constraints

- Weak models only. The decision call runs on the `plan` role, which is Haiku in benchmarks.
- No new dependencies. Python 3.12, existing style: dense code, docstrings that say why.
- Never more spend than the run's caps. Each decision call counts toward `max_usd` and the run's deadline.
- Commits are by Aj only, with no attribution.
- **Who builds it.** By Aj's rule of 2026-12-18, Proofline itself builds this, with Haiku only, against a separate clone of the Proofline repo on Anvil. The plan must therefore come in small tasks of 1–3 files each. Merging stays Aj's call.

## Done looks like

- A rerun of run d's setup (base 928c323, Haiku, $5) shows each of T02, T05, T11 and T14 getting a recorded decision instead of the fixed sequence. The run does not end with more than half its time unused while tasks remain recoverable.
- A unit test for each option, built from run c and run d stuck reasons, shows the fence and the fallback working with a scripted model.
- No loops: a test where the model always answers `rewrite` ends with the task blocked after one rewrite.

## Left to the builder

- The exact wording of `prompts/recover.md`, and how the evidence pack is trimmed.
- Where `decisions.md` is linked in the report and the dashboard.
- The deterministic preconditions per option, for example what counts as "nearly green". They should be written as one small, testable function.

## Settled after the builder check (my calls, Aj to check)

1. **When.** The decision runs as soon as `run_task` returns `blocked`, before `give_up_held` can give up the task's dependants. Its follow-up (a rewritten task, a `more_steps` retry, a repair task) goes to the front of the queue, as `foundation_retry` does in `next_task` today. When less than `max_minutes × 0.5` is left, only `drop`, `defer` and `replan_later` are allowed, because they need no new attempt.
2. **Dependants.**
   - A successful `rewrite`, `fix_base`, `split` or `more_steps` follow-up calls `release_dependants`. The same happens when the follow-up passes.
   - A `dropped` or `defer`red task no longer holds its dependants, with one exception: a dependant that `consumes` a name the task `produces` can't run without it. Such a dependant is either rewritten in the same decision (`replan_later` params), or dropped with the reason "needs <name> from dropped T..". Each of those is recorded.
   - Held tasks never get a decision of their own.
3. **Asking.** Recovery questions use the inbox, not `ask_human`, which is a blocking spec-question channel. Each asked decision goes into `run_dir/DECISIONS.md` (the same file as the record) with its options, its recommendation and the reply to send. A `task.decision` event with `asked: true` shows it on the dashboard. Replies arrive through the existing watcher → `messages.route` → `apply_message`. They never touch `QUESTIONS.md` or `ANSWER.txt`.
4. **Reinterpret.**
   - It rewrites the task's steps and adds `meaning_changed: {old, new, why}` to the requirement in `st["requirements"]`. The requirement text and the spec version stay as they are.
   - The report shows such a requirement as "delivered, meaning changed" with both meanings, not as plainly delivered.
   - New command **`restore T..`**. For a dropped task it re-queues the task. For a reinterpreted one it puts the original steps back and re-queues it. Either way the task's `recovery_used` is cleared, as a human retry clears `attempts` today.
5. **One retry.**
   - `rewrite` and `reinterpret` climb the whole ladder again, because the task is new.
   - `more_steps` skips oneshot and repair and starts at the fast loop, with a per-task `t["max_steps"]` that `run_agent` reads before the config value (capped at 2× config).
   - `start_after=last_model` still applies.
6. **Counters.** With `recovery: auto`:
   - `retry_blocked`, `auto_retries` and the sub-task lock that `split_task` sets today are not used.
   - The deterministic fallback records its action as `retry` or `split` in `recovery_used`, and counts toward `recovery_max_per_task` (3).
   - `recovery: off` brings back today's behaviour exactly.
7. **Repair tasks** (`fix_base`).
   - They get `kind: "repair"` and the blocked task's `req_ids`, and go through the normal worker. The acceptance test checks the repair itself (for example, the migrations apply and the journal lists every file).
   - The report lists them under Decisions and leaves them out of the delivery count.
8. **Eligibility.** A task blocked at the strong-model cap (`blocked_reason = CAP`) gets a decision too, limited to `drop`, `defer` and `replan_later`, because a retry would hit the cap again. Tasks given up as "dependency blocked" don't get a decision; they follow whatever decision is made on the task they wait for.
