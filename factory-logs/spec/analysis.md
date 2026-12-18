# Analysis of the existing system

## Summary
Part 1 adds proofline/recovery.py (MENU, NO_ATTEMPT, allowed_options, dependants, consumers) and new tasks keys in config DEFAULTS. Existing code it touches: time-budget helpers in orchestrator.py (stop_new_at, margin, hard_stop), the ladder worker's blocked and cap path in ladder.py, retry and split fallbacks in agent.py and orchestrator.py (requeue_for_retry, release_dependants), and scrub_migration_names in gates.py. Config loads through config.py. Nothing visible defines recovery, dependants or consumers yet, and the design doc is not shown in full.

## Areas
- proofline/recovery.py: New module: the decision menu and the rules for which options a blocked task may use (to create).
- proofline/config.py: Loads factory config and holds DEFAULTS; gains the tasks.recovery keys.
- tests/test_recovery.py: New focused tests for the menu rules (to create).
- proofline/orchestrator.py: Time budget (stop_new_at, margin), task requeue and dependant release; likely source of the Ctx passed to allowed_options.
- proofline/ladder.py: Ladder worker with the blocked path; the CAP reason the rules depend on is expected here.
- proofline/agent.py: Existing retry and split behaviour (_split, _next_model, _cut_short).
- proofline/gates.py: Holds scrub_migration_names, which every planned or rewritten step must pass through.

## Reuse
- Time-budget helpers stop_new_at and margin for the time-short rule (proofline/orchestrator.py)
- Config loading and deep_merge for the new tasks keys (proofline/config.py)
- scrub_migration_names for step text (used in later parts) (proofline/gates.py)
- Blocked and CAP handling in the ladder worker (proofline/ladder.py)
- Retry and split fallback behaviour (proofline/agent.py (_split) and proofline/orchestrator.py (requeue_for_retry))
- Dependency release logic for dep_ids (proofline/orchestrator.py (release_dependants))

## Risks
- The rules reference ladder.CAP, which is not visible in the overview; confirm it exists before importing it.
- Task dict field names (recovery_used, max_steps, dep_ids, produces, consumes, priority, blocked_reason) are not shown; their exact shape in state.json is unknown.
- recovery.py importing orchestrator or ladder could create an import cycle.
- Adding DEFAULTS affects every run; recovery 'off' must match today's behaviour exactly.
- The 0.5 factor in the time-short rule must match how stop_new_at is computed.
- The design doc is not shown in full, so the rules here may differ from it.
- The existing end-to-end and watchdog tests must still pass after the config change.

## Gaps
- No recovery module, MENU, NO_ATTEMPT, allowed_options, dependants or consumers exists yet.
- No tasks.recovery, recovery_ask or recovery_max_per_task keys exist in the visible config.
- The more_steps option (raising per-task max_steps, capped at 2x) has no visible implementation.
- No visible spec.ask_json helper, which later parts need.

## Open questions
- Confirm ladder.CAP is the name of the cap blocked reason and where it is defined.
- Confirm the task field names (recovery_used, max_steps, dep_ids, produces, consumes, priority) as stored in state.json.
- Should part 1 read recovery_ask at all, or only later parts?
