# Design (shared by every task: use these exact names)

## Decisions
- All recovery rules live in proofline/recovery.py. It must not import orchestrator.py (import-cycle risk). Callers pass stop_at and max_minutes in. ladder.CAP is imported from proofline/ladder.py after confirming it exists.
- Config: tasks.recovery, tasks.recovery_ask and tasks.recovery_max_per_task are added to DEFAULTS in proofline/config.py. With recovery 'off', behaviour must match today exactly.
- Task dicts are read as stored in state.json. Assumed field names: id, status, priority, produces, consumes, dep_ids, recovery_used, max_steps, blocked_reason. Verify these before coding.
- Time-short rule: when now > stop_at - max_minutes*60*0.5, only NO_ATTEMPT options are allowed. stop_at is orchestrator.stop_new_at(), computed by the caller.
- Part 1 defines recovery_ask but does not read it; later parts read it.
- Out of scope for part 1: applying a chosen option, raising max_steps for more_steps, and scrub_migration_names on step text.

## Data
- task: dict: id str, status str ('pending' for dependants), priority str ('must'|'should'|'could'), produces list[str], consumes list[str], dep_ids list[str], recovery_used list[str], max_steps int|None, blocked_reason str|None
- recovery config: tasks.recovery str 'auto'|'off' (default 'auto'); tasks.recovery_ask list[str] (default ['drop_must','reinterpret']); tasks.recovery_max_per_task int (default 3); tasks.max_steps int

## Interfaces
- MENU (type): MENU = ('rewrite', 'split', 'more_steps', 'fix_base', 'replan_later', 'defer', 'drop', 'reinterpret') [proofline/recovery.py]
- NO_ATTEMPT (type): NO_ATTEMPT = ('drop', 'defer', 'replan_later') [proofline/recovery.py]
- allowed_options (function): allowed_options(t: dict, tasks: list[dict], cfg, now: float, stop_at: float, max_minutes: float) -> list[str] [proofline/recovery.py]
- dependants (function): dependants(tasks: list[dict], tid: str) -> list[dict] [proofline/recovery.py]
- consumers (function): consumers(tasks: list[dict], t: dict) -> list[dict] [proofline/recovery.py]

## Conventions
- Constants are UPPER_CASE tuples. Functions return lists in MENU order, and an empty list means nothing is allowed.
- Rule functions are pure: no I/O and no exceptions for normal denial.
- Tests go in tests/test_recovery.py using pytest, run with the venv pytest. Add no new dependencies.
- Each new DEFAULTS key in proofline/config.py gets a one-line comment in the existing style.
