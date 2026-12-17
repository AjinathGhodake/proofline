# Task 1 report: analysis phase

## Changes
- New `proofline/analysis.py` (validate_analysis, facts_only, analyse, analysis_md) and `proofline/prompts/analysis.md`.
- `orchestrator.py`: `phase_baseline` now ends at phase `analysis`; new `phase_analysis` (skips the LLM when `st["analysis"]` exists); `PHASES` has `analysis` between baseline and spec; `_overview` appends the analysis; out-of-time check includes `analysis`.
- Phase lists: `floor.py` (PHASE_TO_STAGE analysis -> spec stage, now-line label), `ui.py` (analysis shows as Spec Writer working, `analysis` llm tag maps to spec worker, label).
- Tests: `tests/test_analysis.py` (6 tests).

## RED / GREEN
RED: ImportError, cannot import name 'analysis' (collection error), saved in task-1-red.txt. GREEN: 6 passed; full suite 506 passed.

## Self-review
- Facts-only path never touches an LLM (test uses a ctx with no llm).
- Role `plan` only; one ask_json call.
- Old state resume: orchestrator line ~161 (resume sets phase tasks/spec) untouched; spec-phase states have no analysis, so `_overview` unchanged for them.
- analysis_md hard-capped at 6000 chars by truncation.

## Fix round 1
- `_plan` now appends the analysis block to `extra` for `plan_tasks` (covers the plan phase and CR re-plans).
- `analyse` falls back to `facts_only` on any Exception (reason = "Type: message").
- Dropped the duplicate TEST FILES list from the analysis prompt (repo map keeps its `# tests` section).
- RED (before fix): test_plan_prompt_gets_analysis failed (extra empty), saved in task-1-red-fix1.txt. GREEN: full suite 509 passed.
