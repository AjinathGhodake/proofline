# Proofline: recovery decisions, part 1 of 7 — the menu and which options a blocked task may use

This repository is Proofline, a Python software factory. The design for this work is in
docs/superpowers/specs/2026-12-18-recovery-decisions-design.md (read it). This run builds only part 1:

### Task 1: The menu and what is allowed

**Files:**
- Create: `proofline/recovery.py`
- Modify: `proofline/config.py` (DEFAULTS `tasks`: `recovery`, `recovery_ask`, `recovery_max_per_task`)
- Test: `tests/test_recovery.py`

**Interfaces:**
- Produces:
  - `MENU: tuple[str, ...]`;
  - `NO_ATTEMPT = ("drop", "defer", "replan_later")`;
  - `allowed_options(ctx, t: dict, now: float | None = None) -> list[str]`, in MENU order;
  - `dependants(tasks: list[dict], tid: str) -> list[dict]`: pending tasks whose `dep_ids` contain tid;
  - `consumers(tasks, t) -> list[dict]`: the dependants whose `consumes` share a name with `t["produces"]`.

Rules for `allowed_options`:
- Return `[]` when `cfg.tasks.recovery == "off"`, or when `len(t.get("recovery_used") or []) >= recovery_max_per_task`.
- Start from MENU and remove anything in `t["recovery_used"]`.
- If time is short, or `blocked_reason == CAP`, keep only NO_ATTEMPT.
- `defer` and `replan_later` need at least one dependant. `defer` also needs a priority of `should` or `could`, and no consumers.
- `more_steps` needs `int(t.get("max_steps") or cfg) < 2 * cfg`.

- [ ] **Step 1: Write the failing tests:**
  - `test_menu_order_and_used_removed`: with `recovery_used == ["rewrite"]` the result has no `rewrite` and keeps MENU order.
  - `test_cap_of_decisions_per_task`: with 3 used, the result is `[]`.
  - `test_time_short_allows_only_no_attempt_options`: `now` within `max_minutes*30` s of `stop_new_at()` gives a subset of NO_ATTEMPT.
  - `test_cap_blocked_only_no_attempt`
  - `test_defer_needs_should_or_could_and_no_consumer`
  - `test_more_steps_capped_at_double`
  - `test_recovery_off_allows_nothing`
- [ ] **Step 2:** Run `.venv/bin/python -m pytest -q tests/test_recovery.py`. Expected: FAIL (no module).
- [ ] **Step 3: Implement.** The config defaults have one-line comments in `config.py`'s style.
- [ ] **Step 4:** Run the focused tests, then the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message `Recovery: the menu and which options a blocked task may use`.

## Global constraints (apply to every part)

- The menu, in this order, with these exact names: `MENU = ("rewrite", "split", "more_steps", "fix_base", "replan_later", "defer", "drop", "reinterpret")`. The fallback actions are `retry` and `split`, and they are recorded under those names.
- Config under `tasks`:
  - `recovery: "auto"`; `"off"` brings back today's behaviour exactly;
  - `recovery_ask: ["drop_must", "reinterpret"]`;
  - `recovery_max_per_task: 3`.
- Time short means `stop_new_at() - now < max_minutes * 60 * 0.5`. Then only `drop`, `defer` and `replan_later` are allowed. The same applies when `blocked_reason == ladder.CAP`.
- `more_steps` raises a per-task `t["max_steps"]`, capped at 2× `tasks.max_steps`, and restarts at the `fast_loop` rung.
- The decision call: `spec.ask_json(ctx, "plan", user, validate, f"{tid}-recover", tries=2)`. Its evidence is capped at 12,000 characters.
- Every planned or rewritten step text goes through `gates.scrub_migration_names`.
- No new dependencies, and match the existing style: dense code, docstrings that say why.
- Commits are by the repo's git user only. Never add Co-Authored-By or any Claude/Anthropic attribution.

Only part 1 is in scope: do not build the decision call, apply, record or wiring (later parts).
