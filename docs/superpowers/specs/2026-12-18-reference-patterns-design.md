# Patterns from Claude Code's own workflows, applied to Proofline's worker

**Date:** 2026-12-18. **Status:** draft. Aj set the goal ("use the claude-code repo and enhance our workflows and AI worker"); the choices are mine, for him to check. This is Part 4 of the recovery work, after Parts 1–3.

## Sources

- **`anthropics/claude-code`** (commit `d50da5c`, all rights reserved). I read only its published source and docs:
  - `.claude/commands/` (dedupe, triage);
  - `mods/` (the hooks the CLI ships, notably `agents-md`);
  - the plugin marketplace list.

  I did not decompile or reverse-engineer the CLI itself. Its licence (Anthropic's Commercial Terms) does not allow that, and the published workflows already show the patterns.
- **`anthropics/claude-plugins-official`** (Apache-2.0), the plugins that marketplace installs:
  - `feature-dev` (explorers, clarifying questions, architects, reviewers);
  - `code-review` (parallel reviewers, then validators, then a filter);
  - `pr-review-toolkit` (`pr-test-analyzer`, `silent-failure-hunter`);
  - `hookify` (stop rules);
  - `ralph-loop` (iterate on files until a completion promise).

Proofline copies no code from either. It takes the patterns.

## What we face, and the pattern that answers it

| Problem seen in today's runs | Pattern in the reference | Already planned? | Change here |
|---|---|---|---|
| The baseline ran 0 tests (no pytest). `baseline.suite_broken` fired, yet the run planned 11 tasks and spent 20 minutes on tasks that could never pass | `code-review` step 1: a cheap precondition check stops the review before any work starts | Part 2 Task 13 decides on `suite_broken`, but planning still goes ahead first | **A.** No planning while the suite is broken. `doctor` checks that tests can be collected |
| Analysis guessed "one order, one tank" and "tank ids are numbers" from a repo map and docs alone | `feature-dev` phase 2: 2–3 explorer agents, each from a different angle, each returning the 5–10 files to read, before any question or design | Part 3 checks each assumption after the fact | **B.** Analysis runs 3 scouts first, one of them on the data model and seed data, and reads the files they name |
| T10 spent 4 review rounds on one objection; T04/T05 stuck reasons were acted on without being checked | `code-review` steps 5–6 and `dedupe` step 4: every finding is validated by a separate agent, and only validated ones are acted on | No | **C.** A reviewer objection is validated by a second call before it is sent back to the coder |
| T06's test passed with an empty plan | `pr-test-analyzer`: judge behavioural coverage by naming the regressions a test would miss, rated 1–10 | Part 3 Task 21 (a regex for shape-only assertions) | **D.** For result requirements, the reviewer must name one wrong implementation the test would still pass. If it can, that is an objection |
| Proofline itself falls back silently: an empty design, a fallback plan, `ask.wait_s: 0` keeping assumptions, the index dropped | `silent-failure-hunter`: "fallbacks must be explicit and justified"; no hidden degraded behaviour | Part 2 covers model errors in some phases | **E.** Every fallback inside Proofline emits `phase.degraded` and shows in the report. Where Part 2 has a decision for it, the fallback goes there |
| Knowledge in a repo's own instruction files (`CLAUDE.md`, `AGENTS.md`, `.claude/rules`) is never read; only `README.md` and `docs/*.md` | `mods/agents-md`: `AGENTS.md` and `CLAUDE.md` are loaded as project instructions, including nested ones when a file in that directory is read | Part 3 adds `docs/decisions.md` | **F.** Instruction files are loaded first, and a task gets the nested ones for the directories it touches |

Two patterns are left out, on purpose:
- **Several architects proposing designs in parallel** (`feature-dev` phase 4). It costs 3× the design calls for a weak model, and Part 3's contradiction check is the cheaper guard.
- **`ralph-loop`** (repeat until a promise). Proofline's ladder, recovery and gates already iterate, with bounds. An unbounded loop is one of Part 1's anti-goals.

## Design

**A. Fail fast on a suite that cannot run**
- `doctor` runs the toolchain's collect command and refuses READY when it collects 0 tests:
  - pytest: `<test> --collect-only -q`;
  - vitest: `<test> --run --reporter=json --passWithNoTests=false list`, or `vitest list`;
  - jest: `--listTests`.
  The doctor line says what to fix, for example `uv sync --extra dev`, when the output shows `No module named`.
- **In `phase_baseline`:** when `suite_broken` fires, the run calls Part 2's `on_phase_error(ctx, "baseline", "suite_broken", hints)` before the analysis phase. Without recovery (`recovery: off`), the run stops with exit code 2 and the hints, instead of planning.

**B. Explore before analysing**
- `phase_analysis` first runs 3 read-only scouts through the existing subagent (`subagent.py`, the same one `agent.scout` uses), with fixed questions:
  1. features in the repo most like the brief, and how they are built;
  2. the data model and seed data for the entities the brief names: keys and their types, sizes and ranges, and a count where a read-only query is allowed;
  3. tests and fixtures: how the existing tests reach the database or app, and what the fixtures contain.
- Each scout returns at most 300 words and a list of up to 8 files. `analyse()` gets the three answers, and the first 2,000 characters of each named file not already in the overview.
- Budget: the scout calls count against `max_usd`. If the scouts fail, the run goes ahead without them, with `phase.degraded` (see E).

**C. Validate a review objection before acting on it**
- When the reviewer returns problems, one `ask_json` call on `review` (tag `<task>-validate`) gets each problem, the diff and the quoted files, and answers `{"keep": [indexes], "why": {...}}`.
- Only kept problems go back to the coder. A dropped problem is recorded in the task history as `review.dropped` with the reason.
- If every problem is dropped, the review counts as passed.
- At most one validation call per review round.

**D. Name the wrong implementation the test would still pass**
- For a task whose requirement has `result: True` (Part 3 Task 21), the review prompt adds: "Name one plausible wrong implementation (for example, one that returns an empty or default result) that would still pass this acceptance test, or answer NONE."
- An answer other than NONE becomes an objection: `[weak test] <answer>`. It goes through C like any other objection.

**E. No silent fallbacks in Proofline**
- These fallbacks emit `phase.degraded` with `{phase, what, why}`:
  - `make_design` returning `empty()`;
  - `plan.fallback`;
  - `ask_human` with `wait_s <= 0` while questions exist;
  - `index.error`, `memory.error`, failed scouts.
- **The report** gets a "Degraded" section, listing each one.
- **Where Part 2 has a decision** (design, plan), the degraded event comes after `on_phase_error` has chosen `continue`. It never replaces that decision.

**F. Read the repo's instruction files**
- `context.docs_globs` defaults gain, ahead of the existing entries: `CLAUDE.md`, `AGENTS.md`, `.claude/CLAUDE.md`, `.claude/rules/*.md`.
- **A task's prompt** also gets the `CLAUDE.md`/`AGENTS.md` of every directory between the repo root and each file in its `files`/`new_files`, under the same character budget. A file already loaded once is not loaded again.
- **Order in `project_docs`:** `docs/decisions.md` (Part 3), then the instruction files, then README and docs.

## Constraints

As Parts 1–3:
- Haiku only, no new dependencies, existing style;
- spend within the run caps;
- built by Proofline itself on the separate clone, in tasks of 1–3 files;
- commits by the repo's git user only, no attribution.

## Done looks like

Scripted unit tests built from today's runs:
- the no-pytest baseline stops before planning;
- `doctor` reports `0 tests collected` and the `uv sync --extra dev` hint;
- the analysis prompt contains the data-model scout's answer, with the order volumes and tank capacities;
- an invalid reviewer objection is dropped and the task passes;
- T06's test draws a `[weak test]` objection;
- an empty design shows up in the report's "Degraded" section;
- a nested `apps/api/CLAUDE.md` reaches a task that edits `apps/api/src/x.ts`, and not a task that edits only `apps/web`.
