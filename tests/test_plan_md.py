import subprocess
from pathlib import Path

import pytest

from proofline import orchestrator, spec, worker
from proofline.agent_context import opening_message
from proofline.config import DEFAULTS
from proofline.pack import build
from proofline.repo import list_files
from proofline.spec import order_by_priority, plan_md, plan_tasks


class Ev:
    def __init__(self):
        self.events = []

    def emit(self, kind, **kw):
        self.events.append((kind, kw))


class Ctx:
    def __init__(self, root, run_dir):
        self.root = Path(root)
        self.run_dir = Path(run_dir)
        self.cfg = {"exec": {}, "tasks": dict(DEFAULTS["tasks"]), "context": {"docs_globs": ["README.md"]}}
        self.tc = {"test": "pytest -q", "test_one": "pytest -q {files}", "lang": "python", "framework": "pytest"}
        self.state = {"requirements": [{"id": "R1", "text": "Subtract two numbers", "acceptance": ["3-1 is 2"],
                                        "priority": "must"}], "tasks": []}
        self.ev = Ev()
        self.index = None

    def files(self):
        return list_files(self.root)

    def save(self):
        pass


@pytest.fixture
def ctx(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    (r / "README.md").write_text("# Calc\n")
    (r / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    subprocess.run("git init -q && git add -A", shell=True, cwd=r, check=True)
    run = tmp_path / "run"
    run.mkdir()
    return Ctx(r, run)


def _plan(ctx, monkeypatch, tasks):
    monkeypatch.setattr(spec, "ask_json", lambda c, role, user, validate, tag, **kw: validate({"tasks": tasks}))
    return plan_tasks(ctx, ctx.state["requirements"], ["calc.py"], "calc.py: add", [], max_tasks=5)


def test_plan_tasks_keeps_interfaces_capped(ctx, monkeypatch):
    long = "x" * 500
    out = _plan(ctx, monkeypatch, [
        {"title": "A", "requirements": ["R1"], "files": ["calc.py"], "consumes": ["a", 3, None, long] + ["z"] * 10,
         "produces": ["subtract(a, b) in calc.py"] * 9},
        {"title": "B", "requirements": ["R1"], "files": ["calc.py"], "consumes": "not a list", "depends_on": [1]}])
    a = next(t for t in out if t["title"] == "A")
    b = next(t for t in out if t["title"] == "B")
    assert len(a["consumes"]) == 6 and all(isinstance(x, str) and len(x) <= 200 for x in a["consumes"])
    assert len(a["produces"]) == 6 and a["produces"][0] == "subtract(a, b) in calc.py"
    assert b["consumes"] == ["not a list"] and b["produces"] == []  # one string is split into names


def test_plan_md_sections():
    reqs = [{"id": "R1", "text": "t", "priority": "must"}, {"id": "R2", "text": "u", "priority": "could"}]
    tasks = [{"id": "T01", "title": "Add subtract", "req_ids": ["R1"], "files": ["calc.py"], "new_files": ["sub.py"],
              "test_file": "tests/test_sub.py", "deps": [], "dep_ids": [], "priority": "must", "steps": "do it",
              "consumes": [], "produces": ["subtract(a, b)"]},
             {"id": "T02", "title": "Show it", "req_ids": ["R2"], "files": [], "new_files": [], "test_file": "",
              "deps": [1], "dep_ids": ["T01"], "priority": "must", "promoted_from": "could", "steps": "x",
              "consumes": ["subtract(a, b)"], "produces": []}]
    md = plan_md(tasks, reqs)
    assert "### T01 [MUST]" in md and "### T02 [MUST]" in md and "promoted from could" in md
    assert "Consumes:" in md and "Produces:" in md and "subtract(a, b)" in md and "Depends on: T01" in md
    assert "calc.py" in md and "sub.py" in md and "tests/test_sub.py" in md and "do it" in md


def _t(**kw):
    return {"id": "T02", "title": "Use it", "steps": "wire it", "req_ids": ["R1"], "files": ["calc.py"],
            "new_files": [], "dep_ids": ["T01"], "consumes": ["subtract(a, b)"], "produces": ["negate(a)"], **kw}


def test_task_context_lists_exact_names(ctx):
    ctx.state["tasks"] = [{"id": "T01", "produces": ["subtract(a, b) in calc.py"]}]
    t = _t()
    pack = build(ctx, t, 12000)
    msg = opening_message(ctx, t, "tests/test_x.py")
    for text in (pack.text, msg):
        assert "USE THESE EXACT NAMES" in text
        assert "negate(a)" in text and "subtract(a, b) in calc.py" in text
    assert "USE THESE EXACT NAMES" not in pack.prefix  # the stable prefix stays the same for every task
    assert build(ctx, _t(produces=[], consumes=[], dep_ids=[]), 12000).prefix == pack.prefix


def test_old_tasks_without_interfaces(ctx):
    t = {"id": "T01", "title": "Old", "steps": "s", "req_ids": ["R1"], "files": ["calc.py"], "new_files": []}
    assert "USE THESE EXACT NAMES" not in build(ctx, t, 12000).text
    assert "USE THESE EXACT NAMES" not in opening_message(ctx, t, "tests/test_x.py")
    md = plan_md([dict(t, deps=[], dep_ids=[])], ctx.state["requirements"])
    assert "### T01" in md
    assert order_by_priority([{"title": "a", "files": [], "new_files": [], "deps": []}])[0].get("produces") is None


def test_interfaces_missing_event_is_non_blocking(ctx):
    (ctx.root / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef subtract(a, b):\n    return a - b\n")
    ctx.git = lambda *a, **k: subprocess.run(["git", *a], cwd=ctx.root, capture_output=True, text=True).stdout
    subprocess.run("git add -A && git -c user.name=t -c user.email=t@t commit -qm x", shell=True, cwd=ctx.root, check=True)
    sha = subprocess.run("git rev-parse HEAD", shell=True, cwd=ctx.root, capture_output=True, text=True).stdout.strip()
    ctx.state["current_task"] = None
    t = {"id": "T01", "started_at": 0, "produces": ["subtract(a, b) in calc.py", "function negate(a)", "POST /api/items"]}
    assert worker._finish(ctx, t, "passed", "ok", sha) == "passed"
    assert t["status"] == "passed"
    kinds = [k for k, _ in ctx.ev.events]
    assert "interfaces.missing" in kinds
    missing = dict(ctx.ev.events)["interfaces.missing"]
    assert missing["task"] == "T01" and missing["names"] == ["function negate(a)", "POST /api/items"]

    ctx.ev.events.clear()
    t2 = {"id": "T02", "started_at": 0, "produces": ["subtract(a, b)"]}
    worker._finish(ctx, t2, "passed", "ok", sha)
    assert "interfaces.missing" not in [k for k, _ in ctx.ev.events]


def test_plan_md_written_next_to_tasks_json(ctx):
    tasks = [{"id": "T01", "title": "A", "req_ids": ["R1"], "files": [], "new_files": [], "deps": [], "dep_ids": [],
              "steps": "s", "priority": "must"}]
    ctx.state["tasks"] = tasks
    (ctx.run_dir / "spec").mkdir()
    orchestrator._save_tasks(ctx, tasks)
    assert (ctx.run_dir / "spec" / "tasks.json").is_file()
    assert "### T01 [MUST]" in (ctx.run_dir / "spec" / "plan.md").read_text()


def test_plan_md_falls_back_to_requirement_priority():
    reqs = [{"id": "R1", "text": "t", "priority": "must"}]
    md = plan_md([{"id": "T01", "title": "J", "req_ids": ["R1"]}], reqs)
    assert "### T01 [MUST]" in md



def test_names_given_as_one_string_are_split(ctx, monkeypatch):
    out = _plan(ctx, monkeypatch, [{"title": "a", "files": ["calc.py"], "consumes": "load_rows() in db.py; add(a, b)",
                                    "produces": "subtract(a, b), negate(a)\nRow type"}])
    assert out[0]["consumes"] == ["load_rows() in db.py", "add(a, b)"]
    assert out[0]["produces"] == ["subtract(a, b)", "negate(a)", "Row type"]


DRIZZLE = {"dir": "", "config": "drizzle.config.ts", "out": "drizzle", "journal": "drizzle/meta/_journal.json",
           "cmd": "npx drizzle-kit generate"}


def test_plan_prompt_says_migrations_are_generated(ctx, monkeypatch):
    asked = []
    monkeypatch.setattr(spec, "ask_json", lambda c, role, user, validate, tag, **kw: asked.append(user) or validate(
        {"tasks": [{"title": "A", "requirements": ["R1"], "files": ["calc.py"]}]}))
    plan_tasks(ctx, ctx.state["requirements"], ["calc.py"], "calc.py: add", [], max_tasks=5)
    assert "MIGRATIONS ARE GENERATED" not in asked[0]
    ctx.tc["migrations"] = [DRIZZLE]
    plan_tasks(ctx, ctx.state["requirements"], ["calc.py"], "calc.py: add", [], max_tasks=5)
    assert 'DATABASE MIGRATIONS ARE GENERATED: "npx drizzle-kit generate" writes the migration files' in asked[1]
    assert "never by a migration file name or count" in asked[1]


def test_plan_drops_migration_file_names(ctx, monkeypatch):
    ctx.tc["migrations"] = [DRIZZLE]
    out = _plan(ctx, monkeypatch, [
        {"title": "A", "requirements": ["R1"], "files": ["calc.py"], "new_files": ["drizzle/0002_plan_cols.sql"],
         "steps": "Add columns and write drizzle/0002_plan_cols.sql, then 0003_more.sql."},
        {"title": "B", "requirements": ["R1"], "new_files": ["drizzle/0004_only.sql"], "steps": "Only a migration."}])
    assert out[0]["new_files"] == [] and out[0]["files"] == ["calc.py"]
    assert "0002_plan_cols" not in out[0]["steps"] and "0003_more" not in out[0]["steps"]
    assert "a generated migration" in out[0]["steps"]
    assert out[1]["files"] == ["drizzle.config.ts"] and out[1]["new_files"] == []


def test_plan_without_migrations_keeps_sql_names(ctx, monkeypatch):
    out = _plan(ctx, monkeypatch, [{"title": "A", "requirements": ["R1"], "files": ["calc.py"],
                                    "new_files": ["db/0002_x.sql"], "steps": "write db/0002_x.sql"}])
    assert out[0]["new_files"] == ["db/0002_x.sql"] and "db/0002_x.sql" in out[0]["steps"]
