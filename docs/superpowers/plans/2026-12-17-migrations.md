# Migrations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Let the agent generate Drizzle migrations with the project's own command, and gate unjournaled or missing migrations.

**Architecture:**
- `toolchain.detect` finds the migration setups.
- `agent_tools` allows their command, plus a scoped `git rm`.
- `agent_context.checks_line` tells the model.
- `gates.migration_problems` runs from `check_gates`, which serves the agent loop and the ladder's one-shot rung.

**Tech Stack:** Python 3.12, pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-migrations-design.md`

## Global Constraints

- Generic, nothing Tankwise-specific. Drizzle only for now; `tc["migrations"]` is a list of dicts `{dir, config, out, journal, cmd}`.
- `exec.migrate_gen`: `"auto"` (default) uses detection; `""` turns it off (empty list); any other string replaces `cmd` for every detected setup, and creates one setup at the root if none was detected and `./drizzle` exists. `exec.migrate_timeout_s`: 120.
- The gate never leaves the migrations folder changed, and never hangs: a timeout or a non-zero exit is a problem string, not an exception.
- Commits by the repo user only, no Co-Authored-By or Claude attribution.

## Review Focus

1. **The generator wants to ask a question** (a drizzle-kit rename prompt): the timeout gives a clear problem, and the folder is restored. Test: `test_drift_gate_timeout_is_a_problem` (Task 3).
2. **The agent already generated the migration** (uncommitted new files): the drift check finds no change, and the agent's files are kept byte for byte. Test: `test_drift_gate_keeps_agent_files` (Task 3).
3. **The diff touches neither schema nor migrations:** no generator run at all, so no cost. Test: `test_drift_gate_skips_unrelated_changes` (Task 3).
4. **`git rm` outside the migrations folder,** or with a flag like `-r`: refused. Test: `test_git_rm_only_inside_migrations` (Task 2).
5. **A repo without Drizzle:** `tc["migrations"] == []`, nothing in the prompt, no gate work. Test: `test_no_drizzle_no_migrations` (Task 1).

---

### Task 1: Detect Drizzle setups

**Files:**
- Modify: `proofline/toolchain.py` (`detect`; add `_drizzle_setups(root, pkgs, pnpm: bool) -> list[dict]`).
- Modify: `proofline/config.py` (exec: `"migrate_gen": "auto"`, `"migrate_timeout_s": 120`).
- Test: `tests/test_units.py`, or a new `tests/test_migrations.py`.

**Interfaces:**
- Produces: `tc["migrations"]: list[dict]` with keys `dir` (relative, `""` for root), `config` (relative path), `out` (relative to repo root, normalised, no `./`), `journal` (relative to repo root), `cmd` (str).

- [ ] **Step 1: Write the failing tests** (build fake repos in tmp_path):
  - `test_pnpm_workspace_drizzle_uses_package_script`:
    - The root `package.json` has `pnpm-lock.yaml` and `pnpm-workspace.yaml` listing `apps/*`.
    - `apps/api/package.json` has scripts `{"db:generate": "drizzle-kit generate"}` and devDependencies `{"drizzle-kit": "^0.31"}`.
    - `apps/api/drizzle.config.ts` contains `out: "./drizzle"`.
    - Expect `tc["migrations"] == [{"dir": "apps/api", "config": "apps/api/drizzle.config.ts", "out": "apps/api/drizzle", "journal": "apps/api/drizzle/meta/_journal.json", "cmd": "pnpm --filter ./apps/api run db:generate"}]`.
  - `test_root_drizzle_without_script_uses_npx`: root package with drizzle-kit, no script, and `out: "./db/migrations"`. Expect `cmd == "npx drizzle-kit generate"` and `out == "db/migrations"`.
  - `test_no_drizzle_no_migrations`: a node repo without drizzle gives `[]`. A python repo has the key `migrations == []`.
  - `test_migrate_gen_override_and_off`: `exec.migrate_gen: "make gen"` replaces `cmd`; `""` gives `[]`.
- [ ] **Step 2: Run** `pytest tests/test_migrations.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Read `out` with the regex `out\s*:\s*["']([^"']+)["']`.
  - The script is the first script whose value contains `drizzle-kit generate`.
  - Always set `tc["migrations"]` (default `[]`).
- [ ] **Step 4: Run** the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message `Toolchain detects Drizzle migration setups and their generate command`.

### Task 2: The agent may run the generator and `git rm` inside migrations; the prompt says how

**Files:**
- Modify: `proofline/agent_tools.py`:
  - In `_allowed_commands`, add each `m["cmd"]` from `ctx.tc.get("migrations")`.
  - In `_run`, before the prefix check, if `argv[:2] == ["git", "rm"]`: allow it only when every remaining token is a path (no token starting with `-`) and each `safe_rel` path lies inside some `m["out"]`. Then run it through the existing path; it may need its own execution, so mirror how allowed commands execute.
- Modify: `proofline/agent_context.py`. `checks_line` appends the DATABASE MIGRATIONS line from the spec, one per setup, when `tc["migrations"]` is non-empty.
- Test: `tests/test_agent_tools.py`, `tests/test_agent_context.py`.

**Interfaces:**
- Consumes: `tc["migrations"]` (Task 1).

- [ ] **Step 1: Write the failing tests:**
  - `test_migration_cmd_is_allowed`: with `ctx.tc["migrations"] = [{..., "cmd": "python gen.py"}]` and a `gen.py` in the repo that writes a file, `run {"cmd": "python gen.py"}` succeeds.
  - `test_git_rm_only_inside_migrations`:
    - `git rm apps/api/drizzle/0001_x.sql` (tracked) succeeds, and the file is gone.
    - `git rm calc.py` is refused.
    - `git rm -r apps/api/drizzle` is refused.
  - `test_checks_line_mentions_migrations`: the line contains `DATABASE MIGRATIONS` and the cmd. Without setups it does not.
- [ ] **Step 2: Run** the focused tests. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message `Agent may run the migration generator and git rm broken migration files; the prompt says how`.

### Task 3: Migration gate

**Files:**
- Modify: `proofline/gates.py`. Add `migration_problems(ctx, base: str) -> list[str]`.
- Modify: `proofline/agent.py`. In `check_gates`, after the anti-cheat block, `mig = gates.migration_problems(ctx, base)`; if it is non-empty, return `_fail("migrations", "the database migrations are not right:\n" + "\n".join(mig[:5]))`.
- Test: `tests/test_migrations.py`.

**Interfaces:**
- Produces: `migration_problems(ctx, base) -> list[str]`, which returns `[]` when `tc["migrations"]` is empty.

Behaviour, per setup:
1. **Unjournaled:** for every `*.sql` directly in `out`, if its stem is not a `tag` in the journal's `entries` (a missing or unreadable journal counts as no entries), the problem is:

   `<path> is not listed in <journal>, so Drizzle never applies it: delete it with "git rm <path>" and create migrations with "<cmd>"`
2. **Drift:**
   - Run only when `ctx.git.name_status(base)` has a path under `m["dir"]` that is in `out`, or that is a non-test source file named in the config's `schema:` value (fallback: any path under `<dir>/src/db/` or ending `schema.ts`).
   - Snapshot every file under `out` (path → bytes). Run `ctx.sh(m["cmd"], timeout)`.
   - Compare: any new or changed file means the problem `the schema has changes no migration covers: run "<cmd>" and keep the files it writes`.
   - A timeout or a non-zero exit means the problem `the migration generator did not finish ("<cmd>": <first line of output or 'timed out'>); it may be asking about a rename: make the schema change in smaller steps`.
   - Always restore the snapshot exactly: delete new files, rewrite changed ones, recreate deleted ones.

- [ ] **Step 1: Write the failing tests.** Use a fake setup whose `cmd` is a small python script that writes `out/0002_gen.sql` only when `schema.ts` contains `NEWCOL`. Commit a base repo with a journal listing `0000_init`.
  - `test_unjournaled_sql_is_a_problem`
  - `test_drift_gate_flags_schema_without_migration`, which also asserts the folder is unchanged after the gate
  - `test_drift_gate_keeps_agent_files`: the agent already ran the generator, so the drift check finds nothing new, and the files are kept byte for byte
  - `test_drift_gate_skips_unrelated_changes`: assert the script never ran, using a marker file
  - `test_drift_gate_timeout_is_a_problem`: a script that sleeps, with `migrate_timeout_s` 1
  - `test_check_gates_fails_on_migrations`: in the `loop_env` fixture with a setup, an unjournaled sql file blocks `done` with reason `migrations`
- [ ] **Step 2: Run** `pytest tests/test_migrations.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message `Gate: unjournaled migrations and schema drift fail done; the migrations folder is left as found`.
