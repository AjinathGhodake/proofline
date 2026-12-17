# Subagents, Hooks and Memory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give Proofline's task agent a read-only scout subagent, pre/post hooks around tasks and actions (built-in plus configured shell hooks), and three-level memory: pinned findings, run notes, and repo memory across runs.

**Architecture:**
- `hooks.py` holds a registry that `run_task` and `run_agent` call at four points.
- `subagent.py` runs a child read-only loop over the parent's `Toolbox` and returns a capped answer. The parent pins that answer so `compact()` never clears it.
- `memory.py` reuses `notes.py` on a per-repo directory and promotes run notes at report time.

**Tech Stack:** Python 3.12, pytest, the existing `FakeLLM` loop fixtures.

**Spec:** `docs/superpowers/specs/2026-12-17-subagents-hooks-memory-design.md`

## Global Constraints

- **Weak models only.** Scouts call `ctx.llm.chat("fast", ...)`. Never `strong` or `review`.
- **Scout limits:**

  | Setting | Value |
  |---|---|
  | `tasks.scout_steps` | 8 (default) |
  | `tasks.scouts_per_attempt` | 3 (default; 0 = action off) |
  | `tasks.scout_first` | False (default) |
  | Answer cap (`SCOUT_ANSWER_MAX`) | 1500 characters |

- **Scout accounting.** Scout steps never count toward the parent's `max_steps`. Scout prompt tokens add to the parent's `st["prompt_tokens"]`, so `max_task_tokens` still holds.
- **Scout actions.** It may use only `read`, `grep`, `ls`, `find` and `answer`. Every other action is refused without running.
- **Shell hooks:**
  - Stdin is JSON with keys `event, task, action, args, ok, text, status`. `text` is ≤2000 characters.
  - Exit 0 stdout (≤1000 characters) is appended to the `post_action` observation.
  - Exit 2 on `pre_action` blocks the action, with stderr as the observation (ok=False).
  - Any other failure or a timeout (`timeout_s`, default 10) emits `hook.error` and is ignored.
  - A hook never raises into the run.
- **Built-in hooks:**
  - `budget_hint` adds this line when ≤5 steps are left: `[N steps left: finish the change and call done, or call stuck with a split]`.
  - `wander_guard` fires once per attempt, at step ≥ `max_steps // 2` with no changed file other than the test file.
- **Pinning.** A message with `"pin": True` is never cleared by `compact()`. `compact()` output never contains a `pin` key.
- **Repo memory:**
  - It lives at `<memory.dir>/<memory.key or repo dir name>/notes.md`. The default dir is `~/.proofline/memory`.
  - `memory.tokens` defaults to 800, `memory.enabled` to True.
  - Promotion takes notes with a count ≥2 and prunes to 60.
  - Header text: `PROJECT MEMORY (lessons from earlier runs on this repo)`.
- **Repo rules:**
  - Commits are by Aj only, with no Co-Authored-By or Claude attribution. Commit and push after each verified task.
  - No change to gates, review or ladder rung order.

## Review Focus

1. **A shell hook that hangs or prints megabytes** is killed at `timeout_s`, its output is capped, and the task carries on. Test: `test_shell_hook_timeout_is_ignored` (Task 1).
2. **A scout that never answers** (invalid JSON or out of steps) returns `[scout: no answer after N steps]` with ok=False, and the parent loop continues to `done`. Test: `test_scout_without_answer_does_not_end_the_task` (Task 4).
3. **A scout that tries `edit` or `write`** gets a refusal it can see, and no file changes. Test: `test_scout_cannot_edit` (Task 4).
4. **Pinned messages near the budget:** compaction still clears the unpinned ones, and the pins stay verbatim. Test: `test_compact_keeps_pins_and_strips_the_key` (Task 3).
5. **An unwritable or corrupt memory dir** leads to load returning "", promote returning 0, and the report still being written. Test: `test_memory_survives_an_unwritable_dir` (Task 6).

---

### Task 1: Hook registry with shell hooks

**Files:**
- Create: `proofline/hooks.py`
- Modify: `proofline/config.py` (DEFAULTS: add top-level `"hooks": []`)
- Modify: `proofline/orchestrator.py` (`Ctx.__init__`: `self.hooks = Hooks(cfg)`)
- Test: `tests/test_hooks.py`

**Interfaces:**
- Produces:
  - `class Hooks(cfg: dict)` with:
    - `add(event: str, fn: Callable) -> None`
    - `pre_task(ctx, t) -> None`
    - `post_task(ctx, t, status: str) -> None`
    - `pre_action(ctx, t, a: Action, st: dict) -> Observation | None`. Returning an Observation blocks the action.
    - `post_action(ctx, t, a: Action, obs: Observation, st: dict) -> Observation`
  - `get(ctx) -> Hooks` returns `ctx.hooks`, or a shared empty `Hooks({})` when `ctx` has none (test stubs).
- Built-in callable signatures are the same as the methods minus `self`. For post_action, a callable returns an Observation or None (None = unchanged).
- `EVENTS = ("pre_task", "post_task", "pre_action", "post_action")`.

- [ ] **Step 1: Write the failing tests** in `tests/test_hooks.py`. Use a tiny `Ctx` stub with `root=tmp_path`, `ev` recording `emit(kind, **data)`, and `cfg={"hooks": [...]}`. Cover:
  - `test_builtin_post_action_appends`: a registered fn returns `Observation(obs.text + "\nX")`, and the result ends with `"\nX"`.
  - `test_shell_pre_action_exit2_blocks`:
    - The hook is `{"event": "pre_action", "match": "^edit$", "cmd": "echo no >&2; exit 2"}`.
    - The result is an `Observation`, with `ok is False` and `"no" in text`.
    - A `read` action is not matched, so the result is None.
  - `test_shell_hook_reads_json_stdin`: the cmd `python3 -c "import json,sys; d=json.load(sys.stdin); print(d['action'], d['task'])"` on post_action appends `"edit T01"`.
  - `test_shell_hook_timeout_is_ignored`:
    - The cmd is `sleep 5` with `timeout_s: 1`, on post_action.
    - The obs comes back unchanged.
    - One `hook.error` event is recorded.
  - `test_shell_hook_nonzero_is_ignored`: exit 1 on pre_action gives None, plus a `hook.error`.
  - `test_shell_output_is_capped`: a cmd printing 5000 `x` appends ≤1000 characters.
  - `test_get_without_hooks_attr`: `get(object())` returns a Hooks whose `pre_action` returns None.

- [ ] **Step 2: Run** `pytest tests/test_hooks.py -q`. Expected: FAIL (`ModuleNotFoundError: proofline.hooks`).

- [ ] **Step 3: Implement `proofline/hooks.py`.**
  - Shell hooks run with `subprocess.run(cmd, shell=True, cwd=ctx.root, input=json, capture_output=True, text=True, timeout=timeout_s)`.
  - Catch `subprocess.TimeoutExpired` and `OSError` and emit `hook.error` with `event`, `cmd[:120]` and `why`.
  - `match` is `re.search` against `a.name` for action events, or `t["id"]` for task events. A missing `match` matches everything.
  - Built-ins run before shell hooks. A built-in that raises emits `hook.error` and is skipped.
  - Add `"hooks": []` to DEFAULTS and construct in `Ctx.__init__`.

- [ ] **Step 4: Run** `pytest tests/test_hooks.py -q`. Expected: PASS.

- [ ] **Step 5: Commit** with the message `Hooks: pre/post task and action registry with config shell hooks`.

### Task 2: Wire hooks into the task runner and agent loop, plus built-in budget_hint and wander_guard

**Files:**
- Modify: `proofline/worker.py`. In `run_task`, call `hooks.get(ctx).pre_task(ctx, t)` after the `task.start` emit, and `post_task(ctx, t, status)` in a `finally` with the returned status, or `"error"` if an exception escaped.
- Modify: `proofline/agent.py`. In `run_agent`'s single-action branch, around `obs = tb.run(a)`, run `pre = H.pre_action(...)`; if `pre` is not None, use it as `obs`, else `obs = tb.run(a)`. Then `obs = H.post_action(...)`.
  - The batch branch calls pre/post per batch item.
  - `done` and `stuck` get no action hooks.
  - Expose `st["max_steps"] = max_steps` and `st["changed"] = tb.changed` and `st["test_file"] = test_file` for the hooks.
- Modify: `proofline/hooks.py`. Add the built-ins `budget_hint` and `wander_guard`, registered in `Hooks.__init__`.
- Test: `tests/test_agent_loop.py` (new tests at the end)

**Interfaces:**
- Consumes: `Hooks`, `get` (Task 1).
- Produces:
  - Event `hook.wander_guard` (`task`, `step`).
  - `st` keys `max_steps`, `changed` and `test_file`, which hooks may read.

- [ ] **Step 1: Write the failing tests.**
  - `test_budget_hint_in_last_five_steps`:
    - Set `ctx.cfg["tasks"]["max_steps"] = 8`.
    - Script 3 `ls` actions, then `happy()`.
    - The observation after step 4 contains `"4 steps left"`.
    - No observation before step 3 contains `"steps left"`.
  - `test_wander_guard_fires_once`:
    - Use `max_steps = 10` and 6 read-only actions (`ls`), then `happy()`.
    - Exactly one observation contains `"stop exploring"`.
    - `len(events("hook.wander_guard")) == 1`.
  - `test_pre_task_and_post_task_hooks_run`:
    - Register both on `ctx.hooks`, recording calls.
    - Calling `worker.run_task(ctx, t)` with the happy script records `["pre", "post:passed"]`.
  - `test_pre_action_block_reaches_the_model`:
    - Add a shell hook `{"event":"pre_action","match":"^edit$","cmd":"echo frozen >&2; exit 2"}` via `ctx.hooks = Hooks(cfg)`.
    - The script is `[write_test_action(SUB_TEST), run_test(), edit_add_subtract(), stuck("frozen")]`.
    - `run_agent` returns `"blocked"`.
    - `observations()[2]` contains `"frozen"`.
    - `calc.py` still equals `CALC` when the edit's observation is produced. Check it in the transcript, or with the hook writing the file content to stderr.

- [ ] **Step 2: Run** `pytest tests/test_agent_loop.py -q -k "budget_hint or wander or pre_task or pre_action_block"`. Expected: FAIL.

- [ ] **Step 3: Implement the wiring and built-ins.**
  - `wander_guard` text: `[half your steps are used and no code is changed yet: stop exploring, make the change now; ask a scout if one question still blocks you]`.
  - The once-per-attempt flag lives in `st["wander_warned"]`.
  - `budget_hint` uses `st["max_steps"] - st["step"]`.

- [ ] **Step 4: Run** `pytest tests -q`. Expected: all pass. The baseline is 617 passed, plus the new tests.

- [ ] **Step 5: Commit** with the message `Agent loop and task runner call hooks; built-in budget hint and wander guard`.

### Task 3: Pinned messages survive compaction

**Files:**
- Modify: `proofline/agent_context.py`, function `compact` (around line 230).
- Test: `tests/test_agent_context.py`

**Interfaces:**
- Produces: `compact(...)` keeps any message with `m.get("pin")` verbatim at every position, and returns dicts without the `pin` key.

- [ ] **Step 1: Write the failing test** `test_compact_keeps_pins_and_strips_the_key`.
  - Build 20 messages: system, opening, then alternating assistant/user, each user message 4000 characters with first line `[read f{i}]`. Set `pin: True` on user message index 5.
  - Call `compact(msgs, budget_tokens=3000)`.
  - Assert that `out[5]["content"] == msgs[5]["content"]`.
  - Assert that at least one other old user message was cleared (ends with the stub).
  - Assert that `all("pin" not in m for m in out)`.
  - Assert that `msgs[5]["pin"] is True`, so the input is not mutated.

- [ ] **Step 2: Run** `pytest tests/test_agent_context.py -q -k pins`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - In the replay, a pinned message's `short` length equals its `full` length, so it never shrinks.
  - The output copies each message without `pin` and keeps the content when pinned.

- [ ] **Step 4: Run** `pytest tests/test_agent_context.py tests/test_agent_loop.py -q`. Expected: PASS.

- [ ] **Step 5: Commit** with the message `compact keeps pinned messages and never sends the pin key`.

### Task 4: Scout subagent action

**Files:**
- Create: `proofline/subagent.py`
- Create: `proofline/prompts/scout.md`
- Modify: `proofline/agent_tools.py`. Add `"scout"` to `ACTIONS`; `Toolbox.run` keeps refusing it, like done/stuck.
- Modify: `proofline/agent.py`. In the single-action branch, `if a.name == "scout":` call `run_scout`, add its tokens to `st["prompt_tokens"]`, and append the observation message with `"pin": True`. Offer the action only when `tasks.scouts_per_attempt > 0`; count per attempt in `st["scouts"]`.
- Modify: `proofline/agent_context.py`. Add `SCOUT_ACTION` and a `$scout_action` placeholder in both opening builders, filled only when scouts are on.
- Modify: `proofline/prompts/agent.md`. Add the `$scout_action` line after `$note_action`.
- Modify: `proofline/config.py`. Add to `tasks`: `"scout_steps": 8`, `"scouts_per_attempt": 3`, `"scout_first": False`.
- Test: `tests/test_subagent.py`

**Interfaces:**
- Consumes: `Toolbox`, `Action`, `Observation`, `parse_actions` (agent_tools); `compact` (Task 3).
- Produces:
  - `run_scout(ctx, t: dict, tb: Toolbox, question: str, tag: str) -> tuple[Observation, int]`. It returns the observation and the summed prompt tokens.
    - The observation header is `[scout answer]` or `[scout: no answer after N steps]`.
    - Its text is the answer capped at `SCOUT_ANSWER_MAX = 1500`.
  - It writes `transcripts/<tag>.json` and emits `agent.scout` (`task`, `steps`, `tokens`, `answered`).
  - `SCOUT_ACTIONS = ("read", "grep", "ls", "find", "answer")`.

- [ ] **Step 1: Write the failing tests** in `tests/test_subagent.py`. Reuse the `loop_env` fixture by importing it from `tests.test_agent_loop`, or move it to `tests/conftest.py` if the import is awkward.
  - `test_scout_answers_and_parent_finishes`:
    - The script is: parent `{"action":"scout","question":"where is add?"}`, scout `{"action":"find","name":"add"}`, scout `{"action":"answer","text":"calc.py:1 add(a, b)"}`, then `happy()`.
    - `run_agent` returns `"passed"`.
    - The first parent observation starts with `[scout answer]` and contains `calc.py:1`.
    - `t["history"][-1]["steps"] == 6`, so scout steps are not counted.
    - A transcript matching `T01-a1-scout1.json` exists.
    - `calls[1]["role"] == "fast"`.
  - `test_scout_without_answer_does_not_end_the_task`:
    - `scout_steps = 2`; the scout replies with two `ls` actions.
    - The observation starts with `[scout: no answer after 2 steps]`, and the parent then passes with `happy()`.
  - `test_scout_cannot_edit`:
    - The scout sends `edit` on `calc.py`, then `answer`.
    - `calc.py` is unchanged before `happy()` runs.
    - The scout transcript has a user message containing `"scout can only"`.
  - `test_scouts_per_attempt_cap`:
    - `scouts_per_attempt = 1`; two scout actions are sent.
    - The second observation contains `"no scouts left"` and makes no LLM call.
  - `test_scout_answer_is_pinned`:
    - After a scout plus 20 large `read` actions with `context_tokens` small, the scout answer is still verbatim in the last call's messages.
  - `test_scout_off_hides_the_action`: with `scouts_per_attempt = 0`, the opening message has no `"scout"` action line.

- [ ] **Step 2: Run** `pytest tests/test_subagent.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement `run_scout`.**
  - Messages are `[system(), {"role":"user","content": prompt("scout", question=..., task=t["title"], files=...)}]`.
  - Each step calls `ctx.llm.chat("fast", compact(messages, budget), tag=f"{tag}-s{n}", until=first_action_end)`.
  - Replies are parsed with `parse_actions(text, SCOUT_ACTIONS)`. Anything outside it gets `[refused] a scout can only read, grep, ls, find and answer`.
  - Reads go through `tb.run`. Do not add scout reads to `tb.changed`; they cannot change anything.
  - `prompts/scout.md`: one paragraph of rules (read only, answer with exact paths, line ranges and names, at most 1500 characters), the action list, and `QUESTION: $question`.

- [ ] **Step 4: Run** `pytest tests -q`. Expected: all pass.

- [ ] **Step 5: Commit** with the message `Scout subagent: read-only child loop on the fast role, answer pinned in the task's memory`.

### Task 5: Pre-task scout (`scout_first`)

**Files:**
- Modify: `proofline/hooks.py`. Add a built-in pre_task hook `scout_first`, active when `cfg["tasks"]["scout_first"]`, the worker is agent or ladder, and `t` has no `scout_brief` for this `attempt_no`.
- Modify: `proofline/agent_context.py`. Add `scout_text(t) -> str`, which returns `"\nWHAT A SCOUT FOUND (check before relying on it):\n" + brief + "\n"` or "". Append it to `guidance` in `opening_message`, and to the same place in `opening_from_pack`.
- Test: `tests/test_subagent.py`

**Interfaces:**
- Consumes: `run_scout` (Task 4), `Toolbox(ctx, t, base, test_file)`.
- Produces: `t["scout_brief"]` (str, ≤1500) and `t["scout_brief_attempt"]` (int).

- [ ] **Step 1: Write the failing tests.**
  - `test_scout_first_brief_reaches_the_opening`:
    - Set `scout_first = True`; the worker is `agent`.
    - The script is the scout `answer` `"edit calc.py add subtract below add"`, then `happy()`.
    - `worker.run_task` returns `"passed"`.
    - The parent's first call's opening contains `WHAT A SCOUT FOUND` and the answer.
  - `test_scout_first_off_by_default`: no scout call is made, and the first call's role is `"edit"`.

- [ ] **Step 2: Run** `pytest tests/test_subagent.py -q -k scout_first`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - The fixed question: `List the files, functions and line ranges this task must change or add, the exact names and signatures it must use, and the nearest existing test to copy. Task: {title}. Steps: {steps}`.
  - The hook builds its own `Toolbox` with `base=ctx.git.head()` and `test_file=guess_test_file(ctx, t, t["files"])`.
  - Its tokens are recorded in `t["scout_tokens"]`.

- [ ] **Step 4: Run** `pytest tests -q`. Expected: all pass.

- [ ] **Step 5: Commit** with the message `Optional pre-task scout whose brief opens the task`.

### Task 6: Repo memory across runs

**Files:**
- Create: `proofline/memory.py`
- Modify: `proofline/notes.py`. Add `prune(dir, keep: int) -> None`, which keeps the `keep` most-used notes in their original order.
- Modify: `proofline/config.py`. Add DEFAULTS `"memory": {"enabled": True, "dir": "~/.proofline/memory", "key": None, "tokens": 800, "promote_min": 2, "keep": 60}`.
- Modify: `proofline/pack.py`. In `_prefix`, add `PROJECT MEMORY (lessons from earlier runs on this repo):\n{text}\n\n` before RUN NOTES when the text is non-empty.
- Modify: `proofline/agent_context.py`. In `opening_message`, prepend the same block to `docs`.
- Modify: `proofline/orchestrator.py`. In `phase_report`, call `memory.promote(ctx.cfg, ctx.run_dir)` first and emit `memory.promoted` (`count`), all inside `try/except Exception`.
- Test: `tests/test_memory.py`

**Interfaces:**
- Produces:
  - `memory.path(cfg) -> Path | None`. It returns None when disabled.
  - `memory.load(cfg) -> str`
  - `memory.promote(cfg, run_dir) -> int`. It returns the number of notes promoted.

- [ ] **Step 1: Write the failing tests** in `tests/test_memory.py`.
  - `test_promote_only_repeated_notes`:
    - Run notes are `[2] use vitest`, `[1] once`.
    - After promote, `load` contains `use vitest` and not `once`, and the call returns 1.
  - `test_promote_twice_raises_count_not_duplicates`: promoting twice gives one line with count 2.
  - `test_prune_keeps_most_used`: 70 notes with counts 1..70 and `keep=60` leave 60 lines, and the count-1 note is gone.
  - `test_memory_key_and_disabled`:
    - `key: "tankwise"` puts the file under `<dir>/tankwise/notes.md`.
    - `enabled: False` makes `path` None, `load` "" and `promote` 0.
  - `test_memory_survives_an_unwritable_dir`: `dir` points at a regular file, `load` is "", and `promote` is 0 without raising.
  - `test_pack_prefix_shows_project_memory`: with the memory file seeded, `pack._prefix(ctx, 12000)` contains `PROJECT MEMORY`.

- [ ] **Step 2: Run** `pytest tests/test_memory.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - The key is `cfg["memory"]["key"]` or `Path(cfg["run"]["repo"]).resolve().name`.
  - Use `notes._load`, `notes.add`, `notes.read` and `notes.prune` on the key dir.
  - Catch `OSError` everywhere.

- [ ] **Step 4: Run** `pytest tests -q`. Expected: all pass.

- [ ] **Step 5: Commit** with the message `Repo memory: promote repeated run notes, read them back in later runs`.

### Task 7: Document the settings

**Files:**
- Modify: `factory.ladder.example.yaml`. Add commented examples for `tasks.scout_first`, `tasks.scouts_per_attempt`, `memory` and one `hooks` entry, for example a post_task hook that runs `echo "$(date) done" >> /tmp/proofline-tasks.log`.
- Modify: `docs/design.md`. Add one short section, "Scouts, hooks and memory", pointing at the spec.

- [ ] **Step 1:** Make both edits.
- [ ] **Step 2: Run** `python -c "import yaml; yaml.safe_load(open('factory.ladder.example.yaml'))"` and `pytest tests -q`. Expected: no error, and all tests pass.
- [ ] **Step 3: Commit** with the message `Document scouts, hooks and repo memory settings`.
