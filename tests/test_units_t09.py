from types import SimpleNamespace

from proofline import gates, worker


def _ctx(full: bool):
    return SimpleNamespace(
        state={"baseline": {"failing": []}, "requirements": [], "full_suite_runs": []},
        full_suite_now=lambda: full,
        git=SimpleNamespace(commit_all=lambda msg: "sha123", reset_to=lambda base: None),
        ev=SimpleNamespace(emit=lambda *a, **k: None),
    )


def _task():
    return {"id": "T09", "title": "x", "req_ids": ["R5"], "steps": "", "files": [], "new_files": [], "kind": "edit"}


def test_full_suite_check_duration_is_recorded(monkeypatch):
    ctx = _ctx(full=True)
    monkeypatch.setattr(worker, "localize", lambda ctx, t, kws: [])
    monkeypatch.setattr(worker, "write_test", lambda *a, **k: (["tests/test_x.py"], {}, {"output": ""}, "already"))
    monkeypatch.setattr(worker, "_finish", lambda ctx, t, status, note="", commit=None: status)
    monkeypatch.setattr(gates, "run_tests", lambda ctx, files=None: {"passed": 1, "failed": 0, "failing": []})
    monkeypatch.setattr(gates, "regressions", lambda *a: [])

    status = worker._run(ctx, _task(), "abc", [], 1e18)

    assert status == "already-satisfied"
    runs = ctx.state["full_suite_runs"]
    assert len(runs) == 1
    assert isinstance(runs[0], float)
    assert runs[0] >= 0


def test_task_level_run_records_nothing(monkeypatch):
    ctx = _ctx(full=False)
    monkeypatch.setattr(worker, "localize", lambda ctx, t, kws: [])
    monkeypatch.setattr(worker, "write_test", lambda *a, **k: (["tests/test_x.py"], {}, {"output": ""}, "already"))
    monkeypatch.setattr(worker, "_finish", lambda ctx, t, status, note="", commit=None: status)
    monkeypatch.setattr(gates, "run_tests", lambda ctx, files=None: {"passed": 1, "failed": 0, "failing": []})

    worker._run(ctx, _task(), "abc", [], 1e18)

    assert ctx.state["full_suite_runs"] == []
