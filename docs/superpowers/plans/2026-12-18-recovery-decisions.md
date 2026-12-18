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
