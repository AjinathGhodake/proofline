# Database migrations: generate, never hand-write; gate the result

**Date:** 2026-12-17. **Status:** approved by Aj ("go ahead").

## Why

Run c blocked T04, T19, T20 and T21, and every task waiting on them, on a migration the factory itself broke:

- At 5:02 PM, T02 hand-wrote `apps/api/drizzle/0001_voyage_plans.sql` in another tool's format (`-- migrate:up/down`). It never added the file to Drizzle's `meta/_journal.json`.
  - Drizzle applies only journaled migrations, so `voyage_plans` never exists in a migrated database.
  - No gate noticed.
- The agent cannot run the project's generator (`pnpm --filter @tankwise/api db:generate`, i.e. `drizzle-kit generate`), because `run` allows only a short list of read-only commands. So it hand-wrote again, and stopped (correctly) as stuck.

## Goals

1. Proofline detects a Drizzle setup and its generate command.
2. The agent may run that command, and may `git rm` files inside the migrations folder. Nothing else.
3. The prompt says: change the schema, then run the command; never write migration SQL or the journal by hand.
4. A gate on `done` refuses:
   - (a) a `.sql` file in the migrations folder that the journal does not list;
   - (b) schema changes that the generator would still turn into a new migration ("drift"). This check runs only when the diff touches the schema or the migrations folder, and the gate leaves the folder exactly as it found it.

## Non-goals

- Prisma, Alembic and others. The detection returns a list of setups, so they can be added later.
- Applying migrations to a database. The test setup already does that.

## Constraints

- Generic. Nothing is Tankwise-specific.
- Weak models only.
- A generator that hangs (for example on drizzle-kit's interactive rename prompt) times out (`exec.migrate_timeout_s`, 120). The gate then reports it as a problem; it never hangs the run.
- `exec.migrate_gen` overrides the detected command: `auto` (default), `""` (off), or a command string.
- Commits by Aj only, with no attribution.

## Approaches

| Approach | Verdict |
|---|---|
| **A. Detect, allow, prompt, gate** | **Chosen.** It fixes both the cause (no generator) and the blind spot (no gate). |
| B. Only allow the command | The broken-T02 case would still pass the gates. |
| C. Have the factory run the generator itself after every schema edit | Hidden magic. It also can't fix an existing unjournaled file. |

## Design

- **`toolchain.detect` adds `tc["migrations"]`**: a list of `{dir, config, out, journal, cmd}`, one per package (the repo root or a workspace package) that has a `drizzle.config.{ts,js,mjs,cjs,json}` and `drizzle-kit` in its dependencies.
  - `out` comes from the config's `out:` value (default `./drizzle`). `journal` is `<dir>/<out>/meta/_journal.json`.
  - `cmd` is:
    - the package script whose value contains `drizzle-kit generate`, run as `pnpm --filter ./<dir> run <script>` in a pnpm workspace or `npm run <script>` at the root;
    - otherwise `pnpm --filter ./<dir> exec drizzle-kit generate`, or `npx drizzle-kit generate` at the root.
- **Agent `run`:**
  - Each `cmd` is an allowed prefix, matched exactly.
  - `git rm <paths>` is allowed only when every path is inside a migrations `out` folder.
- **Prompt:** `checks_line` adds `DATABASE MIGRATIONS: edit <config's schema or the schema files> then run "<cmd>"; never write or edit migration SQL or the journal by hand; delete a broken migration file with "git rm <path>".`
- **Gate:** `gates.migration_problems(ctx, base) -> list[str]`, called from `check_gates` right after anti-cheat. A non-empty list fails with reason `migrations`.
