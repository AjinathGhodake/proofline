# Efficient Factory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cut Proofline's cost and wall time per passed task at least 5x by solving most tasks with one cheap-model call over a prebuilt context pack, escalating to the agent loop and to Claude only on failure.

**Architecture:** A no-LLM code index (`index.py`) feeds a budgeted, stable-first context pack (`pack.py`). A new `ladder` worker runs each task up the rungs `fast one-shot → fast repair → fast loop → strong loop → blocked`, reusing today's gates and `run_agent`. The LLM layer gains `fast`/`strong` roles, cost and cache-read logging for every endpoint, and a run budget that stops Claude use when reached.

**Tech Stack:** Python 3.11+, pyyaml (only runtime dependency), pytest, existing `proofline` modules.

**Spec:** `docs/superpowers/specs/2026-12-16-efficient-factory-design.md`

## Global Constraints

- Python 3.11+; no new runtime dependency unless small and pure-Python (spec: Constraints).
- Gates are never weakened: syntax, anti-cheat, hollow work, type errors, acceptance test, full suite vs baseline, lint, review run in front of every commit, one-shot commits included.
- The acceptance test is applied alone first and must fail at base before code is applied (spec: "Test-first stays").
- Existing configs with only `plan`/`edit` roles and `tasks.worker: agent|pipeline` behave exactly as today; the ladder is opt-in via `tasks.worker: ladder`.
- Defaults pinned by the spec: `tasks.pack_tokens: 12000`; run notes cap ~1500 tokens; one-shot skipped when target files exceed the pack budget or the task creates more than 3 files; `models.max_usd: 5` and a low `models.max_strong_calls` in benchmark configs.
- When `max_usd` or `max_strong_calls` is reached, `strong` is not used again; tasks that need it are blocked with that reason; the run never waits for the Claude 5-hour reset.
- Every model call logs `prompt_tokens`, `completion_tokens`, `cache_read`, `cache_write`, `cost_usd` (or `unpriced: true`).
- Unit tests: `.venv/bin/python -m pytest -q`. Commits carry no AI attribution. Commit and push after each task.
- Benchmark runs happen on Anvil, outside 8:00 AM, 1:00 PM, 5:00 PM and 9:00 PM IST sync slots.

## Review Focus

1. **A provider returns no usage block or no cost** (streamed reply without `usage`, OpenRouter without cost). Expected: the call is logged `unpriced: true` with estimated tokens, the run does not crash, the budget guard still counts it at the price-table rate when one exists. Test in Task 1.
2. **Crash or restart mid-ladder** (process killed during the fast loop rung). Expected: on resume the task restarts at the same rung, not at one-shot, and does not repeat paid rungs. Test in Task 7.
3. **One-shot reply with only code, only a test, or edits to forbidden files (lockfile, CI, `.env`).** Expected: missing test → repair rung asks for it; forbidden edits are refused by the existing anti-cheat gate; nothing is committed. Test in Task 6.
4. **Strong budget reached while a task is in the strong loop.** Expected: the in-flight call finishes, the task is blocked with reason `claude cap reached`, remaining tasks continue on `fast`. Test in Task 5 (guard) and Task 7 (ladder).
5. **Repo with huge, minified, binary or non-UTF-8 files.** Expected: index build skips files over 200 KB or undecodable, finishes in seconds, never raises. Test in Task 2.

---

### Task 1: Cost and cache-read logging for every endpoint

**Files:**
- Modify: `proofline/llm.py` (`_call` around lines 507-627, `stats` line 730)
- Modify: `proofline/config.py` (`DEFAULTS["models"]`)
- Test: `tests/test_llm_layer.py`

**Interfaces:**
- Produces: `usage_fields(usage: dict, ref: str, prices: dict) -> dict` in `llm.py`, returning `{"cache_read": int, "cache_write": int, "cost_usd": float | None, "unpriced": bool}`. Every `llm_calls.jsonl` record carries these keys. `LLM.spent_usd() -> float` (sum of `cost_usd` this run, price-table estimate for unpriced calls with a price).
- Config: `models.prices: {"<endpoint>/<model>": {"in": float, "out": float, "cache_read": float}}` (USD per 1M tokens), default `{}`. OpenAI-compatible endpoints whose `base_url` contains `openrouter.ai` get `usage: {include: true}` merged into the request body.

- [ ] **Step 1: Write failing tests**

```python
def test_usage_fields_openrouter_cost():
    u = {"prompt_tokens": 1000, "completion_tokens": 100, "cost": 0.0012,
         "prompt_tokens_details": {"cached_tokens": 800}}
    f = usage_fields(u, "openrouter/deepseek/deepseek-chat", {})
    assert f == {"cache_read": 800, "cache_write": 0, "cost_usd": 0.0012, "unpriced": False}

def test_usage_fields_deepseek_native_cache_and_price_table():
    u = {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_cache_hit_tokens": 600}
    f = usage_fields(u, "ds/deepseek-chat", {"ds/deepseek-chat": {"in": 0.3, "out": 1.2, "cache_read": 0.03}})
    assert f["cache_read"] == 600 and not f["unpriced"]
    assert abs(f["cost_usd"] - (400 * 0.3 + 600 * 0.03 + 100 * 1.2) / 1e6) < 1e-9

def test_usage_fields_missing_usage_is_unpriced():
    assert usage_fields({}, "x/y", {}) == {"cache_read": 0, "cache_write": 0, "cost_usd": None, "unpriced": True}
```

Plus a test through the existing fake-HTTP harness in `tests/test_llm_layer.py`: a call to an `openrouter.ai` endpoint sends `"usage": {"include": true}` in the body and the logged record has `cost_usd`.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_llm_layer.py -q` — Expected: FAIL (`usage_fields` not defined).
- [ ] **Step 3: Implement `usage_fields` and wire it into `_call`'s `_log`; add `spent_usd()`; add `prices` default.** Cached prompt tokens are billed at `cache_read` price, the rest at `in`. Cache-hit keys to read: `prompt_tokens_details.cached_tokens`, `prompt_cache_hit_tokens`, `cache_read_input_tokens`. `stats()` gains `cache_read`, `cost_usd`, `unpriced` totals.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — Expected: all PASS.
- [ ] **Step 5: Commit** `Every model call logs cache reads and cost; OpenRouter reports its cost; price table for other endpoints`

### Task 2: Benchmark row and script, then baseline 2

**Files:**
- Create: `proofline/bench.py`, `scripts/bench.sh`, `docs/bench.md`
- Modify: `proofline/cli.py` (new subcommand `benchrow`)
- Test: `tests/test_bench.py`

**Interfaces:**
- Produces: `bench_row(run_dir: Path) -> dict` with keys `tasks_passed, tasks_total, prompt_tokens, completion_tokens, cache_read, cost_usd, unpriced_calls, wall_s, strong_calls, by_phase` (`by_phase`: tag with digits replaced by `#` → `{calls, prompt_tokens, cost_usd}`; `strong_calls` counts calls whose model is in `models.roles.strong`, falling back to `cc/` models). `format_row(label: str, row: dict) -> str` returns one Markdown table row.
- CLI: `python -m proofline benchrow <config> --label <text>` prints the row and appends it to `docs/bench.md`.
- `scripts/bench.sh <config> <sha> <label>`: checks out a fresh branch `bench-<timestamp>` at `<sha>` in `run.repo`, points `run.run_dir` at a new empty dir (temp copy of the config), runs `./run.sh`, then `benchrow`. Never `reset --hard` on a branch it did not create.

- [ ] **Step 1: Write failing tests** with a fixture run dir holding `llm_calls.jsonl` (records like the 15 Dec run: tags `T01-s0`, `T01-s1`, `plan-1`, `T01-review-1`) and `report.json` (`tasks_done: 1, tasks_total: 12, wall_time`): assert `by_phase["T#-s#"]["calls"] == 2`, `tasks_passed == 1`, `cost_usd` is the sum, and `format_row` starts with `| <label> |`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_bench.py -q` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement `bench.py`, the CLI subcommand and `scripts/bench.sh`.** `docs/bench.md` starts with the header row and a "Baseline 1 (15 Dec, pre-3e06c7b)" row filled from the spec: 1/12 passed, 5,143,759 prompt tokens, $21.34, 6m 07s.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — Expected: all PASS. Commit and push: `Benchmark: one summary row per run, bench script, baseline 1`.
- [ ] **Step 5: Run baseline 2 on Anvil, twice.** Pull on Anvil (`~/workspace/proofline`), then `scripts/bench.sh factory.postfreeze.yaml 928c323 "Baseline 2a (main)"` and again as `2b`, with `models.max_usd: 5` added to the config copy (the guard arrives in Task 5; until then cap by `tasks.max_tasks: 12` and watch the 5-hour limit). Expected: two rows in `docs/bench.md`. Commit and push `Bench: baseline 2 on main`.

### Task 3: Code index

**Files:**
- Create: `proofline/index.py`
- Modify: `proofline/repo.py:164` (`repo_map` reads the index when given one), `proofline/orchestrator.py` (build after baseline, store on `ctx.index`, refresh after each task commit)
- Test: `tests/test_index.py`

**Interfaces:**
- Produces:
  - `build(root: Path, files: list[str]) -> Index`; `Index.update(root: Path, changed: list[str]) -> None`; `Index.save(path: Path)`, `Index.load(path: Path) -> Index`.
  - `Index.symbols(path: str) -> list[Symbol]` where `Symbol = (name: str, kind: str, start: int, end: int)`.
  - `Index.importers(path: str) -> list[str]`; `Index.imports(path: str) -> list[str]`; `Index.references(name: str) -> list[str]` (files mentioning the identifier).
  - `Index.tests_for(path: str) -> list[str]`.
  - `Index.search(text: str, k: int = 10) -> list[tuple[str, float]]` — BM25 over path parts, symbol names and identifiers split on camelCase/snake_case.
  - Stored at `<run_dir>/index.json`.
- Consumes: `repo.list_files`, `agent_context.nearest_test` / `_IMPORT` / `@/` alias logic, `toolchain.is_test_path`.

- [ ] **Step 1: Write failing tests** on a tmp repo with `src/calc.py` (`def add`, `class Acc`), `src/app.ts` (`export function total`, `import {add} from './calc2'`), `src/calc2.ts`, `tests/test_calc.py` importing `calc`, a 300 KB `bundle.min.js` and a non-UTF-8 `blob.bin`:
  - `[s.name for s in idx.symbols("src/calc.py")] == ["add", "Acc"]`
  - `"src/app.ts" in idx.importers("src/calc2.ts")`
  - `idx.tests_for("src/calc.py") == ["tests/test_calc.py"]`
  - `idx.search("total amount")[0][0] == "src/app.ts"`
  - `"bundle.min.js"` and `"blob.bin"` have no symbols and `build` does not raise (Review Focus 5)
  - after editing `src/calc.py` to add `def sub`, `idx.update(root, ["src/calc.py"])` makes `"sub"` appear; save/load round-trips.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_index.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement `index.py`** with regex parsers for Python, TS/JS/TSX, Go, Java (reuse `repo.symbols` patterns); skip files > 200 KB or undecodable. Make `repo_map(..., index=None)` use the index when given; orchestrator passes `ctx.index` to the planner and calls `ctx.index.update` after every task commit.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — Expected: all PASS (existing planner tests unchanged).
- [ ] **Step 5: Commit** `Code index: symbols, imports, test map and keyword search, built once and updated per commit`

### Task 4: Run notes and context pack

**Files:**
- Create: `proofline/notes.py`, `proofline/pack.py`
- Test: `tests/test_pack.py`

**Interfaces:**
- Produces:
  - `notes.add(run_dir: Path, line: str) -> None` (dedupes by normalised text, stamps a use count); `notes.read(run_dir: Path, cap_tokens: int = 1500) -> str` (drops least-used, then oldest, until under cap). File: `<run_dir>/notes.md`.
  - `pack.build(ctx, t: dict, budget_tokens: int) -> Pack` where `Pack = (text: str, prefix: str, fits: bool, files: list[str])`. `prefix` is the stable part (rules, project docs, notes); `text = prefix + task part`. `fits` is False when the target files alone exceed the budget or `len(t["new_files"]) > 3`.
  - Order, fixed: project rules/docs (`agent_context.project_docs`, trimmed to files matching the targets) → run notes → task + requirement + acceptance → target files (full, or relevant ranges by `repo.file_context` if large) → symbol definitions and top callers from `ctx.index` ranked by `Index.search(task text)` → nearest test + up to 3 helpers (`agent_context.nearest_test`).
  - Token estimate: `len(text) // 4`, same as `llm.py`.
- Consumes: Task 3 `Index`.

- [ ] **Step 1: Write failing tests:** two tasks on the same repo produce packs whose `prefix` is byte-identical; `len(p.text) // 4 <= 12000`; a task whose target file is 80k chars gives `fits is False`; a task with 4 `new_files` gives `fits is False`; `notes.add` twice with the same line keeps one line; `notes.read` with 300 lines stays under 1500 tokens.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_pack.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement `notes.py` and `pack.py`.** Add `tasks.pack_tokens: 12000` to `DEFAULTS`.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — Expected: all PASS.
- [ ] **Step 5: Commit** `Context pack per task (stable prefix first, 12k budget) and run notes`

### Task 5: `fast` / `strong` roles and the run budget

**Files:**
- Modify: `proofline/llm.py` (`chat`, `models_for`), `proofline/config.py`
- Test: `tests/test_usage_guard.py`

**Interfaces:**
- Produces: roles `fast` and `strong` resolve like other roles (`fast` falls back to `edit`, `strong` to `review` then `plan`, when not configured). `BudgetExceeded(LLMError)` raised by `chat("strong", ...)` once `spent_usd() >= models.max_usd` or strong calls `>= models.max_strong_calls`; `chat` on other roles never raises it. `LLM.strong_available() -> bool`. Emits event `llm.budget_reached` once, with which limit.
- Config defaults: `models.max_usd: None`, `models.max_strong_calls: None` (None = no cap).
- Consumes: Task 1 `spent_usd()`.

- [ ] **Step 1: Write failing tests:** with `max_strong_calls: 2` and a fake endpoint, two `chat("strong")` calls succeed, the third raises `BudgetExceeded`, `chat("fast")` still works; with `max_usd: 0.01` and logged cost 0.02, `strong_available()` is False; a call already in flight when the cap is crossed returns normally (Review Focus 4).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_usage_guard.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** in `chat` (check before calling, never mid-call).
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — Expected: all PASS.
- [ ] **Step 5: Commit** `fast and strong roles; run budget stops Claude use at max_usd or max_strong_calls`

### Task 6: One-shot and repair rungs

**Files:**
- Create: `proofline/oneshot.py`
- Modify: `proofline/spec.py` prompts (new prompt `oneshot`, following `prompt("test", ...)` style)
- Test: `tests/test_oneshot.py`

**Interfaces:**
- Produces: `run_oneshot(ctx, t: dict, base: str, deadline: float, pack: Pack, repair: str = "") -> GateResult`. Single `ctx.llm.chat("fast", ...)`; messages are `[system(), {"role": "user", "content": pack.text}]` plus, for repair, the previous assistant reply and a user turn with `repair` (gate output), so the prefix is cached. Returns the gate result; on failure the working tree is restored to `base`.
- Order inside: parse with `protocol.parse_edits` → split edits into test files (`toolchain.is_test_path`) and others → no test edit: fail with reason `no acceptance test` → apply test edits only (`protocol.apply_edits`) → run the acceptance test (same call `worker.write_test` uses) and require red; green at base: fail `test passes before the change` → apply code edits → `agent.check_gates(ctx, t, base, tb)` with a `Toolbox` for the test file → `_review_gate` as in `run_agent` when review is configured.
- Consumes: Task 4 `Pack`, Task 5 role `fast`, `agent.check_gates`, `agent._review_gate`, `agent_tools.Toolbox`.

- [ ] **Step 1: Write failing tests** on the `calc.py` fixture from `tests/test_agent_loop.py` with a scripted fake LLM (same style as that file):
  - reply with test `test_sub` + edit adding `subtract` → `GateResult.ok is True`
  - reply with only the code edit → not ok, reason `no acceptance test`, tree restored (Review Focus 3)
  - reply whose test already passes at base → not ok, reason `test passes before the change`
  - reply editing `uv.lock` → not ok via anti-cheat, nothing committed (Review Focus 3)
  - repair call: the messages sent start with the same two messages as the first call (assert on the fake's recorded messages).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_oneshot.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement `oneshot.py` and the `oneshot` prompt.** The prompt asks for the test and the change as FILE / SEARCH-REPLACE blocks, nothing else.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — Expected: all PASS.
- [ ] **Step 5: Commit** `One-shot rung: one cheap call over the pack, test applied and proven red first, then today's gates`

### Task 7: The ladder worker

**Files:**
- Create: `proofline/ladder.py`
- Modify: `proofline/worker.py:390-410` (`run_task` dispatches `worker == "ladder"`), `proofline/agent.py:185` (`run_agent` gains `role: str = "edit"` and `opening: str | None = None`)
- Test: `tests/test_ladder.py`

**Interfaces:**
- Produces: `run_ladder(ctx, t: dict, base: str, deadline: float) -> str` (same status strings as `run_agent`). Rungs `RUNGS = ("oneshot", "repair", "fast_loop", "strong_loop")`; current rung stored in `t["rung"]` and saved with `ctx.save()` before each rung starts, so a resume continues there (Review Focus 2). Each rung after the first gets `pack.text` plus a short "previous rung failed because: <reason>" line, never the earlier transcript. Skip to `fast_loop` when `pack.fits` is False (event `pack.skip`). `core` tasks start at `strong_loop` only when `tasks.core_starts_strong: true` (default False). `strong_loop` when `not ctx.llm.strong_available()` or on `BudgetExceeded`: blocked with note `claude cap reached`. After the last rung fails: today's blocked/split path. Events: `ladder.rung` with `task, rung, ok, reason, tokens`. When a rung fails a gate and a later rung passes, `notes.add` records `<gate>: <one-line summary of what fixed it>` (the automatic notes from the spec). For `core` tasks under the ladder, review uses role `strong` while `strong_available()`, else `review`.
- `run_agent(ctx, t, base, deadline, role="edit", opening=None)`: uses `role` for `chat` and, when given, `opening` instead of `opening_message(...)`. Default behaviour unchanged.
- Consumes: Task 4 `pack.build`, Task 6 `run_oneshot`, Task 5 `BudgetExceeded`, `strong_available`.

- [ ] **Step 1: Write failing tests** with a scripted fake LLM:
  - one-shot passes → status `passed`, only one `fast` call recorded
  - one-shot and repair fail, fast loop passes → status `passed`, events show rungs `oneshot, repair, fast_loop`
  - all fast rungs fail, strong cap is 0 → status `blocked`, note contains `claude cap reached` (Review Focus 4)
  - one-shot fails `acceptance test red`, repair passes → `notes.md` gains a line starting `acceptance test red:`
  - `t["rung"] = "fast_loop"` set before calling (simulated resume) → no one-shot call is made (Review Focus 2)
  - `tasks.worker: agent` config still calls `run_agent` with role `edit` (regression).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_ladder.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement `ladder.py`, the dispatch and the two `run_agent` parameters.** Add `tasks.core_starts_strong: False` to `DEFAULTS`.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — Expected: all PASS, including `test_e2e_agent.py`.
- [ ] **Step 5: Commit** `Ladder worker: fast one-shot, repair, fast loop, strong loop; resumes at its rung; blocked at the Claude cap`

### Task 8: Agent loop: batched reads, chunked compaction, `note` action, task token cap

**Files:**
- Modify: `proofline/agent_tools.py` (`parse_action`, `ACTIONS`), `proofline/agent.py` (loop body ~235-300), `proofline/agent_context.py:171` (`compact`)
- Test: `tests/test_agent_loop.py`, `tests/test_agent_context.py`

**Interfaces:**
- Produces:
  - `parse_actions(text: str) -> list[Action]`: a JSON list of up to 5 actions is accepted only when every item is `read`, `grep` or `ls`; any other list is a `ParseError` ("send edit, write, test, run, done one at a time"). A single object works as today. The loop runs a batch and appends one observation per action in one user message.
  - New action `note` with arg `text`: calls `notes.add(ctx.run_dir, text)`, observation `noted`.
  - `compact(messages, budget_tokens, keep_last=6, protect_tokens=None, low_water: float = 0.6)`: does nothing while the conversation is under `budget_tokens`; once over, clears old tool results down to `low_water * budget_tokens` in one pass. Messages before that point are then stable for many turns, so the cached prefix holds. When `keep_recent_tokens` is set, the same rule applies with it as the budget.
  - `tasks.max_task_tokens` (default None): the loop ends the attempt with reason `task token cap` once the summed prompt tokens of its calls pass it; under the ladder this escalates.
- Consumes: Task 4 `notes.add`.

- [ ] **Step 1: Write failing tests:**
  - a reply `[{"action":"read","path":"calc.py"},{"action":"grep","pattern":"add"}]` yields two observations in one turn and one model call
  - a list containing `edit` → invalid reply, nothing ran
  - `{"action":"note","text":"tests run with pytest -q"}` → `notes.md` contains that line
  - `compact` on a growing conversation: across 10 appended turns below budget the first N messages are identical between consecutive calls; crossing the budget once shrinks it to ≤ 60% of the budget
  - `max_task_tokens: 1000` with a fake LLM reporting 600 prompt tokens per call ends after the second call with reason `task token cap`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_agent_loop.py tests/test_agent_context.py -q` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.** Update the loop's system prompt text in `spec.py` to describe batching and `note`.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — Expected: all PASS.
- [ ] **Step 5: Commit** `Agent loop: batched reads, compaction in one pass at a threshold so the cache holds, note action, per-task token cap`

### Task 9: Ladder config, Anvil key, benchmark and targets

**Files:**
- Create: `factory.ladder.example.yaml` (committed; the live `factory.ladder.yaml` on Anvil stays uncommitted like the other live configs)
- Modify: `README.md` (one row in "What a run does" for the ladder and a `tasks.worker: ladder` note), `INSTRUCTION.md` (how to run the benchmark), `docs/bench.md`

**Interfaces:**
- Consumes: everything above.
- Config: `tasks.worker: ladder`; endpoints `openrouter` (`api_key_file: ~/.proofline-openrouter-key`, a cache-supporting DeepSeek provider pinned via `extra_body.provider.order`) and `cc` (`kind: claude_code`); roles `fast: [openrouter/deepseek/<latest chat model>, openrouter/qwen/qwen3-coder]`, `strong: [cc/sonnet]`, `review: [openrouter/deepseek/..., cc/opus]`, `plan: [cc/sonnet]`; `models.max_usd: 5`, `models.max_strong_calls: 40`; `models.prices` for the two fast models.

- [ ] **Step 1: Copy the OpenRouter key to Anvil** (approved by Aj 2026-12-16): `ssh anvil 'umask 077; cat > ~/.proofline-openrouter-key' < ~/.proofline-openrouter-key`. Verify with `ssh anvil 'stat -c %a ~/.proofline-openrouter-key'` → `600`.
- [ ] **Step 2: Write `factory.ladder.example.yaml`** from `factory.postfreeze.yaml` with the values above. On Anvil, pull and create `factory.ladder.yaml` from it. Run `.venv/bin/python -m proofline doctor factory.ladder.yaml` and `probe` → Expected: READY and the fast model passes the JSON/edit probe.
- [ ] **Step 3: Run the benchmark twice** on Anvil: `scripts/bench.sh factory.ladder.yaml 928c323 "Ladder a"` and `"Ladder b"`. Expected: two rows in `docs/bench.md`.
- [ ] **Step 4: Check the targets against baseline 2 (mean of 2a/2b):** tasks passed ≥ baseline; cost per passed task ≤ 1/5; prompt tokens per passed task ≤ 1/5; median wall time per task lower. Write the verdict under the table in `docs/bench.md`. If a target is missed, record which phase (`by_phase`) holds the cost and stop for Aj's call; do not tune further on its own.
- [ ] **Step 5: Docs and commit.** Update README and INSTRUCTION. Commit and push: `Ladder benchmark on Tankwise post-freeze: <passed>/12, $<cost>, <tokens> prompt tokens`.
