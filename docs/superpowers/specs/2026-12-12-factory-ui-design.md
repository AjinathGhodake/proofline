# Proofline factory UI — design

## Why
Aj wants to *see* the factory work during the hands-off hours, the way Paperclip shows agents as employees:
every worker, what each is doing right now, and every number we can count, live. It should look like a
factory, not a table. The organisers' Factory Floor shows one tile per team; this is our own inside view
(the rules allow "UI or no UI"; a CLI stays the main interface).

## Approaches considered
- **Mix (picked by Aj):** a Pixel Agents-style factory floor (workers at stations, a conveyor of task
  boxes) on top, an Agents Observe-style numbers panel below (live tokens, per-model stats, feed).
- Characters only (Pixel Agents clone): charming but hides the numbers.
- Dashboard only (Agents Observe / Kanban): informative but doesn't "look like a factory".
How it's built (my call): built into Proofline as `proofline ui`: a Python standard-library HTTP server
plus one self-contained HTML page. No new dependencies, no Node build, works offline at the venue,
ships in the public repo. A React app would need a build step; a hosted page can't read local files.

## Goals
- One screen: header gauges, factory floor, worker cards, models, live feed.
- Live within about 1 second of the run's files changing; the token counter ticks *during* a reply.
- Read-only. It can never slow, block or crash a run. If the run directory is empty it shows an idle floor.
- Works on the Mac at 127.0.0.1; `--host` to expose it on purpose.

## Non-goals / anti-goals
- No controls that change the run (no pause, answer, restart buttons) in this version.
- No third-party art or libraries; sprites are our own SVG/CSS (licence safety for the public repo).
- Never shows secrets (keys, tokens, Authorization headers) or the company/client names.
- A failure if it makes the factory slower or if a bug in it can raise inside the run.

## The crew (worker ← source of truth)
| Worker | Working when |
|---|---|
| Spec Writer | phase `spec`, or a live call tagged spec |
| Planner | phase `plan`, or a live call tagged plan |
| Test Writer | live call tagged `Tn-test*` / `Tn-testreview` |
| Coder | live call tagged `Tn-edit*` or `final-repair` |
| Inspector | phase `tasks`/`final` with no live call (gates/tests run in code), events `task.attempt_failed`, `final.gate` |
| Browser Tester | final gate browser step (`state.browser`) |
| Dispatcher | CR events (`cr.noticed`, `cr.waiting`, `cr.green`) |
| Supervisor | watchdog events, heartbeat age, restarts |
| Reporter | phase `report`, `floor.*` / `report.*` events |
Status per worker: working, idle, waiting (on a human or a model), blocked (error, breaker, stale heartbeat).

## Counted and shown
Tokens in/out (finished calls + live estimate of the reply in flight), calls ok/failed/cached, tokens per
second, average latency, per-model totals with breaker/rate-limit state, tasks done/total with each task's
status and attempts, tests passed/failed (baseline vs last green), checkpoints (last green tag), change
requests, human questions/interventions, restarts, time to hard stop, elapsed time, last 100 events.

## Data
Server endpoint `/api/snapshot` builds one JSON from run_dir: `state.json`, `heartbeat.json`, the tail of
`events.jsonl`, `llm_calls.jsonl` (read incrementally by byte offset and aggregated), and `live.json`.
`live.json` is new: `llm.py` writes it at most once a second while streaming
(`{tag, model, started, chars, est_tokens, ts}`) and clears it when the call ends, all inside try/except.
The page polls the endpoint every second.

## Look
Factory at night: dark steel floor, safety-yellow accent with hazard stripes, green/amber/red status
lamps, monospace numerals only in readouts. Workers are simple SVG characters at their stations; the
working one animates (typing, stamping), task boxes ride the conveyor and get a green or red stamp from the
Inspector. Must work at 700px wide and on a phone; motion off under prefers-reduced-motion.

## Left to the builder
Exact sprite drawings, layout breakpoints, the event-to-sentence wording in the feed.
