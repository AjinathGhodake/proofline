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

- The menu, in this order, with these exact names: `MENU = ("rewrite", "split", "more_steps", "fix_base", "replan_later", "defer", "drop", "reinterpret")`. The fallback actions are `retry` and `split`, and they are recorded under those names.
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
  - After any of these five, call `orchestrator.release_dependants(st["tasks"], t["id"])`, so tasks already given up as "dependency blocked" wait for the follow-up instead.

- [ ] **Step 1: Write the failing tests:**
  - `test_apply_rewrite_requeues_with_new_steps`
  - `test_apply_reinterpret_records_meaning_and_original`
  - `test_apply_more_steps_sets_budget_and_rung`: the cap is applied.
  - `test_split_pieces_inherit_recovery_used`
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

### Task 14: A design assumption is checked against the real data

The Tankwise run of 2026-12-18 passed 14/14 tasks, yet Generate plan returned an empty plan for every seeded voyage. The analysis phase asked "Can one order be split across several tanks?". The spec and design phases then assumed "each order occupies exactly one tank", but only 5 of 66 planned orders fit in any single tank, and `docs/domain.md` says a bill of lading is "one per order per tank". Every gate passed because the test fixtures used small orders. This is a phase error that no gate reports, so the recovery agent never sees it.

**Files:**
- Modify: `proofline/recovery.py`, `proofline/orchestrator.py` (after `phase_plan`, and in the final gate)
- Create: `proofline/prompts/assumption_check.md`
- Test: `tests/test_recovery.py`

**Interfaces:**
- `check_assumptions(ctx) -> list[dict]`. For each assumption in `st["assumptions"]` and each design decision that answers an analysis question:
  - one `ask_json` call on `plan` is given the assumption, the project docs and a repo map, and returns either `{"probe": "<one read-only shell command>"}` or `{"probe": null}`;
  - the probe runs through `ctx.sh` with a 60 s timeout, and only when it matches the allowlist: `grep`, `rg`, `cat`, `head`, `wc`, `jq`, `psql -c "select …"`, or the toolchain's test runner on a named file;
  - a second call returns `{"holds": bool, "evidence": "..."}`.
- An assumption that does not hold goes to `on_phase_error(ctx, "design", "assumption", evidence)`. Its PHASE_MENU gains `revise_design`: the design is changed, as in `fix_design`, every task already planned that used the assumption is rewritten, and any passed task whose behaviour changes is marked `stale`.
- Final gate: when `report.smoke` is configured (a list of `{cmd, expect}` entries), each smoke command runs once on the seeded app. A failure goes to `on_phase_error(ctx, "final", "smoke", out)`.

- [ ] **Step 1: Write the failing tests**, with a scripted model:
  - `test_assumption_contradicted_by_probe_goes_to_recovery`: the assumption is "one order per tank" and the probe output shows the order volumes above the tank capacities.
  - `test_probe_outside_allowlist_not_run`
  - `test_revise_design_marks_dependent_passed_task_stale`
  - `test_smoke_failure_calls_phase_recovery`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the focused tests, then the full suite.
- [ ] **Step 5: Commit** with the message `Recovery: design assumptions are checked against the real data; smoke failures go to the recovery agent`.
