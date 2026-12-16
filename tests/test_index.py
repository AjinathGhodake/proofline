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
    assert (s.kind, s.start, s.end) == ("function", 1, 4)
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
