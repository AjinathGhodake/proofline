# Plan

### T01 [MUST] Add recovery keys to config DEFAULTS
Requirements: R13
Files: proofline/config.py
New files: -
Test file: tests/test_units.py
Depends on: -
Consumes: -
Produces: DEFAULTS tasks.recovery = 'auto' (or 'off'); DEFAULTS tasks.recovery_ask = ['drop_must', 'reinterpret']; DEFAULTS tasks.recovery_max_per_task = 3
Steps: In DEFAULTS under tasks add recovery 'auto', recovery_ask ['drop_must', 'reinterpret'] and recovery_max_per_task 3, each with a one-line comment in the existing style. Add test_recovery_defaults asserting these values after load. Do not read recovery_ask anywhere in part 1.

### T02 [MUST] Create recovery module with MENU and NO_ATTEMPT
Requirements: R1, R2
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: -
Consumes: -
Produces: MENU: tuple of 8 option names in the given order; NO_ATTEMPT = ('drop', 'defer', 'replan_later')
Steps: Create proofline/recovery.py with MENU = ('rewrite', 'split', 'more_steps', 'fix_base', 'replan_later', 'defer', 'drop', 'reinterpret') and NO_ATTEMPT = ('drop', 'defer', 'replan_later') as module-level tuples. Do not import orchestrator.py or ladder.py here. Create tests/test_recovery.py with test_menu_constants asserting both tuples exactly.

### T03 [MUST] allowed_options skeleton: off setting and per-task cap
Requirements: R3, R4
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T01, T02
Consumes: MENU: tuple of 8 option names in the given order; NO_ATTEMPT = ('drop', 'defer', 'replan_later'); DEFAULTS tasks.recovery = 'auto' (or 'off'); DEFAULTS tasks.recovery_max_per_task = 3
Produces: allowed_options(t, tasks, cfg, now, stop_at, max_minutes) -> list[str]
Steps: Add allowed_options(t, tasks, cfg, now, stop_at, max_minutes) returning a list. Return [] when cfg.tasks.recovery == 'off', and return [] when len(t['recovery_used']) >= cfg.tasks.recovery_max_per_task; otherwise return the MENU options as a list. Read cfg as config.load returns it (dict or attribute access, follow the existing code), keep the function pure with no I/O, and add test_recovery_off_allows_nothing and test_cap_of_decisions_per_task.

### T04 [SHOULD] allowed_options removes options already used on the task
Requirements: R5
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T03
Consumes: allowed_options(t, tasks, cfg, now, stop_at, max_minutes) -> list[str]
Produces: -
Steps: In allowed_options, drop every name in t['recovery_used'] from the MENU candidates so the result keeps MENU order. Return [] when no option remains. Add test_menu_order_and_used_removed with recovery_used ['rewrite'] and asserting 'rewrite' is absent and the order matches MENU.

### T05 [SHOULD] Time-short rule restricts allowed options to NO_ATTEMPT
Requirements: R6
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T04
Consumes: allowed_options(t, tasks, cfg, now, stop_at, max_minutes) -> list[str]; NO_ATTEMPT = ('drop', 'defer', 'replan_later')
Produces: -
Steps: In allowed_options, treat time as short when stop_at - now < max_minutes * 60 * 0.5, and then keep only the NO_ATTEMPT options in MENU order. The caller passes stop_at from orchestrator.stop_new_at(), so do not import orchestrator and confirm stop_new_at returns seconds like now. Add test_time_short_allows_only_no_attempt_options covering both the short and not-short cases.

### T06 [SHOULD] Blocked CAP reason restricts options to NO_ATTEMPT
Requirements: R7
Files: proofline/ladder.py
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T05
Consumes: allowed_options(t, tasks, cfg, now, stop_at, max_minutes) -> list[str]; NO_ATTEMPT = ('drop', 'defer', 'replan_later')
Produces: ladder.CAP: blocked_reason string for the Claude cap
Steps: Confirm ladder.py defines CAP as the blocked_reason set when the Claude cap is hit. If it does not, add a module-level CAP holding that existing reason string and use it where the reason is set. In allowed_options, when t.get('blocked_reason') == ladder.CAP keep only NO_ATTEMPT options; add test_cap_blocked_only_no_attempt. Import ladder only after confirming ladder.py does not import recovery.py.

### T07 [SHOULD] dependants returns pending tasks that depend on a task id
Requirements: R11
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T02
Consumes: MENU: tuple of 8 option names in the given order
Produces: dependants(tasks, tid) -> list[dict]
Steps: Add dependants(tasks, tid) returning the tasks whose status == 'pending' and whose dep_ids contain tid. Check the real status and dep_ids keys in how orchestrator.py saves state.json and uses release_dependants, then use those names. Add test_dependants_pending_only with one pending and one non-pending task listing tid.

### T08 [SHOULD] consumers returns dependants that consume the task's produces
Requirements: R12
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T07
Consumes: dependants(tasks, tid) -> list[dict]
Produces: consumers(tasks, t) -> list[dict]
Steps: Add consumers(tasks, t) returning the dependants(tasks, t['id']) entries whose consumes list shares at least one name with t['produces']. Treat missing lists as empty. Add test_consumers_share_produces covering a shared name and no shared name.

### T09 [SHOULD] replan_later offered only when the task has a dependant
Requirements: R9
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T06, T07
Consumes: dependants(tasks, tid) -> list[dict]; allowed_options(t, tasks, cfg, now, stop_at, max_minutes) -> list[str]
Produces: -
Steps: In allowed_options, keep 'replan_later' only when dependants(tasks, t['id']) is non-empty, applied as a filter on the candidates. Add test_replan_later_needs_dependant covering a task with no dependants and one with a dependant.

### T10 [SHOULD] defer offered only for should or could tasks with no consumers
Requirements: R8
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T08, T09
Consumes: consumers(tasks, t) -> list[dict]; allowed_options(t, tasks, cfg, now, stop_at, max_minutes) -> list[str]
Produces: -
Steps: In allowed_options, keep 'defer' only when t['priority'] is 'should' or 'could' and consumers(tasks, t) is empty. Check that priority values are the lowercase strings 'must', 'should' and 'could'. Add test_defer_needs_should_or_could_and_no_consumer covering must priority, a consumer, and a should task with no consumer.

### T11 [SHOULD] more_steps offered only below double the configured max_steps
Requirements: R10
Files: -
New files: proofline/recovery.py, tests/test_recovery.py
Test file: tests/test_recovery.py
Depends on: T10
Consumes: allowed_options(t, tasks, cfg, now, stop_at, max_minutes) -> list[str]; DEFAULTS tasks.max_steps (int)
Produces: -
Steps: In allowed_options, keep 'more_steps' only when int(t.get('max_steps') or cfg.tasks.max_steps) < 2 * cfg.tasks.max_steps. Add test_more_steps_capped_at_double covering a value at exactly double (excluded) and a value below double (allowed).
