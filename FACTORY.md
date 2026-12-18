# FACTORY.md

This change was built by **Proofline**, an automated software factory, with no human-written code. Verdict **PARTIAL**: 8/11 tasks done, 0 new stories applied, 0 human interventions, wall time 72m 01s.

## How the factory works

A deterministic state machine owns the control flow; language models only fill checked slots.

1. **Baseline**: install dependencies and run the existing test suite, twice if needed to spot flaky tests. Those results are the bar nothing may fall below.
2. **Spec**: the problem statement becomes numbered requirements with acceptance criteria (schema-checked JSON).
3. **Plan**: requirements become small tasks, each tied to files and to one requirement.
4. **Build**, per task, test first: the model writes an acceptance test, which must FAIL on the old code; then the model edits the code until that test passes. Every edit goes through gates (below). A task gets up to three attempts with the failing output fed back.
5. **New stories**: the factory watches the repository's GitHub issues during the run. A new issue is diffed against the current requirements (added / modified / removed), affected tasks are marked stale, and new tasks are planned.
6. **Checkpoints**: after verified tasks the full suite runs; green means tag + push, red means roll back to the last green commit.
7. **Final gate**: full suite against the baseline, one repair round, otherwise roll back to the last green checkpoint. A separate watchdog process enforces the deadline and restarts a hung run.

## How it tested its own work

- The agent that writes the code is not the one that judges it: every change is accepted only by gates the model cannot talk its way past:
  syntax check, an anti-cheat guard (no deleted/skipped tests, no edits to the acceptance test while implementing), the task's acceptance test, and the full suite compared with the baseline (no new failures).
- A test that passes on the old code is rejected as not testing anything. A test the model rewrites must still fail on the old code.
- Baseline: 715 passed, 4 failed (`.venv/bin/python -m pytest -q -p no:cacheprovider`).
- Final: 724 passed, 4 failed; new failures vs baseline: 0.

## Decisions it made, and why

- Assumption (the brief did not say): recovery_ask is added to config DEFAULTS in part 1 but not read by any rule in this part, since its use belongs to later parts.
- Assumption (the brief did not say): ladder.CAP is assumed to exist in proofline/ladder.py and is imported from there; if it does not, the implementation must confirm it before importing.
- Assumption (the brief did not say): Task fields recovery_used, max_steps, dep_ids, produces, consumes, priority and blocked_reason are assumed to exist on task dicts as named in the problem statement.
- Assumption (the brief did not say): Time-short uses the same stop_new_at() and max_minutes values as orchestrator.py; the 0.5 factor is taken literally from the statement.
- Assumption (the brief did not say): A task with no priority set is treated as not 'should' or 'could', so defer is not offered (most conservative reading).
- Assumption (the brief did not say): dependants considers only tasks with status pending, as the statement says, and ignores blocked, done or running tasks.
- Assumption (the brief did not say): Option order in allowed_options follows MENU exactly; no reordering by priority or cost is applied.
- Assumption (the brief did not say): recovery 'auto' and any value other than 'off' are treated as enabled, so only the exact string 'off' disables recovery.
- Assumption (the brief did not say): Analysis question: Confirm ladder.CAP is the name of the cap blocked reason and where it is defined.
- Assumption (the brief did not say): Analysis question: Confirm the task field names (recovery_used, max_steps, dep_ids, produces, consumes, priority) as stored in state.json.
- Assumption (the brief did not say): Analysis question: Should part 1 read recovery_ask at all, or only later parts?

## Where it got stuck, and what the human did

- T09 replan_later offered only when the task has a dependant: blocked. task time budget used up
- T10 defer offered only for should or could tasks with no consumers: blocked. not attempted: depends on blocked T09
- T11 more_steps offered only below double the configured max_steps: blocked. not attempted: depends on blocked T10
- finalized by the watchdog (deadline); unfinished work was discarded back to the last green checkpoint
- Automatic restarts by the supervisor: 0.
- Human interventions: 0 (each one is logged as an event in `factory-logs/events.jsonl`).

## Cost

56 model calls, 640629 input + 85190 output tokens:
- `cc/haiku`: 56 ok, 0 failed, 725819 tokens

## Trail

`factory-logs/` holds everything: `RUN_REPORT.md`/`.html`, the hash-chained `events.jsonl`, `llm_calls.jsonl`, every prompt and reply under `transcripts/`, and the spec/requirement history under `spec/`. `sh factory-logs/verify.sh` re-checks the event chain and re-runs the tests.
