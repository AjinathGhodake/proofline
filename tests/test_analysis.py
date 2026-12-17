import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from proofline import analysis, orchestrator
from proofline.analysis import analyse, analysis_md, facts_only, validate_analysis
from proofline.orchestrator import PHASES, phase_analysis, phase_baseline
from proofline.spec import Invalid


class Ev:
    def __init__(self):
        self.events = []

    def emit(self, kind, **kw):
        self.events.append((kind, kw))


class Ctx:
    def __init__(self, root: Path, files=("calc.py", "tests/test_calc.py")):
        self.root = root
        self.run_dir = root / "run"
        (self.run_dir / "spec").mkdir(parents=True)
        self.state = {"phase": "analysis"}
        self.cfg = {}
        self.ev = Ev()
        self.index = None
        self._files = list(files)
        self.llm_calls = 0

    def files(self):
        return self._files

    def save(self):
        pass

    def beat(self, note=""):
        pass


def test_validate_analysis_caps():
    long = "x" * 900
    obj = {"summary": long, "areas": [{"path": long, "role": long} for _ in range(20)],
           "reuse": [{"what": long, "where": long}] * 15, "risks": [long] * 12, "gaps": [long] * 12,
           "questions": [long] * 9}
    a = validate_analysis(obj)
    assert len(a["areas"]) == 12 and len(a["reuse"]) == 10 and len(a["risks"]) == 8
    assert len(a["gaps"]) == 8 and len(a["questions"]) == 5
    assert len(a["summary"]) <= 800
    assert all(len(v) <= 300 for ar in a["areas"] for v in ar.values())
    assert all(len(s) <= 300 for s in a["risks"] + a["gaps"] + a["questions"])
    with pytest.raises(Invalid):
        validate_analysis("not an object")
    with pytest.raises(Invalid):
        validate_analysis({})


def test_analyse_falls_back_on_invalid(tmp_path, monkeypatch):
    ctx = Ctx(tmp_path)

    def boom(*a, **k):
        raise Invalid("bad json")
    monkeypatch.setattr(analysis, "ask_json", boom)
    a = analyse(ctx, "brief", "overview")
    assert set(a) == set(facts_only(ctx))
    assert a["summary"].startswith("Facts only")
    assert [k for k, _ in ctx.ev.events] == ["analysis.fallback"]
    assert "bad json" in ctx.ev.events[0][1]["reason"]


def test_facts_only_never_calls_llm(tmp_path):
    ctx = Ctx(tmp_path)  # no llm attribute at all
    a = facts_only(ctx)
    assert a["summary"].startswith("Facts only") and "1 test" in a["summary"]
    assert a["questions"] == []


def test_analysis_md_sections():
    a = validate_analysis({"summary": "s", "areas": [{"path": "a.py", "role": "r"}] * 12,
                           "reuse": [{"what": "w", "where": "x.py"}] * 10, "risks": ["r"] * 8,
                           "gaps": ["g"] * 8, "questions": ["q"] * 5})
    md = analysis_md(a)
    for h in ("## Summary", "## Areas", "## Reuse", "## Risks", "## Gaps", "## Open questions"):
        assert h in md
    assert len(md) <= 6000
    big = {"summary": "s" * 800, "areas": [{"path": "p" * 300, "role": "r" * 300}] * 12,
           "reuse": [{"what": "w" * 300, "where": "x" * 300}] * 10, "risks": ["r" * 300] * 8,
           "gaps": ["g" * 300] * 8, "questions": ["q" * 300] * 5}
    assert len(analysis_md(big)) <= 6000


def test_phase_order(tmp_path, monkeypatch):
    names = list(PHASES)
    assert names.index("analysis") == names.index("baseline") + 1 == names.index("spec") - 1
    ctx = Ctx(tmp_path)
    ctx.state = {"phase": "baseline", "limitations": []}
    ctx.cfg = {"exec": {"install_timeout_s": 1}}
    ctx.tc = {}
    monkeypatch.setattr(orchestrator, "detect", lambda root, cfg: {"test": "", "lang": "py"})
    monkeypatch.setattr(orchestrator, "ensure_container", lambda c: None)
    monkeypatch.setattr(orchestrator, "index_build", lambda c: None)
    monkeypatch.setattr(orchestrator.gates, "run_tests", lambda c: {"code": 0, "parsed": True, "output": ""})
    monkeypatch.setattr(orchestrator.gates, "type_errors", lambda c: None)
    monkeypatch.setattr(orchestrator.gates, "summarize", lambda r: "ok")
    phase_baseline(ctx, None)
    assert ctx.state["phase"] == "analysis"


def test_phase_analysis_writes_file_and_skips_on_resume(tmp_path, monkeypatch):
    ctx = Ctx(tmp_path)
    (ctx.run_dir / "spec" / "brief.md").write_text("add a thing", encoding="utf-8")
    calls = []

    def fake(ctx_, role, user, validate, tag, **kw):
        calls.append((role, tag))
        return validate({"summary": "does stuff", "areas": [{"path": "calc.py", "role": "maths"}],
                         "reuse": [], "risks": ["r"], "gaps": [], "questions": ["q?"]})
    monkeypatch.setattr(analysis, "ask_json", fake)
    monkeypatch.setattr(orchestrator, "project_docs", lambda c: "docs")
    phase_analysis(ctx, None)
    assert calls == [("plan", "analysis")]
    assert (ctx.run_dir / "spec" / "analysis.md").read_text().startswith("# Analysis")
    assert ctx.state["phase"] == "spec" and ctx.state["analysis"]["summary"] == "does stuff"
    done = [kw for k, kw in ctx.ev.events if k == "analysis.done"]
    assert done == [{"areas": 1, "risks": 1, "questions": 1}]
    assert "ANALYSIS OF THE EXISTING SYSTEM" in orchestrator._overview(ctx)
    ctx.state["phase"] = "analysis"
    phase_analysis(ctx, None)
    assert len(calls) == 1 and ctx.state["phase"] == "spec"


def test_analyse_falls_back_on_any_exception(tmp_path, monkeypatch):
    ctx = Ctx(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("kaboom")
    monkeypatch.setattr(analysis, "ask_json", boom)
    a = analyse(ctx, "brief", "overview")
    assert a["summary"].startswith("Facts only")
    assert ctx.ev.events[0][0] == "analysis.fallback"
    assert ctx.ev.events[0][1]["reason"] == "RuntimeError: kaboom"


def test_analysis_prompt_has_no_duplicate_test_list():
    from proofline.spec import prompt
    assert "TEST FILES" not in prompt("analysis", brief="b", overview="o")


def test_plan_prompt_gets_analysis(tmp_path, monkeypatch):
    ctx = Ctx(tmp_path)
    ctx.cfg = {"tasks": {"max_tasks": 5}}
    seen = {}

    def fake_plan(ctx_, reqs, files, rmap, tests, extra="", **kw):
        seen["extra"] = extra
        return []
    monkeypatch.setattr(orchestrator, "plan_tasks", fake_plan)
    monkeypatch.setattr(orchestrator, "project_docs", lambda c: "docs")
    orchestrator._plan(ctx, [])
    assert "ANALYSIS OF THE EXISTING SYSTEM" not in seen["extra"]
    ctx.state["analysis"] = validate_analysis({"summary": "does stuff"})
    orchestrator._plan(ctx, [])
    assert "ANALYSIS OF THE EXISTING SYSTEM" in seen["extra"] and "does stuff" in seen["extra"]
