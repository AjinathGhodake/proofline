# Evidence before decisions, and one knowledge file every agent reads

**Date:** 2026-12-18. **Status:** Aj picked both approaches below on 2026-12-18. Part 3 of the recovery work. It builds on `2026-12-18-recovery-decisions-design.md` (Part 1) and `2026-12-18-recovery-any-error-design.md` (Part 2), and replaces Task 14 of the plan, which it absorbs.

## Why

The Tankwise run of 2026-12-18 ended with a PASS: 14/14 tasks, 80 tests green. Yet Generate plan returns an empty plan for nearly every seeded voyage. Five checks each let the miss through:

1. **The question was spotted, then guessed.** The analysis phase listed "Can one order be split across several tanks?". The spec phase put it under "Questions for you", then assumed "each order is placed in a single tank". The answer was in the repo:
   - `docs/domain.md` says a bill of lading is "one per order per tank";
   - 61 of 66 planned orders are bigger than any single tank;
   - orders store `freightRateUsdPerM3`, which also answers how freight is shared.
   The docs were in the prompt (`context.docs_globs`). Nothing required an answer with a source, and nothing checked the data.
2. **Nobody was asked.** `ask.wait_s` is 0, so the questions were written to the run folder and the run went on.
3. **The design made the guess binding.** "Each order occupies exactly one tank" became a design decision. Every task and every reviewer then checked code against it, never against the repo.
4. **The tests could not see it.** The unit tests used hand-made small orders. The one route test on seeded data (T06) asserted only that `assignments` is an array.
5. **The end of the run was blind.** The browser check was off. Aj's 5:13 PM bug report ("on ui plan still not showing properly") was routed as a question and answered with "the run state can't explain it". Nothing reproduced it.

The decisions and questions live in `run/spec/` and memory lives in `~/.proofline/memory`, both outside the repo, so the next agent or run never finds them.

## Aj's rule (2026-12-18)

> There should never be guess work. Always see the existing codebase and read the .md files. Knowledge is managed in .md files. It is Proofline's responsibility to write down anything worth recording, so other agents always find it.

## Goals

1. **No decision without a source.** Every assumption, open question and design decision has an answer with evidence: a file and line, a doc quote, or a read-only query with its result. Otherwise it is explicitly open.
2. **Open means asked, not guessed.** An open question goes to the human without stopping the run. Only work that depends on it waits. With no reply by then, Proofline takes the option that keeps the others possible, and marks it unconfirmed.
3. **One knowledge file in the repo**, `docs/decisions.md`. It is written by Proofline and read by every agent before it works.
4. **Tests prove behaviour on real data,** not only shape.
5. **A human report of a problem is a bug to reproduce and fix,** never a question.

## Non-goals

- Making the model smarter at reading docs. The fix is a required evidence step and a check by code, not better prompting alone.
- Running anything that writes outside the toolchain's own test or seed commands to gather evidence. Probes are read-only.
- Replacing the inbox, the change-request flow or `ask_human`'s blocking wait. When `ask.wait_s > 0`, today's wait still happens first.

## Anti-goals: it fails, even if it technically works, when

- An "evidence" field holds a restatement of the assumption, or a source that does not contain the claim. Code checks that the quoted text is in the cited file, or that the probe ran and its output is recorded.
- `docs/decisions.md` grows into a log nobody can read. It holds current decisions, one entry each, replaced when they change, with history kept by git.
- A run stalls waiting for an answer. Asking never blocks work that does not depend on the answer.
- An unconfirmed default is reported as settled. It is labelled unconfirmed in `docs/decisions.md`, in `FACTORY.md` and in the run report.

## Approaches

### Where the knowledge lives (Aj picked A)

| | Approach | Trade-off |
|---|---|---|
| **A** | **One `docs/decisions.md` in the target repo, committed** | One place to look, readable by people and agents, versioned with the code, and already picked up by `context.docs_globs`. It needs a size cap and a fixed entry format. |
| B | Several topic files (`docs/proofline/decisions.md`, `assumptions.md`, `lessons.md`) | Tidier, but a weak model has to know which file to read, and each prompt has more to include. |
| C | Keep `~/.proofline/memory`, write it as `.md` | Outside the repo: other agents, other machines and people never see it. This is the root of today's problem. |

### When no source answers a question (Aj picked B)

| | Approach | Trade-off |
|---|---|---|
| A | Ask and wait | No guessing, but an unattended run stalls for as long as nobody answers. |
| **B** | **Ask without waiting. Hold only the tasks that depend on the answer. With no reply by the time they are next, take the option that keeps the others possible, and mark it unconfirmed.** | The run keeps moving, and the default is a rule, not a guess. A person can overrule it through the inbox at any time. |
| C | Drop the dependent requirement | Never wrong, but it loses scope that the brief asked for. |

## Design

### 1. The knowledge file `docs/decisions.md`

- **Created by Proofline** in the target repo at the end of the design phase. If the file exists from an earlier run, Proofline reads it first: confirmed decisions from earlier runs bind this run.
- **One entry per decision, a fixed format** that code parses and renders (`proofline/knowledge.py`):

  ```
  ## D7: An order may span several tanks
  - Status: confirmed by evidence | confirmed by <person> | unconfirmed default | superseded by D9
  - Question: Can one order be split across several tanks?
  - Answer: Yes. Each tank holds one order's part; freight per tank = volume × order.freightRateUsdPerM3.
  - Evidence: docs/domain.md:32 "one per order per tank"; probe `select count(*) … volume_m3 > max(capacity_m3)` → 61 of 66
  - Affects: R2, R4, design PlanAssignment, T03, T06
  - Decided: 2026-12-18 by spec phase (run tankwise-20261218)
  ```

- **Who writes it:** the spec/design evidence step (section 2); recovery decisions that change the design (`fix_design`, `revise_design`, `reinterpret`); human answers; and lessons promoted from run notes (today's `memory.promote`, which now writes here and no longer to `~/.proofline/memory`).
- **Who reads it:** it is added to `context.docs_globs` by default, and it is always included first and whole, within a 6,000-character cap. Over the cap, superseded entries drop out first, then the oldest confirmed lessons. Every prompt that gets project docs gets it: analysis, spec, design, plan, task agents, reviewer, recovery and router.
- **Committed** with the run's own commits, as `FACTORY.md` is, so it ships with the code.

### 2. Evidence before deciding (spec and design phases)

- After `make_requirements`, every assumption and every analysis question becomes an **open item**.
- **`evidence.resolve(ctx, item) -> dict`.** For each item, one `ask_json` call on `plan` receives the item, the knowledge file, the project docs and the repo map. It returns:
  - `{"source": "doc"|"code", "path", "quote"}`, or
  - `{"source": "probe", "cmd"}`, or
  - `{"source": "none", "options": [...], "keeps_open": "<option>"}`.
- **Code checks every answer:**
  - `doc`/`code`: the quote must appear in the file, after whitespace is normalised. Otherwise the answer is rejected and one retry is allowed, then the item stays open.
  - `probe`: runs through `ctx.sh` with a 60 s timeout, only when it matches the read-only allowlist: `grep`, `rg`, `cat`, `head`, `wc`, `jq`, `find`, a single `SELECT` through the toolchain's database client, or the test runner on a named file. A second call reads the output and returns `{"answer", "holds": bool}`.
  - `none`: `keeps_open` must be one of `options`, and the model must say why it keeps the others possible.
- **Resolved items** become decisions with status "confirmed by evidence". **Open items** go to section 3.
- **The design phase** gets the knowledge file and must not contradict a confirmed decision. A code check flags a design decision whose text negates a recorded answer: the design call is retried once with the conflict quoted.

### 3. Open questions: ask without waiting, hold only the dependents, then take the default that keeps the others open

- Each open item becomes an entry with status `open`, written to `docs/decisions.md` and to the inbox as a question. The question carries the options, the recommendation (`keeps_open`) and how to answer. The existing `ask_human` blocking wait still runs first when `ask.wait_s > 0`.
- **The planner marks dependencies.** Every task lists `decisions: [D..]` for the decisions it relies on. A task that relies on an open decision is held, like a task whose dependency blocked, until the decision has an answer. Other tasks run.
- **When only held tasks are left, or time is short**, the open decision takes its `keeps_open` default with status "unconfirmed default", and the held tasks are released.
- **A later human answer** is routed by the router to the decision:
  - if it confirms the default, the status changes;
  - if it overrules it, the decision is superseded and `fix_design`/`revise_design` (Part 2) applies the change, rewriting pending tasks and marking passed ones stale.

### 4. Tests prove behaviour on real data

- **The test writer's prompt and a test-review check require**, for each requirement whose acceptance criterion is about a result ("gets a plan", "shows", "earns"), at least one acceptance test that runs against the seeded app or database and asserts the result's content. A check of type or shape alone does not count.
- **The test-review gate rejects** an acceptance test whose only assertions on the main result are `Array.isArray`, `toBeDefined`, `typeof` or `toMatchObject` with no value from the data. It sends the test back once with the reason.
- **Smoke checks from the brief.** The spec phase turns each "Done when" line into a smoke check (`{name, cmd, expect}`, using the app's own API or test runner) stored in `st["smoke"]`. The final gate runs them on a freshly seeded app. A failure goes to `on_phase_error(ctx, "final", "smoke", out)` (Part 2).

### 5. A human report of a problem is a bug

- **The router gets a new kind, `bug`,** for a message that says something does not work ("not showing", "broken", "empty", "wrong"). It is not answered as a question.
- **A `bug` becomes a repair task** (`kind: "repair"`, `recovery_front: True`). Its first step reproduces the report in a failing acceptance test, against seeded data, and the fix follows.
- **If the report cannot be reproduced,** the reply says what was tried and asks for the steps. The report is recorded in `docs/decisions.md` as an open item.

## Constraints

As Parts 1 and 2:
- Haiku only, on the existing roles; no new dependencies; existing style.
- Spend within the run caps. The evidence step is capped at 2 calls per open item and 20 items per run, and the rest stay open.
- Commits by the repo's git user only, no attribution.
- Built by Proofline itself on the separate clone on Anvil, in tasks of 1–3 files.
- `recovery: off` turns off sections 3 and 5 and the smoke routing. Sections 1, 2 and 4 are controlled by `evidence: on|off` (default `on`).

## Done looks like

- **Scripted unit tests** built from today's Tankwise run:
  - the split-order question resolves from `docs/domain.md:32` plus a probe, and a quote not in the file is rejected;
  - a design decision that contradicts a confirmed one is retried;
  - a task that relies on an open decision is held, and is released with an unconfirmed default when only held tasks remain;
  - T06's shape-only test is rejected by test review;
  - "plan still not showing" routes to `bug` and creates a repair task;
  - `docs/decisions.md` round-trips through `knowledge.py` and stays under its cap.
- **A rerun of the Tankwise brief** (Haiku, $5):
  - `docs/decisions.md` records "an order may span several tanks" with evidence;
  - Generate plan on a seeded voyage places cargo;
  - no decision in the file lacks a source or an unconfirmed label.

## Left to the builder

- The exact prompt wording for the evidence, test-review and router changes.
- How `knowledge.py` numbers entries and detects that a design decision negates one (string checks are enough to start).
- Which test-runner and database-client commands count as read-only per toolchain, written as one small, testable function.

## Order of work

After Part 2's Tasks 2–13, Task 14 of the plan is replaced by this Part 3, in order:
1. the knowledge file;
2. the evidence step;
3. open questions and holds;
4. the design-contradiction check;
5. real-data tests and the test-review gate;
6. smoke checks;
7. bug routing.

## Settled after the builder check (my calls, Aj to check)

1. **Names.** `proofline/evidence.py` is already the hash-chained event log, so the new code lives in `proofline/grounding.py` (`grounding.resolve(ctx, item)`). The config switch is `grounding: on|off`. The knowledge file code is `proofline/knowledge.py`.
2. **When the file is written.** Entries live in run state (`st["decisions"]`) from the moment the evidence step makes them. `knowledge.flush(ctx)` writes `docs/decisions.md` from that state at three points: the end of the spec phase, the end of the design phase, and after each later change (a human answer, a default, or a recovery decision). Each flush is committed with the next task commit, or by itself at the end of the run. A flush rewrites the whole file from state, so a resumed run neither loses nor duplicates entries. Inbox questions are sent once per entry, marked in state (`asked_at`).
3. **Holds and the default.**
   - Open decisions never get a default in the spec or plan phase.
   - A task that relies on an open decision is held during the tasks phase, as a task with a blocked dependency is.
   - The default is applied in the tasks phase only, when either: (a) every pending task is held by an open decision or by a task that is, or (b) the time left before `stop_new_at()` is less than `tasks.max_minutes` × the number of held tasks, so they would no longer fit.
   - When the default is applied, the held tasks are released in plan order.
4. **Ids.**
   - A decision id (`D1`, `D2`, …) is permanent and never reused, in this run or a later one. `knowledge.py` reads the highest id from the existing file.
   - A superseded entry stays, with status `superseded by Dn`, until it falls out under the cap.
   - When a decision is superseded, every task that lists the old id is re-pointed to the new one in the same step that applies the change.
5. **Linking design to decisions.**
   - The design call is given the decision entries, and each design decision says which `D` ids it rests on (`rests_on: [..]`).
   - The contradiction check compares each design decision with the answers of the entries it rests on, and with every confirmed entry whose `Affects` names a term in it. A string check is enough for now: a negation word (`not`, `no`, `never`, `exactly one`, `only one`) near a term that the answer allows.
   - If the retry still contradicts, `on_phase_error(ctx, "design", "contradiction", …)` (Part 2) decides; its default is `retry_phase` once, then `continue`, with the conflict recorded as an open entry.
6. **Memory.**
   - `memory.promote` writes promoted lessons as entries with `Status: lesson`. The answer is the lesson, the evidence is "seen in N tasks: T..", and Question and Affects are empty.
   - Under the cap, the order of removal is: superseded entries, then lessons (oldest first), then confirmed entries (oldest first). Open and unconfirmed entries always stay.
   - `memory.load/block` stays for repos that have no `docs/decisions.md`, and is deprecated in `docs/design.md`.
   - The `memory.*` config and its tests stay as they are.
7. **Prompt budget.**
   - `docs/decisions.md` is taken out of the `docs_globs` loop and injected first by `project_docs`, under its own 6,000-character cap. That comes on top of `docs_max_chars`.
   - Every prompt builder already calls `project_docs` (`agent_context`, `pack`, `_overview`, `_plan`), so there is a single injection point. The router and the reply prompt get it through the same function.
8. **Probes and data.**
   - The probe runs where the baseline ran, after the install step. Tankwise's install already seeds the database (`pnpm db:reset`).
   - A database `SELECT` is allowed only through a command the toolchain's install or test setup already uses, with the repo's own `.env`. That means the app's `DATABASE_URL` for its seeded database, never another database.
   - If the probe cannot run (no client, no data, timeout), the item stays open: it is not answered from documents alone.
9. **Smoke checks.**
   - A smoke check is `{name, cmd, expect}`. `cmd` is a shell command run with the test environment (normally a test-runner call on a generated smoke test file, or a short API script). `expect` is a substring that must appear in the output, or `exit0`.
   - Smoke checks run after the final gate's test run. They use the toolchain's install command, which seeds the data (no new config field).
   - A repo whose brief has no "Done when" lines, or no runnable app or test runner, gets no smoke checks, and the report says so.
10. **Test review.**
    - Whether a requirement is "about a result" is decided by the model, in the spec phase: a new boolean `result` on each requirement.
    - For a unit-test-only toolchain (no seeded database or app), the rule becomes: assert at least one value that comes from the data the code under test produced. Shape alone still does not count.
    - After one send-back, a test that still fails the rule blocks the task, and recovery decides.
11. **Router.**
    - `bug` outranks `change_story` when a message says something does not work. If it also asks for new behaviour, the bug repair task is made first, then the change is routed as a story.
    - A low-confidence `bug` still becomes a repair task: false repairs cost one task, while a missed bug cost this run its feature.
    - A repair task whose reproducing test cannot be made to fail ends blocked with the note "could not reproduce", and is recorded as an open entry with the reporter's words.
12. **The cap of 20 items.** Items are resolved in order: those linked to must requirements first, then should, then could, then analysis-only questions. Items past 20 are written as open entries with "not checked (cap)", and are held and defaulted like any open item.
