# Proofline

A hands-off AI software factory for **free, open models**. It takes an existing repo and a problem statement, then plans, builds test-first, verifies and reports on its own. It absorbs a change request mid-run, and it leaves a report and an evidence trail the judges can check in two minutes.

Code owns the control flow, and the model only fills small slots that are checked against a schema. Tests are the ground truth: a task is done only when the gates say so, never because the model says so.

Design and reasoning: [`docs/design.md`](docs/design.md).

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
| tasks | For each task: pick files from a closed menu, write a failing test first, then edit | yes |
| gates | Syntax check, anti-cheat guard (no deleted tests, skip markers, lockfile/CI/.env edits, secrets, huge diffs), the acceptance test, the full suite against the baseline, lint | no |
| retry ladder | Attempt 2 gets the exact failure; attempt 3 re-locates files and rewrites whole files; then the task is blocked and reverted | yes |
| checkpoint | Each verified green commit is tagged `proofline/cp-N` and pushed, and an interim report is written | no |
| change request | Polled every few seconds, applied between tasks. The requirements are diffed (v1 to v2); affected tasks go stale and new tasks jump the queue | yes, schema-checked |
| final | Full suite against the baseline, one repair round, otherwise revert to the last green tag. Tagged `proofline/final` | maybe 1 |
| report | `factory-run/` committed: `RUN_REPORT.html`, `RUN_REPORT.md`, `report.json`, hash-chained `events.jsonl`, `llm_calls.jsonl`, `spec/`, `manifest.json`, `verify.sh` | no |

**Change requests** come in from any of these, all polled:
- a file dropped in `cr.inbox`, which is the declared manual fallback
- new commits on `cr.git_ref` that touch CR-like files (`CHANGE_REQUEST*`, `CR*.md`, `docs/change*`, or a new `.md`/`.txt`)
- a URL (ETag or hash)
- new GitHub issues on `cr.gh_repo`

When every task is done early, the factory keeps polling for the CR until the stop-new-work time.

**Time budget** (from `run.hard_stop`, e.g. `"16:30"`):
- 30 minutes before: start no new task.
- 25 minutes before: final gate.
- 8 minutes before: the **watchdog** (a separate process) stops the orchestrator, resets to the last green tag, then writes, commits and pushes the report, whatever state the run is in.

**Crash safety:**
- `run.sh` restarts the orchestrator up to 5 times. It resumes from `state.json`, and an in-flight task is reverted and retried. Restarts are logged as `supervisor.restart`, not as human actions.
- The watchdog kills a process that has been silent for 15 minutes.
- Model calls back off on 429 and 5xx, honour `Retry-After`, halve concurrency on 429, open a circuit breaker per model, fall back to the next model, and cache every response, so a resume costs nothing.

## Evidence

- `sh factory-run/verify.sh` recomputes the hash chain and checks the manifest. Then it re-runs the test suite. It needs no model and no network.
- `SKIP_TESTS=1` checks only the chain and the manifest.
- `TEST_CMD=...` overrides the test command.
- Any edit to `events.jsonl` breaks the chain, and the tests prove it.

Commits are `T03 [R2] <title> (tests: N passed, ...)`, carry no AI trailers, and are authored as `run.author_name`.

## Event day (Sat 12 Dec)

**9:30 AM, before the kickoff**
- [ ] Plugged in. Personal-account apps quit. Wi-Fi works: if the captive portal fails, use DHCP DNS, or the hotspot.
- [ ] `cd ~/workspace/Proofline && git pull && uv sync --extra dev && .venv/bin/python -m pytest -q` (expect all green).
- [ ] `echo $DOCKER_CONTEXT`. `run.sh` forces `desktop-linux` for docker mode. Never use `anvil` here.

**10:00 AM kickoff: ask these and write down the answers**
1. May factory code be prepared beforehand? Is AI-assisted coding allowed during the build window?
2. Shared models: endpoint URL, API format, key, model names, context length, rate limits. Same at 2:30 PM?
3. How does the change request arrive: file, issue, push to upstream, or message? May the factory poll for it?
4. Where does it run (own laptop?), what counts as "hands-off", and are automatic restarts OK?
5. Reporting protocol: format, destination, code standards, how judges verify, and how to submit.

**10:30 AM to 2:00 PM**
- [ ] Fill `models` in `factory.yaml`, then run `proofline doctor` and `proofline probe`. Put the model with `json=true` and the best edit mode first.
- [ ] Qwen3 on vLLM: `extra_body: {chat_template_kwargs: {enable_thinking: false}}`. On Ollama: `extra_body: {reasoning_effort: none}`.
- [ ] Wire the CR source (`cr.git_ref` with `git_remotes`, `gh_repo`, `urls`, or the inbox).
- [ ] Adapt `proofline/report.py` / `RUN_REPORT.md` to the official reporting protocol if needed.
- [ ] Tune `proofline/prompts/*.md` on the real model (transcripts are in `<run_dir>/transcripts/`).
- [ ] Dry run on a public repo with a fake CR in the inbox. **Freeze at 2:00 PM.**

**2:30 PM**
- [ ] Fork, clone, paste the problem statement into `BRIEF.md`, set `run.repo` and `hard_stop: "16:30"`.
- [ ] Start the screen recording (with a clock visible), then run `./run.sh factory.yaml --fresh`. **Hands off.**
- [ ] Watch with `.venv/bin/python -m proofline status factory.yaml` from another terminal (read-only).

**4:30 PM:** open `factory-run/RUN_REPORT.html` and run `sh factory-run/verify.sh`.

## Finals (4 minutes)

| Time | What to show |
|---|---|
| 0:00 | Result in one sentence, then open the report. |
| 0:25 | Verdict bar, tests before and after, chain head, interventions = 0. |
| 1:15 | Timeline, one self-correction, the CR panel. |
| 2:15 | `git log --oneline` and `./verify.sh` live. |
| 2:55 | `factory.yaml`: swap the model in one line; guardrails. |
| 3:35 | Gaps, then "give us a client repo and a week". |

## Layout

```
proofline/
  orchestrator.py  state machine, checkpoints, change requests, final gate, finalize
  worker.py        one task: localize, test-first, edit, gates, retry ladder
  llm.py           OpenAI-compatible client: allowlist, backoff, breaker, fallback, cache, call log
  protocol.py      JSON salvage, SEARCH/REPLACE + FILE blocks, fuzzy apply
  gates.py         test runs, regression vs baseline, syntax, anti-cheat
  spec.py          requirements, CR diff, planning (all schema-validated)
  cr.py            change-request watcher (inbox, git, URL, GitHub issues)
  toolchain.py     detect install/test/lint; parse pytest/jest/vitest/mocha/node:test/maven/go output
  repo.py          git helpers, repo map, keyword grep
  report.py        report.json, HTML, Markdown, manifest, verify.sh
  watchdog.py      separate process: stale kill + deadline finalize
  prompts/*.md     every prompt, editable on site
run.sh             supervisor (doctor, watchdog, restarts, caffeinate, stdin closed)
```
