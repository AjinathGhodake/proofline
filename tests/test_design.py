import subprocess
from pathlib import Path

import pytest

from proofline import design, orchestrator
from proofline.analysis import validate_analysis
from proofline.config import DEFAULTS
from proofline.design import design_md, make_design, validate_design
from proofline.orchestrator import phase_plan
from proofline.pack import build
from proofline.repo import list_files
from proofline.spec import Invalid


class Ev:
    def __init__(self):
        self.events = []

    def emit(self, kind, **kw):
        self.events.append((kind, kw))


class Ctx:
    def __init__(self, root: Path):
        self.root = root
        self.run_dir = root / "run"
        (self.run_dir / "spec").mkdir(parents=True)
        self.state = {"phase": "plan", "requirements": [{"id": "R1", "text": "Subtract", "acceptance": ["3-1 is 2"]}]}
        self.cfg = {"tasks": {"max_tasks": 5}}
        self.ev = Ev()
        self.index = None

    def files(self):
        return []

    def save(self):
        pass

    def beat(self, note=""):
        pass


def test_validate_design_caps():
    long = "x" * 900
    obj = {"decisions": [long] * 15, "data": [{"name": long, "shape": long}] * 15,
           "interfaces": [{"name": long, "kind": "endpoint", "signature": long, "file": long}] * 40,
           "conventions": [long] * 12}
    d = validate_design(obj)
    assert len(d["decisions"]) == 10 and len(d["data"]) == 10 and len(d["interfaces"]) == 25 and len(d["conventions"]) == 8
    assert all(len(s) <= 300 for s in d["decisions"] + d["conventions"])
    assert all(len(v) <= 300 for x in d["data"] + d["interfaces"] for v in x.values())
    assert validate_design({"interfaces": [{"name": "f", "kind": "bogus", "signature": "f()", "file": "a.py"}]})["interfaces"][0]["kind"] == "function"
    with pytest.raises(Invalid):
        validate_design("nope")
    with pytest.raises(Invalid):
        validate_design({})


def test_design_fallback_empty_on_invalid(tmp_path, monkeypatch):
    ctx = Ctx(tmp_path)

    def boom(*a, **k):
        raise Invalid("bad json")
    monkeypatch.setattr(design, "ask_json", boom)
    d = make_design(ctx, ctx.state["requirements"], "analysis")
    assert d == {"decisions": [], "data": [], "interfaces": [], "conventions": []}
    assert [k for k, _ in ctx.ev.events] == ["design.fallback"] and "bad json" in ctx.ev.events[0][1]["reason"]
    assert design_md(d) == ""


def test_design_md_sections():
    d = validate_design({"decisions": ["use sqlite"], "data": [{"name": "Order", "shape": "{id, total}"}],
                         "interfaces": [{"name": "GET /orders", "kind": "endpoint", "signature": "-> Order[]", "file": "api.py"}],
                         "conventions": ["snake_case"]})
    md = design_md(d)
    for h in ("## Decisions", "## Data", "## Interfaces", "## Conventions"):
        assert h in md
    assert "GET /orders" in md and "endpoint" in md and "api.py" in md and len(md) <= 6000
    assert len(design_md({"decisions": ["y" * 300] * 10, "data": [], "interfaces": [], "conventions": []})) <= 6000


@pytest.fixture
def repo_ctx(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    (r / "README.md").write_text("# Calc\n")
    (r / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (r / "stats.py").write_text("def mean(xs):\n    return sum(xs) / len(xs)\n")
    subprocess.run("git init -q && git add -A", shell=True, cwd=r, check=True)
    run = tmp_path / "run"
    run.mkdir()
    c = Ctx(r)
    c.run_dir = run
    c.cfg = {"exec": {}, "tasks": dict(DEFAULTS["tasks"]), "context": {"docs_globs": ["README.md"]}}
    c.files = lambda: list_files(r)
    return c


def test_design_in_pack_prefix_is_stable(repo_ctx):
    repo_ctx.state["design"] = validate_design({"interfaces": [{"name": "subtract", "kind": "function",
                                                                "signature": "subtract(a, b)", "file": "calc.py"}]})
    t1 = {"title": "A", "steps": "s", "req_ids": ["R1"], "files": ["calc.py"], "new_files": []}
    t2 = {"title": "B", "steps": "t", "req_ids": ["R1"], "files": ["stats.py"], "new_files": [], "guidance": ["x"]}
    a, b = build(repo_ctx, t1, 12000), build(repo_ctx, t2, 12000)
    assert a.prefix == b.prefix and "subtract(a, b)" in a.prefix and "## Interfaces" in a.prefix
    assert a.text.startswith(a.prefix) and len(a.text) // 4 <= 12000


def test_pack_without_design_is_unchanged(repo_ctx):
    t = {"title": "A", "steps": "s", "req_ids": ["R1"], "files": ["calc.py"], "new_files": []}
    assert "DESIGN" not in build(repo_ctx, t, 12000).prefix


def test_design_not_regenerated_on_resume(tmp_path, monkeypatch):
    ctx = Ctx(tmp_path)
    ctx.state["analysis"] = validate_analysis({"summary": "does stuff"})
    calls = []

    def fake(ctx_, role, user, validate, tag, **kw):
        calls.append((role, tag, user))
        return validate({"decisions": ["d"], "interfaces": [{"name": "subtract", "kind": "function", "signature": "subtract(a,b)", "file": "calc.py"}]})
    monkeypatch.setattr(design, "ask_json", fake)
    seen = []
    monkeypatch.setattr(orchestrator, "plan_tasks", lambda c, reqs, files, rmap, tests, extra="", **kw: seen.append(extra) or [])
    monkeypatch.setattr(orchestrator, "project_docs", lambda c: "docs")
    phase_plan(ctx, None)
    assert [(r, t) for r, t, _ in calls] == [("plan", "design")] and "does stuff" in calls[0][2] and "Subtract" in calls[0][2]
    assert (ctx.run_dir / "spec" / "design.md").read_text().startswith("# Design")
    assert "subtract(a,b)" in seen[0] and "DESIGN" in seen[0]
    assert [k for k, _ in ctx.ev.events if k == "design.done"] == ["design.done"]
    ctx.state["phase"] = "plan"
    phase_plan(ctx, None)
    assert len(calls) == 1 and "subtract(a,b)" in seen[1]


def test_old_state_without_design_and_past_plan_makes_no_call(tmp_path, monkeypatch):
    ctx = Ctx(tmp_path)
    ctx.state["phase"] = "tasks"
    monkeypatch.setattr(design, "ask_json", lambda *a, **k: pytest.fail("no call mid-run"))
    monkeypatch.setattr(orchestrator, "plan_tasks", lambda *a, **k: [])
    monkeypatch.setattr(orchestrator, "project_docs", lambda c: "docs")
    orchestrator._plan(ctx, [])  # a change request re-plans: no design call, no crash
    from proofline.agent_context import design_text
    assert design_text(ctx) == ""


def test_design_keeps_run_notes_with_big_docs(repo_ctx):
    from proofline import notes
    (repo_ctx.root / "README.md").write_text("doc line\n" * 20000)
    notes.add(repo_ctx.run_dir, "RUNNOTE-SURVIVES")
    repo_ctx.state["design"] = validate_design({"decisions": ["d" * 300] * 10, "conventions": ["c" * 300] * 8})
    t = {"title": "A", "steps": "s", "req_ids": ["R1"], "files": ["calc.py"], "new_files": []}
    p = build(repo_ctx, t, 4000)
    assert "RUNNOTE-SURVIVES" in p.prefix and p.prefix.startswith("DESIGN")


def test_make_design_one_call_and_overview(tmp_path):
    ctx = Ctx(tmp_path)
    ctx.cfg["models"] = {"max_tokens": 1000}
    calls = []

    class Rep:
        text, truncated, model = "not json", False, "m"

    class LLM:
        def chat(self, role, msgs, **kw):
            calls.append(msgs[-1]["content"])
            return Rep()

        def note_outcome(self, ok):
            pass
    ctx.llm = LLM()
    d = make_design(ctx, ctx.state["requirements"], "an", "calc.py: add")
    assert len(calls) == 1 and "calc.py: add" in calls[0] and "reuse" in calls[0].lower()
    assert d == design.empty() and ctx.ev.events[-1][0] == "design.fallback"


def test_no_empty_design_file_on_fallback(tmp_path, monkeypatch):
    ctx = Ctx(tmp_path)
    monkeypatch.setattr(design, "ask_json", lambda *a, **k: (_ for _ in ()).throw(Invalid("x")))
    monkeypatch.setattr(orchestrator, "plan_tasks", lambda *a, **k: [])
    monkeypatch.setattr(orchestrator, "project_docs", lambda c: "docs")
    phase_plan(ctx, None)
    assert ctx.state["design"] == design.empty() and not (ctx.run_dir / "spec" / "design.md").exists()


def test_small_budget_keeps_task_and_run_notes(repo_ctx):
    from proofline import notes
    (repo_ctx.root / "README.md").write_text("doc line\n" * 20000)
    notes.add(repo_ctx.run_dir, "RUNNOTE-SURVIVES")
    repo_ctx.state["design"] = validate_design({"decisions": ["d" * 300] * 10, "conventions": ["c" * 300] * 8,
                                                "interfaces": [{"name": "n" * 100, "kind": "function", "signature": "s" * 200, "file": "f.py"}] * 25})
    t = {"title": "UNIQUE-TASK-TITLE", "steps": "s", "req_ids": ["R1"], "files": ["calc.py"], "new_files": []}
    p = build(repo_ctx, t, 1000)
    assert "RUNNOTE-SURVIVES" in p.prefix and "UNIQUE-TASK-TITLE" in p.text and len(p.text) <= 4000



def test_design_lists_given_as_dicts_keyed_by_name():
    d = validate_design({"data": {"Loan": "id, amount", "Row": {"shape": "dict"}},
                         "interfaces": {"subtract": {"kind": "function", "signature": "subtract(a, b)", "file": "calc.py"},
                                        "GET /loans": "list loans"}})
    assert d["data"] == [{"name": "Loan", "shape": "id, amount"}, {"name": "Row", "shape": "dict"}]
    assert d["interfaces"][0] == {"name": "subtract", "kind": "function", "signature": "subtract(a, b)", "file": "calc.py"}
    assert d["interfaces"][1] == {"name": "GET /loans", "kind": "function", "signature": "list loans", "file": ""}
