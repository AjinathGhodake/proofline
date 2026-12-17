from pathlib import Path

import pytest

from proofline.index import Index, build
from proofline.repo import repo_map
from proofline.toolchain import is_test_path


def _w(root, rel, text="", mode="w"):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text) if mode == "w" else p.write_bytes(text)


@pytest.fixture
def repo(tmp_path):
    _w(tmp_path, "src/calc.py", "def add(a, b):\n    return a + b\n\n\nclass Acc:\n    pass\n")
    _w(tmp_path, "src/app.ts", "import {add} from './calc2'\nexport function total(items) {\n  return add(1, 2)\n}\n")
    _w(tmp_path, "src/calc2.ts", "export function add(a, b) { return a + b }\n")
    _w(tmp_path, "tests/test_calc.py", "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    _w(tmp_path, "bundle.min.js", "function minified(){}" + "x" * 300_000)
    _w(tmp_path, "blob.bin", b"\xff\xfe\x00\x80 function nope(", mode="wb")
    files = ["src/calc.py", "src/app.ts", "src/calc2.ts", "tests/test_calc.py", "bundle.min.js", "blob.bin"]
    return tmp_path, files


def test_symbols_imports_tests_search(repo):
    root, files = repo
    idx = build(root, files)
    assert [s.name for s in idx.symbols("src/calc.py")] == ["add", "Acc"]
    s = idx.symbols("src/calc.py")[0]
    assert (s.kind, s.start, s.end) == ("function", 1, 2)  # trailing blank lines are not part of it
    assert "src/app.ts" in idx.importers("src/calc2.ts")
    assert idx.imports("src/app.ts") == ["src/calc2.ts"]
    assert idx.importers("src/calc.py") == ["tests/test_calc.py"]
    assert idx.tests_for("src/calc.py") == ["tests/test_calc.py"]
    assert idx.search("total amount")[0][0] == "src/app.ts"
    assert set(idx.references("add")) >= {"src/calc.py", "src/app.ts", "tests/test_calc.py"}


def test_big_and_undecodable_files_are_skipped(repo):
    root, files = repo
    idx = build(root, files)
    assert idx.symbols("bundle.min.js") == [] and idx.symbols("blob.bin") == []
    assert "minified" not in idx.references("minified") and idx.references("nope") == []


def test_update_save_load_and_delete(repo, tmp_path):
    root, files = repo
    idx = build(root, files)
    _w(root, "src/calc.py", "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n")
    idx.update(root, ["src/calc.py"])
    assert [s.name for s in idx.symbols("src/calc.py")] == ["add", "sub"]
    assert "sub" in [t for t, _ in idx.search("sub")] or idx.search("sub")[0][0] == "src/calc.py"
    out = tmp_path / "run" / "index.json"
    out.parent.mkdir()
    idx.save(out)
    again = Index.load(out)
    assert [s.name for s in again.symbols("src/calc.py")] == ["add", "sub"]
    assert again.search("total amount") == idx.search("total amount")
    (root / "src/calc2.ts").unlink()
    again.update(root, ["src/calc2.ts"])
    assert again.importers("src/calc2.ts") == [] and again.imports("src/app.ts") == []


def test_repo_map_uses_index_and_matches_plain(repo):
    root, _ = repo
    files = ["src/calc.py", "src/app.ts", "src/calc2.ts", "tests/test_calc.py"]
    idx = build(root, files)
    plain = repo_map(root, files, is_test_path, 5000)
    assert repo_map(root, files, is_test_path, 5000, index=idx) == plain
    assert "src/app.ts: total" in plain


def test_orchestrator_refreshes_after_commit_and_never_raises(repo, tmp_path):
    import subprocess
    from types import SimpleNamespace
    from proofline import orchestrator as o
    from proofline.repo import Git
    root, _ = repo
    (root / "bundle.min.js").unlink()
    (root / "blob.bin").unlink()
    subprocess.run("git init -q && git add -A && git -c user.name=a -c user.email=a@b commit -qm base", shell=True, cwd=root, check=True)
    run = tmp_path / "run"
    run.mkdir()
    events = []
    ctx = SimpleNamespace(root=root, run_dir=run, git=Git(root), index=None, files=lambda: o.list_files(root),
                          ev=SimpleNamespace(emit=lambda k, **d: events.append(k)))
    o.index_build(ctx)
    assert (run / "index.json").exists() and ctx.index.symbols("src/calc.py")
    base = ctx.git.head()
    (root / "src/calc.py").write_text("def mul(a, b):\n    return a * b\n")
    (root / "src/calc2.ts").unlink()
    subprocess.run("git add -A && git -c user.name=a -c user.email=a@b commit -qm t", shell=True, cwd=root, check=True)
    o.index_update(ctx, {"base": base})
    assert [s.name for s in ctx.index.symbols("src/calc.py")] == ["mul"] and "src/calc2.ts" not in ctx.index
    o.index_update(ctx, {})  # no "base": the error is logged and the index dropped, nothing raised
    assert ctx.index is None and "index.error" in events


def test_one_bad_file_is_skipped_not_fatal(repo, monkeypatch):
    import proofline.index as index_mod
    root, files = repo
    real = index_mod._parse_symbols

    def flaky(text, suffix):
        if "class Acc" in text:
            raise RuntimeError("boom")
        return real(text, suffix)

    monkeypatch.setattr(index_mod, "_parse_symbols", flaky)
    idx = build(root, files)
    assert idx.symbols("src/calc.py") == [] and "src/calc.py" not in idx
    assert [s.name for s in idx.symbols("src/calc2.ts")] == ["add"]


def test_resume_rebuilds_the_index_from_the_reset_tree(tmp_path):
    """A crash mid-task leaves half-made edits: Ctx() indexes them, so the resume must index the base tree again."""
    import json
    import time
    from types import SimpleNamespace
    from proofline import orchestrator as o
    from proofline.config import DEFAULTS, deep_merge
    from tests.test_agent_loop import _git
    root, run = tmp_path / "repo", tmp_path / "run"
    _w(root, "calc.py", "def add(a, b):\n    return a + b\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    base = _git(root, "rev-parse", "HEAD").strip()
    _w(root, "calc.py", "def add(a, b):\n    return a + b\n\n\ndef half_done(a):\n    return a\n")  # the abandoned edits
    _w(root, "scratch.py", "def abandoned():\n    pass\n")
    t = {"id": "T01", "title": "t", "status": "running", "base": base, "files": ["calc.py"], "notes": []}
    run.mkdir()
    (run / "state.json").write_text(json.dumps({"phase": "tasks", "baseline": {"failing": []}, "tasks": [t],
                                                "crs": [], "cr_pending": [], "last_green_sha": base}))
    ctx = o.Ctx(deep_merge(DEFAULTS, {"run": {"repo": str(root), "run_dir": str(run)}}))
    ctx.ev.quiet = True
    assert "half_done" in [s.name for s in ctx.index.symbols("calc.py")]  # what Ctx() saw before the reset
    ctx.stop_new_at = lambda: time.time() - 1
    o.phase_tasks(ctx, SimpleNamespace(drain=lambda: [], q=None))
    assert ctx.state["tasks"][0]["status"] == "pending"
    assert [s.name for s in ctx.index.symbols("calc.py")] == ["add"] and "scratch.py" not in ctx.index


def test_definitions(tmp_path):
    _w(tmp_path, "a.ts", "export function dup() {\n  return 1;\n}\n\nexport function dup(a) {\n  return a;\n}\n")
    _w(tmp_path, "b.ts", "export function other() {\n  return 1;\n}\n")
    idx = build(tmp_path, ["a.ts", "b.ts"])
    assert [(p, s.start, s.end) for p, s in idx.definitions("dup")] == [("a.ts", 1, 3), ("a.ts", 5, 7)]
    assert idx.definitions("nope") == []


SERVICE_TS = """import { Injectable } from '@nestjs/common';

@Injectable()
export class TankService {
  constructor(private readonly repo: Repo) {}

  async generateTankPlan(input: PlanInput): Promise<Plan> {
    if (input.size > 3) {
      return this.repo.plan(input);
    }
    return { id: 'x' };
  }

  @Get()
  public list(
    limit: number,
  ): Plan[] {
    for (const p of this.repo.all()) {
      console.log(p);
    }
    return [];
  }
}

export interface PlanInput {
  size: number;
}

export type Plan = { id: string };

export enum Shape { Round, Square }

export const handler: Handler = async (event) => {
  return 1;
};

"""


def test_ts_symbols_cover_methods_interfaces_types_and_typed_consts():
    from proofline.index import _parse_symbols
    got = {s.name: (s.kind, s.start, s.end) for s in _parse_symbols(SERVICE_TS, ".ts")}
    assert got["TankService"] == ("class", 4, 23)
    assert got["generateTankPlan"] == ("method", 7, 12)
    assert got["list"] == ("method", 15, 22)  # ends at its own "}", not the class's, and not at the decorator above it
    assert got["PlanInput"] == ("interface", 25, 27)
    assert got["Plan"] == ("type", 29, 29)
    assert got["Shape"] == ("enum", 31, 31)
    assert got["handler"] == ("const", 33, 35)  # the last symbol stops at its end, not at EOF's blank lines
    assert not {"if", "for", "constructor", "log", "plan", "all"} & set(got)


def test_symbol_ranges_end_before_the_next_top_level_declaration():
    from proofline.index import _parse_symbols
    src = ("export function a() {\n  return 1;\n}\n\nconst table = { x: 1 };\n\n"
           "export function b() {\n  return 2;\n}\nlet n = 3;\n")
    got = {s.name: (s.start, s.end) for s in _parse_symbols(src, ".ts")}
    assert got == {"a": (1, 3), "b": (7, 9)}
    py = "def add(a, b):\n    return a + b\n\n\n@dec\ndef sub(a, b):\n    return a - b\n"
    assert [(s.name, s.start, s.end) for s in _parse_symbols(py, ".py")] == [("add", 1, 2), ("sub", 6, 7)]


def test_arrow_typed_property_is_a_method_and_ends_the_one_before():
    from proofline.index import _parse_symbols
    src = ("export class Form {\n  reset() {\n    return 1;\n  }\n"
           "  onChange: (e: Event) => void = (e) => {\n    this.reset();\n  };\n}\n")
    got = {s.name: (s.kind, s.start, s.end) for s in _parse_symbols(src, ".ts")}
    assert got["reset"] == ("method", 2, 4) and got["onChange"] == ("method", 5, 7)


def test_symbol_names_list_top_level_symbols_before_methods(tmp_path):
    body = "".join(f"  m{i}() {{\n    return {i};\n  }}\n" for i in range(30))
    _w(tmp_path, "s.ts", "export class Big {\n" + body + "}\nexport interface Opts {\n  a: number;\n}\n"
       "export function helper() {\n  return 1;\n}\n")
    idx = build(tmp_path, ["s.ts"])
    names = idx.symbol_names("s.ts")
    assert len(names) == 25 and names[:3] == ["Big", "Opts", "helper"] and names[3] == "m0"
    assert [s.name for s in idx.symbols_top_first("s.ts")][:4] == ["Big", "Opts", "helper", "m0"]
