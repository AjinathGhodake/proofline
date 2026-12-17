from pathlib import Path

from proofline import memory, notes, pack
from proofline.config import DEFAULTS, deep_merge


def _cfg(tmp_path, **mem):
    return deep_merge(DEFAULTS, {"run": {"repo": str(tmp_path / "tankwise-repo")},
                                 "memory": {"dir": str(tmp_path / "mem"), **mem}})


def _run_notes(tmp_path, rows):
    d = tmp_path / "run"
    d.mkdir(exist_ok=True)
    d.joinpath("notes.md").write_text("".join(f"- [{n}] {t}\n" for n, t in rows))
    return d


def test_promote_only_repeated_notes(tmp_path):
    cfg = _cfg(tmp_path)
    run = _run_notes(tmp_path, [(2, "use vitest"), (1, "once")])
    assert memory.promote(cfg, run) == 1
    assert "use vitest" in memory.load(cfg) and "once" not in memory.load(cfg)


def test_promote_twice_raises_count_not_duplicates(tmp_path):
    cfg = _cfg(tmp_path)
    run = _run_notes(tmp_path, [(2, "use vitest")])
    memory.promote(cfg, run)
    memory.promote(cfg, run)
    assert (memory.path(cfg) / "notes.md").read_text() == "- [2] use vitest\n"


def test_prune_keeps_most_used(tmp_path):
    d = _run_notes(tmp_path, [(i, f"note {i}") for i in range(1, 71)])
    notes.prune(d, 60)
    lines = (d / "notes.md").read_text().splitlines()
    assert len(lines) == 60 and "- [1] note 1" not in lines and lines[0] == "- [11] note 11"


def test_prune_ties_drop_the_oldest_like_read(tmp_path):
    d = _run_notes(tmp_path, [(1, "old"), (1, "new")])
    notes.prune(d, 1)
    assert (d / "notes.md").read_text() == "- [1] new\n"


def test_memory_key_and_disabled(tmp_path):
    cfg = _cfg(tmp_path, key="tankwise")
    assert memory.path(cfg) == tmp_path / "mem" / "tankwise"
    memory.promote(cfg, _run_notes(tmp_path, [(2, "a lesson")]))
    assert (tmp_path / "mem" / "tankwise" / "notes.md").is_file()
    assert memory.path(_cfg(tmp_path)) == tmp_path / "mem" / "tankwise-repo"
    off = _cfg(tmp_path, enabled=False)
    assert memory.path(off) is None and memory.load(off) == "" and memory.promote(off, tmp_path / "run") == 0


def test_memory_survives_an_unwritable_dir(tmp_path):
    f = tmp_path / "afile"
    f.write_text("x")
    cfg = _cfg(tmp_path, dir=str(f))
    assert memory.load(cfg) == ""
    assert memory.promote(cfg, _run_notes(tmp_path, [(2, "a lesson")])) == 0


def test_pack_prefix_shows_project_memory(tmp_path):
    cfg = _cfg(tmp_path)
    memory.promote(cfg, _run_notes(tmp_path, [(2, "use vitest")]))

    class Ctx:
        root = tmp_path
        run_dir = tmp_path / "run"
    Ctx.cfg = cfg
    Ctx.state = {}
    Ctx.files = lambda self: []
    text = pack._prefix(Ctx(), 12000)
    assert "PROJECT MEMORY" in text and "use vitest" in text
    assert text.index("PROJECT MEMORY") < text.index("RUN NOTES")
