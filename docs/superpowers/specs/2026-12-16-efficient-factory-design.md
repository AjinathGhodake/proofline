# Efficient factory: cheap first, escalate on failure

Date: 2026-12-16. Status: approved by Aj 2026-12-16.

## Intent and the why

Aj wants Proofline to be a software factory that builds software with frontier models (Claude, plus Qwen,
DeepSeek and similar) at the lowest token use, cost and wall time, while still resolving each task correctly.

The 15 Dec run on Anvil (Tankwise fork, branch `post-freeze`, start SHA `928c323`, `factory.postfreeze.yaml`,
all roles on `cc/sonnet`) shows where the money goes. It finished **1 of 12 tasks** in 6 minutes, then hit the
Claude 5-hour limit, which also broke the 5:00 PM Life OS Slack sync on the same account.

| Call type | Calls | Prompt tokens | Cost |
|---|---|---|---|
| Agent loop steps (`T#-s#`) | 319 | 5.09M (99%) | $20.92 |
| Plan | 19 | 16k | $0.11 |
| Spec | 1 | 12.5k | $0.08 |
| Review | 1 | 26k | $0.21 |

Every agent-loop turn resends the whole conversation (up to ~48k tokens a turn), one action per turn, with no
prompt-cache reads. That run started about an hour before `3e06c7b` (cache-friendly blocks, tool-result
clearing) was committed, so it is a pre-fix baseline. The waste is inside a task: too many turns, too much
resent context, and code knowledge rediscovered with read/grep on every task.

Gas City (gastownhall/gascity) was looked at and set aside: it is an orchestrator (formula files, a Dolt work
store, review quorum) with no code indexing, semantic search, memory of model context or token-saving logic.
None of it moves the number above.

## Goals

- Cut cost per passed task and wall time per task by a large factor on the benchmark (targets below).
- Pass at least as many tasks as the Claude-only loop does on the same benchmark.
- Most tasks are done by a cheap model in one call; the agent loop and Claude are used only when needed.
- Every model call logs prompt, completion, cache-read and cache-write tokens and cost, for every endpoint kind,
  so each change is measured, not assumed.

## Non-goals

- Embeddings, vector databases or a learned code search. Keyword/symbol search over an index is the bet; add
  embeddings later only if the benchmark shows retrieval misses.
- Gas City's formula engine, Dolt store or multi-agent messaging.
- Rewriting the orchestrator, the gates, the UI or the change-request paths.
- Running Claude through paid API keys. Claude stays on `cc/` (`claude -p`, the subscription) unless Aj adds keys.

## Anti-goals (a failure even if it "works")

- Cheaper runs that pass fewer tasks, or let stubs and hollow work through. The gates are not weakened; the
  hollow-work and anti-cheat checks stay in front of every commit, one-shot commits included.
- A run that exhausts Aj's Claude 5-hour limit. Claude use must be capped per run.

## Approaches considered

- **A. Cheap first, escalate on failure (chosen by Aj).** One cheap-model call per task with a prebuilt context
  pack; the agent loop only on failure; Claude only for planning, review and escalation. Most to build, but it
  attacks the 99% directly.
- **B. Claude Code as the worker**, pointed at DeepSeek/Qwen through Anthropic-compatible endpoints. Least to
  build, caching for free, but ~15-20k tokens of Claude Code system prompt every turn and no control over
  context.
- **C. Single call only, no loop.** Cheapest and fastest, but more large tasks would fail, which works against
  "accurately resolve".

## Design

### 1. Measure first: benchmark and baselines

- **Benchmark:** Tankwise fork at `928c323` with the post-freeze brief and its 12 planned tasks, run on Anvil.
  A `proofline bench` command (or a script) resets the target to that SHA, runs to completion or a time cap,
  and writes one summary row: tasks passed, prompt/completion/cache tokens, cost, wall time, Claude calls, per
  phase and per model.
- **Baseline 1:** the 15 Dec numbers above (pre-`3e06c7b`).
- **Baseline 2:** current `main` run once on the benchmark before any change in this design, so the gain from
  `3e06c7b` is not credited to this work.
- Every later step reruns the benchmark and appends a row to `docs/bench.md`.

### 2. Code index (`proofline/index.py`, no LLM)

Built once after the baseline phase, stored in `<run_dir>/index.json`, updated after each commit for the
changed files only.

- Per file: language, size, exported/defined symbols with line ranges, imports (resolved to repo paths where
  possible, reusing `agent_context`'s import and `@/` alias logic).
- Reverse edges: who imports a file, who references a symbol (identifier match, good enough).
- Test map: source file to its tests, using `nearest_test` and naming conventions.
- Keyword search: BM25 over paths, symbol names and identifiers split on case/underscores.
- Languages: Python, TS/JS (incl. TSX), Go, Java, by regex parsers like today's `repo.py`. Tree-sitter is the
  builder's call if regexes prove too weak, but it must not add a heavy dependency.
- `repo_map` for the planner is generated from the index instead of a fresh scan.

### 3. Context pack per task

Deterministic, no LLM, budgeted (default 12k tokens, `tasks.pack_tokens`):

1. Task, its requirement and acceptance criteria.
2. The planner's target files in full (or the relevant ranges if large).
3. Definitions of symbols they use and the top callers, from the index, ranked by BM25 against the task text.
4. The nearest existing test and up to 3 helpers it imports (existing `nearest_test`).
5. Project rules/docs already gathered (`context.*_globs`), trimmed to what matches the target files.
6. Run notes (section 6).

Order is fixed and stable-first (rules, then repo facts, then task-specific parts) so the shared start of the
prompt is identical across tasks and hits the provider's prefix cache.

### 4. One-shot attempt (new first rung)

- The `fast` role (DeepSeek/Qwen) gets the pack and returns the test and the code change in one reply, using
  the existing FILE and SEARCH/REPLACE protocol (`protocol.py`).
- Gates run as today (syntax, anti-cheat, hollow work, type errors, acceptance test, full suite vs baseline,
  lint, review where configured).
- On failure: one repair call to the same model with the gate output appended to the same conversation (prefix
  cached). Still failing: escalate.

### 5. Escalation ladder

`fast one-shot` → `fast repair` → `fast agent loop` → `strong agent loop` (Claude) → blocked / split (existing).
Tasks the planner marks `core` may start at the strong loop (`tasks.core_starts_strong`, default false). Each
rung starts with the pack and a short summary of why the previous rung failed, never the previous rung's full
transcript.

### 6. Run memory (`<run_dir>/notes.md`)

- A short file of facts learned during the run: test command quirks, conventions, file locations that were
  hard to find, gate failures that recurred and their fix.
- Written by a new agent action `note` and automatically from a repeated gate failure plus the fix that
  cleared it.
- Capped at ~1.5k tokens; the oldest/least-used lines drop first. Included in every pack.
- Survives restarts (lives in the run dir with `state.json`).

### 7. Agent loop changes (only reached on escalation)

- **Several actions per turn:** the model may send a list of read/grep/list actions in one turn; edits and runs
  stay one per turn. Fewer round trips.
- **Append-only history for caching:** the opening message (pack) is fixed; turns are appended. Old tool
  results are cleared in large chunks at a threshold, not every turn, so the cached prefix is rewritten rarely.
- **Caching per provider:** Anthropic/`cc` uses the block boundaries from `3e06c7b`; DeepSeek and Qwen rely on
  automatic prefix caching (via their own API or an OpenRouter provider that supports it). Cache-read tokens
  are logged for every endpoint kind.
- **Per-task token cap** (`tasks.max_task_tokens`): a rung that exceeds it ends and escalates.

### 8. Model roles and caps

- New roles: `fast` (one-shot, repair, cheap loop) and `strong` (Claude). Existing `plan`, `edit`, `review`
  keep working; `edit` maps to the loop rungs.
- Default routing: spec and plan on `strong` (small and cheap today), review on `fast` with `strong` for `core`
  tasks.
- **Run budget:** `models.max_usd` and `models.max_strong_calls`. When either is hit, `strong` is no longer
  used and tasks that need it are blocked with that reason in the report. This is the guard for Aj's Claude
  limit.

## Success targets (my call, Aj can change them)

On the benchmark, against baseline 2:
- tasks passed: equal or higher;
- cost per passed task: at least 5x lower;
- prompt tokens per passed task: at least 5x lower;
- median wall time per task: lower.

Each step in the plan reports its row in `docs/bench.md`; if a step makes passed tasks drop, it is reverted or
fixed before the next.

## Constraints

- Python 3.11+, one runtime dependency (pyyaml) today; new dependencies only if small and pure-Python.
- Runs on Anvil (`anvil-run --image python:3.13` or the existing Anvil checkout). Claude via `cc/` uses the
  `coditas` Claude login on Anvil and counts against that plan.
- Benchmark runs should avoid Anvil's scheduled sync slots (8:00 AM, 1:00 PM, 5:00 PM, 9:00 PM IST).
- Existing tests stay green; new parts get unit tests (index, pack budget, ladder, notes cap, budget guard).

## Calls made after the builder check (Claude's, Aj can change them)

- **Test-first stays.** In the one-shot rung the reply carries both test and code, but they are applied in two
  steps: the test alone, which must fail at base (existing `write_test` check), then the code. No extra model
  call; the anti-goal "gates not weakened" requires it.
- **Cost for every endpoint.** Read OpenRouter's returned usage cost (request `usage: {include: true}`); for
  other OpenAI-compatible endpoints use a per-model price table in config (`models.prices`). `cc/` keeps
  `total_cost_usd`. Calls with no price are logged as unpriced and shown as such in the bench row.
- **Ladder state machine.** Each rung ends on: gates pass (done), its own failure count (one-shot: 1, repair: 1,
  loop rungs: `tasks.max_steps` or `tasks.max_task_tokens`), or the task deadline. `state.json` records the
  current rung so a restart resumes there. `max_attempts` counts loop rungs only.
- **Pack overflow.** If the target files alone exceed the pack budget, or the task creates more than 3 files,
  the one-shot rungs are skipped and the task starts at the `fast` loop. Logged as `pack.skip`.
- **`core` already exists** in the plan schema (`spec.py:248`) and in `agent.py:198`; the ladder reuses it.
- **Default models:** `fast` = DeepSeek (latest chat/coder model on OpenRouter, a cache-supporting provider
  pinned), Qwen3-Coder as its fallback; `strong` = `cc/sonnet`, `cc/opus` only for `core` reviews.
- **Opt-in, then default.** The ladder is `tasks.worker: ladder`. Existing configs with only `plan`/`edit` run
  unchanged. It becomes the default only after the benchmark meets the targets.
- **Benchmark variance.** Baseline 2 and the final version are each run twice; intermediate steps once. A step
  that loses passed tasks is rerun once before it is judged.

## Decided by Aj (approved with the recommended options, 2026-12-16)

- **Claude cap reached:** tasks that need `strong` are blocked with that reason and the run finishes partial; it
  does not wait for the 5-hour reset. The factory may share the Claude login on Anvil with the Life OS syncs as
  long as the per-run cap stays low (`models.max_strong_calls`).
- **OpenRouter key on Anvil:** copied from the Mac to `~/.proofline-openrouter-key` on Anvil, mode 0600.
- **Benchmark spend:** `models.max_usd: 5` per run; the whole build budgets roughly $30-50 across 8-10 runs.

## Left to the builder

- Exact index data structures, BM25 parameters and parser regexes.
- Pack ranking details within the budget.
- How `note` lines are scored for eviction.
- Which OpenRouter providers to pin for cache support, as long as cache reads are logged and visible.
