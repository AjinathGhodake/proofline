# Requirements v1

## R1 [MUST]
The recovery module defines MENU as the tuple of option names in the exact order rewrite, split, more_steps, fix_base, replan_later, defer, drop, reinterpret.
_Why: Every later part and the decision call depend on the exact menu names and order._
- WHEN the recovery module is imported THEN MENU equals ('rewrite', 'split', 'more_steps', 'fix_base', 'replan_later', 'defer', 'drop', 'reinterpret')

## R2 [MUST]
The recovery module defines NO_ATTEMPT as the tuple ('drop', 'defer', 'replan_later').
_Why: The time-short and cap rules restrict options to this set._
- WHEN the recovery module is imported THEN NO_ATTEMPT equals ('drop', 'defer', 'replan_later')

## R3 [MUST]
allowed_options returns an empty list when the tasks.recovery config value is 'off'.
_Why: Recovery 'off' must bring back today's behaviour exactly._
- WHEN cfg.tasks.recovery is 'off' THEN allowed_options returns []

## R4 [MUST]
allowed_options returns an empty list when the number of options already used on the task reaches tasks.recovery_max_per_task.
_Why: Caps the number of recovery decisions per task so retries cannot loop forever._
- WHEN the task has 3 entries in recovery_used and recovery_max_per_task is 3 THEN allowed_options returns []

## R5 [SHOULD]
allowed_options removes every option listed in the task's recovery_used from the menu and keeps the remaining options in MENU order.
_Why: (was must; over the must budget) Prevents repeating an option already tried and keeps a predictable ordering for the decision call._
- WHEN the task's recovery_used is ['rewrite'] and the other rules allow all options THEN the result contains no 'rewrite' and its order matches MENU order

## R6 [SHOULD]
allowed_options restricts the result to NO_ATTEMPT options when time is short, meaning stop_new_at minus now is less than max_minutes times 60 times 0.5.
_Why: (was must; over the must budget) Near the deadline only options that finish without a new attempt are safe._
- WHEN now is within max_minutes * 30 seconds of stop_new_at() THEN the result is a subset of NO_ATTEMPT
- WHEN now is further than max_minutes * 30 seconds before stop_new_at() THEN time shortness does not restrict the result

## R7 [SHOULD]
allowed_options restricts the result to NO_ATTEMPT options when the task's blocked_reason equals ladder.CAP.
_Why: (was must; over the must budget) A task blocked by the Claude-call cap cannot afford a new attempt._
- WHEN the task's blocked_reason equals ladder.CAP THEN the result is a subset of NO_ATTEMPT

## R8 [SHOULD]
allowed_options offers 'defer' only when the task has a priority of 'should' or 'could' and no consumers.
_Why: (was must; over the must budget) Deferring a must task or one that others consume would silently break the plan._
- WHEN the task priority is 'must' THEN 'defer' is not in the result
- WHEN the task has at least one consumer THEN 'defer' is not in the result
- WHEN the task priority is 'should' or 'could' and it has no consumers THEN 'defer' is allowed if it is otherwise permitted

## R9 [SHOULD]
allowed_options offers 'replan_later' only when the task has at least one dependant.
_Why: (was must; over the must budget) Replanning later only makes sense when pending tasks depend on the blocked one._
- WHEN the task has no dependants THEN 'replan_later' is not in the result
- WHEN the task has at least one dependant THEN 'replan_later' is allowed if it is otherwise permitted

## R10 [SHOULD]
allowed_options offers 'more_steps' only when the task's max_steps (or the config default when unset) is less than twice tasks.max_steps.
_Why: (was must; over the must budget) Caps the per-task step budget at double the configured value._
- WHEN int(max_steps or cfg) is at least 2 times cfg THEN 'more_steps' is not in the result
- WHEN int(max_steps or cfg) is less than 2 times cfg THEN 'more_steps' is allowed if it is otherwise permitted

## R11 [SHOULD]
dependants returns the pending tasks whose dep_ids contain the given task id.
_Why: (was must; over the must budget) allowed_options needs to know which pending tasks rely on the blocked one._
- WHEN a pending task lists tid in dep_ids THEN dependants includes that task
- WHEN a task that is not pending lists tid in dep_ids THEN dependants excludes that task

## R12 [SHOULD]
consumers returns the dependants whose consumes list shares at least one name with the task's produces list.
_Why: (was must; over the must budget) Consumers block the defer option because another task needs the produced names._
- WHEN a dependant's consumes shares a name with t['produces'] THEN consumers includes that dependant
- WHEN no dependant's consumes shares a name with t['produces'] THEN consumers is empty

## R13 [MUST]
The tasks config section defaults recovery to 'auto', recovery_ask to ['drop_must', 'reinterpret'], and recovery_max_per_task to 3, each with a one-line comment in config.py's style.
_Why: The rules read these keys, and their defaults define the feature's standard behaviour._
- WHEN the default configuration is loaded THEN tasks.recovery equals 'auto', tasks.recovery_ask equals ['drop_must', 'reinterpret'] and tasks.recovery_max_per_task equals 3

## R14 [SHOULD]
The recovery tests cover the menu order, the per-task cap, the time-short rule, the CAP rule, the defer rule, the more_steps cap and the off setting.
_Why: The task plan names these tests as the verification of the rules._
- WHEN tests/test_recovery.py is run with the venv pytest THEN the seven named tests test_menu_order_and_used_removed, test_cap_of_decisions_per_task, test_time_short_allows_only_no_attempt_options, test_cap_blocked_only_no_attempt, test_defer_needs_should_or_could_and_no_consumer, test_more_steps_capped_at_double and test_recovery_off_allows_nothing exist and pass

## Assumptions
- recovery_ask is added to config DEFAULTS in part 1 but not read by any rule in this part, since its use belongs to later parts.
- ladder.CAP is assumed to exist in proofline/ladder.py and is imported from there; if it does not, the implementation must confirm it before importing.
- Task fields recovery_used, max_steps, dep_ids, produces, consumes, priority and blocked_reason are assumed to exist on task dicts as named in the problem statement.
- Time-short uses the same stop_new_at() and max_minutes values as orchestrator.py; the 0.5 factor is taken literally from the statement.
- A task with no priority set is treated as not 'should' or 'could', so defer is not offered (most conservative reading).
- dependants considers only tasks with status pending, as the statement says, and ignores blocked, done or running tasks.
- Option order in allowed_options follows MENU exactly; no reordering by priority or cost is applied.
- recovery 'auto' and any value other than 'off' are treated as enabled, so only the exact string 'off' disables recovery.

## Questions for you
- Confirm ladder.CAP is the name of the cap blocked reason and where it is defined.
- Confirm the task field names (recovery_used, max_steps, dep_ids, produces, consumes, priority) as stored in state.json.
- Should part 1 read recovery_ask at all, or only later parts?
