# Proofline run report

**Verdict: PARTIAL** · tasks 8/11 · change requests 0/0 applied · human interventions: 0 · wall time 72m 01s

## Tests
- Baseline: 715 passed, 4 failed, 0 errors (`.venv/bin/python -m pytest -q -p no:cacheprovider`)
- Final: 724 passed, 4 failed, 0 errors
- New failures vs baseline: 0
- Not attempted (dependency blocked): 2

## Priorities
MUST 5/5 delivered
SHOULD 5/9 delivered
COULD 0/0 delivered
Priorities confirmed by a person: no

## Requirements → tasks → commits
| Req | Task | Status | Commit | Tests | Steps | Models |
|---|---|---|---|---|---|---|
| R13 | T01 Add recovery keys to config DEFAULTS | passed | 831b6346 | tests/test_units_t01.py |  |  |
| R1,R2 | T02 Create recovery module with MENU and NO_ATTEMPT | passed | d9c8e39f | tests/test_recovery.py |  |  |
| R3,R4 | T03 allowed_options skeleton: off setting and per-task cap | passed | 9e32a41a | tests/test_recovery_t03.py |  |  |
| R5 | T04 allowed_options removes options already used on the task | passed | 8f7f8738 | tests/test_recovery_t04.py |  |  |
| R6 | T05 Time-short rule restricts allowed options to NO_ATTEMPT | passed | 7b4d2769 | tests/test_recovery_t05.py | 7 | cc/haiku |
| R7 | T06 Blocked CAP reason restricts options to NO_ATTEMPT | passed | d3bcdf33 | tests/test_recovery_t06.py |  |  |
| R11 | T07 dependants returns pending tasks that depend on a task id | passed | e2e3f528 | tests/test_recovery_t07.py | 7 | cc/haiku |
| R12 | T08 consumers returns dependants that consume the task's produces | passed | bf451f75 | tests/test_recovery_t08.py | 10 | cc/haiku |
| R9 | T09 replan_later offered only when the task has a dependant | blocked |  |  | 2 | cc/haiku |
| R8 | T10 defer offered only for should or could tasks with no consumers | blocked |  |  |  |  |
| R10 | T11 more_steps offered only below double the configured max_steps | blocked |  |  |  |  |

## Models and usage
56 calls (56 ok, 0 failed, 0 cached), 640629 prompt + 85190 completion tokens
- `cc/haiku`: 56 ok, 0 failed, 725819 tokens, avg 8.5s

## Blocked tasks and assumptions
- T09 replan_later offered only when the task has a dependant: task time budget used up
- T10 defer offered only for should or could tasks with no consumers: not attempted: depends on blocked T09
- T11 more_steps offered only below double the configured max_steps: not attempted: depends on blocked T10
- Assumption: recovery_ask is added to config DEFAULTS in part 1 but not read by any rule in this part, since its use belongs to later parts.
- Assumption: ladder.CAP is assumed to exist in proofline/ladder.py and is imported from there; if it does not, the implementation must confirm it before importing.
- Assumption: Task fields recovery_used, max_steps, dep_ids, produces, consumes, priority and blocked_reason are assumed to exist on task dicts as named in the problem statement.
- Assumption: Time-short uses the same stop_new_at() and max_minutes values as orchestrator.py; the 0.5 factor is taken literally from the statement.
- Assumption: A task with no priority set is treated as not 'should' or 'could', so defer is not offered (most conservative reading).
- Assumption: dependants considers only tasks with status pending, as the statement says, and ignores blocked, done or running tasks.
- Assumption: Option order in allowed_options follows MENU exactly; no reordering by priority or cost is applied.
- Assumption: recovery 'auto' and any value other than 'off' are treated as enabled, so only the exact string 'off' disables recovery.
- Assumption: Analysis question: Confirm ladder.CAP is the name of the cap blocked reason and where it is defined.
- Assumption: Analysis question: Confirm the task field names (recovery_used, max_steps, dep_ids, produces, consumes, priority) as stored in state.json.
- Assumption: Analysis question: Should part 1 read recovery_ask at all, or only later parts?

## Integrity
- Event chain: OK (112 events), head `2695ce43b0b238037a568d1c5e94fca5bf1a3fcd578cfd8da3e39da593d5be44`
- Start SHA `e91218b1076fb0225eaaadbb022fc14b00516338` → final `bf451f75fb76069adab4d5f09415b19561311c38` (tag `proofline/cp-3`)
- Config hash `429ba08c9b718d36b5b3011c087f25703463961dda41768a6c2f63809166e751`; endpoint allowlist: 
- Verify: `sh factory-logs/verify.sh`

## Limitations
- finalized by the watchdog (deadline); unfinished work was discarded back to the last green checkpoint
