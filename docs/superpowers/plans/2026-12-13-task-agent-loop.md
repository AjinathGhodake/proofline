# Per-task Agent Loop and Message Routing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace Proofline's one-shot task worker with a short tool-using agent loop, read every human message for intent before acting on it, and fix the model-call bugs (cut-off replies, cache replay, reasoning models) found in the 12 Dec event logs.

**Architecture:** `worker.run_task` keeps its signature and outer error handling but delegates to a new `agent.run_agent` loop (tools in `agent_tools.py`, opening message and context compaction in `agent_context.py`). A new `messages.py` routes human messages on the change-request watcher thread; the orchestrator applies the routed actions between tasks. `llm.py` learns `finish_reason`, reasoning deltas, per-attempt cache salts and a pinned start model.

**Tech Stack:** Python 3.11+, stdlib + pyyaml only, pytest; OpenAI-compatible chat endpoints (fake HTTP servers in tests).

**Spec:** `docs/superpowers/specs/2026-12-13-task-agent-loop-design.md`

## Global Constraints

- No new runtime dependencies: stdlib + pyyaml.
- The model never decides a task is done; only the gates (syntax, anti-cheat, acceptance test, full suite vs baseline, lint) do.
- Text action protocol: one JSON object per model turn. No native function-calling API.
- Commit message format stays `T03 [R2] <title> (tests: N passed, ...)`; no AI trailers.
- Every step, tool call, routing decision and reply is an event in `events.jsonl` (hash-chained via `ctx.ev.emit`).
- GitHub issues and git/URL change requests skip the router and always go to `apply_cr`.
- A routed message is applied **between tasks** only; a running task is never interrupted.
- Low-confidence routing never changes state destructively.
- Defaults: `tasks.worker: agent`, `tasks.max_steps: 30`, `tasks.retry_blocked: 2`, `models.min_max_tokens: 1024`.
- Times shown to people use the 12-hour clock (`util.clock`).
- Existing tests keep passing; the existing pipeline e2e tests pin `tasks.worker: pipeline`.

## Review Focus

1. A message targets the task that is running, and that task then passes → retry/split is not applied and the person gets a reply saying so (Task 7, `test_command_on_task_that_passed_meanwhile_is_refused`).
2. The model sends prose around its JSON, or two JSON actions in one reply → the first valid action runs and the observation says only one action runs per turn (Task 2, `test_parse_action_takes_first_object`).
3. An `edit` whose `old` text occurs more than once → refused with the match count, nothing changed (Task 2, `test_edit_ambiguous_old_is_refused`).
4. Paths that escape the repo or hit protected files (`../x`, `/etc/passwd`, `.env`, lockfiles) and `run` commands that chain shells (`;`, `&&`, `|`, `>`, backticks, `$(`) → refused with a reason (Task 2, `test_paths_and_commands_are_fenced`).
5. The orchestrator crashes after a message was routed but before it was applied → on resume it is applied exactly once, not lost and not doubled (Task 7, `test_routed_message_survives_restart_once`).

---

### Task 1: Model-call layer: finish reason, reasoning, cache salt, start model, empty-reply demotion

**Files:**
- Modify: `proofline/llm.py` (`Reply`, `chat`, `_call`, `_read`, `_stream`, `_log`)
- Modify: `proofline/spec.py:31` (`ask_json`)
- Modify: `proofline/config.py` (models defaults: `min_max_tokens`)
- Test: `tests/test_llm_layer.py` (new; fake server pattern from `tests/test_fallback.py`)

**Interfaces:**
- Produces:
  - `Reply.finish_reason: str = ""` (`"stop"`, `"length"`, or `""` when the server sent none); `Reply.truncated` property → `finish_reason == "length"`.
  - `LLM.chat(role, messages, max_tokens=None, temperature=None, tag="", start_after: str | None = None, cache_salt: str = "") -> Reply`. `start_after`: the usable refs are rotated so the list starts right after that ref and that ref goes last. `cache_salt` is mixed into the cache key.
  - `class EmptyReply(LLMError)`, raised for empty content.
  - `llm_calls.jsonl` records gain `finish_reason` and `reasoning_chars`.

- [ ] **Step 1: Write the failing tests** in `tests/test_llm_layer.py`. The fake server can reply plain JSON with `finish_reason` and stream SSE with `reasoning` deltas.

```python
def test_length_reply_is_returned_marked_and_not_cached(tmp_path):
    llm = make_llm(tmp_path, replies=[{"content": "half a fi", "finish_reason": "length"}])
    r = llm.chat("edit", [{"role": "user", "content": "x"}])
    assert r.truncated and r.text == "half a fi"
    assert list((tmp_path / "cache").glob("*.json")) == []
    assert json.loads((tmp_path / "llm_calls.jsonl").read_text().splitlines()[-1])["finish_reason"] == "length"

def test_stop_reply_is_cached_per_salt(tmp_path):
    hits = []
    llm = make_llm(tmp_path, replies=[{"content": "a", "finish_reason": "stop"}] * 3, hits=hits)
    llm.chat("edit", [{"role": "user", "content": "x"}], cache_salt="T01:1:0")
    llm.chat("edit", [{"role": "user", "content": "x"}], cache_salt="T01:1:0")
    llm.chat("edit", [{"role": "user", "content": "x"}], cache_salt="T01:2:0")
    assert len(hits) == 2

def test_reasoning_deltas_are_not_reply_text(tmp_path):
    llm = make_llm(tmp_path, stream=[{"reasoning": "thinking..."}, {"content": "{\"ok\": true}"}], finish="stop")
    r = llm.chat("edit", [{"role": "user", "content": "x"}])
    assert r.text == '{"ok": true}'
    assert json.loads((tmp_path / "llm_calls.jsonl").read_text().splitlines()[-1])["reasoning_chars"] == 11

def test_start_after_skips_to_next_model(tmp_path):
    llm, hits = two_models(tmp_path)  # roles edit: [a/m, b/m], both ok
    r = llm.chat("edit", [{"role": "user", "content": "x"}], start_after="a/m")
    assert r.model == "b/m"

def test_two_empty_replies_demote_model(tmp_path):
    llm, hits = two_models(tmp_path, first_empty=True)
    llm.chat("edit", [{"role": "user", "content": "x"}])
    llm.chat("edit", [{"role": "user", "content": "y"}])
    assert llm.breaker["a/m"][1] - time.time() > 250   # demote_s default 300
    llm.chat("edit", [{"role": "user", "content": "z"}])
    assert hits.count("a") == 2 * 2                      # retries_before_fallback=2 per call, not called on the 3rd

def test_max_tokens_floor(tmp_path):
    seen = []
    llm = make_llm(tmp_path, replies=[{"content": "ok", "finish_reason": "stop"}], bodies=seen)
    llm.chat("plan", [{"role": "user", "content": "x"}], max_tokens=400)
    assert seen[-1]["max_tokens"] == 1024
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_llm_layer.py -q`
Expected: FAIL (`Reply` has no `truncated`, `chat` has no `cache_salt`).

- [ ] **Step 3: Implement in `proofline/llm.py`**
  - `_read`/`_stream` return `(text, usage, finish_reason)`; take `choices[0].finish_reason` from the plain body or the last SSE chunk that carries it. A loop cut (`find_loop`) counts as `"length"`.
  - In `_stream`, `delta.get("reasoning") or delta.get("reasoning_content")` adds to a `reasoning_chars` counter and refreshes the stall heartbeat; it is not added to `parts`.
  - `_call`: `mt = max(mt, int(self.m.get("min_max_tokens", 1024)))` (apply in `chat`). Cache key = `sha256([url, body, cache_salt])`. Write the cache only when `finish_reason != "length"`. Empty text raises `EmptyReply`.
  - `chat`: `refs` rotated by `start_after` when it is in the list. Keep a `self.empty: dict[str, int]`: an `EmptyReply` increments it, a good reply resets it, and at 2 the ref's breaker is set to `time.time() + demote_s` (endpoint `demote_s`, else `models.demote_s`, else 300) when another usable model exists.
  - `config.py`: `"min_max_tokens": 1024` in models defaults.
- [ ] **Step 4: `spec.ask_json` handles truncation.** On `rep.truncated`, retry once with `max_tokens` doubled (capped at `models.max_tokens`); a second truncation calls again with `start_after=rep.model`. Add test `test_ask_json_retries_truncated_reply_with_larger_budget` in `tests/test_llm_layer.py` (fake LLM object with a scripted `chat`).
- [ ] **Step 5: Run the new tests and the existing model tests**

Run: `.venv/bin/python -m pytest tests/test_llm_layer.py tests/test_fallback.py tests/test_units.py -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add proofline/llm.py proofline/spec.py proofline/config.py tests/test_llm_layer.py
git commit -m "LLM: read finish_reason and reasoning deltas, never cache cut-off replies, per-attempt cache salt, start_after, demote on empty replies"
```

---

### Task 2: Agent tools: action parsing and execution

**Files:**
- Create: `proofline/agent_tools.py`
- Test: `tests/test_agent_tools.py` (tmp git repo like `make_repo` in `tests/test_e2e.py`, minimal ctx stub with `root`, `cfg`, `tc`, `state`, `git`, `sh`, `files()`)

**Interfaces:**
- Consumes: `protocol.extract_json`, `protocol.fuzzy_replace`, `protocol.safe_rel`, `gates.forbidden_reason`, `gates.run_tests`, `worker._green`, `worker.env_hint`, `worker.phantom_imports`, `toolchain.is_test_path`.
- Produces:
  - `ACTIONS = ("read", "grep", "ls", "edit", "write", "test", "run", "plan", "done", "stuck")`
  - `@dataclass Action: name: str; args: dict; note: str = ""` (`note` carries "only the first action was run").
  - `parse_action(text: str) -> Action`; raises `protocol.ParseError` with a message meant for the model.
  - `@dataclass Observation: text: str; ok: bool = True; header: str = ""` (`header` is the first line, e.g. `[read apps/x.ts 1-200 of 534]`, used for stubs in Task 3).
  - `class Toolbox(ctx, t: dict, base: str, test_file: str)` with `run(a: Action) -> Observation` for every action except `done`/`stuck`, and the state `red_seen: bool`, `already_green: bool`, `changed: list[str]`, `todo: list[str]`, `red_snapshot: dict[str, str]` (the test file's content when it first ran red).
  - Caps: `READ_LINES = 200`, `GREP_MAX = 50`, `LS_MAX = 200`, `OUT_CHARS = 3000`.
  - Run allowlist: the configured `exec.test`, `exec.test_one`, `exec.lint`, plus prefixes in `tasks.agent_commands`, default `["git status", "git diff", "git log", "tsc --noEmit", "pnpm exec tsc", "npx tsc", "python -m py_compile"]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_action_takes_first_object():
    a = parse_action('Sure.\n{"action":"read","path":"a.py"}\n{"action":"ls","dir":"."}')
    assert a.name == "read" and a.args["path"] == "a.py" and "only the first" in a.note

def test_parse_action_rejects_unknown():
    with pytest.raises(ParseError, match="one of: read"):
        parse_action('{"action":"delete_everything"}')

def test_read_pages_and_numbers(tb):            # 450-line file
    o = tb.run(Action("read", {"path": "big.py"}))
    assert o.header == "[read big.py 1-200 of 450]" and "   1| " in o.text

def test_code_edit_refused_before_red_test(tb):
    o = tb.run(Action("edit", {"path": "calc.py", "old": "def add", "new": "def add"}))
    assert not o.ok and "failing test first" in o.text

def test_red_requires_loaded_test(tb):
    tb.run(Action("write", {"path": tb.test_file, "content": "import nope\n"}))
    o = tb.run(Action("test", {}))
    assert not tb.red_seen and "did not load" in o.text
    tb.run(Action("write", {"path": tb.test_file, "content": SUB_TEST}))
    tb.run(Action("test", {}))
    assert tb.red_seen and tb.red_snapshot[tb.test_file] == SUB_TEST

def test_green_first_run_marks_already(tb):
    tb.run(Action("write", {"path": tb.test_file, "content": ADD_TEST}))
    tb.run(Action("test", {}))
    assert tb.already_green and not tb.red_seen

def test_edit_ambiguous_old_is_refused(tb_red):   # calc.py has "return a" twice
    o = tb_red.run(Action("edit", {"path": "calc.py", "old": "return a", "new": "return b"}))
    assert not o.ok and "2 places" in o.text

def test_edit_miss_shows_nearest_region(tb_red):
    o = tb_red.run(Action("edit", {"path": "calc.py", "old": "def ad(a, b):", "new": "x"}))
    assert not o.ok and "def add(a, b):" in o.text

def test_other_test_files_refused_unless_allowed(tb_red):
    o = tb_red.run(Action("write", {"path": "tests/test_calc.py", "content": ""}))
    assert not o.ok and "test file" in o.text

def test_paths_and_commands_are_fenced(tb_red):
    for p in ("../x.py", "/etc/passwd", ".env", "pnpm-lock.yaml"):
        assert not tb_red.run(Action("write", {"path": p, "content": "x"})).ok
    for c in ("git status; rm -rf .", "git diff && echo", "git log | head", "git status > f", "echo `id`", "echo $(id)", "rm -rf ."):
        assert not tb_red.run(Action("run", {"cmd": c})).ok
    assert tb_red.run(Action("run", {"cmd": "git status"})).ok

def test_plan_is_stored(tb):
    tb.run(Action("plan", {"todo": ["write test", "add subtract"]}))
    assert tb.todo == ["write test", "add subtract"]
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_agent_tools.py -q`
Expected: FAIL (`ModuleNotFoundError: proofline.agent_tools`).

- [ ] **Step 3: Implement `proofline/agent_tools.py`** to the interface above.
  - `edit`: exact match first (count occurrences; refuse when the count is not 1). On no exact match, try `fuzzy_replace`. If that fails too, return the 8 lines around the best `difflib` match.
  - `write` of the acceptance test is always allowed before red. Other test files need `t.get("allow_test_edits")` or a path in `ctx.state["stale_tests"]`. Every write goes through `gates.forbidden_reason`.
  - `test`: `gates.run_tests(ctx, [path or test_file])`. "Loaded" means `passed + failed > 0` and no `phantom_imports`. The first loaded run of the acceptance test sets `red_seen` (red) or `already_green` (green, and only when `changed` holds no non-test file).
  - `run`: refuse any of `; && || | > < \` $(`, then require a prefix match against the allowlist; run with `ctx.sh(cmd, timeout=120)`.
  - Output beyond the caps is trimmed with `util.trim_output` and a "[trimmed]" line.
- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_agent_tools.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add proofline/agent_tools.py tests/test_agent_tools.py
git commit -m "Agent tools: one-JSON-action protocol with read/grep/ls/edit/write/test/run/plan, test-first and path/command fences"
```

---

### Task 3: Agent context: opening message, nearest test with helpers, compaction

**Files:**
- Create: `proofline/agent_context.py`
- Create: `proofline/prompts/agent.md` (the protocol and rules; placeholders `$task`, `$steps`, `$requirements`, `$files`, `$test_file`, `$test_cmd`, `$example_test`, `$helpers`, `$repo_map`, `$rules`, `$guidance`, `$history`)
- Test: `tests/test_agent_context.py`

**Interfaces:**
- Consumes: `worker._reqs_for`, `worker.agent_rules`, `worker.component_docs`, `repo.repo_map`, `spec.prompt`, `orchestrator.clarifications`, `agent_tools.Observation.header`.
- Produces:
  - `nearest_test(ctx, near: str) -> tuple[str, list[str]]`: path of the existing test closest to `near` (same top-level package, same suffix, deepest shared directory, a page test for `*Page.tsx`) and the repo-local files it imports (relative imports and the `@/` alias resolved against the package's `src/`), at most 3.
  - `opening_message(ctx, t: dict, test_file: str) -> str`. History comes from `t.get("history", [])`; guidance from `t.get("guidance", [])` plus `ctx.state.get("guidance_all", [])`.
  - `compact(messages: list[dict], budget_tokens: int, keep_last: int = 6) -> list[dict]`: messages 0 and 1 (system, opening) and the last `keep_last` messages are kept verbatim. Older user-role observations become `<header> [elided; repeat the action if you need it again]`, oldest first, until `sum(len(content)) // 4 <= budget_tokens`.

- [ ] **Step 1: Write the failing tests**

```python
def test_nearest_test_prefers_page_test_and_resolves_alias(web_repo):
    path, helpers = nearest_test(web_repo.ctx, "apps/web/src/pages/voyages/VoyageDetailPage.tsx")
    assert path == "apps/web/src/pages/orders/OrdersPage.test.tsx"
    assert "apps/web/src/test/render.tsx" in helpers

def test_opening_message_has_history_and_guidance(ctx_stub):
    t = task(history=[{"attempt_no": 1, "models": ["a/m"], "steps": 12, "changed": ["calc.py"],
                       "last_gate": "acceptance test red: 0 passed, 1 failed"}],
             guidance=["use renderRoutes from @/test/render"])
    msg = opening_message(ctx_stub, t, "tests/test_sub_t01.py")
    assert "attempt 1" in msg and "acceptance test red" in msg and "renderRoutes" in msg
    assert "tests/test_sub_t01.py" in msg and '"action"' in msg

def test_compact_keeps_head_and_tail_and_stubs_middle():
    msgs = [sys_msg(), opening()] + [turn(i, 4000) for i in range(20)]
    out = compact(msgs, budget_tokens=6000, keep_last=6)
    assert out[:2] == msgs[:2] and out[-6:] == msgs[-6:]
    assert any("[elided; repeat the action" in m["content"] for m in out[2:-6])
    assert sum(len(m["content"]) for m in out) // 4 <= 6000
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_agent_context.py -q`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement `proofline/agent_context.py` and `proofline/prompts/agent.md`.** The prompt states:
  - one JSON action per reply, and the action table from the spec;
  - write and run the acceptance test at `$test_file` first; it must load and fail on an assertion;
  - call `done` only after `test` passes;
  - use `stuck` with an optional `split` list of `{title, steps, files}` when the task cannot be done as specified.
- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_agent_context.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add proofline/agent_context.py proofline/prompts/agent.md tests/test_agent_context.py
git commit -m "Agent context: opening message with nearest test and its helpers, attempt history, guidance; context compaction"
```

---

### Task 4: The agent loop, wired into `run_task`

**Files:**
- Create: `proofline/agent.py`
- Modify: `proofline/worker.py:382-416` (`run_task`: `attempt_no`, dispatch on `tasks.worker`)
- Modify: `proofline/worker.py:481` (`_finish`: never an empty note)
- Modify: `proofline/orchestrator.py:512-520` (`phase_tasks` resume sets `t["resuming"] = True`)
- Modify: `proofline/config.py` (tasks defaults: `"worker": "agent"`, `"max_steps": 30`, `"agent_commands": [...]` from Task 2)
- Modify: `tests/test_e2e.py`, `tests/test_e2e_cr_modify.py`, `tests/test_e2e_selfheal.py`, `tests/test_deadline.py` (add `"tasks": {"worker": "pipeline"}` to their cfg so they keep testing the old worker)
- Test: `tests/test_agent_loop.py` (unit, scripted fake `ctx.llm`), `tests/test_e2e_agent.py` (fake HTTP model, tiny repo, full `run(cfg)`)

**Interfaces:**
- Consumes: Task 1 `chat(..., start_after, cache_salt)`, `Reply.truncated`, `Reply.model`; Task 2 `parse_action`, `Toolbox`, `Observation`; Task 3 `opening_message`, `compact`; `worker.guess_test_file`, `worker._finish`, `worker._restore`, `worker.TEST_CASE`, `gates.*`.
- Produces:
  - `run_agent(ctx, t: dict, base: str, deadline: float) -> str` (status from `_finish`).
  - `check_gates(ctx, t: dict, base: str, tb: Toolbox) -> GateResult`, with `@dataclass GateResult: ok: bool; reason: str; feedback: str; summary: str = ""; full_checked: bool = False`. Gate order as in `worker._run`: syntax, anti-cheat (`protected` = none, `allow_test_changes` = stale tests plus the acceptance test), test-case count of the acceptance test not below `tb.red_snapshot` (count with `worker.TEST_CASE`), the acceptance test green, the full suite vs baseline when `ctx.full_suite_now()`, lint.
  - Task fields written: `t["attempt_no"]`, `t["history"]` (list of `{attempt_no, models, steps, changed, last_gate}`), `t["split_proposal"]`, `t["last_model"]`.
  - Events: `agent.step` (`task, step, action, args` cut to 200 chars, `ok, obs_chars, model, tokens`), `agent.model_switch` (`task, from, to, why`), `agent.refused` (`task, action, why`).
  - Transcript: `transcripts/<task>-a<attempt_no>-loop.json` rewritten after every step.

- [ ] **Step 1: Write the failing unit tests** in `tests/test_agent_loop.py`, driving `run_agent` with a fake `ctx.llm.chat` that pops scripted replies and records kwargs.

```python
def test_happy_path_red_then_edit_then_done_commits(loop_env):
    loop_env.script([write_test_action(SUB_TEST), test_action(), edit_add_subtract(), test_action(), done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert loop_env.git_log()[0].startswith("T01 [R1] Add subtract (tests:")

def test_gate_failure_feeds_back_instead_of_restarting(loop_env):
    loop_env.script([write_test_action(SUB_TEST), test_action(), bad_edit(), done(), fix_edit(), done()])
    assert run_agent(...) == "passed"
    assert "acceptance test" in loop_env.observations()[4]          # the failed gate came back as an observation

def test_truncated_reply_gets_smaller_action_hint(loop_env):
    loop_env.script([truncated('{"action":"write","path":"tests/t.py","content":"imp')] + happy())
    run_agent(...)
    assert "cut off" in loop_env.observations()[0]

def test_three_invalid_replies_switch_model(loop_env):
    loop_env.script(["no json", "still none", "nope"] + happy(), models=["a/m"] * 3 + ["b/m"] * 5)
    run_agent(...)
    assert loop_env.calls[3]["start_after"] == "a/m"
    assert loop_env.events("agent.model_switch")

def test_step_budget_blocks_with_last_gate_note(loop_env):
    loop_env.ctx.cfg["tasks"]["max_steps"] = 4
    loop_env.script([write_test_action(SUB_TEST), test_action(), bad_edit(), done()])
    assert run_agent(...) == "blocked"
    assert "step budget" in loop_env.t["notes"][-1] and loop_env.t["notes"][-1].split(":", 1)[1].strip()
    assert loop_env.worktree_clean_at_base()

def test_already_satisfied_commits_test_only(loop_env):
    loop_env.script([write_test_action(ADD_TEST), test_action(), done()])
    assert run_agent(...) == "already-satisfied"

def test_stuck_records_split_proposal(loop_env):
    loop_env.script([stuck("too big", split=[{"title": "A", "steps": "a", "files": ["calc.py"]}])])
    assert run_agent(...) == "blocked" and loop_env.t["split_proposal"][0]["title"] == "A"

def test_cache_salt_is_per_attempt_and_step(loop_env):
    loop_env.script(happy())
    run_agent(...)
    assert [c["cache_salt"] for c in loop_env.calls[:2]] == ["T01:1:0", "T01:1:1"]

def test_dropping_test_cases_fails_gate(loop_env):   # red with 2 cases, later rewritten to 1
    ...
    assert "fewer test cases" in loop_env.observations()[-1]
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_agent_loop.py -q`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement `proofline/agent.py`.** The loop:
  - Start: `test_file = guess_test_file(ctx, t, t["files"])`, `messages = [system(), {"role": "user", "content": opening_message(...)}]`, `step = 0`.
  - Each step: `_check_time(deadline)`; `ctx.beat(...)`; `rep = ctx.llm.chat("edit", compact(messages, budget), tag=f"{id}-s{step}", cache_salt=f"{id}:{attempt_no}:{step}", start_after=pin)`. Append the reply as an assistant message.
  - The reply then turns into the next observation:
    - truncated → "cut off" hint;
    - `ParseError` → corrective message, with `invalid += 1`; at 3, `pin = rep.model` and emit `agent.model_switch`;
    - `done` → `check_gates`; ok → commit with the existing message format, then `_finish(... "passed" ...)`; not ok → `GateResult.feedback`;
    - `done` while `tb.already_green` and nothing else changed → the "already satisfied" commit path from `worker._run`, including the full-suite regression check;
    - `stuck` → `_restore`, then `_finish(... "blocked", reason)`;
    - anything else → `tb.run(action)`.
  - Append the observation as a user message; emit `agent.step`; rewrite the transcript.
  - Leaving the loop after `max_steps` → `_restore(ctx, base, None)`, then `_finish(... "blocked", f"step budget used up after {n} steps: {last_gate or 'no gate result recorded'}")`.
  - Always append to `t["history"]` before returning.
  - `pin` starts as `t.pop("start_after", None)`.
  - Budget for `compact`: `int(cfg.models.context_tokens * 0.8) - cfg.models.max_tokens`.
- [ ] **Step 4: Wire it in `worker.py`.**
  - `run_task`: `if not t.pop("resuming", False): t["attempt_no"] = t.get("attempt_no", 0) + 1`.
  - Inside the existing `try`: `return run_agent(ctx, t, base, deadline) if ctx.cfg["tasks"].get("worker", "agent") == "agent" else _run(ctx, t, base, kws, deadline)`.
  - `_finish`: an empty or whitespace note after "last error:" becomes "last error: (none recorded; see the task transcript)".
  - `phase_tasks` resume branch: set `t["resuming"] = True`. Config defaults as listed.
- [ ] **Step 5: Write `tests/test_e2e_agent.py`.** Copy the fake server and `make_repo` from `tests/test_e2e.py`. Script replies by recognising the agent prompt ("one JSON action") and the last observation header. The run must end `phase == "done"` with "Add subtract" `passed`, `verify_chain(events).ok`, and at least 4 `agent.step` events.
- [ ] **Step 6: Pin the old e2e tests to the pipeline worker** (cfg `"tasks": {"worker": "pipeline"}`) and run the whole suite.

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add proofline/agent.py proofline/worker.py proofline/orchestrator.py proofline/config.py tests/
git commit -m "Agent loop per task: tools, gates on done with feedback, step budget, model switch on invalid replies; default worker"
```

---

### Task 5: Retries that change approach: escalation and task splitting

**Files:**
- Modify: `proofline/orchestrator.py:313-331` (`requeue_blocked`), add `split_task`
- Modify: `proofline/ui.py` (`retry_failed`: keep the mechanics; drop `attempts=0` reliance for the agent worker; record `t["human_retries"]`)
- Modify: `proofline/report.py`, `proofline/floor.py`, `proofline/ui.py` (treat `"skipped"` like `"superseded"` wherever live tasks are filtered, Python side only; needed by Task 7). Line numbers moved after the React UI merge: find the filters by searching for `"superseded"`
- Modify: `proofline/config.py` (`"retry_blocked": 2`)
- Test: `tests/test_retry_split.py`

**Interfaces:**
- Consumes: Task 4 `t["history"]`, `t["last_model"]`, `t["split_proposal"]`; `orchestrator._plan`, `_assign_ids`.
- Produces:
  - `split_task(ctx, t: dict, guidance: str = "", proposal: list[dict] | None = None) -> list[str]`: plans 2-3 sub-tasks for `t["req_ids"]` through `_plan(ctx, reqs, extra=..., max_tasks=3)`. `extra` holds the original title, steps, files, the last history entry, the guidance, and the proposal (as a starting point the planner must still validate). The sub-tasks are chained through `deps` in order and inserted at the first pending position. `t["status"] = "superseded"`; `t["superseded_by"] = ids`. Emits `task.split` (`task, into, why`).
  - `t["auto_retries"]` counts automatic retries only.

- [ ] **Step 1: Write the failing tests**

```python
def test_first_auto_retry_starts_on_next_model(orch_ctx):
    t = blocked_task(history=[{"attempt_no": 1, "models": ["a/m", "b/m"], "last_gate": "x"}], last_model="b/m")
    assert requeue_blocked(orch_ctx)
    assert t["status"] == "pending" and t["start_after"] == "b/m" and t["auto_retries"] == 1

def test_second_auto_retry_splits(orch_ctx, fake_planner):
    t = blocked_task(auto_retries=1, split_proposal=[{"title": "A", "steps": "a", "files": ["calc.py"]}])
    requeue_blocked(orch_ctx)
    assert t["status"] == "superseded"
    subs = [x for x in orch_ctx.state["tasks"] if x["id"] in t["superseded_by"]]
    assert 2 <= len(subs) <= 3 and subs[1]["deps"] == [subs[0]["id"]]
    assert all(s["req_ids"] == t["req_ids"] for s in subs)
    assert "A" in fake_planner.last_prompt

def test_no_third_auto_retry(orch_ctx):
    t = blocked_task(auto_retries=2)
    assert not requeue_blocked(orch_ctx) and t["status"] == "blocked"

def test_human_retry_does_not_use_up_escalation(ui_env):
    ...  # retry_failed on a blocked task: auto_retries unchanged, human_retries == 1, status pending

def test_skipped_tasks_are_not_counted_live(tmp_path):
    ...  # report.build / floor task list exclude status "skipped"
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_retry_split.py -q`
Expected: FAIL.

- [ ] **Step 3: Implement.** In `requeue_blocked`: `auto_retries == 0` → pending with `start_after = t.get("last_model")`; `== 1` → `split_task(ctx, t, proposal=t.get("split_proposal"))`; `>= retry_blocked` → leave blocked. Keep incrementing `retries` for the UI's queue ordering. The pipeline worker keeps its `retry_context` path.
- [ ] **Step 4: Run the tests and the UI tests**

Run: `.venv/bin/python -m pytest tests/test_retry_split.py tests/test_ui.py tests/test_floor.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add proofline/orchestrator.py proofline/ui.py proofline/report.py proofline/floor.py proofline/config.py tests/test_retry_split.py
git commit -m "Retries escalate: next model, then split into chained sub-tasks; human retry does not use up escalation"
```

---

### Task 6: Message router and question answerer

**Files:**
- Create: `proofline/messages.py`
- Create: `proofline/prompts/route.md`, `proofline/prompts/reply.md`
- Test: `tests/test_messages.py` (fake `ctx.llm`; the event-day messages as fixtures in `tests/fixtures/messages/` with the 12 Dec texts from `~/.proofline/runs/target-old-20261212-180535/spec/CR*.md`, `ANSWER.txt`, and the post-freeze question from `~/.proofline/runs/postfreeze/ANSWER.txt`)

**Interfaces:**
- Consumes: `spec.ask_json`, `spec.Invalid`, `llm.LLMError`.
- Produces:
  - `KINDS = ("new_story", "change_story", "task_command", "hint", "answer", "question")`, `COMMANDS = ("retry", "split", "skip")`
  - `run_state(ctx) -> str`: requirements (`id: text | status`), tasks (`id: title | status | last note cut to 120 chars`), open assumptions, phase, current task.
  - `route(ctx, text: str) -> dict` with keys `kind, targets, command, guidance, read_as, confidence, fallback`. It always returns and never raises. It emits `human.message_routed` (`kind, targets, command, read_as, confidence, fallback`).
  - `normalize(r: dict, state: dict) -> dict`:
    - An unknown target id, or an `R`-id on a `task_command`, sets `confidence = "low"`.
    - Low confidence becomes `hint` (if any target is a known task) or `question` (otherwise), and `read_as` gets "I wasn't sure; I treated this as a hint. Re-send it naming the task and what to do." or the question equivalent.
    - When a target is `state["current_task"]`, `read_as` gets " (will take effect when <id> finishes)".
  - Fallback on `Invalid`/`LLMError`: `{"kind": "new_story", "fallback": True, "read_as": "I couldn't work out what you meant, so I took it as a new story.", ...}`.
  - `answer_question(ctx, text: str) -> str`: one `plan`-role call with `run_state` plus `requirements.v<latest>.md`; appends `## <clock()> Q: ...\n\nA: ...` to `<run_dir>/REPLIES.md`; emits `human.reply` (`text` cut to 2000 chars). On `LLMError` it replies "I couldn't answer right now; the current state is:" followed by `run_state`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("fixture,kind,command,target", [
    ("cr1_story.md", "new_story", None, None),
    ("cr2_split_t03.md", "task_command", "split", "T03"),
    ("cr3_t08_card.md", "task_command", "retry", "T08"),
    ("cr4_split_t06.md", "task_command", "split", "T06"),
    ("answer_decisions.txt", "answer", None, None),
    ("postfreeze_question.txt", "question", None, None),
])
def test_event_day_messages_route_by_code_path(ctx_with_event_state, fixture, kind, command, target):
    ctx_with_event_state.llm.script(model_reply_for(fixture))   # the fake model returns the matching route JSON
    r = route(ctx_with_event_state, read(fixture))
    assert (r["kind"], r["command"]) == (kind, command)
    assert target is None or r["targets"] == [target]
    assert ctx_with_event_state.events("human.message_routed")

def test_unknown_target_becomes_low_confidence_hint_or_question(ctx_stub):
    r = normalize({"kind": "task_command", "command": "split", "targets": ["T99"], "confidence": "high",
                   "guidance": "", "read_as": "split T99"}, state_with_tasks(["T01"]))
    assert r["kind"] == "question" and r["confidence"] == "low" and "wasn't sure" in r["read_as"]

def test_requirement_id_on_task_command_is_low_confidence(ctx_stub):
    r = normalize({"kind": "task_command", "command": "retry", "targets": ["R10", "T01"], ...}, state_with_tasks(["T01"]))
    assert r["kind"] == "hint" and r["confidence"] == "low"

def test_running_target_read_as_says_when(ctx_stub):
    r = normalize({... "targets": ["T06"], ...}, state_with_tasks(["T06"], current="T06"))
    assert "when T06 finishes" in r["read_as"]

def test_router_failure_falls_back_to_story(ctx_stub):
    ctx_stub.llm.raise_on_chat(LLMError("down"))
    r = route(ctx_stub, "anything")
    assert r["kind"] == "new_story" and r["fallback"]

def test_answer_question_writes_replies_md(ctx_stub, tmp_path):
    ctx_stub.llm.script(["Auto plan picks tanks by ..."])
    answer_question(ctx_stub, "what exactly is it?")
    assert "Q: what exactly is it?" in (tmp_path / "run" / "REPLIES.md").read_text()
    assert ctx_stub.events("human.reply")
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_messages.py -q`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement `proofline/messages.py` and the two prompts.** `route.md` gives the six kinds with one short example each, taken from the spec's table. It says a pasted task card or a task id with "retry/try again" is a `task_command`, and "break into steps/chunks" is `split`. It asks for exactly the JSON schema in the spec. The validator rejects unknown kinds and commands.
- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_messages.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add proofline/messages.py proofline/prompts/route.md proofline/prompts/reply.md tests/test_messages.py tests/fixtures/messages
git commit -m "Message router: read each human message for intent with the run state in view; question answerer"
```

---

### Task 7: Wire routing into the watcher, orchestrator, answers, UI and report

**Files:**
- Modify: `proofline/cr.py:67-78` (`_found`: route inbox messages on the watcher thread)
- Modify: `proofline/orchestrator.py` (add `apply_message`; `phase_tasks` drain loop; `ask_human`; `absorb_late_answer`)
- Modify: `proofline/ui.py` (event labels for `human.message_routed` and `human.reply`; the Dispatcher shows the latest `read_as`; `/api/state` exposes the last 10 routed messages and replies)
- Modify: the React app in `proofline/webapp/src/` — never `proofline/web/index.html` by hand, and leave `proofline/web/legacy.html` alone:
  - `Pages.tsx` "Add a story by hand" panel becomes "Tell the factory something" (helper text: "a new story, a change, an instruction about a task, or a question"), button "Send", still posting to `/api/story`, with a list of the last 10 messages showing each `read_as` and any reply;
  - `Overview.tsx` needs-attention area shows new replies; `WorkOrders.tsx` gets a "Skipped" status filter next to "Replaced by a newer story";
  - `api.ts`/`state.tsx` types for the new `/api/state` fields.
- Build: `cd proofline/webapp && npm install && npm run build` (writes `proofline/web/index.html`; `tsc --noEmit` runs first and must pass); commit the rebuilt `proofline/web/index.html`
- Modify: `proofline/report.py` ("Messages from people" section in `render_md`, `render_html` and `render_factory_md`; per task `steps` and `models` from `t["history"]`)
- Modify: `README.md`, `INSTRUCTION.md` (message box, routing, agent loop, `REPLIES.md`, `tasks.worker`)
- Test: `tests/test_message_wiring.py`

**Interfaces:**
- Consumes: Task 6 `route`, `answer_question`; Task 5 `split_task`; `apply_cr`.
- Produces:
  - `apply_message(ctx, cr: dict) -> None`. `cr["route"]` is used if present, otherwise `route(ctx, cr["text"])` is called.
    - `new_story`/`change_story` → `apply_cr(ctx, cr)`.
    - `retry` on a failed task (status in `FAILED`) → pending, with `guidance` appended to `t["guidance"]` and `human_retries += 1`.
    - `split` on a pending/blocked task → `split_task(ctx, t, guidance)`.
    - `skip` → `t["status"] = "skipped"` with a note.
    - retry/split/skip on a passed task → no change; reply "T06 already passed, so I didn't <command> it. If the behaviour should change, send it as a change to the story."
    - `hint` → append to each target's `t["guidance"]`, or to `state["guidance_all"]` when there are no targets.
    - `answer` → `state["answers"].append(text)`.
    - `question` → `answer_question`.
    - Every outcome is appended to `state["messages"]` (`key, text, route, outcome, at`) and emits `human.message_applied` (`key, kind, outcome`).
  - Drain dedupe: a key already in `state["crs"]` or `state["messages"]` is skipped.

- [ ] **Step 1: Write the failing tests**

```python
def test_inbox_message_is_routed_on_watcher_thread_and_queued(watch_env):
    watch_env.llm.script([route_json("task_command", "split", ["T03"])])
    drop_inbox(watch_env, "T03 · break it in multiple steps")
    watch_env.watcher.poll_once()
    cr = watch_env.watcher.q.get_nowait()
    assert cr["route"]["command"] == "split"
    assert watch_env.events("human.message_routed")

def test_question_is_answered_at_once_and_not_queued(watch_env):
    watch_env.llm.script([route_json("question"), "It plans tanks by ..."])
    drop_inbox(watch_env, "what exactly is it?")
    watch_env.watcher.poll_once()
    assert watch_env.watcher.q.empty() and watch_env.events("human.reply")

def test_github_issue_skips_router(watch_env):
    ...  # _found(source="github-issue") queues without calling the LLM

def test_split_command_supersedes_task_without_new_requirement(orch_env):
    apply_message(orch_env.ctx, routed("task_command", "split", ["T03"], guidance="smaller steps"))
    assert task(orch_env, "T03")["status"] == "superseded"
    assert orch_env.ctx.state["req_version"] == 1

def test_command_on_task_that_passed_meanwhile_is_refused(orch_env):
    task(orch_env, "T06")["status"] = "passed"
    apply_message(orch_env.ctx, routed("task_command", "split", ["T06"]))
    assert task(orch_env, "T06")["status"] == "passed"
    assert "already passed" in orch_env.events("human.reply")[-1]["text"]

def test_hint_reaches_next_opening_message(orch_env):
    apply_message(orch_env.ctx, routed("hint", None, ["T04"], guidance="use renderRoutes"))
    assert "use renderRoutes" in opening_message(orch_env.ctx, task(orch_env, "T04"), "x.test.tsx")

def test_routed_message_survives_restart_once(orch_env):
    # cr persisted in cr_pending with a route, orchestrator restarted before applying
    ...
    assert len([m for m in orch_env.ctx.state["messages"] if m["key"] == key]) == 1

def test_late_answer_that_is_a_question_is_answered_not_applied(orch_env):
    write_answer(orch_env, "recheck again. i want to understand it thoroughly, exactly what it is?")
    orch_env.llm.script([route_json("question"), "Here is what it is ..."])
    absorb_late_answer(orch_env.ctx)
    assert "recheck again" not in " ".join(orch_env.ctx.state.get("answers", []))
    assert orch_env.events("human.reply")

def test_report_lists_messages_from_people(tmp_path):
    ...  # render_md contains "## Messages from people" with text, read_as, outcome
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_message_wiring.py -q`
Expected: FAIL.

- [ ] **Step 3: Implement.**
  - `_found`: after persisting, `if source == "inbox"`: `r = route(ctx, text)` (catch every exception into the fallback); store `cr["route"] = r` in `cr_pending` and save. A `question` gets `answer_question(...)`, is recorded in `state["messages"]` and is not queued. Everything else is queued.
  - `phase_tasks` drain: `apply_message` for `source == "inbox"`, `apply_cr` otherwise.
  - `ask_human` routes each new `ANSWER.txt` text. `question` → `answer_question`, remember the text in `state["answers_seen"]`, keep waiting. Anything else → today's answer handling.
  - `absorb_late_answer` routes the same way. Non-answer, non-question kinds go to `apply_message` with a synthetic `cr` keyed `answer:<sha16>`.
  - UI: change the React source as listed under Files, then run `cd proofline/webapp && npm run build` and check it exits 0.
- [ ] **Step 4: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add proofline/cr.py proofline/orchestrator.py proofline/ui.py proofline/webapp/src proofline/web/index.html proofline/report.py README.md INSTRUCTION.md tests/test_message_wiring.py
git commit -m "Route human messages: read on arrival, shown back at once, applied between tasks; questions answered; report lists them"
```

---

### Task 8: Probe the action protocol

**Files:**
- Modify: `proofline/cli.py:160` (`cmd_probe`), `proofline/cli.py` doctor output
- Test: `tests/test_units.py` (add `test_probe_reports_action_protocol`)

**Interfaces:**
- Consumes: Task 2 `parse_action`, `Toolbox`; Task 3 `prompts/agent.md`.
- Produces: each probe row gains `"agent_loop": bool`, true when the model, on a two-step mini task in a temp repo (step 1: read `calc.py`; step 2, given the file: one exact `edit` fixing `add`), returns a valid `read` and then a valid `edit` that applies. Doctor prints "not for the agent loop: <refs>" for models with `agent_loop` false. Nothing is dropped automatically (builder's call, left off).

- [ ] **Step 1: Write the failing test.** A fake server answers `{"action":"read","path":"calc.py"}` and then a correct `edit`; a second fake answers prose. Assert the rows give `agent_loop` True and False.
- [ ] **Step 2: Run it to see it fail**

Run: `.venv/bin/python -m pytest tests/test_units.py::test_probe_reports_action_protocol -q`
Expected: FAIL (`KeyError: 'agent_loop'`).

- [ ] **Step 3: Implement the two-step check in `cmd_probe`** and the doctor line.
- [ ] **Step 4: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add proofline/cli.py tests/test_units.py
git commit -m "Probe: check each model can follow the agent action protocol"
```

---

## After the build (Aj)

The acceptance run from the spec: a fresh run against the Tankwise fork at start SHA `3cf90e31` with the event brief, re-sending the four event-day messages. This needs real models and the target's toolchain, so it is not part of the automated suite.
