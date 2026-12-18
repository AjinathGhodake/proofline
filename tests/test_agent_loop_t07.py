from types import SimpleNamespace

from proofline import agent, gates


class _Git:
    def name_status(self, base):
        return []


def _ctx(full):
    return SimpleNamespace(
        root=".", git=_Git(), state={"baseline": {"failing": []}, "stale_tests": []},
        tc={"test": "pytest -q"}, cfg={"exec": {"lint_blocking": False}},
        full_suite_now=lambda: full,
    )


def _tb():
    return SimpleNamespace(test_file="tests/test_feature.py", red_snapshot={}, red_seen=True, already_green=False)


def _stub(monkeypatch, calls):
    monkeypatch.setattr(gates, "syntax_errors", lambda ctx, changed: [])
    monkeypatch.setattr(gates, "run_made_tests", lambda ctx, t: [])
    monkeypatch.setattr(gates, "anticheat", lambda *a, **k: [])
    monkeypatch.setattr(gates, "migration_problems", lambda ctx, base: [])
    monkeypatch.setattr(gates, "hollow", lambda ctx, t, base: [])
    monkeypatch.setattr(gates, "new_type_errors", lambda ctx: [])
    monkeypatch.setattr(gates, "regressions", lambda baseline, full, stale: [])
    monkeypatch.setattr(gates, "summarize", lambda r: "ok")
    monkeypatch.setattr(gates, "lint", lambda ctx, changed: (True, ""))
    monkeypatch.setattr(agent, "_green", lambda r, failing: True)

    def run_tests(ctx, files=None):
        calls.append({"files": files, "recorded": list(ctx.state.get("full_suite_runs", []))})
        return {"output": ""}

    monkeypatch.setattr(gates, "run_tests", run_tests)


def test_full_suite_check_records_its_duration(monkeypatch):
    calls = []
    _stub(monkeypatch, calls)
    ctx = _ctx(full=True)
    g = agent.check_gates(ctx, {"id": "T1", "title": "x", "files": []}, "HEAD", _tb())
    assert g.ok and g.full_checked
    runs = ctx.state["full_suite_runs"]
    assert len(runs) == 1 and isinstance(runs[0], float) and runs[0] >= 0
    # nothing is appended before the full run finishes
    assert calls[-1]["files"] is None and calls[-1]["recorded"] == []


def test_task_level_run_records_nothing(monkeypatch):
    calls = []
    _stub(monkeypatch, calls)
    ctx = _ctx(full=False)
    g = agent.check_gates(ctx, {"id": "T1", "title": "x", "files": []}, "HEAD", _tb())
    assert g.ok and not g.full_checked
    assert ctx.state.get("full_suite_runs", []) == []
    assert [c["files"] for c in calls] == [["tests/test_feature.py"]]
