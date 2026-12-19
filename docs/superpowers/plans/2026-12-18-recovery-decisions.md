# Recovery Decisions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **For this plan:** by Aj's rule of 2026-12-18, Proofline itself builds it with Haiku only. Each task below is one Proofline run, with the task text as the brief, on a separate clone of this repo on Anvil.

**Goal:** When a task ends blocked, Proofline picks a way forward from a fixed menu, using evidence and one small model call fenced by code. It applies the choice, records it, and asks a human only about dropping a must or reinterpreting a requirement, without waiting.

**Architecture:** A new module `proofline/recovery.py` holds everything:
- `allowed_options` works out which options are allowed;
- `decide` makes one `ask_json` call and validates it, with a fallback;
- `apply` carries the choice out;
- `record` writes `DECISIONS.md` and an event.

`orchestrator.phase_tasks` calls `recovery.on_blocked` when `run_task` returns `blocked`. The orchestrator keeps only the small changes: hook-in, queue order and dependency rules. `ladder`/`agent` honour the per-task overrides, `messages` learns `restore`, and `report` shows decisions and dropped scope.

**Tech Stack:** Python 3.12, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-18-recovery-decisions-design.md` (approved 2026-12-18; its "Settled after the builder check" section is binding).

## Global Constraints

- The menu, in this order, with these exact names: `MENU = ("rewrite", "split", "more_steps", "fix_base", "replan_later", "defer", "drop", "reinterpret")` (Task 3 adds `already_done` at the end of it, plus the fallback names `retry` and `split`: `MENU + ("already_done",)`. The fallback actions are `retry` and `split`, and they are recorded under those names.
- Config under `tasks`:
  - `recovery: "auto"`; `"off"` brings back today's behaviour exactly;
  - `recovery_ask: ["drop_must", "reinterpret"]`;
  - `recovery_max_per_task: 3`.
- Time short means `stop_new_at() - now < max_minutes * 60 * 0.5`. Then only `drop`, `defer` and `replan_later` are allowed. The same applies when `blocked_reason == ladder.CAP`.
- `more_steps` raises a per-task `t["max_steps"]`, capped at 2× `tasks.max_steps`, and restarts at the `fast_loop` rung.
- The decision call: `spec.ask_json(ctx, "plan", user, validate, f"{tid}-recover", tries=2)`. Its evidence is capped at 12,000 characters.
- Every planned or rewritten step text goes through `gates.scrub_migration_names`.
- No new dependencies, and match the existing style: dense code, docstrings that say why.
- Commits are by the repo's git user only. Never add Co-Authored-By or any Claude/Anthropic attribution.

## Review Focus

1. **The model answers the same option forever.** A task whose decision is always `rewrite` gets one rewrite, then the fallback, then stays blocked once `recovery_max_per_task` is reached. Test: `test_no_loop_when_model_always_rewrites` (Task 6).
2. **The decision call returns garbage or raises `LLMError`.** The fallback is used (`retry`, then `split`), and `fallback: true` is recorded. Test: `test_decide_falls_back_on_invalid_and_llm_error` (Task 2).
3. **A dropped task produced a name another task consumes.** That dependant is dropped with "needs <name> from dropped <id>" unless the decision rewrote it. It is never released to fail on a missing name. Test: `test_drop_cascades_to_consumers_only` (Task 4).
4. **`recovery: off`.** Behaviour is exactly as today: requeue_blocked, foundation retry, sub-task lock. Test: `test_recovery_off_keeps_old_sequence` (Task 6).
5. **A decision made with little time left** never queues a new attempt. Test: `test_time_short_allows_only_no_attempt_options` (Task 1).

---

### Task 1: The menu and what is allowed

**Files:**
- Create: `proofline/recovery.py`
- Modify: `proofline/config.py` (DEFAULTS `tasks`: `recovery`, `recovery_ask`, `recovery_max_per_task`)
- Test: `tests/test_recovery.py`

**Interfaces:**
- Produces:
  - `MENU: tuple[str, ...]`;
  - `NO_ATTEMPT = ("drop", "defer", "replan_later")`;
  - `allowed_options(ctx, t: dict, now: float | None = None) -> list[str]`, in MENU order;
  - `dependants(tasks: list[dict], tid: str) -> list[dict]`: pending tasks whose `dep_ids` contain tid;
  - `consumers(tasks, t) -> list[dict]`: the dependants whose `consumes` share a name with `t["produces"]`.

Rules for `allowed_options`:
- Return `[]` when `cfg.tasks.recovery == "off"`, or when `len(t.get("recovery_used") or []) >= recovery_max_per_task`.
- Start from MENU and remove anything in `t["recovery_used"]`.
- If time is short, or `blocked_reason == CAP`, keep only NO_ATTEMPT.
- `defer` and `replan_later` need at least one dependant. `defer` also needs a priority of `should` or `could`, and no consumers.
- `more_steps` needs `int(t.get("max_steps") or cfg) < 2 * cfg`.

- [ ] **Step 1: Write the failing tests:**
  - `test_menu_order_and_used_removed`: with `recovery_used == ["rewrite"]` the result has no `rewrite` and keeps MENU order.
  - `test_cap_of_decisions_per_task`: with 3 used, the result is `[]`.
  - `test_time_short_allows_only_no_attempt_options`: `now` within `max_minutes*30` s of `stop_new_at()` gives a subset of NO_ATTEMPT.
  - `test_cap_blocked_only_no_attempt`
  - `test_defer_needs_should_or_could_and_no_consumer`
  - `test_more_steps_capped_at_double`
  - `test_recovery_off_allows_nothing`
- [ ] **Step 2:** Run `.venv/bin/python -m pytest -q tests/test_recovery.py`. Expected: FAIL (no module).
- [ ] **Step 3: Implement.** The config defaults have one-line comments in `config.py`'s style.
- [ ] **Step 4:** Run the focused tests, then the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message `Recovery: the menu and which options a blocked task may use`.

### Task 2: The decision call, validation and fallback

**Files:**
- Modify: `proofline/recovery.py`
- Create: `proofline/prompts/recover.md`
- Test: `tests/test_recovery.py`

**Interfaces:**
- Consumes: `allowed_options` from Task 1, `spec.ask_json`, `spec.prompt`, `gates.scrub_migration_names`, and `spec.Invalid`.
- Produces:
  - `evidence(ctx, t: dict) -> str`, at most 12,000 characters. It contains the title, steps, files, priority and the requirement text, the last 2 `history` entries (`ended`, `last_gate`), the last `stuck` reason, `split_proposal`, the dependants (id, title, priority), `recovery_used`, and the minutes and USD left.
  - `decide(ctx, t: dict, allowed: list[str]) -> dict`, which returns `{"choice", "why", "options", "params", "fallback": bool}`.
  - `fallback(t, allowed) -> dict`:
    - `retry` if `"retry"` is not in `recovery_used` and time is not short;
    - else `split` if `split` is in allowed;
    - else `{"choice": "none"}`.

Validation, raising `Invalid` on any failure:
- `choice` must be in `allowed`.
- `rewrite`/`reinterpret` need `params.steps` (a non-empty str, cut to 1500). `reinterpret` also needs `params.meaning`.
- `more_steps` needs an int `params.steps_needed` ≥ 1.
- `fix_base` needs `params.title`, `params.steps` and `params.files`, where every file exists under `ctx.root`.
- `replan_later` needs `params.tasks`, a `{id: steps}` dict whose keys are all dependants.
- `split` takes an optional `params.guidance`.
- Step texts pass through the migration scrub, applied to a `{"steps": ...}` dict.

The prompt asks for ONLY JSON: `{"choice": "...", "why": "...", "options": [{"option": "...", "fits": "...", "cost": "..."}], "params": {...}}`. It lists the allowed options with one line each, taken from the spec's menu table, and says: "Prefer the option that lets the most waiting tasks run soonest; never pick one that repeats what already failed."

- [ ] **Step 1: Write the failing tests** (monkeypatch `recovery.ask_json` to call `validate` on a scripted object):
  - `test_decide_accepts_valid_rewrite`: steps containing `0002_x.sql` come back scrubbed when the ctx has a migration setup.
  - `test_decide_rejects_choice_not_allowed_then_falls_back`
  - `test_decide_falls_back_on_invalid_and_llm_error`: the result has `fallback: True` and `choice == "retry"`. When `retry` was already used, the choice is `split`.
  - `test_fix_base_files_must_exist`
  - `test_replan_later_only_dependants`
  - `test_evidence_is_capped_and_has_stuck_reason`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.** `decide` catches `Invalid` and `LLMError` (and re-raises `DeadlineHit` and `BudgetExceeded`), then returns `fallback(...)` with `fallback: True`.
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: one fenced decision call with a deterministic fallback`.

### Task 3: Apply the options that retry the task

**Files:**
- Modify: `proofline/recovery.py`, `proofline/ladder.py` (`_start` honours `t.pop("start_rung")` when it is in RUNGS), `proofline/agent.py` (`max_steps = int(t.get("max_steps") or tcfg.get("max_steps", 30))`)
- Test: `tests/test_recovery.py`, `tests/test_agent_loop.py`

**Interfaces:**
- Consumes: `orchestrator.requeue_for_retry(t, human=False, guidance=...)` and `orchestrator.split_task(ctx, t, guidance=...)`. Import these inside the function to avoid an import cycle.
- Produces: `apply(ctx, t: dict, d: dict) -> list[str]`, which returns the ids of the tasks it queued or changed. This task covers `rewrite`, `reinterpret`, `more_steps`, `retry` and `split`; Task 4 adds the rest.
  - Every applied choice is appended to `t["recovery_used"]`, and every re-queued task gets `t["recovery_front"] = True`.
  - `rewrite`: sets `t["steps"]` and re-queues with `why` as guidance.
  - `reinterpret`: does the same, stores `t["original_steps"]` once, and sets `meaning_changed = {"old": <req text>, "new": params.meaning, "why": why}` on each of the task's requirements.
  - `more_steps`: sets `t["max_steps"] = min(2*cfg, max(cfg, int(t.get("max_steps") or cfg)) + steps_needed)` and `t["start_rung"] = "fast_loop"`, then re-queues.
  - `split`: calls `split_task`. Each sub-task gets `recovery_used = list(parent's)`. With recovery `auto`, it also gets `auto_retries = 0` (this undoes today's lock).
  - `already_done` (added 2026-12-18 after the Task 2 rerun, where T02 blocked twice with "R2 is already implemented"):
    - **Allowed when** the stuck reason says the work already exists and a test of the requirement passes on the current code.
    - **Params:** `{"test": "<path to a test file the agent wrote>"}`.
    - **Apply:** run that test once. If it passes and the full suite has no new failures, mark the task `passed` with the note "already implemented; verified by <test>", commit the test, and release the dependants. Otherwise fall back to `retry`.
    - **Never** used for a task whose acceptance test failed after a code change.
  - After any of these five, call `orchestrator.release_dependants(st["tasks"], t["id"])`, so tasks already given up as "dependency blocked" wait for the follow-up instead.

- [ ] **Step 1: Write the failing tests:**
  - `test_apply_rewrite_requeues_with_new_steps`
  - `test_apply_reinterpret_records_meaning_and_original`
  - `test_apply_more_steps_sets_budget_and_rung`: the cap is applied.
  - `test_split_pieces_inherit_recovery_used`
  - `test_already_done_verifies_and_passes`
  - `test_already_done_falls_back_when_test_fails`
  - `test_retrying_options_release_given_up_dependants`
  - `test_ladder_start_rung_override`
  - `test_agent_reads_task_max_steps`: in test_agent_loop, with `t["max_steps"] = 2`, the loop stops after 2 steps.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: apply rewrite, reinterpret, more steps, retry and split`.

### Task 4: Apply the options that change other tasks

**Files:**
- Modify: `proofline/recovery.py`, `proofline/orchestrator.py` (`_dep_failing`: a `dropped` task does not hold; `_assign_ids` and `_save_tasks` are reused)
- Test: `tests/test_recovery.py`

**Interfaces:**
- Consumes: `dependants` and `consumers` (Task 1), and `apply` (Task 3).
- Produces: `apply` also handles the following.
  - **`drop`.** Sets `t["status"] = "dropped"` and adds a note. Each consumer named in `params.tasks` gets the new steps. Every other consumer is dropped with the note `needs <name> from dropped <tid>`. `t["id"]` is then removed from every dependant's `dep_ids`/`deps`.
  - **`defer`.** Removes tid from the dependants' `dep_ids`, re-queues t, and moves it to the end of `st["tasks"]`, with no `recovery_front`.
  - **`fix_base`.** Creates one task with `kind: "repair"`, the given title, steps and files, `req_ids = t["req_ids"]`, priority = t's and `recovery_front: True`, inserted before the first pending task. Then `t["dep_ids"].append(new_id)`, and t is re-queued.
  - **`replan_later`.** Sets steps on the named dependants.

- [ ] **Step 1: Write the failing tests:**
  - `test_drop_cascades_to_consumers_only`: a dependant with no shared name is released; a consumer is dropped with the note.
  - `test_drop_rewrites_named_consumer_instead`
  - `test_defer_moves_to_end_and_releases`
  - `test_fix_base_inserts_repair_task_first`
  - `test_replan_later_sets_steps`
  - `test_dropped_dependency_does_not_hold`: `orchestrator._dep_failing` returns False for a `dropped` task.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: drop, defer, fix the base and re-plan later tasks`.

### Task 5: Record, ask without waiting, and `restore`

**Files:**
- Modify: `proofline/recovery.py`, `proofline/messages.py` (`COMMANDS` gains `"restore"`), `proofline/orchestrator.py` (`apply_message` handles `restore`)
- Test: `tests/test_recovery.py`, `tests/test_message_wiring.py`

**Interfaces:**
- Produces:
  - `needs_ask(ctx, t, d) -> str | None`: returns `"drop_must"` for a drop of a must task, `"reinterpret"` for a reinterpret, and None otherwise; only kinds listed in `recovery_ask` count.
  - `record(ctx, t, d, asked: str | None) -> None`. It appends to `run_dir/DECISIONS.md` a block with time, task, choice, why, options, whether it was a fallback and, when asked, the line ``Reply "restore <id>" in the inbox to undo.`` It also emits `task.decision` with `task, choice, why, options, asked, fallback`.
  - `restore` in `apply_message`:
    - a `dropped` task is re-queued;
    - a task with `original_steps` gets them back and is re-queued, and `meaning_changed` is removed from its requirements;
    - both clear `recovery_used`.
  - The router prompt (`prompts/route.md`) lists `restore` with one example.

- [ ] **Step 1: Write the failing tests:**
  - `test_record_writes_decisions_md_and_event`
  - `test_needs_ask_only_for_configured_kinds`
  - `test_restore_requeues_dropped`
  - `test_restore_undoes_reinterpret`: this runs through `apply_message` with a routed `task_command` `restore` targeting the task.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: record decisions, ask without waiting, restore command`.

### Task 6: Wire it into the run

**Files:**
- Modify: `proofline/recovery.py` (`on_blocked`), `proofline/orchestrator.py` (`phase_tasks`, `next_task`, `requeue_blocked`, `_foundation_retry`)
- Test: `tests/test_recovery.py`

**Interfaces:**
- Produces: `on_blocked(ctx, t) -> str`, which returns the choice. It runs `allowed_options`, then `decide` (or a direct `fallback` when nothing is allowed but retry or split is), then `needs_ask`, `apply`, `record`, and finally `ctx.save()`. Its effects on the run:
  - In `phase_tasks`, right after `status = run_task(ctx, t)`: if `status == "blocked"`, `cfg.tasks.recovery == "auto"` and the task is not "dependency blocked", call `recovery.on_blocked(ctx, t)`.
  - In `next_task`, pending tasks with `recovery_front` sort first, like `foundation_retry`. The flag is popped when the task runs.
  - With recovery `auto`, `requeue_blocked` and `_foundation_retry` return early.

- [ ] **Step 1: Write the failing tests** (orchestrator-level, with a scripted `run_task` and a scripted decision):
  - `test_blocked_task_gets_a_decision_before_dependants_are_given_up`
  - `test_recovery_front_runs_next`
  - `test_no_loop_when_model_always_rewrites`: the task ends blocked, with `recovery_used == ["rewrite", "retry", "split"]` at most and no further decision.
  - `test_recovery_off_keeps_old_sequence`: `requeue_blocked` acts as before, and no `task.decision` event is emitted.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the full suite. Expected: all pass, with no existing test changed except where it asserts the old sequence under the default config. Set `recovery: "off"` in those tests.
- [ ] **Step 5: Commit** with the message `Recovery: decide as soon as a task blocks; decided follow-ups run first`.

### Task 7: Report, dashboard line and docs

**Files:**
- Modify: `proofline/report.py`, `factory.ladder.example.yaml`, `docs/design.md`
- Test: `tests/test_report.py` (or the existing report test file)

**Interfaces:**
- Consumes: the task fields `dropped`, `meaning_changed`, `kind == "repair"` and `run_dir/DECISIONS.md`.
- Produces: changes in `report.py`.
  - `live` leaves out `kind == "repair"` tasks.
  - A requirement with any `dropped` linked task is not delivered, and is listed as `not delivered (dropped: <why>)`.
  - A requirement with `meaning_changed` is shown as `delivered, meaning changed: "<old>" -> "<new>"`.
  - A `## Decisions` section in both MD and HTML lists one line per `task.decision` event (task, choice, asked, fallback) and links DECISIONS.md.
  - `factory.ladder.example.yaml` and `docs/design.md` describe `recovery`, `recovery_ask` and `recovery_max_per_task`.

- [ ] **Step 1: Write the failing tests:**
  - `test_dropped_requirement_not_delivered`
  - `test_meaning_changed_shown`
  - `test_repair_tasks_not_counted`
  - `test_decisions_section_lists_events`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the full suite.
- [ ] **Step 5: Commit** with the message `Report: decisions, dropped scope and changed meanings`.

---

## Part 2: any error goes to the recovery agent (Aj, 2026-12-18)

**Spec:** `docs/superpowers/specs/2026-12-18-recovery-any-error-design.md`. These tasks run after Tasks 2–7, in this order. Each one is a Proofline run, with the task text as the brief. The source is today's Tankwise run: a wrong design type (`tankId: number` against text `tanks.id`), two splits that contradicted each other (T13 against T15/T16), a types-only task with no red signal, and T13 rewriting T16's passed test.

### Task 8: The decision and the split see the whole run

**Files:**
- Modify: `proofline/recovery.py` (`evidence`), `proofline/orchestrator.py` (`split_task`, `requeue_blocked`)
- Test: `tests/test_recovery.py`

**Interfaces:**
- Produces: `run_context(ctx, t: dict) -> str`, at most 3,000 characters, with three sections:
  - "Decisions so far": the last 10 `task.decision` records (task, choice, why);
  - "Design changes already made (do not reverse)": `st["design_changes"]`, or nothing;
  - "Tasks that passed since this task started": id, title and produces, for done tasks whose `finished_at` is after `t["started_at"]`, falling back to every done task when the times are missing.
- `evidence` includes `run_context`.
- `split_task` adds `run_context` to its `lines`. It also adds "Sub-tasks already created in this run for other failures:" with the id, title and steps (cut to 200 characters) of every pending task that has `split_from` set and was not created from this task.
- `requeue_blocked` already splits one task at a time; it keeps that order, so each split sees the earlier ones in `st["tasks"]`.

- [ ] **Step 1: Write the failing tests:**
  - `test_run_context_lists_passed_since_start`
  - `test_split_prompt_sees_sibling_split`: two blocked tasks are split in one `requeue_blocked` pass with a scripted `_plan` that captures `extra`, and the second capture names the first split's sub-task ids.
  - `test_run_context_capped`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: decisions and splits see the whole run`.

### Task 9: `fix_design`: correct the shared design once

**Files:**
- Modify: `proofline/recovery.py` (MENU, `allowed_options`, `decide` validation, `apply`), `proofline/orchestrator.py` (`_plan` adds `st["design_changes"]` to `extra`)
- Test: `tests/test_recovery.py`

**Interfaces:**
- MENU becomes `("rewrite", "fix_design", "split", "more_steps", "fix_base", "replan_later", "defer", "drop", "reinterpret")`.
- `design_names(st) -> list[str]`: the type, field and function names in `st["design"]`, found by matching identifiers in `design_md(st["design"])`.
- **Allowed when** some design name appears in the last stuck reason, the last gate text or the last review problems, and no entry in `st["design_changes"]` has that name.
- **Params:** `{"name", "old", "new", "why", "code_change": bool}`. `name` must come from `design_names`; `old` and `new` must be non-empty strings.
- **`apply`:**
  - replace `old` with `new` in the design text where `name` appears (the matching entry of `st["design"]`);
  - append `{name, old, new, why, task: tid}` to `st["design_changes"]`;
  - for every pending task whose steps, consumes or produces mention `name`, add a guidance line: "Design changed: <name>: <old> -> <new> (<why>)";
  - if `code_change`, insert a repair task as `fix_base` does, with steps that change the code to the design;
  - re-queue t with `recovery_front`, and release the dependants.
- **`_plan`** appends "DESIGN CHANGES ALREADY MADE (do not reverse):" followed by one line per change, after the design block.

- [ ] **Step 1: Write the failing tests**, using today's T04 stuck reason ("The design types PlanAssignment.tankId ... as number, but tanks.id in schema.ts is text"):
  - `test_fix_design_allowed_when_stuck_names_design_name`
  - `test_fix_design_once_per_name`
  - `test_fix_design_updates_design_and_pending_guidance`
  - `test_plan_extra_lists_design_changes`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: fix_design corrects the shared design once for every task`.

### Task 10: Passed acceptance tests are protected

**Files:**
- Modify: `proofline/agent_tools.py` (`Toolbox._gate_write`)
- Test: `tests/test_agent_tools.py` (or the existing Toolbox test file)

**Interfaces:**
- `_gate_write(path)` refuses a write or edit to a path that is the `test_file` of any task with status in `DONE_STATES`, unless the path is in `self.t.get("may_edit_tests") or []`. The refusal text is: "<path> is the acceptance test of passed task <id>; do not change it. If this task cannot be done without changing it, call stuck and say why."
- `recovery.apply` for `fix_design` and `replan_later` may set `may_edit_tests` on the tasks it rewrites, listing the test files of passed tasks that use the changed name. (Add this line to recovery.py only if Task 9 is merged; otherwise leave it for Task 9's follow-up.)

- [ ] **Step 1: Write the failing tests:**
  - `test_write_to_passed_acceptance_test_refused`
  - `test_may_edit_tests_allows_it`
  - `test_other_existing_tests_unchanged`: the existing rules still apply.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Guard: a passed task's acceptance test cannot be changed by another task`.

### Task 11: A types-only task gets a red signal from the type check

**Files:**
- Modify: `proofline/agent_tools.py` (the acceptance-test classification in `Toolbox.run` for the `test` action), `proofline/oneshot.py` (the `already_green` branch)
- Test: `tests/test_agent_tools.py`, `tests/test_oneshot.py`

**Interfaces:**
- When the acceptance test passes before any code change and `ctx.tc.get("typecheck")` is set, run `gates.type_errors(ctx)`. If it reports an error in the acceptance test file, treat the run as red (`_mark_red()`), set `self.red_by_types = True`, and add "red by the type check: <first error>" to the observation.
- When `red_by_types` is set, the gates after the change also require no type error in the test file.
- `oneshot.py` uses the same classification, so "test passes before the change" is reported only when the type check is also clean.

- [ ] **Step 1: Write the failing tests** (scripted `run_tests` and `type_errors`):
  - `test_types_only_test_is_red_by_typecheck`
  - `test_no_typecheck_keeps_old_rule`
  - `test_oneshot_types_only_not_rejected`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Gates: a types-only acceptance test is red through the type check`.

### Task 12: Phase errors get a decision (module)

**Files:**
- Modify: `proofline/recovery.py`, `proofline/prompts/recover.md` (a phase section)
- Test: `tests/test_recovery.py`

**Interfaces:**
- `PHASE_MENU = ("retry_phase", "repair_task", "continue")`.
- `phase_allowed(ctx, phase: str, kind: str) -> list[str]`, where `kind` is `model` (invalid output or `LLMError`), `install`, `suite_broken` or `final`:
  - start from PHASE_MENU, minus `st["phase_recovery_used"][phase]`;
  - `retry_phase` only for `model`;
  - `repair_task` only for `install`, `suite_broken` or `final`, and only when time is not short;
  - `continue` is always allowed unless it is already used.
- `on_phase_error(ctx, phase, kind, error: str) -> dict` returns `{"choice", "why", "guidance", "fallback"}`:
  - one `ask_json` call on `plan` (`f"{phase}-recover"`, tries=2);
  - the fallback is `continue`;
  - it records to `DECISIONS.md`, emits `phase.decision`, and appends the choice to `st["phase_recovery_used"][phase]`.
- `repair_task` creates a task with `kind: "repair"` and the steps from the decision, inserted first and marked `recovery_front`. Its acceptance check: install exits 0, or the suite runs at least one test.

- [ ] **Step 1: Write the failing tests:**
  - `test_phase_retry_only_for_model_errors`
  - `test_install_failure_gets_repair_then_continue`
  - `test_phase_option_used_once`
  - `test_phase_fallback_is_continue`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: phase errors get a fenced decision`.

### Task 13: Phase errors get a decision (wiring)

**Files:**
- Modify: `proofline/orchestrator.py` (`phase_baseline`, `phase_analysis`, `phase_spec`, `phase_plan`, the final gate)
- Test: `tests/test_recovery.py` or an orchestrator test file

**Interfaces:**
- `phase_baseline`:
  - install `code != 0`: call `on_phase_error(ctx, "baseline", "install", out)`;
  - `suite_broken`: call `on_phase_error(ctx, "baseline", "suite_broken", hints)`;
  - for `continue`, keep today's limitation text.
- `phase_analysis`, `phase_spec` and `phase_plan`:
  - wrap the model call; on `Invalid` or `LLMError` (never `DeadlineHit` or `BudgetExceeded`), call `on_phase_error(ctx, phase, "model", str(e))`;
  - for `retry_phase`, call again once with the decision's `guidance` added to `extra` (or to the brief for analysis);
  - for `continue`, re-raise as today.
- Final gate: when the repair round fails, call `on_phase_error(ctx, "final", "final", regressions)`. For `repair_task`, only when time allows; otherwise roll back as today.
- With `recovery: off`, none of these calls are made.

- [ ] **Step 1: Write the failing tests:**
  - `test_plan_invalid_retries_with_guidance_once`
  - `test_install_failure_calls_phase_recovery`
  - `test_recovery_off_no_phase_calls`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: baseline, analysis, spec, plan and final-gate errors go to the recovery agent`.

---

## Part 3: evidence before decisions, and one knowledge file every agent reads (Aj, 2026-12-18)

**Spec:** `docs/superpowers/specs/2026-12-18-evidence-and-knowledge-design.md` (approved 2026-12-18; its "Settled after the builder check" section is binding). These tasks run after Task 13, in this order. They replace the earlier Task 14.

**Part 3 constraints (on top of the Global Constraints above):**
- New config section `grounding`: `{"enabled": True, "max_items": 20, "calls_per_item": 2, "cap_chars": 6000, "probe_timeout_s": 60}`. `enabled: False` turns off Tasks 14–18 and 21; `tasks.recovery: "off"` turns off the default in Task 18 and the routing in Tasks 22–23.
- The knowledge file is `docs/decisions.md` in the target repo, and a decision id is `D<n>`, permanent and never reused.
- The statuses, written exactly like this: `open`, `confirmed by evidence`, `confirmed by <who>`, `unconfirmed default`, `superseded by D<n>`, `lesson`.
- The code lives in `proofline/knowledge.py` (the file) and `proofline/grounding.py` (the evidence step). `proofline/evidence.py` is the event log; do not touch it.

**Part 3 review focus:**
1. **A quote that is close but not exact.** Whitespace and case are normalised, and nothing else: a paraphrase is rejected. Test: `test_quote_must_appear_in_file` (Task 15).
2. **An existing `docs/decisions.md` written by a person,** with extra prose between the entries. Parsing keeps the prose, and a flush never deletes it. Test: `test_flush_keeps_unparsed_prose` (Task 14).
3. **A probe that writes** (`DELETE`, `UPDATE`, `rm`, `>` redirection, `;` chaining). It is never run. Test: `test_read_only_rejects_writes_and_chaining` (Task 15).
4. **A run resumed after a crash between two flushes.** No entry is duplicated, and a question is never asked twice. Test: `test_flush_idempotent_and_asks_once` (Task 16).
5. **Every task held by open decisions at the start of the tasks phase.** The defaults apply at once; the run never idles. Test: `test_all_held_applies_defaults` (Task 18).

### Task 14: The knowledge file

**Files:**
- Create: `proofline/knowledge.py`
- Modify: `proofline/agent_context.py` (`project_docs`), `proofline/config.py` (the `grounding` defaults)
- Test: `tests/test_knowledge.py`

**Interfaces:**
- **Produces:**
  - An entry is a dict: `{"id": "D7", "title": str, "status": str, "question": str, "answer": str, "evidence": str, "affects": list[str], "decided": str, "asked_at": float | None, "options": list[str], "keeps_open": str}`.
  - `parse(text: str) -> tuple[list[dict], str]` returns the entries and the prose that is not part of any entry.
  - `render(entries: list[dict], prose: str = "") -> str` writes `# Decisions`, then the prose, then one `## D<n>: <title>` block per entry with `- Status:`, `- Question:`, `- Answer:`, `- Evidence:`, `- Affects:` and `- Decided:` lines (empty lines are left out).
  - `next_id(entries) -> str`
  - `add(st: dict, **fields) -> str`: appends to `st["decisions"]` and returns the new id.
  - `get(st, did) -> dict | None`
  - `capped(entries, cap_chars: int) -> list[dict]`. Removal order: `superseded by` entries, then `lesson` entries (oldest first), then `confirmed` entries (oldest first). `open` and `unconfirmed default` entries are never removed.
  - `load_existing(ctx) -> None`: at run start, merges the entries of `<repo>/docs/decisions.md` into `st["decisions"]` and keeps its prose in `st["decisions_prose"]`.
  - `flush(ctx) -> bool`: renders `capped(st["decisions"])` to `<repo>/docs/decisions.md` and commits only that path with the message `proofline: decisions <ids>`. Returns False when nothing changed.
  - `block(ctx) -> str`: the rendered file under `cap_chars`, headed `DECISIONS (read first; never contradict a confirmed one):`, or `""`.
- `project_docs(ctx)` puts `knowledge.block(ctx)` first and skips `docs/decisions.md` in its glob loop. The 6,000 characters are on top of `docs_max_chars`.

- [ ] **Step 1: Write the failing tests:**
  - `test_parse_render_roundtrip`: render, then parse, gives the same entries.
  - `test_next_id_never_reuses`: with D1, D3 and a superseded D4, the next id is `D5`.
  - `test_capped_drops_superseded_then_lessons_keeps_open`
  - `test_flush_keeps_unparsed_prose`
  - `test_project_docs_puts_decisions_first_and_once`
- [ ] **Step 2:** Run `.venv/bin/python -m pytest -q tests/test_knowledge.py`. Expected: FAIL (no module).
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message `Knowledge: docs/decisions.md, read first by every agent`.

### Task 15: The evidence step

**Files:**
- Create: `proofline/grounding.py`, `proofline/prompts/grounding.md`
- Test: `tests/test_grounding.py`

**Interfaces:**
- **Consumes:** `spec.ask_json`, `spec.prompt`, `ctx.sh`, `knowledge.block`, `agent_context.project_docs`.
- **Produces:**
  - `read_only(cmd: str, tc: dict) -> bool`. It allows `grep`, `rg`, `cat`, `head`, `wc`, `jq` and `find` (with no `-exec` or `-delete`). It also allows a single `select` through a database client that `tc["install"]` or `tc["test"]` already names, and `tc["test_one"]` on a named file. It refuses `;`, `&&`, `||`, `>`, `|` into a non-allowed command, backticks and `$(`.
  - `quote_in_file(root, path: str, quote: str) -> bool`: true when the quote appears in the file after case is folded and whitespace is collapsed.
  - `resolve(ctx, item: str) -> dict`. Its result is one of:
    - `{"status": "confirmed by evidence", "answer", "evidence"}`;
    - `{"status": "open", "options": [...], "keeps_open": str, "why": str}`.
- **The first call** (on `plan`, tag `ground-<n>`) answers `{"source": "doc"|"code"|"probe"|"none", ...}`, as the spec describes.
  - A `doc` or `code` answer whose quote fails `quote_in_file` gets one retry, then the item stays open.
  - A `probe` that fails `read_only`, times out or returns nothing leaves the item open.
  - Otherwise a second call returns `{"answer", "holds": bool}`, and the evidence is `<cmd> → <first 300 chars of output>`.
- At most `grounding.calls_per_item` calls per item.

- [ ] **Step 1: Write the failing tests** (scripted `ask_json` and `ctx.sh`, using today's Tankwise wording):
  - `test_quote_must_appear_in_file`: `docs/domain.md` containing "one per order per tank" resolves; a paraphrase stays `open`.
  - `test_probe_answers_split_question`: the probe output `61` resolves to an answer whose evidence holds the command and the output.
  - `test_read_only_rejects_writes_and_chaining`: `select 1; delete from t`, `cat a > b` and `rm x` are all refused.
  - `test_none_requires_keeps_open_in_options`
  - `test_call_cap_per_item`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Grounding: every assumption gets a checked source or stays open`.

### Task 16: Wire the evidence step into the spec phase

**Files:**
- Modify: `proofline/orchestrator.py` (`phase_spec`, and the run start, which calls `knowledge.load_existing`)
- Test: `tests/test_grounding_wiring.py`

**Interfaces:**
- **Consumes:** `grounding.resolve`, `knowledge.add/flush/load_existing`.
- **Produces:** after `make_requirements`, `ground_items(ctx) -> None`.
  - **Items:** each assumption and each analysis question (the `QUESTION_PREFIX` ones, with the prefix removed). Items already present as an entry's `question` are skipped.
  - **Order:** items linked to a must requirement first, then should, then could, then the rest. The link is a requirement id, or a word shared with the requirement text.
  - **Cap:** the first `grounding.max_items` are resolved. The rest are added as `open` entries with the evidence `not checked (cap)`.
  - **Recording:** every result becomes an entry. An `open` entry also gets a line appended to `run_dir/QUESTIONS.md` (the question, the options, and "Recommended: <keeps_open>. Answer in the inbox: D<n> <your answer>"), and `asked_at` is set. An entry whose `asked_at` is already set is never asked again.
  - **Flush:** `knowledge.flush(ctx)` runs at the end of the spec phase.
  - **Resume:** a resumed run that already has `st["decisions_grounded"] = True` skips all of this.

- [ ] **Step 1: Write the failing tests:**
  - `test_items_ordered_by_priority_and_capped`
  - `test_flush_idempotent_and_asks_once`: run `ground_items` twice (a resume); the entries and the `QUESTIONS.md` lines are not duplicated.
  - `test_existing_confirmed_entry_not_regrounded`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Spec phase grounds every assumption and records it in docs/decisions.md`.

### Task 17: The design may not contradict a decision

**Files:**
- Modify: `proofline/design.py` (`make_design` passes `knowledge.block`), `proofline/prompts/design.md` (each decision ends with `(rests on D<n>, …)` when it relies on an entry), `proofline/knowledge.py` (`contradicts`)
- Test: `tests/test_knowledge.py`

**Interfaces:**
- **Produces:**
  - `knowledge.ids_in(text) -> list[str]`
  - `knowledge.contradicts(decision: str, entries: list[dict]) -> list[str]`. It returns the ids of `confirmed …` entries that the decision cites, or whose `affects` terms appear in it, where the decision contains a negation (`not`, `no `, `never`, `exactly one`, `only one`, `single`) within 8 words of a term from that entry's answer that the answer does not negate.
- **In `make_design`:** if any decision contradicts, there is one retry with "These decisions contradict confirmed entries: <decision> vs D<n>: <answer>". If it still contradicts, call `recovery.on_phase_error(ctx, "design", "contradiction", text)`, then add an `open` entry naming the conflict.

- [ ] **Step 1: Write the failing tests:**
  - `test_contradicts_one_tank_vs_split_answer`: "Each order occupies exactly one tank" against D1 "Yes, an order may span several tanks" returns `["D1"]`.
  - `test_no_contradiction_when_consistent`
  - `test_design_retried_once_then_phase_error`: the design call is scripted.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Design: never contradict a confirmed decision`.

### Task 18: Tasks wait for open decisions; then the default that keeps the others open

**Files:**
- Modify: `proofline/spec.py` (the `plan_tasks` validator keeps `decisions: list[str]` matching `D\d+`), `proofline/prompts/plan.md` (each task lists the decision ids its steps rely on), `proofline/orchestrator.py` (`next_task`, `apply_defaults`)
- Test: `tests/test_decision_holds.py`

**Interfaces:**
- **Consumes:** `knowledge.get/flush`.
- **Produces:**
  - **In `next_task`:** a pending task with any decision whose status is `open` is held with `held_by = ["D<n>", ...]`, as a task with a blocked dependency is held.
  - **`apply_defaults(ctx, held) -> list[str]`:**
    - applies when every pending task is held, or when `stop_new_at() - now < tasks.max_minutes * 60 * len(held)`;
    - each `open` entry that a held task needs gets `answer = keeps_open` and status `unconfirmed default`;
    - emits `decision.default`, calls `knowledge.flush`, and releases the held tasks in plan order;
    - returns the ids it changed.
  - It is not applied in the spec or plan phase, and not at all when `tasks.recovery == "off"`.

- [ ] **Step 1: Write the failing tests:**
  - `test_task_with_open_decision_is_held_others_run`
  - `test_all_held_applies_defaults`
  - `test_time_short_applies_defaults`
  - `test_plan_validator_keeps_decision_ids`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Tasks wait for open decisions, then take the default that keeps the others open`.

### Task 19: A human answers a decision

**Files:**
- Modify: `proofline/messages.py` (the router may target `D<n>`), `proofline/prompts/route.md` (one example: `D3 yes, orders can span tanks`), `proofline/orchestrator.py` (`apply_message`)
- Test: `tests/test_message_wiring.py`

**Interfaces:**
- **Produces:** an `answer` whose targets include `D<n>` is applied to that entry.
  - If the answer agrees with the entry's answer (the model's `read_as` says it confirms, or it states the same option), the status becomes `confirmed by human`.
  - Otherwise a new entry is added with the human's answer, status `confirmed by human`. The old entry becomes `superseded by D<new>`, and every task listing the old id is re-pointed. Then `recovery.apply` runs with `{"choice": "fix_design", ...}` when Task 9 is merged, or else marks the dependent passed tasks `stale`.
  - `knowledge.flush` runs after either.

- [ ] **Step 1: Write the failing tests:**
  - `test_answer_confirms_default`
  - `test_answer_overrules_supersedes_and_repoints_tasks`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `A human answer confirms or supersedes a decision`.

### Task 20: Lessons go into the knowledge file

**Files:**
- Modify: `proofline/memory.py` (`promote`), `docs/design.md` (`~/.proofline/memory` is deprecated)
- Test: `tests/test_memory.py`

**Interfaces:**
- **Produces:** when `st["decisions"]` exists (grounding enabled), `promote(cfg, run_dir, st=None) -> int` adds each promoted note as an entry:
  - `status: "lesson"`, `title` = the note cut to 80 characters, `answer` = the note, `evidence` = `seen <n> times in this run`;
  - a lesson whose answer already exists is not added again.
- Without `st`, today's behaviour stays. The orchestrator call at the end of the run passes `ctx.state`, then calls `knowledge.flush`.

- [ ] **Step 1: Write the failing tests:**
  - `test_promote_writes_lessons_into_decisions`
  - `test_promote_without_state_keeps_old_memory`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Lessons are written into docs/decisions.md`.

### Task 21: Acceptance tests must prove results on real data

**Files:**
- Modify: `proofline/spec.py` (`_norm_req` keeps `result: bool`, default False; `prompts/spec.md` asks for it), `proofline/gates.py` (`shape_only` and its use in `check_gates`), `proofline/prompts/test.md` (the rule)
- Test: `tests/test_gates.py`

**Interfaces:**
- **Produces:** `gates.shape_only(test_text: str) -> bool`. It is true when every assertion in the test is one of the following, and none compares against a literal value or a length above 0:
  - `Array.isArray(...)`, `toBeDefined()`, `toBeTruthy()`, `typeof ... ===`;
  - `toMatchObject` with only keys taken from the request;
  - `isinstance(...)` or `is not None`.
- **In `check_gates`:** when any requirement of the task has `result: True` and `shape_only` is true for the acceptance test, the gate fails with "the acceptance test checks only the shape of the result; assert values the code produced from the seeded data". It fails once per task. A second failure blocks the task with that note, and recovery decides.

- [ ] **Step 1: Write the failing tests:**
  - `test_shape_only_flags_t06_test`: the T06 Tankwise test from this plan's spec, with `Array.isArray(res.json().assignments)` only, is flagged.
  - `test_value_assertion_not_shape_only`: `expect(plan.assignments.length).toBeGreaterThan(0)` is not flagged.
  - `test_gate_applies_only_to_result_requirements`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Gates: a result requirement needs a test that checks values, not shape`.

### Task 22: Smoke checks from the brief's "Done when"

**Files:**
- Modify: `proofline/spec.py` (`make_smoke`), `proofline/orchestrator.py` (`phase_spec` stores `st["smoke"]`; `phase_final` runs them)
- Test: `tests/test_smoke.py`

**Interfaces:**
- **Produces:** `spec.make_smoke(ctx, brief: str) -> list[dict]`.
  - It makes one `ask_json` call on `plan` that turns each numbered line under a `Done when` heading into `{"name", "cmd", "expect"}`. `expect` is a substring, or `exit0`.
  - It returns `[]` when the brief has no such heading, or when the toolchain has no test command.
  - Each `cmd` must start with the toolchain's test command, or with `tc["test_one"]`'s program.
- **`phase_final`:** after the final test run, it runs the toolchain's install command once (which seeds the data), then each smoke check with `exec.test_timeout_s`.
  - A failure calls `recovery.on_phase_error(ctx, "final", "smoke", "<name>: <output tail>")`.
  - The results go to `st["smoke_results"]` and the report. With no checks, the report says "no smoke checks (brief has no Done when)".

- [ ] **Step 1: Write the failing tests:**
  - `test_make_smoke_from_done_when_lines`: uses the Tankwise brief's four lines, with a scripted model.
  - `test_no_done_when_no_smoke`
  - `test_smoke_failure_calls_phase_recovery`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Final gate: smoke checks from the brief's Done when`.

### Task 23: A human report of a problem is a bug

**Files:**
- Modify: `proofline/messages.py` (`KINDS` gains `"bug"`; in `normalize`, a low-confidence `bug` stays `bug`), `proofline/prompts/route.md` (bug outranks change_story), `proofline/orchestrator.py` (`apply_message`)
- Test: `tests/test_message_wiring.py`

**Interfaces:**
- **Produces:** a `bug` message creates one task, `kind: "repair"`, `recovery_front: True`, with `req_ids` = the targets (or every requirement its words name). Its steps are:
  > Reproduce the report in a new acceptance test against the seeded data: "<message>". The test must fail before the fix. Then fix the code.
  - The reply says the report became T<n>.
  - A repair task that ends blocked because its test could not be made to fail gets the note "could not reproduce", and an `open` entry with the reporter's words.
  - If the message also asks for new behaviour, it is routed again as a story after the repair task is queued.

- [ ] **Step 1: Write the failing tests:**
  - `test_not_showing_routes_to_bug_and_queues_repair`: uses Aj's 5:13 PM text ("on ui plan still not showing properly. can you check").
  - `test_low_confidence_bug_still_repair`
  - `test_unreproducible_bug_recorded_open`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Router: a reported problem becomes a repair task that reproduces it first`.

---

## Part 4: patterns from Claude Code's own workflows (2026-12-18)

**Spec:** `docs/superpowers/specs/2026-12-18-reference-patterns-design.md`. These tasks run after Task 23, in this order, under the same Global Constraints.

**Part 4 review focus:**
1. **A repo with no tests at all** (a new project). `doctor` must not refuse it: zero collected tests only fails READY when `exec.test` is set or detected **and** the collect command itself ran. Test: `test_doctor_no_test_command_is_not_broken` (Task 24).
2. **A validator that drops every objection for a real bug.** A dropped problem is still recorded, so a person can see it. Test: `test_dropped_objection_recorded` (Task 26).

### Task 24: No planning while the suite cannot run

**Files:**
- Modify: `proofline/toolchain.py` (`collect_cmd`), `proofline/cli.py` (`cmd_doctor`), `proofline/orchestrator.py` (`phase_baseline`)
- Test: `tests/test_toolchain.py`, `tests/test_cli.py`

**Interfaces:**
- **Produces:** `toolchain.collect_cmd(tc: dict) -> str`. It returns:
  - pytest: `<tc["test"]> --collect-only -q`;
  - vitest: the test command with `list` added;
  - jest: the test command with `--listTests`;
  - otherwise `""`.
- **`cmd_doctor`:** with a non-empty `collect_cmd`, it runs the command after install. When that collects 0 tests, it prints `[FAIL] tests collected: 0` plus up to 3 telling lines. When the output has `No module named` and the toolchain is python, it adds the hint `install the dev dependencies (e.g. uv sync --extra dev)`. READY is refused.
- **`phase_baseline`:** when `suite_broken` fires, it calls `recovery.on_phase_error(ctx, "baseline", "suite_broken", hints)` before setting phase `analysis`. With `tasks.recovery == "off"` it raises `SystemExit(2)` with the hints, so no task is planned.

- [ ] **Step 1: Write the failing tests:**
  - `test_collect_cmd_per_framework`
  - `test_doctor_fails_on_zero_collected_with_hint`: uses today's output, "No module named pytest".
  - `test_doctor_no_test_command_is_not_broken`
  - `test_suite_broken_stops_before_plan_when_recovery_off`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Doctor and baseline: a suite that collects no tests stops the run before planning`.

### Task 25: Explore before analysing

**Files:**
- Modify: `proofline/analysis.py` (`analyse` takes `scouts: str`), `proofline/orchestrator.py` (`phase_analysis` runs the scouts), `proofline/prompts/analysis.md` (a `{scouts}` section)
- Test: `tests/test_analysis.py`

**Interfaces:**
- **Consumes:** `subagent.run_scout(ctx, t, tb, question, tag, deadline)`. Use a synthetic task `{"id": "A0", "title": "analysis"}` and a read-only `Toolbox` on the start commit.
- **Produces:** `analysis.SCOUT_QUESTIONS`, a tuple of 3 strings:
  1. "Which existing features are most like this brief: <brief first 300 chars>? How are they built? List the files to read."
  2. "For the entities this brief names, what are their keys and key types, and the sizes and ranges in the seed data? Give a count where a read-only query is allowed. List the files."
  3. "How do the existing tests reach the database or app, and what do their fixtures contain? List the files."
- **`analyse(ctx, brief, overview, scouts="")`** gets the scout answers, plus the first 2,000 characters of each named file not already in the overview.
- A scout failure records `phase.degraded` (Task 28 adds the event; until then use `ctx.ev.emit("phase.degraded", ...)` directly), and the analysis continues.

- [ ] **Step 1: Write the failing tests** (scripted `run_scout`):
  - `test_analysis_prompt_contains_scout_answers_and_named_files`
  - `test_scout_failure_degrades_not_stops`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Analysis: three read-only scouts explore the repo and its data first`.

### Task 26: Validate a reviewer's objection before acting on it

**Files:**
- Modify: `proofline/agent.py` (`review`, `_review_gate`)
- Create: `proofline/prompts/review_validate.md`
- Test: `tests/test_agent_loop.py`

**Interfaces:**
- **Produces:** `validate_problems(ctx, t, base, problems: list[str]) -> tuple[list[str], list[dict]]`. It returns the kept problems and the dropped ones as `[{"problem", "why"}]`.
  - One `ask_json` call on `review` (tag `<tid>-validate`, tries=2) gets the problems, the diff (`ctx.git.diff(base, 3)`, cut to 6,000 characters) and the files that each problem names (cut to 3,000 characters each). It answers `{"keep": [int], "why": {"<index>": "..."}}`.
  - When the call fails, every problem is kept.
- **`_review_gate`** sends back only the kept problems. Each dropped one is appended to `t["history"]` as `{"review_dropped": ..., "why": ...}` and emitted as `review.dropped`. With none kept, the review passes.

- [ ] **Step 1: Write the failing tests:**
  - `test_invalid_objection_dropped_and_task_passes`
  - `test_validator_failure_keeps_all`
  - `test_dropped_objection_recorded`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Review: objections are validated by a second call before the coder sees them`.

### Task 27: The reviewer names the wrong implementation a test would still pass

**Files:**
- Modify: `proofline/prompts/review.md`, `proofline/agent.py` (`review`, which parses the answer)
- Test: `tests/test_agent_loop.py`

**Interfaces:**
- **Consumes:** the requirement flag `result` (Task 21) and `validate_problems` (Task 26).
- **Produces:** when any requirement of the task has `result: True`, the review prompt adds:
  > WEAK TEST CHECK: name one plausible wrong implementation (for example one that returns an empty or default result) that would still pass this acceptance test, or write WEAK: NONE.
  - A line `WEAK: <text>` other than `NONE` becomes the problem `[weak test] <text>`. It goes through `validate_problems` like any other.

- [ ] **Step 1: Write the failing tests:**
  - `test_weak_test_answer_becomes_objection`: the T06 test, with the scripted answer "WEAK: returns a plan with no assignments".
  - `test_weak_none_adds_nothing`
  - `test_weak_check_only_for_result_requirements`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Review: name the wrong implementation a result test would miss`.

### Task 28: No silent fallbacks inside Proofline

**Files:**
- Modify: `proofline/design.py` (`make_design` fallback), `proofline/spec.py` (the `plan_tasks` fallback), `proofline/report.py` (a "Degraded" section)
- Test: `tests/test_report.py`, `tests/test_design.py`

**Interfaces:**
- **Produces:** each fallback emits `phase.degraded` with `{"phase", "what", "why"}`:
  - `design` / "empty design";
  - `plan` / "one task per requirement";
  - `spec` / "questions kept as assumptions, nobody asked" (when `ask.wait_s <= 0` and questions exist; emitted from `orchestrator.ask_human`, the one line there);
  - the existing `index.error` and `memory.error` sites, which also emit `phase.degraded`.
- **The report** gets `## Degraded`, in both MD and HTML, with one line per event, or "none".

- [ ] **Step 1: Write the failing tests:**
  - `test_empty_design_emits_degraded`
  - `test_plan_fallback_emits_degraded`
  - `test_report_lists_degraded`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Every fallback inside Proofline is reported as degraded`.

### Task 29: Read the repo's instruction files

**Files:**
- Modify: `proofline/config.py` (`context.docs_globs` default), `proofline/agent_context.py` (`project_docs(ctx, files=None)`)
- Test: `tests/test_agent_context.py`

**Interfaces:**
- **Produces:** `docs_globs` default = `["CLAUDE.md", "AGENTS.md", ".claude/CLAUDE.md", ".claude/rules/*.md", "README.md", "README.rst", "docs/*.md", "docs/*.rst"]`.
- **`project_docs(ctx, files=None)`:**
  - when `files` is given, it adds the `CLAUDE.md` and `AGENTS.md` of every directory from the repo root to each file's parent, nearest last, each once;
  - order: `knowledge.block` (Task 14) first, then the instruction files, then the rest;
  - same `docs_max_chars` budget.
- The task prompt builders (`agent_context` and `pack`) pass the task's `files + new_files`.

- [ ] **Step 1: Write the failing tests:**
  - `test_nested_claude_md_reaches_only_tasks_in_that_dir`: `apps/api/CLAUDE.md` reaches a task editing `apps/api/src/x.ts`, not one editing `apps/web/src/y.tsx`.
  - `test_instruction_files_loaded_before_readme`
  - `test_file_loaded_once`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Context: the repo's CLAUDE.md, AGENTS.md and rules are read first`.

### Task 30: Streak limits — a repeated failure ends the rung early

**Files:**
- Modify: `proofline/agent.py` (the step loop), `proofline/orchestrator.py` (resume of a `running` task)
- Test: `tests/test_agent_loop.py`

**Interfaces:**
- **In the agent loop:** keep `t["gate_streak"] = {"gate": str, "count": int}`. Each failed gate check (the `GateResult.reason` of a `test`, `check` or done-gate run) with the same reason as the last one increments the count; any other result resets it. At 3, the rung ends with `end("blocked", f"repeated {reason} (3 times in a row)")`, without using its remaining steps.
- **Identical failing calls:** keep the last failed action as `(name, args)` with its error. When the same action with the same args fails with the same error twice in a row, the next observation gets this note: "You repeated the same failing call; it will fail again. Read the file or change the call." A third repeat counts as a gate failure for the streak. (Seen in the opencode REA trace of 2026-12-18: a weak model sent the same `edit` with a wrong `oldString` 4 times, then stopped, and the harness exited 0 with the bug unfixed.)
- **On resume:** a task found `running` at run start gets `t["resumes"] += 1`. At 2, it is set `blocked` with the note "interrupted repeatedly; not resumed again", and recovery decides.

- [ ] **Step 1: Write the failing tests:**
  - `test_same_gate_three_times_ends_rung`
  - `test_different_gate_resets_streak`
  - `test_task_resumed_twice_is_blocked`
  - `test_identical_failing_call_gets_note_then_counts`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Agent: a repeated gate failure or resume ends early and goes to recovery`.

### Task 31: A superseded decision is announced to the running agent

**Files:**
- Modify: `proofline/knowledge.py` (`changes_since`), `proofline/agent.py` (inject before each step)
- Test: `tests/test_knowledge.py`

**Interfaces:**
- **Produces:** `knowledge.changes_since(st, seq: int) -> tuple[list[str], int]` returns one line per entry superseded or newly confirmed after `seq` (`st["decisions_seq"]` increments on every change), and the current seq.
  - Superseded: "D<old> was superseded by D<new>: <answer>".
  - Confirmed: "D<n> is now confirmed: <answer>".
- **In the agent loop:** before each model call, lines for decisions that the task lists, or that name a file the task touches, are added to the next user message as `DECISION UPDATE:` lines. The agent's seq is then advanced.

- [ ] **Step 1: Write the failing tests:**
  - `test_changes_since_reports_supersede`
  - `test_agent_gets_decision_update_once`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Agent: a superseded decision is announced before the next step`.

### Task 32: The full suite runs once per task slot, as configured

Found 2026-12-18 in the self-build: Task 3's first run spent about 80 of 117 minutes on 20 full-suite runs of about 4 minutes each, with `full_suite_every: 3` set.

**Files:**
- Modify: `proofline/orchestrator.py` (`full_suite_now`, the task loop's checkpoint call), `proofline/agent.py` and `proofline/worker.py` (the full-suite gate sites), `proofline/gates.py` (`record_full_suite_run`)
- Test: `tests/test_full_suite_policy.py`

**Interfaces:**
- **The setting is honoured:** when the baseline takes longer than `tasks.full_suite_max_s`, `full_suite_now()` uses `tasks.full_suite_every` from the config. The hard-coded 3 in `orchestrator.py` goes. The default of `full_suite_every` stays 1.
- **Decided once per task:** the slot is fixed when the task starts, as `t["full_suite_slot"]`. Every gate site reads that, not `full_suite_now()`.
- **No repeat on the same code:** within a task, a full run is skipped when the working tree is unchanged since the last full run (same `git write-tree` of the index after `git add -A`), and that result is reused.
- **Already-satisfied tasks:** they count toward `passed_since_cp` but no longer force an unverified checkpoint on their own. The next normal checkpoint covers them.
- **No test files:** `worker.py` forces a full run for a task without test files only when the task changed files outside `tests/` and docs.
- **Counted everywhere:** every full run, including checkpoint runs, goes through `record_full_suite_run`, so `full_suite_runs` in the state and the run report show the true count and time.
- **Existing callers keep working (found in the self-build runs of 2026-12-19):** many existing tests build a task dict without `full_suite_slot` and a `ctx` whose `full_suite_now` is a lambda (for example `tests/test_agent_loop_t07.py::test_full_suite_check_records_its_duration`). The gate wiring was reverted twice because those tests broke.
  - A gate site reads the slot through one helper, `full_suite_slot(ctx, t)`. It returns `t["full_suite_slot"]` when the key is present, and `ctx.full_suite_now()` when it is not. No gate site reads the key directly.
  - The tree-hash reuse treats a git object without `stage_all` or `write_tree` (the test doubles) as "hash unknown": it runs the full suite as before and never raises.
  - Do not edit existing tests to add the new key or methods. Existing tests must pass unchanged.

- [ ] **Step 1: Write the failing tests:**
  - `test_full_suite_every_from_config_for_slow_suite`
  - `test_slot_is_fixed_for_the_whole_task`
  - `test_unchanged_tree_reuses_last_full_run`
  - `test_already_satisfied_does_not_force_checkpoint`
  - `test_no_test_files_and_only_docs_skips_full_run`
  - `test_checkpoint_run_is_recorded`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Gates: the full suite runs once per configured slot, never twice on the same code`.

### Task 33: Fix the retry call and the generated tests that pin wrong behaviour

Found 2026-12-19 in the Task 3 self-build re-run: every remaining Task 3 sub-task was blocked by tests that earlier runs generated, and agents may not edit existing tests.

**Files:**
- Modify: `proofline/recovery.py` (the `retry` branch of `apply`)
- Modify (allowed for this task only): `tests/test_recovery_t05_t05_t05.py`, `tests/test_recovery_t05_t05.py`, and the `meaning_changed` assertions in `tests/test_recovery_t04*.py`
- Test: `tests/test_recovery_signatures.py`

**Interfaces:**
- **The retry bug:** `recovery.py` calls `orchestrator.requeue_for_retry(st, t, decision['why'])`, but the real function is `requeue_for_retry(t, human=True, guidance=None)`. The retry branch calls it as `requeue_for_retry(t, human=False, guidance=_scrub(ctx, decision['why']))`, like the other branches.
- **Fakes keep the real signature:** a test that replaces an `orchestrator` function in `recovery` tests uses a fake with the same signature (`inspect.signature` of the real function, or `create_autospec`), so a wrong call fails the test. `test_retry_requeues_at_front_with_why_and_records_it` asserts the call `(t,)` with `human=False` and the scrubbed `guidance`.
- **Tests follow the spec:** where a named test contradicts the plan, the plan wins.
  - `meaning_changed` on each requirement is exactly `{old, new, why}` (Task 3).
  - `more_steps` needs `steps_needed` as an int of at least 1 (Task 1's menu). A decision without it is invalid and leaves the task unchanged; the test that requires it stays.
- No other existing test may change.

- [ ] **Step 1: Write the failing tests:**
  - `test_retry_branch_calls_requeue_with_real_signature`
  - `test_recovery_fakes_match_real_signatures` (every `orchestrator` function a recovery test patches has the real parameters)
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement** the fix, and change the named tests to match the spec.
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: retry calls requeue_for_retry correctly; test fakes keep real signatures`.
