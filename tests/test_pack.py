import subprocess
from pathlib import Path

import pytest

from proofline import notes
from proofline.config import DEFAULTS
from proofline.index import build as build_index
from proofline.pack import build
from proofline.repo import list_files


class Ctx:
    def __init__(self, root, run_dir):
        self.root = Path(root)
        self.run_dir = Path(run_dir)
        self.cfg = {"exec": {}, "tasks": dict(DEFAULTS["tasks"]), "context": {"docs_globs": ["README.md"]}}
        self.state = {"requirements": [{"id": "R1", "text": "Subtract two numbers", "acceptance": ["3-1 is 2"]}]}
        self.index = None

    def files(self):
        return list_files(self.root)


def _w(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture
def ctx(tmp_path):
    r = tmp_path / "repo"
    _w(r, "README.md", "# Calc\nA small calculator.\n")
    _w(r, "calc.py", "def add(a, b):\n    return a + b\n")
    _w(r, "stats.py", "def mean(xs):\n    return sum(xs) / len(xs)\n")
    _w(r, "huge.py", "x = 1\n" * 14000)
    _w(r, "tests/test_calc.py", "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    subprocess.run("git init -q && git add -A", shell=True, cwd=r, check=True)
    c = Ctx(r, tmp_path / "run")
    c.run_dir.mkdir()
    c.index = build_index(r, c.files())
    return c


def _task(**kw):
    return {"title": "Add subtract", "steps": "write subtract", "req_ids": ["R1"], "files": ["calc.py"], "new_files": [], **kw}


def test_prefix_is_identical_across_tasks_and_pack_fits(ctx):
    notes.add(ctx.run_dir, "run tests with pytest -q")
    a = build(ctx, _task(), 12000)
    b = build(ctx, _task(title="Mean of a list", steps="fix mean", files=["stats.py"], guidance=["be brief"]), 12000)
    assert a.prefix == b.prefix and a.prefix.startswith("PROJECT DOCS:") and "run tests with pytest -q" in a.prefix
    assert a.text.startswith(a.prefix) and b.text.startswith(b.prefix)
    assert a.text != b.text and "def mean" in b.text and "def add" in a.text
    assert a.fits and a.files == ["calc.py"] and len(a.text) // 4 <= 12000
    assert "tests/test_calc.py" in a.text and "CODE INDEX" in a.text


def test_pack_works_without_index(ctx):
    ctx.index = None
    p = build(ctx, _task(), 12000)
    assert p.fits and "CODE INDEX" not in p.text and "def add" in p.text


def test_prefix_changes_only_when_notes_change(ctx):
    before = build(ctx, _task(), 12000).prefix
    assert build(ctx, _task(files=["stats.py"]), 12000).prefix == before
    notes.add(ctx.run_dir, "use python -m pytest")
    assert build(ctx, _task(), 12000).prefix != before


def test_big_target_does_not_fit(ctx):
    p = build(ctx, _task(files=["huge.py"]), 12000)
    assert p.fits is False and len(p.text) // 4 <= 12000


def test_more_than_three_new_files_does_not_fit(ctx):
    assert build(ctx, _task(new_files=["a.py", "b.py", "c.py", "d.py"]), 12000).fits is False
    assert build(ctx, _task(new_files=["a.py", "b.py", "c.py"]), 12000).fits is True


def test_notes_dedupe_and_cap(tmp_path):
    notes.add(tmp_path, "Use  pytest -q")
    notes.add(tmp_path, "use pytest -q")
    assert (tmp_path / "notes.md").read_text().count("\n") == 1
    assert notes.read(tmp_path) == "- Use pytest -q"
    for i in range(300):
        notes.add(tmp_path, f"note number {i} " + "word " * 10)
    notes.add(tmp_path, "use pytest -q")
    out = notes.read(tmp_path, 1500)
    assert len(out) // 4 <= 1500 and "Use pytest -q" in out and "note number 0 " not in out


def test_resume_rebuilds_a_stale_index(tmp_path):
    from proofline.config import deep_merge
    from proofline.orchestrator import Ctx as RealCtx
    r = tmp_path / "repo"
    _w(r, "a.py", "def one():\n    pass\n")
    subprocess.run("git init -q && git add -A", shell=True, cwd=r, check=True)
    cfg = deep_merge(DEFAULTS, {"run": {"repo": str(r), "run_dir": str(tmp_path / "run")}})
    first = RealCtx(cfg)
    assert first.index is None  # fresh run: the baseline phase builds it
    first.state.update(phase="spec", baseline={"passed": 1})
    first.save()
    _w(r, "a.py", "def two():\n    pass\n")
    subprocess.run("git add -A", shell=True, cwd=r, check=True)
    (tmp_path / "run" / "index.json").write_text('{"version": 1, "files": {"a.py": {"symbols": [["one", "function", 1, 2]], "imports": [], "ids": [], "terms": {}}}}')
    again = RealCtx(cfg)
    assert [s.name for s in again.index.symbols("a.py")] == ["two"]


def test_ceiling_holds_for_oversized_task_pieces(ctx):
    big = "x " * 60000
    t = _task(steps=big, guidance=[big], retry_context=big,
              history=[{"attempt_no": i, "steps": 3, "changed": ["calc.py"] * 500, "ended": big} for i in range(50)])
    ctx.state["guidance_all"] = [big]
    ctx.state["answers"] = [big]
    ctx.state["requirements"][0]["acceptance"] = [big]
    p = build(ctx, t, 12000)
    assert len(p.text) // 4 <= 12000
    assert p.prefix == build(ctx, _task(), 12000).prefix and p.text.startswith(p.prefix)
    assert "def add" in p.text  # the target file still made it in


def test_small_budget_with_large_docs(ctx):
    _w(ctx.root, "README.md", "doc line\n" * 20000)
    for i in range(200):
        notes.add(ctx.run_dir, f"note {i} " + "word " * 20)
    a, b = build(ctx, _task(), 2000), build(ctx, _task(files=["stats.py"], steps="y " * 9000), 2000)
    assert len(a.text) // 4 <= 2000 and len(b.text) // 4 <= 2000
    assert a.prefix == b.prefix and len(a.prefix) // 4 <= 2000


def test_long_steps_do_not_cut_off_the_requirements(ctx):
    p = build(ctx, _task(steps="step " * 20000), 12000)
    assert "REQUIREMENTS AND ACCEPTANCE:" in p.text and "3-1 is 2" in p.text
    assert len(p.text) // 4 <= 12000


def test_one_long_note_cannot_wipe_the_others(tmp_path):
    notes.add(tmp_path, "use pytest -q")
    notes.add(tmp_path, "x" * 7000)
    out = notes.read(tmp_path, 1500)
    assert "- use pytest -q" in out
    assert max(len(ln) for ln in (tmp_path / "notes.md").read_text().splitlines()) <= notes.NOTE_MAX + 10



def test_names_cannot_push_out_the_requirements(ctx):
    ctx.state["tasks"] = [{"id": "T01", "produces": ["n" * 200] * 6}]
    t = _task(title="t" * 400, steps="s " * 2000, new_files=["a" * 300 + ".py", "b" * 300 + ".py"], dep_ids=["T01"], produces=["p" * 200] * 6,
              consumes=["c" * 200] * 6)
    p = build(ctx, t, 2000)
    assert "3-1 is 2" in p.text and "USE THESE EXACT NAMES" in p.text


def test_scout_brief_reaches_the_pack(ctx):
    t = _task(scout_brief="calc.py:1 add; put subtract below it")
    p = build(ctx, t, 4000)
    assert "WHAT A SCOUT FOUND" in p.text and "put subtract below it" in p.text
    assert "WHAT A SCOUT FOUND" not in build(ctx, _task(), 4000).text
