# Analyse → Prioritise → Plan Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Before writing code, Proofline analyses the existing system, ranks the requirements by importance and aligns that ranking with a person, then plans and builds most-important-first. Implementation and testing stay as they are.

**Architecture:** A new `analysis` phase between `baseline` and `spec` writes `spec/analysis.md` from the code index plus one weak-model call. The spec phase gives every requirement a priority (`must` / `should` / `could`). The existing ask-a-person step (`ask_human`) is extended to show those priorities and accept changes. The planner gives each task its requirements' priority and orders tasks must → should → could, keeping dependencies and cheapest-first ordering inside each tier. The report shows how many of each priority were delivered.

**Tech Stack:** Python 3, pytest; existing `proofline` package.

**Spec:** None written separately. Aj asked for this on 2026-12-17 ("first do analysis/brainstorming of existing system, and then get the priority align, create a plan then implementation and testing") and went straight to planning. The design decisions below are Claude's calls, listed for Aj to check. The binding project constraints come from `docs/superpowers/specs/2026-12-16-efficient-factory-design.md` (gates never weakened) and Aj's 2026-12-17 decision that everything must work with **weak models only**.

## Design calls (Claude's, for Aj to check)

1. **Analysis is one weak-model call, built on facts with no LLM.** The input is the brief, the repo map from the code index (5,000-char budget, as `_overview` uses today), project docs, and the list of test files. The output is JSON with `summary`, `areas`, `reuse`, `risks`, `gaps` and `questions`. If the call fails or returns invalid output, a facts-only analysis is written so the run never stops here.
2. **Priorities use three levels, `must` / `should` / `could`.** Each has a one-line `why`. Default `should`. There is no `won't`: something out of scope does not become a requirement at all.
3. **Priority alignment reuses `ask_human`.** The question lists each requirement with its priority. A person can reply `ok`, or with lines such as `R3 could, R5 must`, or with free text. Free text is treated as today's answer to the assumptions. With `ask.wait_s: 0`, as in the benchmark runs, the model's priorities are kept and the report says they were not confirmed.
4. **The analysis's open questions join the assumptions** in the same single question to the person. That means one wait, not two.
5. **Order:** a task's priority is the highest priority of its requirements. Tasks run must → should → could. A lower-priority task that a higher one depends on runs first and is reported as promoted. Inside a tier, the current `order_cheapest_first` logic applies unchanged.
6. **Out of scope:** UI changes, and new stopping rules. Time and budget limits already stop new tasks, and running must tasks first means the leftovers are coulds.

## Global Constraints

- Weak models only. The analysis call uses role `plan` with no stronger fallback added.
- At most one analysis LLM call per run (plus the existing `ask_json` retries). The analysis input is capped at the brief plus a 5,000-char repo map plus project docs. `spec/analysis.md` ≤ 6,000 chars.
- Analysis JSON caps: `areas` ≤ 12, `reuse` ≤ 10, `risks` ≤ 8, `gaps` ≤ 8, `questions` ≤ 5, each string ≤ 300 chars, `summary` ≤ 800 chars.
- Priority values are exactly `must`, `should` or `could` (lower-case in state; upper-case tags `[MUST]` / `[SHOULD]` / `[COULD]` in Markdown). Anything else normalises to `should`.
- Gates, the agent loop and the ladder are unchanged.
- Old run state still resumes: requirements and tasks without `priority` mean `should`, and a state already past `analysis` never re-runs it.
- No new runtime dependencies. Match existing style. TDD per task.

## Review Focus

1. An analysis reply that is invalid, empty or not JSON → facts-only `analysis.md` and a `analysis.fallback` event. The run continues to `spec`.
2. A person's reply that mixes priority changes, unknown ids (`R99`) and other text → valid changes applied. Unknown ids are listed in the `priority.aligned` event. The rest is kept as the answer text.
3. A `must` task that depends on a `could` task → the `could` task runs first, with `promoted_from: "could"`.
4. Resuming an old state (phase `spec` or `plan`, requirements without `priority`) → no crash, everything is treated as `should`, and the order equals today's.
5. All requirements at the same priority → task order is identical to today's `order_cheapest_first`.

---

### Task 1: Analysis phase

**Files:**
- Create: `proofline/analysis.py`, `proofline/prompts/analysis.md`
- Modify: `proofline/orchestrator.py` (`PHASES`, `phase_baseline` → next phase `analysis`, new `phase_analysis`, `_overview` appends the analysis summary when present)
- Test: `tests/test_analysis.py`

**Interfaces:**
- Produces:
  - `analyse(ctx, brief: str, overview: str) -> dict` (validated JSON, or the facts-only fallback).
  - `facts_only(ctx) -> dict` (same keys, built from `ctx.files()`, `is_test_path` and `ctx.index`).
  - `analysis_md(a: dict) -> str` (≤ 6,000 chars).
  - `validate_analysis(obj) -> dict` (raises `Invalid`).
  - State `st["analysis"]` (the dict) and file `run_dir/spec/analysis.md`.
  - Event `analysis.done` with `areas`, `risks`, `questions` counts, or `analysis.fallback` with `reason`.
- Consumes: `spec.ask_json(ctx, "plan", user, validate, "analysis")`, `spec.prompt("analysis", brief=..., overview=..., tests=...)`.

- [ ] **Step 1: write the failing tests** in `tests/test_analysis.py`:
  - `test_validate_analysis_caps`: a reply with 20 areas and 900-char strings comes back with 12 areas, each string ≤ 300 chars and `summary` ≤ 800.
  - `test_analyse_falls_back_on_invalid`: a fake `ask_json` raising `Invalid` gives back `facts_only` keys, with `summary` starting `"Facts only"`, and emits `analysis.fallback`.
  - `test_analysis_md_sections`: the output contains `## Summary`, `## Areas`, `## Reuse`, `## Risks`, `## Gaps`, `## Open questions` and is ≤ 6,000 chars.
  - `test_phase_order`: `list(PHASES)` has `"analysis"` right after `"baseline"` and before `"spec"`; `phase_baseline` leaves `st["phase"] == "analysis"`.
  - `test_phase_analysis_writes_file_and_skips_on_resume`: the first call writes `spec/analysis.md` and sets `st["phase"] == "spec"`; with `st["analysis"]` already present it makes no LLM call.
- [ ] **Step 2:** run `.venv/bin/python -m pytest -q tests/test_analysis.py`; expect failures (module missing).
- [ ] **Step 3:** implement. The prompt asks for JSON only, in plain words: what the system already does that the brief touches (`areas`: `{"path","role"}`), code to reuse (`reuse`: `{"what","where"}`), `risks`, `gaps` between the brief and the code, and up to 5 `questions` for a person. `_overview(ctx)` appends `"\n\nANALYSIS OF THE EXISTING SYSTEM:\n" + analysis_md(...)` when `st.get("analysis")` is set, so both the spec and plan prompts get it.
- [ ] **Step 4:** run the tests and the full suite; commit `"Analysis phase: study the existing system before writing requirements"`.

### Task 2: Priorities on requirements

**Files:**
- Modify: `proofline/spec.py` (`_norm_req`, `render_reqs`, `requirements_md`, `bullets_fallback`), `proofline/prompts/spec.md`
- Modify: `proofline/orchestrator.py` (`phase_spec`: the analysis `questions` are added to `st["assumptions"]` with the prefix `"Analysis question: "`)
- Test: `tests/test_spec.py` (or the file that already tests `_norm_req`)

**Interfaces:**
- Produces: every requirement dict carries `"priority"` (`must|should|could`) and `"why"` (≤ 200 chars). Also `PRIORITIES = ("must", "should", "could")` and `norm_priority(x) -> str` in `spec.py`.

- [ ] **Step 1: failing tests:**
  - `test_norm_req_priority`: `{"priority": "MUST"}` gives `"must"`; `"high"`, a missing value or `None` gives `"should"`; `why` is kept and cut to 200 chars.
  - `test_requirements_md_shows_priority`: the line for R1 contains `[MUST]`.
  - `test_render_reqs_shows_priority`: the planner input shows `R1 [must]`.
  - `test_analysis_questions_become_assumptions`: after `phase_spec` with `st["analysis"]["questions"] == ["Q?"]`, the assumptions contain `"Analysis question: Q?"`.
- [ ] **Step 2:** run them; they fail.
- [ ] **Step 3:** implement. `prompts/spec.md` asks for `"priority"` and `"why"` per requirement: `must` = the brief fails without it, `should` = expected, `could` = nice to have. It also says to use the analysis to judge.
- [ ] **Step 4:** run the tests and the full suite; commit `"Requirements carry a priority (must/should/could) with a one-line why"`.

### Task 3: Align priorities with a person

**Files:**
- Modify: `proofline/orchestrator.py` (`ask_human`), `proofline/spec.py` (new parser)
- Test: `tests/test_ask_human.py` (or the existing ask-human tests)

**Interfaces:**
- Produces:
  - `apply_priority_answer(reqs: list[dict], answer: str) -> tuple[list[dict], list[str]]`, returning the changes `{"id","from","to"}` and the unknown ids. It matches `\b(R\d+)\s*[:=\-]?\s*(must|should|could)\b`, case-insensitive, and mutates `reqs` in place.
  - Events `priority.aligned` (`changes`, `unknown`, `confirmed: true`) and `priority.unconfirmed` (when there is no answer or `wait_s` is 0).
  - `st["priorities_confirmed"]: bool`.
  - `spec/requirements.v1.md` is rewritten after changes.

- [ ] **Step 1: failing tests:**
  - `test_apply_priority_answer`: the answer `"R2 could, r3: MUST, R99 must, also add dark mode"` changes R2 and R3, reports unknown `["R99"]`, and leaves R1 unchanged.
  - `test_ok_confirms_without_changes`: the answer `"ok"` gives no changes and `priorities_confirmed is True`.
  - `test_ask_human_asks_when_only_priorities`: with no assumptions but priorities present and `wait_s > 0`, a `human.question` is emitted whose text lists `R1 [must] …` and the reply hint `"Reply ok, or e.g. R3 could, R5 must"`.
  - `test_no_wait_keeps_model_priorities`: with `wait_s: 0`, there is no question, `priority.unconfirmed` is emitted, and `priorities_confirmed is False`.
  - `test_free_text_answer_still_answers_assumptions`: an answer with no `R\d+ <priority>` keeps today's behaviour (`st["assumptions"]` starts with `"Human answer to the open questions:"`).
- [ ] **Step 2:** run them; they fail.
- [ ] **Step 3:** implement inside the existing wait loop. Only the "answer" branch changes: apply the priority changes first, then keep the existing assumption-answer handling for the text. Today the early return skips the question when there are no assumptions; with this change it skips only when there are neither assumptions nor requirements.
- [ ] **Step 4:** run the tests and the full suite; commit `"Ask a person to confirm or change requirement priorities, with the analysis questions"`.

### Task 4: Plan and run most-important-first

**Files:**
- Modify: `proofline/spec.py` (new `order_by_priority`; tasks get `priority`), `proofline/orchestrator.py` (call site near line 588/595, where tasks are planned and stored)
- Test: `tests/test_plan_order.py`

**Interfaces:**
- Produces:
  - `task_priority(task: dict, reqs: list[dict]) -> str`: the highest priority of the task's `req_ids`, default `should`.
  - `order_by_priority(tasks: list[dict]) -> list[dict]`: a stable tier sort that keeps dependency order. A dependency of a higher-tier task is moved up with it, given `priority` = the higher tier and `promoted_from` = its own tier. Inside a tier the order is `order_cheapest_first`. Tasks carry `"priority"` in state.
  - The orchestrator calls `order_by_priority(order_cheapest_first(...))`, or equivalent, wherever `order_cheapest_first` is called today.

- [ ] **Step 1: failing tests:**
  - `test_tiers_order`: tasks with priorities [could, must, should] and no deps come out ordered must, should, could.
  - `test_dependency_promoted`: a must task whose `deps` points at a could task gives the could task first, with `priority == "must"` and `promoted_from == "could"`. The `deps` indices stay valid after reordering; check how `deps` are numbered (1-based positions in the planned list) and remap them.
  - `test_same_priority_is_todays_order`: all `should` gives the same order as `order_cheapest_first` alone.
  - `test_old_state_without_priority`: tasks with no `priority` key behave as `should`.
- [ ] **Step 2:** run them; they fail.
- [ ] **Step 3:** implement, then wire it into the plan phase.
- [ ] **Step 4:** run the tests and the full suite; commit `"Plan runs must tasks first, then should, then could; dependencies promoted"`.

### Task 5: Report priorities and the analysis

**Files:**
- Modify: `proofline/report.py` (`build`, `render_md`, `render_html`, `write_pack`)
- Test: `tests/test_report.py`

**Interfaces:**
- Produces:
  - `report.json` gains `"priorities": {"must": {"total": n, "passed": n}, "should": {...}, "could": {...}, "confirmed": bool}`. A requirement counts as passed when every task linked to it passed, using the report's existing per-requirement status.
  - `RUN_REPORT.md` has a `## Priorities` section with one line per tier (`MUST 4/5 delivered`) and the line `Priorities confirmed by a person: yes|no`.
  - The evidence pack includes `spec/analysis.md` when it exists.

- [ ] **Step 1: failing tests:**
  - `test_report_priorities_counts`: two `must` requirements, one passed, plus one `could`, not attempted, give `must: {total 2, passed 1}` and `could: {total 1, passed 0}`.
  - `test_report_md_priorities_section`: the Markdown has `## Priorities` and `MUST 1/2 delivered`.
  - `test_pack_includes_analysis`: `spec/analysis.md` is copied into the pack.
- [ ] **Step 2:** run them; they fail.
- [ ] **Step 3:** implement.
- [ ] **Step 4:** run the tests and the full suite; commit `"Report: delivered per priority and the analysis of the existing system"`.

### Task 6 (controller): check on Anvil

- [ ] Fast-forward `~/workspace/proofline-ef`. Run the Haiku-only config (`factory.ladder-weak.yaml`) with `ask.wait_s: 0` on Tankwise.
- [ ] Check that `spec/analysis.md` exists, the requirements have priorities, tasks run must-first, and the report has the Priorities section.
- [ ] Copy the bench row back, commit and push.

---

## Addendum (Aj, 2026-12-17): spec and plan as .md files, if they raise accuracy

Aj: "create .md file of spec and planner if it increase the accuracy". Claude's call: the files help people review the run; for accuracy, what counts is the content that reaches each task's prompt. That means a shared design, so tasks agree on names and shapes, and exact interfaces per task, so a weak model doesn't guess. Both are added below and measured on the benchmark (Task 6 in the controller check now compares pass rate with the previous Haiku-only run).

### Task 7: Design doc shared by every task

**Files:**
- Create: `proofline/design.py`, `proofline/prompts/design.md`
- Modify: `proofline/orchestrator.py` (after priority alignment, before planning: `phase_plan` starts with the design when `st.get("design")` is missing), `proofline/pack.py` (the design goes in the pack's stable prefix), `proofline/agent_context.py` (the same in `opening_message` for the default worker)
- Test: `tests/test_design.py`

**Interfaces:**
- Produces:
  - `make_design(ctx, reqs: list[dict], analysis_text: str) -> dict` with keys `decisions` (≤ 10 strings), `data` (≤ 10 `{"name","shape"}`), `interfaces` (≤ 25 `{"name","kind","signature","file"}`, where `kind` is one of `function|endpoint|component|type|table`) and `conventions` (≤ 8 strings). Every string is ≤ 300 chars.
  - `design_md(d: dict) -> str` (≤ 6,000 chars; sections `## Decisions`, `## Data`, `## Interfaces`, `## Conventions`).
  - State `st["design"]`, file `run_dir/spec/design.md`, events `design.done` and `design.fallback`. On `Invalid`, the design is empty and the run continues.
- Consumes: `spec.ask_json(ctx, "plan", ...)`, the prioritised requirements and `analysis_md`.

- [ ] Step 1: failing tests:
  - `test_validate_design_caps`.
  - `test_design_fallback_empty_on_invalid`.
  - `test_design_md_sections`.
  - `test_design_in_pack_prefix_is_stable`: two tasks' packs share the same prefix, which contains the design text.
  - `test_design_not_regenerated_on_resume`.
- [ ] Step 2: run them; they fail.
- [ ] Step 3: implement. The prompt tells the model to reuse names that already exist in the repo (from the analysis) and to invent new names only for new things.
- [ ] Step 4: run the tests and the full suite; commit `"Design doc: one shared set of decisions, data shapes and interface names for every task"`.

### Task 8: plan.md with exact interfaces per task

**Files:**
- Modify: `proofline/spec.py` (`plan_tasks` validation keeps `consumes` / `produces`; new `plan_md`), `proofline/prompts/plan.md` (it receives the design and asks for `consumes` / `produces` per task, using design interface names), `proofline/orchestrator.py` (writes `run_dir/spec/plan.md` next to `tasks.json`, and rewrites it when tasks are added or split), `proofline/pack.py` and `proofline/agent_context.py` (the task part shows `USE THESE EXACT NAMES` with consumes/produces), `proofline/oneshot.py` prompt input (same block)
- Test: `tests/test_plan_md.py`

**Interfaces:**
- Produces:
  - Task fields `consumes: list[str]` and `produces: list[str]`, each ≤ 6 entries of ≤ 200 chars. Missing means `[]`.
  - `plan_md(tasks: list[dict], reqs: list[dict]) -> str`: one section per task with id, priority (and `promoted_from`), title, requirement ids, files, new files, test file, deps, consumes, produces and steps.
  - A non-blocking `interfaces.missing` event after a task passes, listing `produces` names not found in the task's diff. It is logged only; gates are unchanged.

- [ ] Step 1: failing tests:
  - `test_plan_tasks_keeps_interfaces_capped`.
  - `test_plan_md_sections`: it contains `### T01 [MUST]`, `Consumes:` and `Produces:`.
  - `test_task_context_lists_exact_names`: the pack task part and the default opening both contain `USE THESE EXACT NAMES` and the names.
  - `test_interfaces_missing_event_is_non_blocking`: a passed task whose diff lacks a produced name still passes and emits the event.
  - `test_old_tasks_without_interfaces`.
- [ ] Step 2: run them; they fail.
- [ ] Step 3: implement.
- [ ] Step 4: run the tests and the full suite; commit `"plan.md and exact consumes/produces names per task, shown to the worker"`.

### Task 6 (controller), extended

Run the Haiku-only benchmark once on the finished branch. Compare tasks passed, cost per passed task and `interfaces.missing` counts against "Ladder weak b" (the run before these features). Report whether accuracy went up. Revert neither feature on a single run's result; report it and let Aj decide.

---

## Addendum 2 (Aj, 2026-12-17): don't build on a blocked task

Evidence: in "Ladder weak b", T01 (the core algorithm, no deps) blocked. T02, T03, T05, T07 and T08 depend on it directly or through each other, and each one then used its full step budget to find that what it needs doesn't exist ("agent stuck: … needs an endpoint that doesn't exist"). The run ended with 1 task passed out of 8. Aj: "fix to the plan". Executed right after Task 5, before Tasks 7–8.

### Task 9: Hold tasks whose dependency is blocked; retry a must foundation once at once

**Files:**
- Modify: `proofline/orchestrator.py` (where planned tasks get their ids, around `T{n + i:02d}`; the task-picking loop in `phase_tasks`; `requeue_blocked`), `proofline/report.py` (a count of tasks not attempted)
- Test: `tests/test_dependency_hold.py`

**Interfaces:**
- Produces:
  - Task field `dep_ids: list[str]`, filled when ids are assigned (each `deps` position maps to the id of the task at that position in the same planned batch; split and change-request batches map within their own batch). Old tasks without `dep_ids` have none, so they are never held.
  - Held state: a `pending` task with any `dep_ids` entry whose status is `blocked` or failed (not `passed` or satisfied) is skipped by the picker. The task is not attempted and no LLM call is made. It gets `held_by: [ids]` and one `task.held` event (`task`, `waits_for`). When those deps pass later (for example after an automatic retry), the task becomes eligible again and `held_by` is cleared.
  - Foundation retry: when a task blocks, has no `blocked_reason`, has `auto_retries == 0` and at least one pending task lists it in `dep_ids`, and its priority is `must` (including promoted to must), it is requeued at once through the existing `requeue_for_retry(t, human=False)`. `auto_retries` goes to 1, and a `task.retry` event is emitted with `why` prefixed `"foundation: "`. It runs before the held tasks.
  - End of queue: when only held tasks remain and `requeue_blocked` has nothing left to do, each held task becomes `blocked` with note `"not attempted: depends on blocked <ids>"` and `blocked_reason = "dependency blocked"`. `requeue_blocked` already skips tasks that have a `blocked_reason`.
  - `report.json` gains `"not_attempted": n`, and the Markdown gets a line `Not attempted (dependency blocked): n`.

- [ ] Step 1: failing tests:
  - `test_dep_ids_assigned_from_positions`: positions [1, 2] in a batch whose ids are T05 and T06 map to `["T05","T06"]`; split and change-request batches map within their own batch.
  - `test_task_with_blocked_dep_is_held_not_attempted`: with T01 blocked and T02 (dep T01) pending, the picker returns T03 (no deps), never T02; `task.held` is emitted once.
  - `test_held_task_released_when_dep_passes`.
  - `test_must_foundation_retried_at_once`: with T01 `must` blocked and T02 depending on it, T01 is requeued before T03 runs, with `auto_retries == 1`.
  - `test_should_foundation_not_retried_early`: the same with a `should` T01 leaves today's behaviour (retry only when the queue is empty).
  - `test_cap_blocked_foundation_not_retried`: a `blocked_reason` set means no retry.
  - `test_end_marks_held_blocked`: the end state has `blocked_reason == "dependency blocked"` and the report counts `not_attempted`.
  - `test_old_state_without_dep_ids_unchanged`.
- [ ] Step 2: run them; they fail.
- [ ] Step 3: implement in the picker. Reuse `requeue_for_retry` and the existing FAILED/blocked status sets; add no new task status.
- [ ] Step 4: run the tests and the full suite; commit `"Hold tasks whose dependency is blocked; retry a must foundation once at once"`.
