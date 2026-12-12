# Per-task agent loop and message routing

Date: 2026-12-13. Status: draft for Aj's approval.

## Intent and the why

On event day (12 Dec, Tankwise "Auto plan") Proofline finished 10 of 22 tasks and needed 21 human interventions,
15 of them presses of Retry. The parts the hidden tests look for (Auto plan tab wired into the voyage page,
Generate plan, Approve plan) never landed. The post-freeze run on 13 Dec repeats the same failures. The problem
statement was simple; the factory, not the task, was the bottleneck.

Aj wants Proofline to behave like Claude Code: understand what a person means when they type something, and fix
things on its own by looking at the code, running the tests, reading the real output and trying again until it
works. The log review found two root causes:

1. **Intent.** Everything a person typed went down one path, "diff the requirements". Operator commands
   ("break T03 into steps", "T06 blocked, break into small chunks", a pasted task card) became new requirements
   R13 and R14 plus 14 duplicate tasks, while the stuck tasks stayed stuck. A question ("recheck again... exactly
   what it is?") was applied as an answer to the assumptions.
2. **No agency inside a task.** The model got a partial snapshot of files and had to produce one finished answer.
   It could not read more, search, or run anything. "SEARCH block did not match" and "renders without a Router"
   failures repeated because the model never saw the real file or the repo's test helpers.

Plus failures in the model-call layer that made everything worse:
- `finish_reason` is never read. 52 replies were cut off at exactly 3,000 tokens (a provider-side cap) and
  accepted as complete.
- Those cut-off replies were cached by prompt hash. Human Retry replayed the same bad test from the cache: on
  all 5 manual retries of T01, the localize step and the first test came from the cache.
- 168 of 169 failed calls were "empty content" from reasoning models. Reasoning deltas are not read, the
  localize step allowed only 400 tokens, and DeepSeek failed 103 times while its breaker opened only 6 times.

## Goals

- Inside each task the model works in a loop with tools (read, search, list, edit, write, run the test, run an
  allowed command) until the gates pass or the task's budget runs out. Gate failures go back into the loop as
  observations instead of restarting the task.
- Every message a person sends is first read for intent, with the run's state in view, and then acted on in the
  way that intent calls for: new story, change to a story, command about a task, hint, answer, or question.
- The factory says what it understood ("Read as: split T03, with your note") so a misreading is visible at once.
- Retry means a genuinely new attempt: fresh conversation, no cache replay, a summary of what failed before,
  and freedom to rewrite the acceptance test (still under the anti-cheat guard).
- Cut-off and empty replies are detected, never cached, and handled.

## Non-goals

- No rewrite of the orchestrator's phases, checkpoints, final gate, watchdog, evidence chain, report, scoreboard
  or browser check. They stay as they are and call the new worker through the same `run_task(ctx, t)` entry.
- No change to how specs and plans are generated from the brief (beyond what message routing needs).
- No native function-calling API. The loop uses a text action protocol (below) so every endpoint in the chain
  works, including the local MLX server. This matches the original design choice of text over native tools.
- No new runtime dependencies (stdlib + pyyaml stays).

## Anti-goals (a failure even if it technically works)

- The model decides a task is done. Only the gates decide, as today.
- A loop that eats the whole run on one task, or keeps going past the freeze margins.
- A person's message that is silently ignored, or acted on in a way the person can't see.
- Weaker evidence: every step, tool call and observation must be in `events.jsonl` and `transcripts/`.
- Tests weakened to pass: deleting cases, skip markers, editing tests outside the task's own test files.

## Constraints

- Free open models through OpenRouter (gpt-oss-120b, qwen3-coder, GLM, DeepSeek, Kimi) and the local MLX
  Qwen3-Coder as the last fallback. They are weaker than Claude at long multi-step work: the loop must be short,
  structured, and recover from malformed replies.
- `max_concurrency: 1`, so one task at a time; tasks run sequentially as today.
- Hands-off: stdin is closed; people reach the factory only through the UI story box, the inbox folder,
  `proofline answer`, Retry, and GitHub issues.
- Hard freeze with margins (`stop_new_tasks_min`, `final_gate_min`, `force_finalize_min`) and the watchdog.
- Python 3.11+, stdlib + pyyaml.

## Approaches considered

- **A. Patch the pipeline.** Add a message classifier, read `finish_reason`, fix caching, show test helpers,
  escalate retries. Smallest change, but the model still sees a partial snapshot and cannot look again, so the
  SEARCH-mismatch and wrong-context failures remain.
- **B. Per-task agent loop plus message routing.** Each task becomes a short Claude Code-style tool loop; every
  human message is read for intent first. Orchestrator, gates and evidence stay. **Picked by Aj.** It fixes both
  root causes while keeping what works, and a short loop per task suits open models better than a long session.
- **C. One agent drives the whole run.** Closest to Claude Code, but open models drift in long sessions,
  context grows without bound, evidence is harder to keep, and the freeze is harder to guarantee.
- Variant of B: run opencode as the per-task worker. Less to build, but less control over evidence, caching and
  retries. Not chosen.

## Design

### 1. The task loop (`proofline/agent.py`, new)

`run_task(ctx, t)` keeps its signature and its outer handling (timeouts, deadline, LLM outage requeue,
internal errors, restore to `base`). `_run` is replaced by an agent loop. The old pipeline worker stays behind
`tasks.worker: pipeline` as a fallback; the default becomes `agent`.

**Opening message** (built by code, not the model):
- Task: title, steps, its requirement(s) with acceptance criteria, planned files and new files.
- Clarifications from the human and any task-specific guidance (see routing).
- If this is a retry: a short summary of each earlier attempt (what was changed, which gate failed, the last
  failure output, trimmed).
- Repo orientation: the repo map (as today), agent rules and component docs (as today), the test command for one
  file, and **the nearest existing test of the same kind** (a page test for a page task, an API test for a route
  task), plus the repo's test helper files it imports (e.g. `apps/web/src/test/render.tsx`). This is what the
  event run lacked when it kept rendering pages without a Router.
- The action protocol and the rules (below).

**Action protocol.** Each model turn is exactly one JSON object, salvaged with the existing `protocol.py` JSON
salvage. Actions:

| Action | Args | Result fed back |
|---|---|---|
| `read` | `path`, optional `start`, `end` | numbered lines; large files paged, with total line count |
| `grep` | `pattern`, optional `glob` | matching `path:line: text`, capped |
| `ls` | `dir` | entries, capped |
| `edit` | `path`, `old`, `new` | applied or the exact reason it didn't match plus the nearest matching region (reuses fuzzy apply) |
| `write` | `path`, `content` | written; new files and whole rewrites |
| `test` | optional `path` (default: the task's acceptance test) | pass/fail counts and trimmed output |
| `run` | `cmd` | output; only commands on an allowlist (typecheck, lint, the test command, read-only git) |
| `plan` | `todo` list | stored and echoed back each turn, so the model keeps its own checklist |
| `done` | `summary` | code runs the gates; failures come back as the next observation |
| `stuck` | `reason`, optional `split` (sub-task list) | task ends blocked with that reason; a proposed split goes to the orchestrator (see retry) |

A reply that isn't a valid action gets one corrective observation ("reply with one JSON action; your reply was
cut off / had no JSON"). Three invalid replies in a row move the conversation to the next model in the role's
chain, carrying the conversation over. To support this, `LLM.chat` gains an optional `start_after` (a model
ref) and returns which model answered; the switch still skips models whose breaker is open or that are demoted.
"Next model" always means the next usable model after the one that answered last.

**Test-first is kept, enforced by code.** Code assigns the acceptance test path before the loop starts, using
today's `guess_test_file` (and its forbid/normalize helpers); the opening message names it, and the default
`test` action runs it. Until that test exists and has been run red, `edit`/`write` on non-test files are
refused with a message saying so. "Red" means the test loaded and an assertion failed. A test that fails to
load (syntax, transform or import error, today's `task.test_did_not_load`) does not count: the observation says
so, with today's `env_hint` and `phantom_imports` diagnostics attached, and the model fixes the test first. If the test is green on first run, the task follows
today's "already satisfied" path (commit the test, no code change). The agent may revise its own acceptance test
later in the task; code enforces the existing guards: no fewer test cases without a reason, no skip markers, no
edits to other test files unless the task allows test edits (CR tasks, as today).

**Gates on `done`.** Exactly today's gates: syntax, anti-cheat guard, the acceptance test, the full suite against
the baseline when `full_suite_now()`, lint. Pass: commit with today's message format and `_finish(..., "passed")`.
Fail: the failing gate and trimmed output become the next observation and the loop continues.

**Budget.** Per task: `tasks.max_steps` (default 30), `tasks.max_minutes` (existing, 15), and the run's
`final_gate_at()` deadline, whichever comes first. Running out ends the task as `blocked` with the last gate
result as the note. The heartbeat is beaten every step.

**Context management.** The conversation is kept under `context_tokens * 0.8 - max_tokens`:
- Always kept verbatim: the opening message, the current todo, and the last few turns.
- Older observations are replaced by one-line stubs ("read apps/web/src/api/plans.ts 1-120 [elided; read again
  if needed]"). Files can always be read again, so nothing important is lost.
- Older edits keep their path and a one-line summary.

### 2. Model-call layer fixes (`proofline/llm.py`)

- Read `finish_reason` from both streaming and plain replies and record it in `llm_calls.jsonl`.
- `length` (cut off): never cached. In the loop the model is told its reply was cut off and to make a smaller
  action. Outside the loop (spec, plan, routing) it is retried once with a larger budget, then the next model.
- Read reasoning deltas (`reasoning`, `reasoning_content`) separately: not part of the reply text, but counted as
  progress for the stall timer and logged as reasoning tokens.
- Empty content: count it toward the breaker like an error; two empty replies in a row from a model demote it for
  `demote_s`, so later calls stop paying for its dead tries.
- Raise the per-call floor for `max_tokens` so a reasoning model is never given a budget smaller than a minimum
  (the 400-token localize call disappears with the loop anyway).
- Cache: only complete (`stop`) replies are written. The cache key gains the task's attempt identity (task id,
  `attempt_no`, step), so a Retry never replays an earlier attempt. `attempt_no` is a new per-task counter that
  only ever goes up: every fresh start of a task (first run, human Retry, automatic retry) increments it. The
  existing `attempts`/`retries` fields keep their current meanings. A resume after a crash still hits the cache
  for steps that already happened in the same attempt.

### 3. Message routing (`proofline/messages.py`, new)

Every message a person sends goes through one router before anything acts on it: the UI story box, files in
`cr.inbox`, and `proofline answer` text. **GitHub issues and git/URL change requests skip the router**: those come
from the organizers and are always stories, handled by `apply_cr` as today.

The router makes one schema-checked model call (plan role) with:
- the message text,
- a compact run state: requirements (id, one-line text, status), tasks (id, title, status, last failure in one
  line), open questions/assumptions, and the current phase.

It returns:

```json
{"kind": "new_story | change_story | task_command | hint | answer | question",
 "targets": ["T06", "R10"],
 "command": "retry | split | skip | null",
 "guidance": "the person's instruction, restated for the worker",
 "read_as": "one line shown back to the person",
 "confidence": "high | low"}
```

What code does with each kind:

| Kind | Example from event day | Action |
|---|---|---|
| `new_story` | "cargo in tanks there should be auto plan button..." | `apply_cr` as today |
| `change_story` | a change to how an existing feature should behave | `apply_cr` as today |
| `task_command: retry` | pasted T08 card with "Tries 3 ... failed" | Retry that task (section 4) with `guidance` attached |
| `task_command: split` | "T03 ... break it in multiple steps", "T06 blocked ... break in small chunks" | Plan sub-tasks for that task only (same requirements, same files as a starting point, `guidance` as context); the original becomes `superseded`; sub-tasks jump the queue. No new requirement is created |
| `task_command: skip` | "drop T18" | Task marked `skipped` with the reason |
| `hint` | "use the existing renderRoutes helper" | Stored as guidance on the targeted tasks (or on all upcoming tasks if none named); goes into their opening message |
| `answer` | the 7 decisions answering QUESTIONS.md | Applied as today's answer (answers list, assumptions) |
| `question` | "recheck again. i want to understand it thoroughly, exactly what it is?" | The router (or one follow-up call with read access to state and spec files) writes a plain answer to `<run_dir>/REPLIES.md` and the UI. **No state change** |

When it runs and when it acts (decided by Aj: wait until the task ends):
- The router runs as soon as a message arrives, in the orchestrator process on the change-request watcher's
  thread (which already polls the inbox). It emits `human.message_routed` straight away, so the person sees
  `read_as` within seconds even while a task is running.
- Questions are answered straight away, since they change no state.
- Every other kind is queued and applied by the orchestrator **between tasks**, where `apply_cr` runs today. The
  running task is never interrupted. A hint, retry or split aimed at the running task takes effect when that task
  ends: if it passed, retry/split are dropped with a reply (see the rule below); if it got stuck, they apply.
  `read_as` says when the message will take effect ("Will split T06 when it finishes").
- The UI Retry button keeps working as today: it only targets failed tasks.

Rules:
- Commands on a task that has already passed (retry, split) are not applied; `read_as` says so and suggests
  sending it as a change to the story. Unknown ids, or a requirement id on a task command, are treated as
  low confidence.
- `confidence: low` never changes state destructively: it is treated as a `hint` on the named targets (or a
  `question` if there are none), and `read_as` says "I wasn't sure; I treated this as a hint. Re-send with ...".
- Every routed message emits `human.message_routed` with kind, targets, command and `read_as`, and the UI shows
  `read_as` next to the message, so a misreading is visible within seconds.
- `proofline answer` text also goes through the router, so a question sent through it is answered, not applied.
- Router failure (no valid JSON after retries) falls back to today's behaviour: new story via `apply_cr`, with
  `read_as` saying so. A message is never dropped.

### 4. Retry

- **Human Retry (UI, one task or all failed).** Task reset to `pending` with a fresh conversation, a summary of
  earlier attempts in the opening message, any guidance from the person, and no cache replay (cache key includes
  the retry number). The agent may rewrite the acceptance test. The current stop-and-resume mechanics in
  `ui.retry_failed` stay.
- **Splitting** (human `split` command, an agent's `stuck` proposal, or automatic retry 2) always goes through
  the planner with today's `plan_tasks` validation: same requirement ids, the original's files as the starting
  menu, 2-3 sub-tasks chained in order through `deps`, placed at the front of the queue. Sub-tasks count like any
  task on the scoreboard and in the report, and obey the same freeze margins.
- **Automatic retries of blocked tasks** (`requeue_blocked`, idle time only, as today) escalate instead of
  repeating. The default `tasks.retry_blocked` becomes 2. Escalation counts only automatic retries; a human
  Retry doesn't use one up:
  1. Retry 1: fresh conversation, starting on the next model in the chain, summary of the earlier attempt.
  2. Retry 2: split. If the agent proposed a split via `stuck`, use it; otherwise ask the planner to split the
     task into 2-3 smaller ones. The original becomes `superseded`.
  3. No further automatic retries for that line of work; it stays blocked with the reasons, for the report.
- A blocked task's note always carries a non-empty last error (event day had blocked tasks with
  "last error: " and nothing after it).

### 5. Evidence and UI

- New events: `agent.step` (task, step, action, short args, observation size and status, model, tokens),
  `agent.model_switch`, `agent.refused` (e.g. code edit before a red test), `human.message_routed`,
  `human.reply`.
- Transcripts: one file per task attempt holding the whole loop conversation, plus today's per-call files.
- Report: per task, steps used and models used; a "Messages from people" section listing each message, how it
  was read and what was done.
- UI: the story box becomes a general message box ("Tell the factory something"); the Dispatcher shows
  `read_as` and any reply.

### 6. Probe

`proofline probe` gains an action-protocol check: a two-step mini task (read a file, then make one exact edit)
per model in the `edit` chain, and reports which models follow the protocol. Models that fail it are listed as
"not for the loop" in doctor output; the builder decides whether to drop them from the loop's chain automatically.

## Testing

- Unit: action parsing and salvage; each action's result format; test-first refusal; context elision staying
  under budget; `finish_reason` handling and the cache rules; breaker on empty replies.
- Router: the event-day messages as fixtures (the four story-box messages, the 7-point answer, the post-freeze
  question) with a fake model; code paths for each kind; low confidence and router failure fallbacks.
- End to end, extending the existing fake-model e2e tests: a task that needs a read, an edit that first misses
  then succeeds, a gate failure fixed inside the loop, budget exhaustion, a human split and retry.
- Acceptance run (by Aj, after the build): a fresh run against the Tankwise fork at the event start SHA with the
  event brief. Success is: the Auto plan tab, Generate plan, Approve plan and Plan summary are wired into the
  voyage page and pass their tests; no task is blocked because of a cut-off reply or a cache replay; and the
  event-day messages, re-sent, are read the way Aj meant them.

## Decided by Aj

- Approach B: per-task agent loop plus message routing, keeping orchestrator, gates and evidence.
- A message about the running task is read and shown back at once, but applied only when that task ends.

## Calls made in this design (Aj to check)

- Text action protocol, not native function calling, so every endpoint including local MLX works.
- GitHub issues and git/URL change requests skip the router and are always stories.
- Low-confidence routing never changes state destructively.
- The old pipeline worker stays as `tasks.worker: pipeline`.
- Automatic retry escalation: next model, then split, then stop.
- Default step budget 30 per task.
- The acceptance test path is assigned by code; a test that doesn't load isn't "red".
  Exception (first real run): when all it is missing is a file this task creates, that counts as red.
- New `attempt_no` counter for cache keys; `tasks.retry_blocked` default 2; human Retry doesn't count toward
  escalation.
- `LLM.chat` gains `start_after` and reports the answering model; model switches respect breakers.
- Splits always go through the planner (2-3 chained sub-tasks, same requirements).
- Retry/split on an already-passed task is refused with a reply; unknown ids count as low confidence.

## Left to the builder

- Exact prompt wording for the loop, the router and the question answerer.
- The `run` command allowlist details and output caps per action.
- Elision heuristics and how many recent turns stay verbatim.
- How the nearest same-kind test and its helpers are chosen.
- Whether failing the action-protocol probe drops a model from the loop chain automatically.
