# Weak-Model Tools Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the ladder pass tasks with a weak model only (Haiku today, open-weight models via OpenRouter later) at minimum tokens, by fixing prompt caching on the Claude Code path, giving the loop cheap precise tools (`check`, `find`, symbol `read`), and sending exact failure detail back to the model.

**Architecture:** Changes stay inside the existing agent loop (`agent_tools.Toolbox`, `prompts/agent.md`, `agent_context`), the Claude Code call (`llm._call_claude_code`) and the one-shot repair feedback (`oneshot.py`/`ladder.py`). No new modules, no new dependencies.

**Tech Stack:** Python 3, pytest; existing `proofline` package.

**Spec:** `docs/superpowers/specs/2026-12-16-efficient-factory-design.md` (anti-goal: gates are never weakened). Decision by Aj, 2026-12-17: "we have to achieve this with weak model only, because [we] have to use [it] with open weight model". No task may rely on Sonnet/Opus to pass.

## Evidence this plan argues from (Ladder a, 17 Dec, stopped 11:20 AM)

- 90 calls, 2.27M prompt tokens, $4.95, 2 tasks passed (Baseline 2a: $1.01 per passed task; ladder: $2.47).
- Every Claude call had `cache_read = 0` and `cache_write ≈ prompt_tokens`. Probe (two Haiku calls, same 15k prefix, stream-json blocks): with the trailing `"[assistant]\n"` block → call 2 read 0 / wrote 15,312; without it → call 2 read 14,945 / wrote 362.
- T02 fast loop spent steps 14–17 guessing type-check commands (`pnpm exec tsc -p apps/api` exit 254, `tsc` exit 127, `npx tsc` exit 1, one refused); the gates' own command is `ctx.tc["typecheck"]`.
- The loop finds code with grep + 200-line reads although `ctx.index` already holds every symbol with its start and end line.
- Haiku one-shot and repair failed on every task ("type errors", "regression").

## Global Constraints

- Gates are never weakened: `check` and `find` are read-only; the run allowlist and test-file guard are unchanged.
- Every new observation is capped: `check` ≤ 2,000 chars, `find` ≤ 1,500 chars, symbol `read` ≤ 200 lines (same cap as `read`).
- The default `agent` worker behaves as before except that it also gets `check` and `find` (cheap, read-only, useful to any model).
- No new runtime dependencies. Match existing style. TDD per task.

## Review Focus

1. A conversation of N turns sent to Claude Code must be an exact block-prefix of the N+1-turn conversation (that is what lets the provider cache hit).
2. `check` with no typecheck configured, or a typecheck that crashes (non-zero exit, no parsable errors), must say so in one line, never dump the whole output.
3. `find` for a name that does not exist must answer "no definition of X" plus up to 3 closest names, not an empty string.
4. Symbol `read` for a symbol defined twice (overloads, two files) must list the candidates rather than pick one silently.
5. Repair feedback for a regression must name the newly failing tests and show their first assertion lines.

---

### Task 1: Claude Code prompt cache actually hits

**Files:** Modify `proofline/llm.py` (`_call_claude_code`, the `blocks` branch); Test `tests/test_llm.py` (or the file that already tests `_call_claude_code`).

- [ ] Step 1: failing test `test_claude_code_blocks_are_a_prefix_of_the_next_call`: build the stream-json prompt for turns `[u1]` + `[a1,u2]` and for `[u1,a1,u2]` + `[a2,u3]` through the real code path (fake the subprocess, capture stdin). Assert the content-block list of call 1 equals the first `len(call1)` blocks of call 2, and that no block is the bare `"[assistant]\n"`.
- [ ] Step 2: run it, see it fail (the trailing `"[assistant]\n"` block).
- [ ] Step 3: drop the trailing `"[assistant]\n"` block in the `blocks` branch. Leave the single-block (non-`blocks`) path unchanged.
- [ ] Step 4: test `test_agent_steps_share_a_prefix`: two consecutive `run_agent` steps with no compaction send messages where step 1's list is a prefix of step 2's (fake LLM capturing messages). If this already holds, the test documents it.
- [ ] Step 5: full suite, commit.

### Task 2: `check` action and exact commands in the opening

**Files:** Modify `proofline/agent_tools.py` (`ACTIONS`, a `_check` handler, the "command not allowed" message), `proofline/prompts/agent.md`, `proofline/agent_context.py` (fill the new prompt slot); Test `tests/test_agent_loop.py`.

- [ ] Step 1: failing tests:
  - `test_check_reports_only_new_type_errors`: with a fake `ctx.tc["typecheck"]` whose output has one baseline error and one new one, `{"action":"check"}` returns only the new `file:line: TSxxxx: message` line, ≤ 2,000 chars.
  - `test_check_clean_and_unconfigured`: clean → `"type check passed (<cmd>)"`; no typecheck → `"no type check configured; use the test action"`; crash with no parsable errors → one line with the exit code and the last 300 chars.
  - `test_run_refusal_points_to_check`: refusing `tsc --noEmit` mentions the `check` action.
- [ ] Step 2: run, see them fail.
- [ ] Step 3: implement `_check` with `gates.new_type_errors(ctx)` / `gates.type_errors(ctx)` (reuse, don't re-parse); add `check` to `ACTIONS` (not to `BATCH_ACTIONS`); add the line `- {"action": "check"}   type-check the project with the factory's own command; shows only errors your change added` to `prompts/agent.md`; add one line to the opening (both `opening_message` and `opening_from_pack`): `CHECKS THE FACTORY RUNS: type check: <cmd or none>; tests: <test command>`.
- [ ] Step 4: tests pass; full suite; commit.

### Task 3: `find` action and symbol `read`

**Files:** Modify `proofline/agent_tools.py`, `proofline/index.py` (only if a small lookup helper is needed: `definitions(name) -> list[tuple[path, Symbol]]`), `proofline/prompts/agent.md`; Test `tests/test_agent_loop.py`, `tests/test_index.py`.

- [ ] Step 1: failing tests:
  - `test_find_returns_definitions`: `{"action":"find","name":"generateTankPlan"}` → `path:start-end kind name` lines (≤ 10, ≤ 1,500 chars).
  - `test_find_text_search`: `{"action":"find","text":"safe plan revenue"}` → top 5 files from `index.search` with their best-matching symbol names.
  - `test_find_unknown_name`: → `"no definition of X"` + up to 3 closest names (difflib).
  - `test_read_symbol`: `{"action":"read","path":"a.ts","symbol":"total"}` returns exactly lines `start..end` of that symbol (capped at 200 lines, numbered as `read` numbers them); two definitions → lists both with line ranges and asks for `start`/`end`.
  - `test_find_batches`: `find` may appear in a batch list with read/grep/ls.
- [ ] Step 2: run, see them fail.
- [ ] Step 3: implement over `ctx.index` (no re-scan); add `find` to `ACTIONS` and `BATCH_ACTIONS`; document both in `prompts/agent.md` and update the batch sentence ("read, grep, ls and find"). When the index is missing, `find` says "code index not available; use grep".
- [ ] Step 4: tests pass; full suite; commit.

### Task 4: exact failure detail in repair and loop feedback

**Files:** Modify `proofline/oneshot.py` and/or `proofline/gates.py` (where the `regression` / `type errors` feedback text is built); Test `tests/test_oneshot.py`.

- [ ] Step 1: failing tests:
  - `test_regression_feedback_names_tests_and_assertions`: a one-shot reply that breaks an existing test yields `g.feedback` containing the failing test's name and its first assertion/expected-vs-received lines, ≤ 3,000 chars.
  - `test_type_error_feedback_lists_new_errors`: a reply that adds a type error yields feedback with the `file:line: TSxxxx: message` lines only (no full compiler output).
- [ ] Step 2: run, see them fail (or, if the current feedback already carries this, the test documents it — say so in the report).
- [ ] Step 3: build the feedback from the structured results already computed (`regressions(...)` names, test output around each failure, `new_type_errors`).
- [ ] Step 4: tests pass; full suite; commit.

### Task 5 (controller): weak-only benchmark

- [ ] Anvil: fast-forward `~/workspace/proofline-ef`; config `factory.ladder-weak.yaml` = the Claude-only ladder config with every role `[cc/haiku]` (plan, edit, fast, strong, review), `max_usd: 5`, `max_strong_calls: 400`.
- [ ] Probe live: two consecutive loop calls show `cache_read > 0` in `llm_calls.jsonl`.
- [ ] One run `scripts/bench.sh factory.ladder-weak.yaml 928c323 "Ladder weak (Haiku only, USD5 cap)"`, outside 12:45–1:30 PM / 4:45–5:30 PM.
- [ ] Copy `docs/bench.md` + `docs/bench/*.json` back, write the verdict against Baseline 2a, commit, push.
