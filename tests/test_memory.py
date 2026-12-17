import re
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
    key = memory.path(_cfg(tmp_path)).name
    assert re.fullmatch(r"tankwise-repo-[0-9a-f]{8}", key) and key == memory.default_key(tmp_path / "tankwise-repo")
    other = deep_merge(_cfg(tmp_path), {"run": {"repo": str(tmp_path / "elsewhere" / "tankwise-repo")}})
    assert memory.path(other).name.startswith("tankwise-repo-") and memory.path(other) != memory.path(_cfg(tmp_path))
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


def test_corrupt_memory_file_reads_as_empty_and_pack_still_builds(tmp_path):
    cfg = _cfg(tmp_path)
    p = memory.path(cfg)
    p.mkdir(parents=True)
    (p / "notes.md").write_bytes(b"- [2] \xff\xfe broken\n")
    assert memory.load(cfg) == "" and memory.promote(cfg, _run_notes(tmp_path, [(2, "x")])) in (0, 1)

    class Ctx:
        root = tmp_path
        run_dir = tmp_path / "run"
        state = {}
        files = lambda self: []  # noqa: E731
    Ctx.cfg = cfg
    assert "PROJECT MEMORY" not in pack._prefix(Ctx(), 12000)


def test_small_budget_keeps_run_notes_with_memory_seeded(tmp_path):
    cfg = _cfg(tmp_path)
    memory.promote(cfg, _run_notes(tmp_path, [(2, f"memory lesson number {i} " + "x" * 200) for i in range(30)]))
    (tmp_path / "run" / "notes.md").unlink()
    (tmp_path / "README.md").write_text("docs " * 2000)
    notes.add(tmp_path / "run", "run note survives")

    class Ctx:
        root = tmp_path
        run_dir = tmp_path / "run"
        state = {}
        files = lambda self: []  # noqa: E731
    Ctx.cfg = cfg
    Ctx.cfg["context"] = {"docs_globs": ["README.md"]}
    text = pack._prefix(Ctx(), 2000)
    assert "PROJECT MEMORY" in text and "run note survives" in text


def test_phase_report_survives_a_promote_exception(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS

    from proofline import orchestrator

    def boom(*a, **k):
        raise RuntimeError("disk on fire")
    events = []
    monkeypatch.setattr(orchestrator.memory, "promote", boom)
    monkeypatch.setattr(orchestrator, "write_pack", lambda ctx, final: {"verdict": "ok", "tasks_done": 0, "tasks_total": 0})
    monkeypatch.setattr(orchestrator, "write_handover", lambda *a: None)
    monkeypatch.setattr(orchestrator.floor, "send_done", lambda *a: 0)
    ctx = NS(state={"tasks": [], "crs": []}, cfg={"run": {"push": False}}, run_dir=tmp_path,
             ev=NS(emit=lambda name, **kw: events.append(name)), root=tmp_path, save=lambda: None)
    ctx.git = type("G", (), {"__call__": lambda self, *a, **k: None, "clear_lock": lambda self: None,
                             "commit_all": lambda self, *a, **k: None, "head": lambda self: "abc"})()
    orchestrator.phase_report(ctx)
    assert "memory.error" in events and ctx.state["phase"] == "done"


def test_phase_report_promotes_once_per_run(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS

    from proofline import orchestrator
    calls = []
    monkeypatch.setattr(orchestrator.memory, "promote", lambda cfg, rd: calls.append(rd) or 1)
    monkeypatch.setattr(orchestrator, "write_pack", lambda ctx, final: {"verdict": "ok", "tasks_done": 0, "tasks_total": 0})
    monkeypatch.setattr(orchestrator, "write_handover", lambda *a: None)
    monkeypatch.setattr(orchestrator.floor, "send_done", lambda *a: 0)
    ctx = NS(state={"tasks": [], "crs": []}, cfg={"run": {"push": False}}, run_dir=tmp_path,
             ev=NS(emit=lambda name, **kw: None), root=tmp_path, save=lambda: None)
    ctx.git = type("G", (), {"__call__": lambda self, *a, **k: None, "clear_lock": lambda self: None,
                             "commit_all": lambda self, *a, **k: None, "head": lambda self: "abc"})()
    orchestrator.phase_report(ctx)
    orchestrator.phase_report(ctx)
    assert len(calls) == 1 and ctx.state["memory_promoted"] is True
