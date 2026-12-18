"""Toolchain detection of the target repo's migration generator (Drizzle)."""
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

from proofline import gates
from proofline.config import DEFAULTS, deep_merge
from proofline.orchestrator import Ctx
from proofline.toolchain import detect
from test_agent_loop import loop_env  # noqa: F401  (fixture)


def _w(p, text=""):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _pnpm_repo(tmp_path):
    _w(tmp_path / "package.json", json.dumps({"name": "root"}))
    _w(tmp_path / "pnpm-lock.yaml")
    _w(tmp_path / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n")
    _w(tmp_path / "apps/api/package.json", json.dumps(
        {"scripts": {"db:generate": "drizzle-kit generate"}, "devDependencies": {"drizzle-kit": "^0.31"}}))
    _w(tmp_path / "apps/api/drizzle.config.ts", 'export default { out: "./drizzle" }')


def test_pnpm_workspace_drizzle_uses_package_script(tmp_path):
    _pnpm_repo(tmp_path)
    assert detect(tmp_path, {"mode": "host"})["migrations"] == [{
        "dir": "apps/api", "config": "apps/api/drizzle.config.ts", "out": "apps/api/drizzle",
        "journal": "apps/api/drizzle/meta/_journal.json", "cmd": "pnpm --filter ./apps/api run db:generate"}]


def test_root_drizzle_without_script_uses_npx(tmp_path):
    _w(tmp_path / "package.json", json.dumps({"devDependencies": {"drizzle-kit": "^0.31"}}))
    _w(tmp_path / "drizzle.config.ts", "export default { out: './db/migrations' }")
    m = detect(tmp_path, {"mode": "host"})["migrations"]
    assert len(m) == 1 and m[0]["cmd"] == "npx drizzle-kit generate" and m[0]["out"] == "db/migrations"
    assert m[0]["dir"] == "" and m[0]["journal"] == "db/migrations/meta/_journal.json"


def test_no_drizzle_no_migrations(tmp_path):
    _w(tmp_path / "package.json", json.dumps({"scripts": {"test": "vitest"}}))
    assert detect(tmp_path, {"mode": "host"})["migrations"] == []
    py = tmp_path / "py"
    _w(py / "requirements.txt", "pytest\n")
    assert detect(py, {"mode": "host"})["migrations"] == []
    assert detect(tmp_path / "nothing", {"mode": "host"})["migrations"] == []


def test_migrate_gen_override_and_off(tmp_path):
    _pnpm_repo(tmp_path)
    assert detect(tmp_path, {"migrate_gen": "make gen"})["migrations"][0]["cmd"] == "make gen"
    assert detect(tmp_path, {"migrate_gen": ""})["migrations"] == []
    bare = tmp_path / "bare"
    _w(bare / "package.json", "{}")
    (bare / "drizzle").mkdir()
    m = detect(bare, {"migrate_gen": "make gen"})["migrations"]
    assert [(x["dir"], x["out"], x["cmd"]) for x in m] == [("", "drizzle", "make gen")]
    assert detect(bare, {})["migrations"] == []


def test_out_regex_needs_word_boundary_and_stays_inside(tmp_path):
    for body, want in (('timeout: "30", out: "./gen"', "gen"), ('layout: "x"', "drizzle"),
                       ('out: "/abs/mig"', "drizzle"), ('out: "../../x"', "drizzle")):
        r = tmp_path / want.replace("/", "_") / str(abs(hash(body)))
        _w(r / "package.json", json.dumps({"devDependencies": {"drizzle-kit": "1"}}))
        _w(r / "drizzle.config.ts", f"export default {{ {body} }}")
        assert detect(r, {})["migrations"][0]["out"] == want


def test_npm_workspace_and_js_config_use_plain_commands(tmp_path):
    _w(tmp_path / "package.json", json.dumps({"workspaces": ["apps/*"]}))
    kit = {"devDependencies": {"drizzle-kit": "1"}}
    _w(tmp_path / "apps/a/package.json", json.dumps({**kit, "scripts": {"gen": "drizzle-kit generate"}}))
    _w(tmp_path / "apps/a/drizzle.config.js", "module.exports = { out: './m' }")
    _w(tmp_path / "apps/b/package.json", json.dumps(kit))
    _w(tmp_path / "apps/b/drizzle.config.ts", "export default {}")
    m = detect(tmp_path, {})["migrations"]
    assert [(x["dir"], x["config"], x["cmd"]) for x in m] == [
        ("apps/a", "apps/a/drizzle.config.js", "npm --prefix apps/a run gen"),
        ("apps/b", "apps/b/drizzle.config.ts", "npm --prefix apps/b exec -- drizzle-kit generate")]
    root = tmp_path / "r"
    _w(root / "package.json", json.dumps(kit))
    _w(root / "drizzle.config.ts", "export default {}")
    _pnpm = tmp_path / "p"
    _pnpm_repo(_pnpm)
    _w(_pnpm / "apps/api/package.json", json.dumps(kit))
    cmds = [x["cmd"] for r in (tmp_path, root, _pnpm) for x in detect(r, {})["migrations"]]
    assert "pnpm --filter ./apps/api exec drizzle-kit generate" in cmds
    assert not any(c in cmd for cmd in cmds for c in ";&|<>$")


# -- the gate --------------------------------------------------------------------------------------------------------
GEN = ("import pathlib, sys, time\n"
       "pathlib.Path('ran').write_text('x')\n"
       "if 'SLEEP' in pathlib.Path('src/db/schema.ts').read_text(): time.sleep(30)\n"
       "if 'FAIL' in pathlib.Path('src/db/schema.ts').read_text():\n"
       "    pathlib.Path('drizzle/junk.sql').write_text('x'); pathlib.Path('drizzle/newdir').mkdir(); "
       "pathlib.Path('drizzle/newdir/f.txt').write_text('x'); pathlib.Path('drizzle/0000_init.sql').write_text('CHANGED')\n"
       "    pathlib.Path('drizzle/meta/_journal.json').unlink()\n"
       "    print('Warning: something'); print('Error: column clash'); print('bye'); sys.exit(1)\n"
       "if 'NEWCOL' in pathlib.Path('src/db/schema.ts').read_text():\n"
       "    pathlib.Path('drizzle/0002_gen.sql').write_text('ALTER TABLE t ADD c int;')\n")


def _git(root, *args):
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "PATH": os.environ["PATH"], "HOME": str(root)}
    return subprocess.run(["git", *args], cwd=root, check=True, env=env, capture_output=True, text=True).stdout


def _setup(tmp_path, timeout=30):
    repo = tmp_path / "repo"
    _w(repo / "gen.py", GEN)
    _w(repo / "drizzle.config.ts", 'export default { schema: "./src/db/schema.ts", out: "./drizzle" }')
    _w(repo / "src/db/schema.ts", "export const t = 1;\n")
    _w(repo / "src/other.ts", "export const o = 1;\n")
    _w(repo / "drizzle/0000_init.sql", "CREATE TABLE t (id int);")
    _w(repo / "drizzle/meta/_journal.json", json.dumps({"entries": [{"tag": "0000_init"}]}))
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    cfg = deep_merge(DEFAULTS, {"run": {"repo": str(repo), "run_dir": str(tmp_path / "run")},
                                "exec": {"migrate_timeout_s": timeout}})
    ctx = Ctx(cfg)
    ctx.ev.quiet = True
    ctx.tc = {"migrations": [{"dir": "", "config": "drizzle.config.ts", "out": "drizzle",
                              "journal": "drizzle/meta/_journal.json", "cmd": f"{sys.executable} gen.py"}]}
    return SimpleNamespace(ctx=ctx, repo=repo, base=ctx.git.head())


def _tree(folder):
    return {str(f.relative_to(folder)): f.read_bytes() for f in sorted(folder.rglob("*")) if f.is_file()}


def test_unjournaled_sql_is_a_problem(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "drizzle/0001_hand.sql", "ALTER TABLE t ADD b int;")
    probs = gates.migration_problems(e.ctx, e.base)
    assert probs == ['drizzle/0001_hand.sql is not listed in drizzle/meta/_journal.json, so Drizzle never applies it: '
                     f'delete it with "git rm drizzle/0001_hand.sql" and create migrations with "{sys.executable} gen.py"']


def test_drift_gate_flags_schema_without_migration(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "src/db/schema.ts", "export const t = 1; // NEWCOL\n")
    before = _tree(e.repo / "drizzle")
    probs = gates.migration_problems(e.ctx, e.base)
    assert len(probs) == 1 and probs[0].startswith("the schema has changes no migration covers")
    assert _tree(e.repo / "drizzle") == before


def test_drift_gate_keeps_agent_files(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "src/db/schema.ts", "export const t = 1; // NEWCOL\n")
    _w(e.repo / "drizzle/0002_gen.sql", "ALTER TABLE t ADD c int;")
    _w(e.repo / "drizzle/meta/_journal.json", json.dumps({"entries": [{"tag": "0000_init"}, {"tag": "0002_gen"}]}))
    before = _tree(e.repo / "drizzle")
    assert gates.migration_problems(e.ctx, e.base) == []
    assert _tree(e.repo / "drizzle") == before


def test_drift_gate_skips_unrelated_changes(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "src/other.ts", "export const o = 2;\n")
    assert gates.migration_problems(e.ctx, e.base) == []
    assert not (e.repo / "ran").exists()


def test_drift_gate_timeout_is_a_problem(tmp_path):
    e = _setup(tmp_path, timeout=1)
    _w(e.repo / "src/db/schema.ts", "export const t = 1; // SLEEP\n")
    probs = gates.migration_problems(e.ctx, e.base)
    assert len(probs) == 1 and 'did not finish ("' in probs[0] and "timed out" in probs[0]
    assert not (e.repo / "drizzle/0002_gen.sql").exists()


def test_check_gates_fails_on_migrations(loop_env):  # noqa: F811
    from proofline.agent import check_gates
    from proofline.agent_tools import Toolbox
    repo = loop_env.repo
    _w(repo / "drizzle/0001_hand.sql", "ALTER TABLE t ADD b int;")
    loop_env.ctx.tc["migrations"] = [{"dir": "", "config": "", "out": "drizzle", "journal": "drizzle/meta/_journal.json",
                                      "cmd": "echo gen"}]
    g = check_gates(loop_env.ctx, loop_env.t, loop_env.base, Toolbox(loop_env.ctx, loop_env.t, loop_env.base, "tests/test_sub.py"))
    assert not g.ok and g.reason == "migrations" and "git rm drizzle/0001_hand.sql" in g.feedback


def test_drift_gate_nonzero_exit_picks_the_error_line_and_restores_everything(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "src/db/schema.ts", "export const t = 1; // FAIL\n")
    before = _tree(e.repo / "drizzle")
    probs = gates.migration_problems(e.ctx, e.base)
    assert len(probs) == 1 and "Error: column clash" in probs[0] and "did not finish" in probs[0]
    assert _tree(e.repo / "drizzle") == before  # changed and deleted files back, new ones gone
    assert not (e.repo / "drizzle/newdir").exists()


def test_drift_gate_missing_command_is_an_environment_problem(tmp_path):
    e = _setup(tmp_path)
    e.ctx.tc["migrations"][0]["cmd"] = "definitely-not-a-command-xyz"
    _w(e.repo / "src/db/schema.ts", "export const t = 1; // NEWCOL\n")
    probs = gates.migration_problems(e.ctx, e.base)
    assert len(probs) == 1 and "could not run" in probs[0] and "call stuck" in probs[0]


def test_glob_schema_value_still_triggers_drift(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "drizzle.config.ts", 'export default { schema: "./lib/models/*.ts", out: "./drizzle" }')
    _w(e.repo / "lib/models/user.ts", "export const u = 1;\n")
    _git(e.repo, "add", "-A")
    _git(e.repo, "commit", "-qm", "models")
    base = e.ctx.git.head()
    _w(e.repo / "lib/models/user.ts", "export const u = 1; // x\n")
    gates.migration_problems(e.ctx, base)
    assert (e.repo / "ran").exists()


def test_non_list_journal_entries_count_as_none(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "drizzle/meta/_journal.json", json.dumps({"entries": {"tag": "0000_init"}}))
    _w(e.repo / "drizzle/0000_init.sql", "CREATE TABLE t (id int, x int);")  # modified, so the gate looks at it
    probs = gates.migration_problems(e.ctx, e.base)
    assert len(probs) == 1 and "0000_init.sql is not listed" in probs[0]


def test_generated_snapshot_does_not_count_toward_the_diff_cap(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "drizzle/meta/0001_snapshot.json", "{\n" + '  "a": 1,\n' * 900 + "}\n")
    _w(e.repo / "drizzle/0001_gen.sql", "ALTER TABLE t ADD c int;")
    assert not any("diff too large" in p for p in gates.anticheat(e.ctx, e.base))
    _w(e.repo / "src/big.ts", "export const x = 1;\n" * 900)
    assert any("diff too large" in p for p in gates.anticheat(e.ctx, e.base))


def test_review_diff_drops_snapshot_json_only(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "drizzle/meta/0001_snapshot.json", "{}\n")
    _w(e.repo / "drizzle/0001_gen.sql", "ALTER TABLE t ADD c int;")
    _w(e.repo / "src/other.ts", "export const o = 2;\n")
    d = gates.review_diff(e.ctx, e.ctx.git.diff(e.base, unified=3))
    assert "0001_gen.sql" in d and "src/other.ts" in d and "snapshot.json" not in d


def test_resumed_run_without_migrations_key_detects_it(tmp_path):
    repo = tmp_path / "repo"
    _w(repo / "package.json", json.dumps({"devDependencies": {"drizzle-kit": "1"}}))
    _w(repo / "drizzle.config.ts", "export default { out: './drizzle' }")
    run = tmp_path / "run"
    _w(run / "state.json", json.dumps({"toolchain": {"test": "keep me", "lang": "node"}}))
    cfg = deep_merge(DEFAULTS, {"run": {"repo": str(repo), "run_dir": str(run)}})
    ctx = Ctx(cfg)
    assert ctx.tc["test"] == "keep me" and ctx.tc["migrations"][0]["out"] == "drizzle"
    assert Ctx(deep_merge(DEFAULTS, {"run": {"repo": str(repo), "run_dir": str(tmp_path / "fresh")}})).tc == {}


def test_pipeline_worker_gates_unjournaled_migrations(loop_env):  # noqa: F811
    from proofline import worker
    repo, ctx, t = loop_env.repo, loop_env.ctx, loop_env.t
    _w(repo / "drizzle/meta/_journal.json", json.dumps({"entries": []}))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "journal")
    base = ctx.git.head()
    ctx.tc["migrations"] = [{"dir": "", "config": "", "out": "drizzle", "journal": "drizzle/meta/_journal.json", "cmd": "echo gen"}]
    ctx.cfg["tasks"]["max_attempts"] = 1
    t.update(kind="remove", files=["calc.py"], new_files=[])
    sql = "FILE: drizzle/0001_hand.sql\n```\nALTER TABLE t ADD b int;\n```\n"
    loop_env.script([sql])
    assert worker._run(ctx, t, base, [], time.time() + 600) == "blocked"
    ev = loop_env.events("task.attempt_failed")
    assert [e["reason"] for e in ev] == ["migrations"] and "git rm drizzle/0001_hand.sql" in ev[0]["detail"][0]


def test_unjournaled_file_already_in_the_base_is_not_a_gate_problem(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "drizzle/0001_old.sql", "ALTER TABLE t ADD b int;")
    _git(e.repo, "add", "-A")
    _git(e.repo, "commit", "-qm", "old broken file")
    base = e.ctx.git.head()
    assert gates.migration_problems(e.ctx, base) == []
    assert gates.unjournaled_files(e.repo, e.ctx.tc["migrations"][0]) == ["drizzle/0001_old.sql"]
    _w(e.repo / "drizzle/0002_new.sql", "ALTER TABLE t ADD c int;")
    probs = gates.migration_problems(e.ctx, base)
    assert len(probs) == 1 and probs[0].startswith("drizzle/0002_new.sql is not listed")


def test_checks_line_lists_known_broken_unjournaled_files(tmp_path):
    from proofline.agent_context import checks_line
    e = _setup(tmp_path)
    e.ctx.tc.update(typecheck="", test="", test_one="")
    assert "Known broken" not in checks_line(e.ctx, "tests/test_x.py")
    _w(e.repo / "drizzle/0001_old.sql", "ALTER TABLE t ADD b int;")
    line = checks_line(e.ctx, "tests/test_x.py")
    assert (" Known broken (not in the journal, Drizzle never applies them): drizzle/0001_old.sql; if your task changes the "
            f'database, remove them with "git rm <path>" and run "{sys.executable} gen.py".') in line


def test_generator_errors_that_the_agent_can_cause_are_not_environment_problems():
    from proofline.gates import _generator_problem
    r = lambda out, code=1: SimpleNamespace(timed_out=False, code=code, out=out)  # noqa: E731
    for out in ("Error: Cannot find module './tables'", "error: file not found: src/db/schema.ts", "No such file or directory"):
        p = _generator_problem("gen", r(out))
        assert "environment problem" not in p and "may be asking about a rename" in p
    for res in (r("sh: gen: command not found"), r("", 127), r(" ERR_PNPM_NO_SCRIPT  Missing script: db:generate")):
        assert "environment problem" in _generator_problem("gen", res)


def test_only_snapshots_are_exempt_from_the_diff_cap(tmp_path):
    e = _setup(tmp_path)
    _w(e.repo / "drizzle/meta/0001_snapshot.json", "{\n" + '  "a": 1,\n' * 900 + "}\n")
    assert not any("diff too large" in p for p in gates.anticheat(e.ctx, e.base))
    for name in ("0002_big.sql", "helper.ts", "meta/notes.txt"):
        _w(e.repo / "drizzle" / name, "select 1;\n" * 900)
        assert any("diff too large" in p for p in gates.anticheat(e.ctx, e.base)), name
        (e.repo / "drizzle" / name).unlink()


def test_oneshot_prompt_carries_the_migration_rule():
    from proofline.spec import prompt
    assert "RULE-LINE" in prompt("oneshot", test_file="t.ts", framework="vitest", migrations="RULE-LINE\n")
    assert "$migrations" not in prompt("oneshot", test_file="t.ts", framework="vitest", migrations="")
