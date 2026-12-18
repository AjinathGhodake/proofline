# Proofline

A hands-off AI software factory for **free, open models**. It takes an existing repo and a problem statement, then plans, builds test-first, verifies and reports on its own. It picks up new stories (GitHub issues) mid-run, reports live status to an HTTP scoreboard, and leaves `FACTORY.md`, an updated README and a full evidence trail (`factory-logs/`) in the repo it worked on.

Code owns the control flow, and the model only fills small slots that are checked against a schema. Tests are the ground truth: a task is done only when the gates say so, never because the model says so.

How to run it, start a job and follow it through each stage: [`INSTRUCTION.md`](INSTRUCTION.md).

## Quickstart

```sh
uv sync --extra dev          # Python 3.11+, one runtime dependency (pyyaml)
.venv/bin/python -m pytest   # unit tests, end-to-end run with a CR, watchdog deadline test
cp factory.example.yaml factory.yaml   # then edit repo, brief, models
.venv/bin/python -m proofline doctor factory.yaml
.venv/bin/python -m proofline probe factory.yaml    # can the shared model do JSON and edits?
./run.sh factory.yaml        # hands off from here
```

## What a run does

| Phase | What happens | LLM? |
|---|---|---|
| start | Records the start SHA, config hash, endpoint allowlist and models as event #1. A probe call. | 1 tiny call |
| baseline | Detects the toolchain (Python, Node, Java Maven/Gradle, Go), installs, runs the suite twice and quarantines pre-existing and flaky failures | no |
| spec | Turns the brief into `R1..Rn` requirements with WHEN/THEN acceptance criteria. Falls back to the brief's bullets if the model fails | yes, schema-checked |
| plan | Small tasks (1-3 files, one behaviour), with paths checked against the real repo | yes, schema-checked |
| tasks | For each task, the agent loop (`tasks.worker: agent`, the default): the model sends one JSON action per turn (read, grep, write the test, edit, run the test, done) for up to `tasks.max_steps` turns; the gates decide when it is done. `tasks.worker: pipeline` keeps the older fixed ladder: pick files from a closed menu, write a failing test first, then edit. `tasks.worker: ladder` climbs cheap to costly: one call to the `fast` model over a prebuilt context pack (code index, nearest test, run notes), one repair call, the agent loop on `fast`, the agent loop on `strong` (Claude), then blocked; `models.max_usd` / `models.max_strong_calls` stop Claude use for the rest of the run | yes |
| gates | Syntax check, anti-cheat guard (no deleted tests, skip markers, lockfile/CI/.env edits, secrets, huge diffs), hollow work (existing code thrown away, dead controls, components nothing shows), new type errors (`exec.typecheck`), the acceptance test, the full suite against the baseline, lint | no |
| review | Agent loop, when `models.roles.review` is set: another model reads the change against the requirement and the project's docs (`context.docs_globs`) and sends back concrete defects, up to `tasks.review_rounds` times. Tasks the planner marks `core` are built by that model | yes, schema-checked |
| retry ladder | Pipeline worker: attempt 2 gets the exact failure; attempt 3 re-locates files and rewrites whole files; then the task is blocked and reverted. Either worker: when the queue is empty and time is left, a blocked task is escalated automatically, first retried (the agent loop starts on the next model), then split into 2-3 smaller chained sub-tasks; those sub-tasks get no further automatic retries | yes |
| checkpoint | Each verified green commit is tagged `proofline/cp-N` and pushed, and an interim report is written | no |
| change request | Polled every few seconds, applied between tasks. The requirements are diffed (v1 to v2); affected tasks go stale and new tasks jump the queue | yes, schema-checked |
| ask | Optional: after the spec, asks a person to confirm its assumptions (`proofline answer`), else decides on purpose and writes it down | no |
| final | Full suite against the baseline, one repair round, otherwise revert to the last green tag. Tagged `proofline/final`. Then a browser check: start the app, click through it in headless Chromium, screenshots, console errors, failed requests. With `browser.journey` set (a Playwright script you own, e.g. `journeys/tankwise_autoplan.py`), the app is also used as its user would when the task queue empties: each failure becomes a new task, and the verdict is not PASS until it works | maybe 1 |
| report | `FACTORY.md` (how it worked, how it checked itself, decisions, where it got stuck), a README section for the feature, and `factory-logs/` committed: `RUN_REPORT.html`, `RUN_REPORT.md`, `report.json`, hash-chained `events.jsonl`, `llm_calls.jsonl`, every prompt and reply in `transcripts/`, `spec/`, `manifest.json`, `verify.sh`. Then `done` is sent to the scoreboard | no |

**Change requests** come in from any of these, all polled:
- a file dropped in `cr.inbox`, which is the declared manual fallback
- new commits on `cr.git_ref` that touch CR-like files (`CHANGE_REQUEST*`, `CR*.md`, `docs/change*`, or a new `.md`/`.txt`)
- a URL (ETag or hash)
- new GitHub issues on `cr.gh_repo`

When every task is done early, the factory keeps polling for the CR until the stop-new-work time.

**Messages from people** (the UI box "Tell the factory something", a file in `cr.inbox`, and `proofline answer` text) are read for intent as soon as they arrive: a new story, a change to a story, a command on a task (retry, split, skip), a hint, an answer, or a question. How each was read (`read_as`) shows in the UI within seconds. Questions are answered at once in `<run_dir>/REPLIES.md` and the UI, with no state change. Everything else is applied between tasks; the running task is never interrupted, and a command on a task that has passed meanwhile is not applied (the reply says so). When the router is unsure it treats the message as a hint, never as a destructive command; when it fails, the message is taken as a new story. GitHub issues and git/URL change requests skip the router and are always stories. The report lists every message, how it was read and what was done.

**Time budget** (from `run.hard_stop`, e.g. `"16:30"`):
- 30 minutes before: start no new task.
- 25 minutes before: final gate.
- 8 minutes before: the **watchdog** (a separate process) stops the orchestrator, resets to the last green tag, then writes, commits and pushes the report, whatever state the run is in.

**Crash safety:**
- `run.sh` restarts the orchestrator up to 5 times. It resumes from `state.json`, and an in-flight task is reverted and retried. Restarts are logged as `supervisor.restart`, not as human actions.
- The watchdog kills a process that has been silent for 15 minutes.
- Model calls back off on 429 and 5xx, honour `Retry-After`, halve concurrency on 429, open a circuit breaker per model, fall back to the next model, and cache every response, so a resume costs nothing.

## Evidence

- `sh factory-logs/verify.sh` recomputes the hash chain and checks the manifest. Then it re-runs the test suite. It needs no model and no network.
- `SKIP_TESTS=1` checks only the chain and the manifest.
- `TEST_CMD=...` overrides the test command.
- Any edit to `events.jsonl` breaks the chain, and the tests prove it.

Commits are `T03 [R2] <title> (tests: N passed, ...)`, carry no AI trailers, and are authored by the factory's own git identity (`run.author_name`, default `Proofline Factory`).

## Layout

```
proofline/
  orchestrator.py  state machine, checkpoints, change requests, final gate, finalize
  agent.py         one task as an agent loop: one JSON action per turn, gates on done
  worker.py        one task, pipeline worker: localize, test-first, edit, gates, retry ladder
  ladder.py        one task, ladder worker: one-shot, repair, fast loop, strong loop, blocked at the Claude cap
  oneshot.py       one cheap call over the pack: test applied and proven red, then the code, then the gates
  index.py         code index (symbols, imports, test map, keyword search), no LLM
  pack.py          per-task context pack: stable prefix first, hard token budget
  notes.py         run notes: short lessons shared by every later task
  bench.py         one summary row per run (`proofline benchrow`, `scripts/bench.sh`)
  messages.py      reads each human message for intent; answers questions
  llm.py           OpenAI-compatible client: allowlist, backoff, breaker, fallback, cache, call log
  protocol.py      JSON salvage, SEARCH/REPLACE + FILE blocks, fuzzy apply
  gates.py         test runs, regression vs baseline, syntax, anti-cheat
  spec.py          requirements, CR diff, planning (all schema-validated)
  cr.py            change-request watcher (inbox, git, URL, GitHub issues)
  toolchain.py     detect install/test/lint; parse pytest/jest/vitest/mocha/node:test/maven/go output
  repo.py          git helpers, repo map, keyword grep
  report.py        report.json, HTML, Markdown, manifest, verify.sh, FACTORY.md, README section
  floor.py         live status to an HTTP scoreboard: pipeline, heartbeats, done
  browser.py       browser check: serve the app, click through it, screenshots and errors
  watchdog.py      separate process: stale kill, deadline finalize, scoreboard heartbeats
  prompts/*.md     every prompt, editable on site
run.sh             supervisor (doctor, watchdog, restarts, caffeinate, stdin closed)
```

## Licence

MIT, see [LICENSE](LICENSE).

<!-- proofline:feature:start -->
## What was added (by the factory)

- **R1** The recovery module defines MENU as the tuple of option names in the exact order rewrite, split, more_steps, fix_base, replan_later, defer, drop, reinterpret.
- **R2** The recovery module defines NO_ATTEMPT as the tuple ('drop', 'defer', 'replan_later').
- **R3** allowed_options returns an empty list when the tasks.recovery config value is 'off'.
- **R4** allowed_options returns an empty list when the number of options already used on the task reaches tasks.recovery_max_per_task.
- **R5** allowed_options removes every option listed in the task's recovery_used from the menu and keeps the remaining options in MENU order.
- **R6** allowed_options restricts the result to NO_ATTEMPT options when time is short, meaning stop_new_at minus now is less than max_minutes times 60 times 0.5.
- **R7** allowed_options restricts the result to NO_ATTEMPT options when the task's blocked_reason equals ladder.CAP.
- **R8** allowed_options offers 'defer' only when the task has a priority of 'should' or 'could' and no consumers.
- **R9** allowed_options offers 'replan_later' only when the task has at least one dependant.
- **R10** allowed_options offers 'more_steps' only when the task's max_steps (or the config default when unset) is less than twice tasks.max_steps.
- **R11** dependants returns the pending tasks whose dep_ids contain the given task id.
- **R12** consumers returns the dependants whose consumes list shares at least one name with the task's produces list.
- **R13** The tasks config section defaults recovery to 'auto', recovery_ask to ['drop_must', 'reinterpret'], and recovery_max_per_task to 3, each with a one-line comment in config.py's style.
- **R14** The recovery tests cover the menu order, the per-task cap, the time-short rule, the CAP rule, the defer rule, the more_steps cap and the off setting.

Run the tests: `.venv/bin/python -m pytest -q -p no:cacheprovider`

How it was built and checked: see [FACTORY.md](FACTORY.md) and `factory-logs/`.
<!-- proofline:feature:end -->
