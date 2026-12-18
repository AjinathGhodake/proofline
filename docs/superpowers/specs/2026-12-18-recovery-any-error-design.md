# Recovery for any error: every task or phase error goes to the recovery agent

**Date:** 2026-12-18. **Status:** Aj asked for this on 2026-12-18 ("if any phase error occurs in any requirement, another agent should take it and fix it"). The details are my calls, for Aj to check. It extends `2026-12-18-recovery-decisions-design.md`, which stays binding. Where the two differ, this file wins.

## Why: the Tankwise run of 2026-12-18 (Haiku, 4:00–5:55 PM)

The run reached 6/14 tasks, with 7 held. Each stuck agent explained the cause correctly, and the factory acted on none of it:

1. **The design phase was wrong.** The shared design typed tank ids as `number`, but `tanks.id` in the existing schema is text (`V1-3P`). T01–T03 passed because they only use types. T04 and T05 both stopped with "the spec conflicts with the schema", twice each.
2. **Two splits fixed the same conflict in opposite directions.** T05 was split into T15 (add numeric `tank_no` keys to the schema, passed) and T16 (passed). T04 was split into T13 ("make the tank ids text", which reverses T15/T16) and T14 (store `tank_id` as text). Both splits were planned in the same `requeue_blocked` pass, and each saw only its own failure.
3. **T13 could not pass the gates.** It is a types-only change, so its acceptance test passes before any change ("test passes before the change"). Its steps say to edit three existing test files, but its file list allows only `planner.ts` ("type errors").
4. **T13 then rewrote T16's passed acceptance test** (`typeof t.id === "number"` → `"string"`) to get green. Passed work has no protection from a later task.
5. **The run's own phase errors go nowhere.** A failed install only adds to `limitations`, and a broken suite only logs `baseline.suite_broken`. An exception in analysis, spec, design or plan crashes the orchestrator, and the watchdog restarts the same phase with the same input.

The recovery-decisions spec covers a blocked task. It lists failures outside a task as a non-goal, and its menu has no way to fix the design that every task shares.

## Goal

Any error during a run goes to the recovery agent: one small decision call, fenced by code, with the same menu, record and ask-without-waiting rules as the recovery-decisions spec. The agent that hit the error never decides its own way out. The decision sees the whole run, not just one task.

## What this adds

### A. `fix_design`: correct the shared design once, for every task

- **New option** in MENU, after `rewrite`. It fits when the stuck reason, the last failed check or a review problem says that a design name (type, field, function) conflicts with existing code.
- **Precondition (code):** the evidence names at least one name from `st["design"]`.
- **Params:** `{"name", "old", "new", "why", "code_change": bool}`.
  - `code_change: false` (preferred): the design is changed to match the existing code.
  - `code_change: true`: the design stays, and a repair task, as in `fix_base`, changes the code first.
- **Apply:**
  - update the entry in `st["design"]`;
  - append `{name, old, new, why, task}` to `st["design_changes"]`;
  - rewrite the steps of **every** pending task whose steps, consumes or produces mention the name (scrubbed);
  - retry the blocked task.
- **Passed tasks that used the old shape** get a `stale` mark only when the change makes their code wrong. Otherwise they are left alone.
- **Once per design name per run.** A second conflict on the same name is not fixed by changing the design again. It may only use `rewrite`, `split`, `drop` or `reinterpret`.
- **Splits and rewrites see the change.** `_plan` already passes the design to the planner, so a later split or rewrite sees the corrected design. `st["design_changes"]` is also passed to the planner as "DESIGN CHANGES ALREADY MADE (do not reverse)".

### B. The decision sees the whole run

- **Evidence pack additions:**
  - the run's decisions so far (the last 10: task, choice, why);
  - `st["design_changes"]`;
  - the tasks that passed since this task first started (id, title, produces).
- **One at a time.** `requeue_blocked` and `on_blocked` handle blocked tasks one at a time. Each decision, and each split, sees the tasks created by the ones before it. `split_task` adds "Sub-tasks already created in this run for other failures: …" and "Tasks that passed since this task started: …" to its prompt.

### C. Passed work is protected

- **Write gate.** The agent loop's write gate (`Toolbox._gate_write`) and the one-shot gate refuse edits to the acceptance test (`test_file`) of a task whose status is done.
- **One exception:** the current task carries `may_edit_tests` listing that file. Only a `fix_design` or `replan_later` decision sets it, and the decision record names it.
- **The refusal says why** and asks the agent to call `stuck`, so the recovery agent decides.

### D. Types-only tasks have a red signal

- **When the toolchain has a type check**, an acceptance test that passes before the change but fails the type check on the old code counts as red (the type check is the failing signal).
- **The gate then requires both** the test and the type check to be green after the change.
- **Without a type check,** today's rule stays.

### E. Phase errors go to the recovery agent

- **`recovery.on_phase_error(ctx, phase, error) -> str`.** Its own small menu, `PHASE_MENU = ("retry_phase", "repair_task", "continue")`:
  - `retry_phase`: run the phase again, with the error and the decision's guidance added to its model call (`extra`). Allowed for `analysis`, `spec`, `design` and `plan` when the error is invalid model output or an `LLMError`.
  - `repair_task`: insert a repair task first (`kind: "repair"`, as `fix_base`), for an install exit ≠ 0, a broken baseline suite (`suite_broken`) or a missing test runner. Its acceptance test checks the repair (install exits 0, or the suite runs at least one test).
  - `continue`: today's behaviour. Record the limitation and go on.
- **Hook points:**
  - `phase_baseline`: install exit ≠ 0, and `suite_broken`;
  - `phase_analysis`, `phase_spec` and `phase_plan`: around the model call;
  - the final gate's repair round failing (choice limited to `continue` or `repair_task` when time allows).
- **Bounded.** Each option is used at most once per phase (`st["phase_recovery_used"][phase]`). The fallback is `continue`, so a phase error never loops and never crashes the run when `continue` is possible.
- **Recorded** in `DECISIONS.md`, and as a `phase.decision` event.
- **Asks without waiting** only when `continue` would leave the run with no tests (`test_mode: none`).

## Constraints

As the recovery-decisions spec:
- Haiku only, on the `plan` role.
- No new dependencies; existing style.
- Spend stays within the run caps.
- Commits by the repo's git user only, no attribution.
- Built by Proofline itself on a separate clone on Anvil, in tasks of 1–3 files.
- `recovery: off` turns all of this off and brings back today's behaviour.

## Done looks like

- **Scripted-model unit tests** built from today's Tankwise events:
  - T04/T05 get `fix_design` on `tankId` once, and the second conflict on `tankId` is not given `fix_design`;
  - a split planned after T15 passed sees T15 in its prompt;
  - T13's edit of T16's test is refused;
  - a types-only acceptance test counts as red through the type check;
  - an install exit 1 gets `repair_task`, then `continue`, never a third decision.
- **A rerun of today's Tankwise setup** (Haiku, $5) records a `fix_design` decision on tank ids. It does not create two splits that contradict each other, and it holds fewer than 7 tasks at the end.

## Order of work

Tasks 2–7 of the recovery-decisions plan come first: the decision call, apply, record and wiring. Then Tasks 8–13 in the plan, in this order: B (run-wide evidence), A (`fix_design`), C (protect passed tests), D (types-only red), and E (phase errors, in two parts).
