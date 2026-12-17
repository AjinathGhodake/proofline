# PROOFLINE: Buildathon R&D brief for Aj
Fri 2026-12-11, about 10:00 PM. Event is Sat 12 Dec, 9:30 AM to 6:30 PM. Items marked **[UNVERIFIED]** come from vendor claims, secondhand sources, or things nobody has tested yet.

## 1. Verdict

- **Build Proofline.** It is a small deterministic Python factory: code owns control flow and the LLM only fills schema-checked slots. It is built from the judge-wow design, which scored highest on the panel (148 vs 143.5 vs 136.5).
- **It wins on proof, not agent theatrics.** Judges have about 2 minutes per run. Yours hands them a verdict bar, tests before and after, a change-request panel, and a hash-chained log with a `verify.sh` that runs in seconds.
- **The change request is a requirement diff, not a restart.** The chain is R-ID, then task, then test, then commit. The CR marks tasks stale, re-plans only what changed, and reports reaction time and time-to-green. No published system carries impact through to tests and code **[UNVERIFIED, from search only]**.
- **It is built for a weak, shared, contended model.** It uses a text protocol, a salvage parser, fuzzy edits, adaptive rate limits and a loop guard. It always ends on the last green tag and always writes a report.
- **Scope is capped to what one tired person can finish.** Tonight is about 3 hours (stop by 1:00 AM). A hard cut order protects the core. LoopTroop, Gemini, OpenRouter, the Mac Qwen relay and Anvil leave the run path.

Grafts from the other designs:
- From reliability-first: a separate watchdog **process**, closed-menu localization, anti-cheat gates, a degraded mode, and the cut order.
- From leverage-existing: cheapest-task-first ordering, a worktree per task, and a swappable worker interface with Aider as an optional hedge.
- Cut or fixed from judge-wow: no dual native/text tool protocol (text only), the dashboard is the first thing cut, the edit-format mini-eval is tiny, and the watchdog is a process, not a thread.

## 2. What others will build, and why they lose

| Archetype | Est. share (my guess) | How it fails in a 2-hour hands-off run on free models |
|---|---|---|
| CrewAI/LangGraph role chain (PM, Dev, QA) | ~35% | Prose handoffs drift. The tool-call parser loops. QA never runs the suite. The CR is ignored because the pipeline is linear. |
| Off-the-shelf agent (Aider/OpenHands/Cline/OpenCode) plus a wrapper | ~20% | Tool-format loops, context filled with file dumps, and no structured report. |
| MetaGPT/ChatDev clone | ~10% | Built for greenfield, so it invents a new project instead of editing the fork. No "done" signal. |
| AutoGen group chat | ~8% | Agents agree "looks good" and stop early. Token cost balloons. |
| LoopTroop/BMAD-style spec loop | ~10% | Planning ceremony eats the budget. Human gates. No CR path. |
| n8n/Flowise flows | ~7% | Rigid DAG with no entry for a CR and no loop-until-green. |
| Custom Python loop | ~10% | The serious minority, but usually no resume, no 429 handling and no baseline. |

The failure rates below are my estimates, not measured:
- Never runs the real suite, or ignores the result: about 80%.
- CR missed or half-applied: about 70%.
- Tool-call spiral with no recovery: about 65%.
- Breaks existing tests unnoticed: about 60%.
- Dies on a 429 or a crash with no resume: about 40%.
- No report, or a fabricated "all tests pass": about 40%.

Proofline's answer to each is a baseline gate, a test-run-only definition of "done", a salvage parser, a regression gate, resumable state, and a report generated from tool output.

## 3. Architecture

```
factory.yaml ─► CLI: doctor | probe | run | resume | verify | report
                        │
        ┌───────────────▼────────────────┐
        │ Orchestrator (plain state       │◄── CR Watcher (between tasks)
        │ machine; state.json atomic)     │
        └──┬───────┬───────┬──────────────┘
           │       │       │         ▲
        Sandbox  Model   Evidence    │ WATCHDOG = separate OS process
        (docker/ client  events.jsonl│ (kills hung children, forces report)
        worktree)(text   (hash chain)│
           │     proto)  artifacts, git tags
        Detectors      └─► report.json ─► RUN_REPORT.html / .md / official-format adapter
        (py,node;java,go stubs)
```

Components (Python 3.12, `uv`, under 8 dependencies, wheels cached tonight):
- `orchestrator.py`: state machine, resume, deadline scheduler, supervisor `run.sh` (up to 5 automatic restarts, logged as "supervisor", not a human).
- `llm/client.py` and `llm/protocol.py`: one `chat()` over an OpenAI-compatible URL, plus the text protocol and salvage parser.
- `repo/detect.py`: toolchain detector. `repo/map.py`: a grep/ctags map first, tree-sitter and PageRank only if time allows.
- `gates.py`: baseline diff, tests, syntax, lint, and the anti-cheat guard.
- `spec.py`: `requirements.vN.md` with stable IDs, `tasks.json`, `assumptions.md`.
- `cr.py`: watcher, differ, impact analysis.
- `evidence.py`: hash chain, manifest, `verify.sh`.
- `report.py`: Jinja templates over `report.json`. The LLM writes at most one summary paragraph.
- `doctor`: checks the Docker context, sleep prevention, disk, endpoint reachability, and the dependency cache.
- `watchdog.py`: separate process.

State on disk, committed to the fork under `factory-logs/`:
- `events.jsonl`, `llm_calls.jsonl`, `baseline.json`, `spec/`, `manifest.json`, `verify.sh`, `RUN_REPORT.html`.

## 4. The run loop (2:30 PM start, 4:30 PM hard stop)

**Clock**

| Time | Event |
|---|---|
| 2:30 PM | Fork, start recording, `run.sh`, stdin closed. Hands off. |
| about 3:30 PM | CR lands. |
| 4:00 PM | Stop starting new tasks. |
| 4:05 PM | Final gate. |
| 4:10 PM | Report. |
| 4:20 PM | Push and `verify.sh` done. |
| 4:22 PM | Watchdog force-renders the report from whatever exists, resets to the last green tag, and commits. |
| 4:30 PM | Submission closes. |

**Steps**
1. **INIT (1 min).** Log the start SHA and wall time as event #1. Print the chain head and photograph it. Freeze `factory.yaml` and log its hash. Run the endpoint-allowlist self-check and the capability probe.
2. **BASELINE (8 min cap, no LLM).** Detect install, test and lint commands. Run the suite, then rerun failures twice to flag flakes. Write `baseline.json`. Pre-existing failures are quarantined and never count against the factory. If the suite can't run, set `reproduction-only` mode and say so in the report.
3. **SPEC (2 to 3 LLM calls).** Brief to `requirements.v1.md` as JSON `{id, text, acceptance[]}`, with EARS-style criteria. Validate against a schema and retry with the validator error, up to 3 times. Fallback: the brief's bullets become R1..Rn verbatim. Ambiguity is resolved to the most conservative reading and logged in `assumptions.md`.
4. **PLAN.** Tasks of 1 to 3 files, one behavior, and a test command. Code rejects hallucinated paths and cyclic dependencies. **Order cheapest-first** (fewest files), so a partial win is guaranteed. Only `gates.py` can set `status=passed`.
5. **TASK LOOP.** Each task gets a fresh context holding only the task, its requirement, a map slice and the last 5 progress lines, in a worktree from the last green tag.
   - **Localize.** grep/BM25 produces candidates, and the model picks from a closed menu, not free text.
   - **Test-first.** Write a failing test that fails for a plausible reason (an assertion, not an ImportError). If the behavior already passes, mark `already-satisfied` with evidence.
   - **Edit.** Search/replace blocks in plain text, applied with a whitespace-tolerant fuzzy matcher. Whole-file mode is allowed for files under about 150 lines. Syntax check every edit.
   - **Gate (code only, short-circuit).**
     - Syntax check.
     - Anti-cheat: no deleted tests, no added `skip`/`xfail`, no assertion-count drop, no edits to CI, lockfiles, `.env` or migrations, a secret scan, and a diff-size cap.
     - The unit test.
     - The regression subset mapped to touched files.
     - Lint.
   - **Retry ladder.** Attempt 2 feeds back trimmed failure output. Attempt 3 re-localizes and changes edit mode. Then the task is marked `blocked`, the worktree is reverted, and the loop continues. Cap: 3 attempts and about 12 minutes per task.
   - **Commit.** `T07 [R3] summary (tests: n pass)`, with no AI trailers. Run the full suite every 3 tasks and tag `cp-N` if green. If a previously green test turned red and the CR didn't touch its requirement, revert to the last tag and block the culprit.
   - **Loop guard.** Hash `(role, normalized prompt tail, output[:200])` over a window of 8. Warn at 3 repeats, abort the attempt at 5.
6. **FINAL GATE (4:05 PM).** Full suite and lint against baseline. One repair round. If still red, bisect and revert to the last green tag. Tag `final`.
7. **REPORT.** Always runs, including after a crash. Push at every green tag, not only at the end.

**Change-request handling**
- **Detect.** The transport is unknown until 10:00 AM, so sources are pluggable, all polled every 10 seconds: a watched file or path pattern (`CHANGE_REQUEST*`, `docs/**`, new top-level markdown matching change/request/cr), `git fetch` on upstream and origin, URL ETag polling, and GitHub issues via `gh`. Checks happen at task boundaries only. An ambiguous arrival is treated as a CR, because a false positive costs less than a miss.
- **Absorb.**
  1. Freeze dispatch and snapshot v1.
  2. The model emits `requirements.v2.md` with the same IDs, each marked unchanged, modified, added or removed. Schema-validate it. Fallback: the whole CR text becomes one added requirement.
  3. Impact is mostly mechanical. Modified or removed requirements make their tasks and tests `stale`. Neighbors found through the reference graph and the stale commits' diffs become `needs-recheck`. Added requirements become new tasks at the front of the queue.
  4. Removed work gets its own `cr1-remove` commit, deleting its tests and code, with no dead code kept. This is the one case the anti-cheat guard allows.
  5. Resume. The v1 acceptance suite for unchanged requirements must stay green.
- **Budget the CR.** The 12-minute cap means the in-flight task finishes quickly. If the in-flight task belongs to a stale requirement, abort and revert it. CR tasks get the first slot, and the report logs arrival, noticed, delta-plan, first-CR-commit and back-to-green times.
- **Edge cases.** A second CR becomes v3 through the same path. A contradiction with finished work is logged as a conflict in the report.

## 5. Open-model client layer checklist

Build each item in this order, about 1 hour total:
- [ ] A single `chat(role, messages)` returning `{text, usage, latency, raw}` with a configurable base URL, headers, path template, key and model per role (plan, edit, review).
- [ ] **Egress allowlist.** Any host not in `factory.yaml` raises. After 2:30 PM it contains only the organizers' endpoint. Log the config hash. This makes "open models only" structural and demonstrable.
- [ ] **Text protocol only.** JSON fenced blocks for spec, plan and picks, and search/replace blocks for edits. No native tool calling, so the tool-call parser failures documented in the research can't hit you.
- [ ] **Salvage parser** before any retry: extract from fences or stray prose, then `json.loads`, then `ast.literal_eval`, then `json_repair`. Strip `<think>` blocks. On failure, send the exact error back, at most 2 or 3 times, then change format or model.
- [ ] **Probe** (`proofline probe`, run at 10:00 AM and again at 2:30 PM). Check context length via `/models`, latency, whether reasoning tokens appear, and a trivial JSON request. Add a **small** edit-format check: 3 tiny edit tasks each for search/replace and whole-file. This is deliberately not the full 5×3 eval, to avoid loading a contended endpoint.
- [ ] **Resilience.** Jittered backoff honoring `Retry-After`. A global semaphore starting at 1 to 2 (halve on a 429, add 1 after 10 successes). A token bucket. A 120-second per-call timeout. A per-model circuit breaker (skip for 60 seconds after 3 failures). A fallback chain across the shared models.
- [ ] **Response cache** keyed by hash of (model, messages, params), so resume and retries are free.
- [ ] **Context guard.** Estimate tokens as chars/4, cap at 80% of the window, trim old tool output to one-line stubs, cut test logs to failing lines with head and tail, and re-inject the task and any CR every call.
- [ ] **Degraded mode** when over 50% of calls fail or parse-fail over 5 minutes: whole-file edits only, smaller tasks, concurrency 1.
- [ ] Prompts are short, one instruction each, with one few-shot example of the exact format, at temperature 0 to 0.2, one file per role in `prompts/`. Tune them against the real shared model from the first hour on site.
- [ ] Call log (JSONL) feeds the report's usage table.

## 6. Evidence and report the judges see, and the 4-minute finals script

**Artifacts** (committed under `factory-logs/`):
- `RUN_REPORT.html`: static, no network, opens by double-click.
- `events.jsonl`: hash-chained, with `prev_hash` on every line.
- `verify.sh`: recomputes the chain, re-runs the tests at the final tag, and prints OK. It must work offline, take seconds, and not need the LLM.
- `manifest.json`, `baseline.json`, `spec/`, `llm_calls.jsonl`.

**Report sections, in order**
1. Verdict bar: PASS, PARTIAL or FAIL, wall time, tasks done out of total, CR status, human interventions = 0.
2. Tests before and after, with the exact command.
3. Timeline with CR arrival, noticed and applied times.
4. Traceability matrix: R-ID to task to commit to test, across v1 and v2.
5. CR panel: text, v1/v2 diff, impact list, new tasks, tests added, regression result.
6. Models, tokens, calls, retries and latency, plus an estimated cost at a reference price.
7. Failures and self-corrections, each with error, retry and fix.
8. Blocked tasks and assumptions, stated honestly.
9. Integrity: chain head, SHAs, config hash, endpoint allowlist.
10. Limitations.

Rules for the report:
- Every number comes from tool output.
- Never claim a pass the output doesn't show.
- It is template-driven, so adapt to the official reporting protocol at 10:00 AM by editing a template or adding a second renderer. Budget 30 minutes for this at 11:30 AM.

**Hands-off proof**
- Start SHA and time in event #1.
- stdin is closed.
- A process-tree screenshot.
- A full-run screen recording with the clock visible, started before pressing go.
- Any manual action is logged as an intervention. Define "hands-off" at kickoff.

**4-minute finals** (rehearse to 3:40; `verify.sh` is the only live command; if the demo stalls 5 seconds, play the backup recording)

| Time | Content |
|---|---|
| 0:00 to 0:25 | One sentence and the result. "Requirement at 2:30. At 4:30, a green fork with N tests, the CR absorbed in X minutes, zero human touches, on the shared free model." Open the report. |
| 0:25 to 1:15 | Verdict bar, tests before and after, the chain head you photographed, interventions = 0. |
| 1:15 to 2:15 | Timeline, one real self-correction (failed test, retry, fix), then the CR panel and its impact analysis. This is the core of the demo. |
| 2:15 to 2:55 | `git log --oneline`, a small clean diff, and `./verify.sh` live. |
| 2:55 to 3:35 | `factory.yaml`, a one-line model swap, guardrails, the cost table. |
| 3:35 to 4:00 | What failed or is left, a two-line roadmap, and the ask: "Give us a client-style repo and a week." |

## 7. Fit-gap vs the existing LoopTroop/Anvil setup

| Item | Decision | Why |
|---|---|---|
| Container discipline (non-root, tini, dropped caps, limits, 0600 env) | **Keep** | Still right, and the egress guard idea matters more now. |
| Commit-msg hooks (AI-trailer stripper, key-leak) | **Keep, but check** | Check against the organizers' code standards first. |
| `doctor` pattern and README runbook structure | **Keep and extend** | Add the Docker context, sleep, disk and endpoint checks. |
| OpenCode as agent runtime | **Optional hedge only** | Needs native tool calls, so it's not on the critical path. |
| CodeAF 0.8.4 (`codeaf do "<brief>" --json --timeout`) | **Optional hedge** | Headless by design, but early preview and untested here **[UNVERIFIED]**. Its own benchmark numbers are vendor-run. |
| LoopTroop 0.6.5 | **Drop** | Human gates, a long interview step, one ticket at a time, and no documented CR entry point. |
| Gemini Flash and OpenRouter keys | **Drop from the run path** | Not the organizers' shared open models, so a rules risk. Use only as tonight's stand-in model. |
| Mac Qwen3 8B via reverse tunnel | **Drop** | Unshared model via a side channel, and slow. |
| Anvil | **Tonight only** | Tailscale fails on office Wi-Fi. It holds work credentials, so it is an awkward answer to "where did this run?". Not in the run path. |
| Tailnet door proxy, auto sign-in, SSH fallback | **Drop** | Irrelevant to a hands-off run. |
| The organisers' public competition repo | **Don't build there** | Work in a fresh repo. The run uses a fork. |
| Mac Docker default context is `anvil` | **Change** | Set `export DOCKER_CONTEXT=desktop-linux` in `run.sh`. `doctor` must fail loudly if it's wrong. Otherwise toolchain containers run on an unreachable machine. |

**Where it runs:** the Mac in your hands, on venue Wi-Fi, in Docker Desktop. Quit the personal account's heavy apps (Chrome, Teams, Docker) first, because two-account memory pressure caused the earlier typing lag. Don't run local Ollama during the real run.

## 8. Build plan

**Tonight, about 3 hours (10:00 PM to 1:00 AM, then sleep).** This is deliberately smaller than the 5 to 6 hours reliability-first proposed. If you slip, use the cut order.

| Time | Work |
|---|---|
| 10:00 to 10:45 PM | Repo skeleton, `factory.yaml`, `doctor` (Docker context, `caffeinate`, disk), model client, salvage parser, fuzzy search/replace matcher, allowlist, backoff, cache. A fake-server chaos test for 429, 503 and hangs. |
| 10:45 to 11:30 PM | State machine, `state.json`, resume, `run.sh` supervisor, separate watchdog process, hash-chained log, git worktree/commit/tag/revert. |
| 11:30 PM to 12:15 AM | Python and Node detectors, baseline with flake reruns, gates and the anti-cheat guard. Spec, plan and task-loop prompts. |
| 12:15 to 12:45 AM | CR watcher (file, git, URL), differ, impact, re-plan, with a mock CR. |
| 12:45 to 1:00 AM | Minimal `report.json` to HTML renderer and `verify.sh`. One end-to-end dry run against a stand-in open model on one small public repo you didn't write, with a synthetic CR. Tag `v0-tonight`. Pack the bag, set two alarms, sleep. |

**Cut order (keep the top):**
1. state machine and gates
2. salvage parser
3. baseline
4. CR handler
5. report and `verify.sh`
6. backoff and fallback

Cut first: dashboard, mutation checks, best-of-N, extra detectors, tree-sitter map.

Tonight, also do these that aren't coding:
- Pre-pull images on the `desktop-linux` context (python, node; temurin and golang if there's time).
- Cache pip wheels and npm packages for offline install.
- Test the screen recorder for 5 minutes with audio and a visible clock.
- Test a push to a throwaway fork with the exact auth you'll use.
- Test the phone hotspot.
- Disable macOS auto-update.
- Record the dry run as the backup video.

**Tomorrow on site**

| Time | Work |
|---|---|
| 9:30 AM | Check-in and setup. Run `doctor`. Ask the kickoff questions below. |
| 10:00 AM | Kickoff: capture the models, endpoint and format, limits, reporting protocol, code standards, CR transport, and the pre-build rule. Run `probe` immediately. |
| 10:30 to 11:30 AM | Point at the shared model, tune prompts and edit mode, get one clean end-to-end run on a toy repo. **Checkpoint 11:30 AM: one clean end-to-end run on the real shared model.** |
| 11:30 AM to 12:30 PM | Wire the real CR transport and the official report format (30-minute budget). Full dry run with a fake CR. **Checkpoint 12:30 PM: CR absorbed end to end, report in the official format.** |
| 12:30 to 2:00 PM | Chaos tests (kill and resume, garbage JSON, 429s, full context), a second dry run on a different stack, add Java/Go detectors if time allows. Working lunch at 1:00 PM. **Checkpoint 2:00 PM: freeze. No edits after this.** |
| 2:00 to 2:30 PM | Re-run `probe`, start the recording, record the chain head. |
| 2:30 PM | Fork, `run.sh`, hands off. Use the run to rehearse the finals. |

**If pre-built code is banned** (decide at 10:00 AM):
- Say so openly, as "our factory template" if the organizers accept that.
- Otherwise rebuild the minimum slice from the written spec in this order: state machine and baseline gate, model client with salvage parser, task loop with commits, report, then the CR handler. Detectors, repo map and dashboard come last.
- Keep prompts, schemas and the state-machine spec in a notes file you're allowed to bring.
- Also ask whether AI-assisted coding is allowed during the build window.

## 9. Risk register and kickoff questions

| # | Risk | L | I | Mitigation |
|---|---|---|---|---|
| 1 | Shared model is weak, slow or has no tool calling | H | H | Text protocol, probe, salvage parser, per-task wall-clock caps, cheapest-first ordering. |
| 2 | Endpoint overloaded (20+ teams, 429s) | H | H | Adaptive concurrency, cache, fewer larger calls, fallback chain. |
| 3 | Pre-build ban | M | H | Minimum-slice rebuild runbook (section 8). |
| 4 | Unknown stack at 2:30 PM | M | H | Python and Node detectors, Java/Go stubs, LLM picks from a closed candidate list, `reproduction-only` mode. |
| 5 | CR transport unknown | H | H | Pluggable sources plus a logged, declared manual-trigger fallback. Rehearse 5 synthetic CRs (add, change, remove, rename, contradict). |
| 6 | Docker context is `anvil` | H | H | `DOCKER_CONTEXT=desktop-linux` in `run.sh` and a `doctor` check. |
| 7 | Tailscale fails on office Wi-Fi | H (known) | M | Nothing in the run path depends on Anvil or the tailnet. Captive portal: use DHCP DNS, not manual DNS. |
| 8 | Slow or throttled pip/npm/Docker pulls | H | H | Pre-cache images, wheels and `node_modules` tonight. Offline install path. |
| 9 | Wi-Fi drop or captive-portal re-auth mid-run | M | H | Hotspot tested tonight. Ask whether hotspot use is allowed. |
| 10 | Mac sleeps, battery or disk pressure | M | H | `caffeinate -dimsu` in `run.sh`, power plugged in, quit personal-account apps, at least 30 GB free. |
| 11 | Code written tonight has an untested bug | H | H | One full dry run tonight, a second on a different stack tomorrow, freeze at 2:00 PM, `v0-tonight` tag to revert to. |
| 12 | Strict reading of "hands-off" (a supervisor restart counts) | M | H | Restarts automatic and logged as "supervisor". No keyboard or trackpad on the factory window after launch. Confirm the definition at kickoff. |
| 13 | Rules violation (client data, non-shared model) | L | H | Allowlist, no client code anywhere, no work credentials or `GH_TOKEN` in the run shell. A violation is disqualification, not a lower rank. |
| 14 | Push to the fork fails | M | H | Test the push tonight. Push at every green tag. Fallback: a patch or tarball. |
| 15 | Judges can't reproduce the run | M | H | `verify.sh` is offline, quick and LLM-free. A 3-command README quickstart. |
| 16 | Over-engineering and no sleep | H | H | Hard stop at 1:00 AM and the cut order. A finished 60% factory beats a crashed ambitious one. |
| 17 | Demo or projector failure | M | M | Adapter packed, backup recording on the Mac and a USB stick or phone, rehearse to 3:40. |
| 18 | Recorder eats CPU or fails | M | M | Test tonight, with a second recorder available. |
| 19 | Task test suite is slow or flaky | M | M | 8-minute baseline cap, flake reruns, regression subset by touched files. |
| 20 | Judges favor a visible UI or business story | M | M | A clear report and CR panel plus a one-slide "what it does, what failed, what's next". The dashboard is optional. |

**Five questions for the 10:00 AM kickoff**
1. **Pre-built code and tools.** May the factory code, prompts and scaffolding be prepared before today, or must it be written this morning? Is AI-assisted coding (Claude or others) allowed during the build window, as opposed to the run?
2. **Shared models.** Which models, what endpoint and API format (OpenAI-compatible?), context length, tool-calling support and rate limits? Do they stay the same at 2:30 PM, and can we test them now?
3. **Change request.** How does it arrive (file, issue, push to the fork, message), in what format, and may the factory poll for it?
4. **Run rules and environment.** Does it run on our own laptop on venue Wi-Fi? What exactly counts as "hands-off" (are automatic restarts fine)? Is a hotspot allowed, and what happens if the endpoint or Wi-Fi fails mid-run?
5. **Reporting and judging.** What are the reporting protocol (format, destination, schema), the code standards, how judges verify a run (which artifacts, whether they re-run tests), and the exact submission mechanism and deadline?

## 10. Sources

Benchmark and model numbers are mostly vendor-reported. Several figures above 90% on vals.ai could not be verified, and I did not read full papers.

Agents, benchmarks, models
- https://www.benchleader.com/benchmarks/swe_bench_verified_epoch
- https://www.benchleader.com/benchmarks/swe_bench_verified
- https://www.vals.ai/benchmarks/swebench
- https://llm-stats.com/benchmarks/swe-bench-verified
- https://gpuwerk.com/blog/best-open-weight-coding-models/
- https://modal.com/resources/best-open-source-models-swe-bench-coding-agents
- https://www.morphllm.com/best-open-source-coding-model-2026
- https://huggingface.co/datasets/OpenHands/openhands-index/blob/main/README.md
- https://www.openhands.dev/blog/openhands-index-3-months-out
- https://github.com/SWE-agent/mini-swe-agent
- https://github.com/looptroop-ai/LoopTroop
- https://hackernoon.com/inside-looptroop-a-local-open-source-ai-orchestrator
- https://github.com/Agent-Field/CodeAF
- https://raw.githubusercontent.com/Agent-Field/CodeAF/main/docs/HEADLESS.md
- https://llmconfigurator.com/en/blog/best-agent-harness-for-local-llms
- https://llmconfigurator.com/en/guides/coding-agents/terminal-coding-agents-local-models
- https://arxiv.org/pdf/2607.07946
- https://senior-swe-bench.snorkel.ai/blog/2026-07-30-refresh

Brownfield repair, specs, long-running harnesses
- https://arxiv.org/abs/2407.01489 and https://github.com/OpenAutoCoder/Agentless
- https://arxiv.org/abs/2404.05427
- https://arxiv.org/html/2411.10213v2
- https://aider.chat/2023/10/22/repomap.html and https://deepwiki.com/Aider-AI/aider/4.1-repository-mapping
- https://github.github.com/spec-kit/ and https://github.blog/ai-and-ml/generative-ai/spec-driven-development-with-ai-get-started-with-a-new-open-source-toolkit/
- https://kiro.dev/docs/specs/concepts and https://kiro.dev/docs/specs/feature-specs/requirements-first/
- https://aws.amazon.com/blogs/devops/ai-driven-development-life-cycle
- https://aws.amazon.com/blogs/devops/open-sourcing-adaptive-workflows-for-ai-driven-development-life-cycle-ai-dlc
- https://github.com/bmad-code-org/BMAD-METHOD
- https://anthropic.com/engineering/effective-harnesses-for-long-running-agents
- https://anthropic.com/engineering/harness-design-long-running-apps
- https://www.thoughtworks.com/radar/techniques/ralph-loop and https://www.aihero.dev/s/r-wiggum-article
- https://arxiv.org/html/2511.00262v1

Failure modes, tool calling, resilience
- https://arxiv.org/abs/2503.13657v3
- https://community.crewai.com/t/my-crew-makes-an-infinite-loop-and-a-few-errors/5763
- https://community.crewai.com/t/issues-with-complex-crew-architexture-tool-calling-memory-running-in-air-gapped-environments/5657
- https://dev.to/jovan_chan_9500711396d4e6/cline-ollama-stuck-in-a-loop-in-2026-the-qwen25-coder-json-tool-call-bug-and-the-90-second-98i
- https://dev.to/tonkotsu/ive-failed-17-consecutive-times-with-the-exact-same-error-1efn
- https://hackernoon.com/the-multi-agent-blame-game-tracing-three-failures
- https://hackernoon.com/what-building-a-six-agent-ai-code-reviewer-taught-me-about-agentic-systems
- https://dev.to/kuroko1t/what-happens-when-local-llms-fail-at-tool-calling-testing-7-models-with-a-rust-coding-agent-cep
- https://www.docker.com/blog/local-llm-tool-calling-a-practical-evaluation/
- https://arxiv.org/pdf/2504.18851
- https://arxiv.org/pdf/2609.05736
- https://dev.to/happynood/does-quantization-break-tool-calling-i-measured-it-on-a-4gb-laptop-gpu-bfcl-3-seeds-bootstrap-185l
- https://arxiv.org/pdf/2512.18470
- https://arxiv.org/pdf/2509.16941
- https://arxiv.org/html/2602.16069v1
- https://github.com/vllm-project/vllm/issues/17790
- https://github.com/vllm-project/vllm/issues/22975
- https://docs.vllm.ai/en/v0.23.0/api/vllm/tool_parsers/qwen3coder_tool_parser/
- https://github.com/hanXen/vllm-qwen2.5-coder-tool-parser
- https://github.com/waybarrios/vllm-mlx/issues/63
- https://huggingface.co/nvidia/GLM-5.2-NVFP4/discussions/7
- https://developers.openai.com/cookbook/article/harmony
- https://arxiv.org/pdf/2604.00362
- https://aider.chat/docs/more/edit-formats.html
- https://aider.chat/docs/unified-diffs.html
- https://arxiv.org/html/2510.12487v2
- https://princeton-nlp.github.io/SWE-agent/background/aci and https://arxiv.org/abs/2405.15793v3
- https://docs.litellm.ai/docs/router/learn/reliability
- https://dev.to/debmckinney/your-litellm-failover-might-be-adding-30-seconds-of-latency-heres-why-1lm
- https://www.getmaxim.ai/articles/handle-429-errors-in-production-llm-applications/
- https://docs.rs/crate/zeptoclaw/0.7.2/src/zeptoclaw/agent/loop_guard.rs
- https://docs.rs/crate/rsclaw/latest/source/src/agent/loop_detection.rs
- https://www.jetbrains.com/pages/ai-agents/architecture/ai-agent-loops/
- https://arxiv.org/html/2504.07164v1

Local files read for the fit-gap
- /Users/aj/life-os/projects/active/competition-factory-2026-12.md
- /Users/aj/life-os/docs/superpowers/specs/2026-12-10-competition-software-factory-design.md
- /Users/aj/life-os/docs/superpowers/plans/2026-12-10-competition-software-factory.md
- /Users/aj/life-os/scripts/competition_factory/README.md

**Unverified, collected in one place**
- All open-model benchmark scores, which are vendor or secondhand.
- CodeAF's per-task results.
- mini-swe-agent and OpenHands headless flags.
- LoopTroop headless behavior.
- The "no published CR-to-code impact system" claim, which comes from search only.
- Every competitor-share and failure-rate percentage, which is my estimate.
- The shared model, CR transport, reporting protocol and pre-build rule, which are unknown until 10:00 AM.

## 11. Scouts, hooks and memory

Design: `docs/superpowers/specs/2026-12-17-subagents-hooks-memory-design.md`. Settings are in `factory.ladder.example.yaml`.

- **Scouts.** `tasks.scout_steps` (8) caps the turns one scout may take. It is a read-only child loop on role `fast`. `tasks.scouts_per_attempt` (3, 0 = off) caps scouts per attempt. `tasks.scout_first` (false) starts every attempt with one scout whose brief opens the loop.
- **Must budget.** `spec.must_share` (0.4, 0 = off) caps the share of requirements marked "must". A human priority answer always overrides it.
- **Test correction.** A later task may correct a test written by an earlier task of the same run. It may not delete or strip its assertions. Tests from before the run stay locked.
- **Hooks.** `hooks:` is a list of `{event, match, cmd, timeout_s}`. Events are `pre_task`, `post_task`, `pre_action` and `post_action`. The hook reads JSON on stdin. Exit 0 appends stdout to the post_action observation (1000 chars max). Exit 2 on `pre_action` blocks the action and sends stderr back. Other failures and timeouts are logged as `hook.error` and ignored.
- **Built-in hooks.** `budget_hint`, `wander_guard` and `scout_first`.
- **Repo memory.** `memory:` (enabled, `~/.proofline/memory`, tokens 800) keeps notes across runs. At the end of a run, a run note used at least `promote_min` (2) times is promoted into repo memory. Each repo keeps `keep` (60) notes. Its folder is `memory.key`, or by default `<repo dir name>-<first 8 hex of the sha1 of the resolved repo path>`, so two repos with the same folder name keep separate memory. `scripts/bench.sh` turns memory off for bench runs.
