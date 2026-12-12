# Factory UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `proofline ui` serves a live, read-only factory-floor page for the current run.

**Architecture:** `proofline/ui.py` builds one snapshot dict from run_dir files and serves it at `/api/snapshot`
next to a single static page `proofline/ui/index.html` (vanilla JS polls every 1 s). `llm.py` writes
`run_dir/live.json` while a reply streams so tokens tick live.

**Tech Stack:** Python 3.11 stdlib (`http.server.ThreadingHTTPServer`), vanilla HTML/CSS/SVG/JS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-12-factory-ui-design.md`

## Global Constraints
- Bind 127.0.0.1 by default; `--host` only on purpose. Never 0.0.0.0 by default.
- Serve only `/`, `/api/snapshot`; never any other file. Never put keys, headers or key files in live.json or the snapshot.
- No new dependencies; no third-party art.
- live.json: at most once per second, atomic (`util.atomic_write`), every error swallowed; removed when the call ends.
- Before commit: `tests/test_fallback.py tests/test_units.py tests/test_ui.py` pass. Done before 2:30 PM; commit + push to private origin only, then tell the other session the SHA.

## Review Focus
- Empty/missing run_dir (before the reveal): snapshot returns an idle floor, page renders, no 500.
- Torn last line in a jsonl being appended: skipped, not an exception (reuse `floor._jsonl`).
- Stale live.json (process killed mid-stream, ts older than 30 s): ignored, worker not shown typing.
- Huge llm_calls.jsonl: aggregate incrementally by byte offset, not re-read every second.
- Event text with `<script>`: page renders it as text (textContent only).

---

### Task 1: live.json hook in llm.py
**Files:** Modify `proofline/llm.py` (`_call` sets context before the retry loop; `_read` writes/clears). Test: `tests/test_ui.py`.
**Produces:** file `run_dir/live.json` = `{"tag": str, "model": str, "started": float, "chars": int, "est_tokens": int, "ts": float}`.
- [ ] Test `test_live_json_written_and_cleared`: fake SSE response with ~3 s of chunks (monkeypatch `time.time`), assert live.json existed during the read with `est_tokens == chars // 4` and tag/model set, and is gone after `_read` returns; and contains no "Authorization"/"key".
- [ ] Implement: `self._live_ctx = (tag, ref)` at the top of `_call`; in `_read` streaming branch write at most 1/s; `finally:` unlink. All inside try/except.
- [ ] Run `pytest tests/test_ui.py tests/test_fallback.py tests/test_units.py -q` → pass.

### Task 2: snapshot builder
**Files:** Create `proofline/ui.py`. Test: `tests/test_ui.py`.
**Produces:** `class Snapshotter(cfg)` with `.build() -> dict` keys: `now, phase, hard_stop, started_at, totals{calls, ok, failed, cached, in_tokens, out_tokens, live_tokens, tok_per_s, avg_latency}, models[{model, calls, failed, in_tokens, out_tokens, avg_latency, state: ok|rate_limited|breaker|standby}], tasks[{id, title, status, attempts, req_ids}], tests{passed, failed}, last_green, crs[], human{questions, interventions, pending}, restarts, heartbeat_age, live{...}|null, workers[{id, name, status: working|idle|waiting|blocked, doing, tokens, calls}], feed[{ts, kind, text}] (last 100, newest first), now_line`.
- [ ] Tests: `test_snapshot_empty_run_dir` (no files → phase "idle", all workers idle, no exception); `test_snapshot_counts` (fixture state/events/calls → totals and per-model sums, worker "coder" working when live tag `T2-edit1`, "test_writer" for `T2-test1`); `test_stale_live_ignored`; `test_incremental_calls` (append a line, second build adds only it).
- [ ] Implement with `floor._jsonl` for events (tail) and an offset-based reader for llm_calls.jsonl; worker mapping per spec table; model state from latest `llm.rate_limited` / `llm.breaker_open` events (within their window, default 120 s).
- [ ] Run tests → pass.

### Task 3: server + CLI
**Files:** `proofline/ui.py` (`serve(cfg, host="127.0.0.1", port=8790)`), `proofline/cli.py` (`ui` subparser: `config`, `--host`, `--port`), test in `tests/test_ui.py`.
- [ ] Test `test_server_routes`: start on port 0 in a thread; `/` → 200 text/html, `/api/snapshot` → 200 JSON, `/../factory.yaml` and `/x` → 404.
- [ ] Implement `ThreadingHTTPServer`, quiet logging, `Cache-Control: no-store`; prints URL.
- [ ] Run tests → pass.

### Task 4: the page
**Files:** Create `proofline/ui/index.html`; package data (hatch includes non-py files under packages by default; verify).
- [ ] Header gauges (time left, tokens ticking = in+out+live, calls, tok/s, tests, tasks, CRs, humans, last green); SVG factory floor with 9 stations, conveyor with task boxes (status-coloured, stamped pass/fail), working worker animated; worker cards; models panel; live feed. Industrial night palette, safety yellow accent, hazard stripes; works at 400/700 px; reduced-motion respected; all data via textContent.
- [ ] Verify: run `proofline ui` against a fixture run dir, screenshot once, fix once.
- [ ] Full: `pytest -q` → all pass. Commit + push to origin main. Message the other session with the SHA.
