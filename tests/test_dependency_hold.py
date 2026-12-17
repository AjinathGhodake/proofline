import threading
import time
from types import SimpleNamespace

import pytest

from proofline import orchestrator, report
from proofline.orchestrator import _assign_ids, next_task, phase_tasks, split_task


def task(i, status="pending", dep_ids=None, **kw):
    t = {"id": i, "title": i, "status": status, "req_ids": ["R1"], "files": [], "new_files": [], "deps": [],
         "notes": ["failed: no endpoint"] if status == "blocked" else []}
    if dep_ids is not None:
        t["dep_ids"] = dep_ids
    t.update(kw)
    return t


@pytest.fixture
def ctx(tmp_path):
    events = []
    (tmp_path / "spec").mkdir()
    st = {"tasks": [], "crs": [], "requirements": [{"id": "R1", "text": "x", "acceptance": []}]}
    return SimpleNamespace(state=st, run_dir=tmp_path, lock=threading.RLock(), events=events,
                           cfg={"tasks": {"retry_blocked": 2, "max_minutes": 12, "max_tasks": 12},
                                "cr": {"wait_for_cr": False}},
                           save=lambda: None, beat=lambda *a: None, stop_new_at=lambda: time.time() + 3600,
                           ev=SimpleNamespace(emit=lambda k, **d: events.append((k, d))))


def kinds(ctx, k):
    return [d for e, d in ctx.events if e == k]


def test_dep_ids_assigned_from_positions(ctx, monkeypatch):
    ctx.state["tasks"] = [task(f"T0{i}", "passed") for i in range(1, 5)]
    batch = _assign_ids(ctx, [{"title": "a", "deps": []}, {"title": "b", "deps": [1]}, {"title": "c", "deps": [1, 2]}])
    assert [t["id"] for t in batch] == ["T05", "T06", "T07"]
    assert batch[2]["dep_ids"] == ["T05", "T06"] and batch[1]["dep_ids"] == ["T05"] and batch[0]["dep_ids"] == []
    # a split batch maps within itself (its deps are overwritten with ids)
    monkeypatch.setattr(orchestrator, "_plan", lambda *a, **k: [
        {"title": "p1", "req_ids": ["R1"], "files": [], "new_files": [], "deps": []},
        {"title": "p2", "req_ids": ["R1"], "files": [], "new_files": [], "deps": [1]}])
    blocked = task("T08", "blocked")
    ctx.state["tasks"] += batch + [blocked]
    ids = split_task(ctx, blocked)
    subs = [t for t in ctx.state["tasks"] if t["id"] in ids]
    assert subs[0]["dep_ids"] == [] and subs[1]["dep_ids"] == [ids[0]]


def test_cr_batch_maps_within_its_own_batch(ctx, monkeypatch):
    ctx.state.update(tasks=[task("T01", "passed", files=["a.py"])], req_version=1, req_history=[], stale_tests=[],
                     requirements=[{"id": "R1", "text": "x", "acceptance": []}, {"id": "R2", "text": "y", "acceptance": []}])
    ctx.root = ctx.run_dir
    monkeypatch.setattr(orchestrator, "diff_requirements", lambda *a: {"summary": "", "requirements": [
        {"id": "R1", "text": "x", "status": "removed", "acceptance": []},
        {"id": "R3", "text": "z", "status": "added", "acceptance": []}]})
    monkeypatch.setattr(orchestrator, "_plan", lambda *a, **k: [
        {"title": "n1", "req_ids": ["R3"], "files": [], "new_files": [], "deps": []},
        {"title": "n2", "req_ids": ["R3"], "files": [], "new_files": [], "deps": [1]}])
    orchestrator.apply_cr(ctx, {"key": "k", "source": "file", "text": "change", "arrived_at": time.time()})
    new = {t["title"]: t for t in ctx.state["tasks"] if t["id"] != "T01"}
    assert new["n2"]["dep_ids"] == [new["n1"]["id"]]  # not the remove task in front of them


def test_task_with_blocked_dep_is_held_not_attempted(ctx):
    ctx.state["tasks"] = [task("T01", "blocked", auto_retries=1), task("T02", dep_ids=["T01"]), task("T03", dep_ids=[])]
    t, waiting, held = next_task(ctx)
    assert t["id"] == "T03" and [h["id"] for h in held] == ["T02"] and not waiting
    assert ctx.state["tasks"][1]["held_by"] == ["T01"]
    next_task(ctx)
    assert kinds(ctx, "task.held") == [{"task": "T02", "waits_for": ["T01"]}]


def test_held_task_released_when_dep_passes(ctx):
    ctx.state["tasks"] = [task("T01", "blocked", auto_retries=1), task("T02", dep_ids=["T01"])]
    t, _, held = next_task(ctx)
    assert t is None and held
    ctx.state["tasks"][0]["status"] = "passed"
    t, _, held = next_task(ctx)
    assert t["id"] == "T02" and not held and "held_by" not in t


def test_held_while_dep_waits_for_its_retry(ctx):
    ctx.state["tasks"] = [task("T01", retries=1, retry_context="x"), task("T02", dep_ids=["T01"])]
    t, _, held = next_task(ctx)
    assert t["id"] == "T01" and [h["id"] for h in held] == ["T02"]


def test_dep_split_holds_until_children_pass(ctx):
    ctx.state["tasks"] = [task("T03", "blocked", split_from="T01"), task("T04", "passed", split_from="T01"),
                          task("T01", "superseded", superseded_by=["T03", "T04"]), task("T02", dep_ids=["T01"])]
    t, _, held = next_task(ctx)
    assert t is None and ctx.state["tasks"][3]["held_by"] == ["T01"]
    ctx.state["tasks"][0]["status"] = "passed"
    assert next_task(ctx)[0]["id"] == "T02"


def test_skipped_dep_releases(ctx):
    ctx.state["tasks"] = [task("T01", "skipped"), task("T02", dep_ids=["T01"])]
    assert next_task(ctx)[0]["id"] == "T02"


def test_must_foundation_retried_at_once(ctx):
    ctx.state["tasks"] = [task("T01", "blocked", priority="must", last_model="a/m"), task("T02", dep_ids=["T01"]),
                          task("T03", dep_ids=[])]
    t, _, held = next_task(ctx)
    f = ctx.state["tasks"][0]
    assert f["status"] == "pending" and f["auto_retries"] == 1 and f["start_after"] == "a/m"
    assert [h["id"] for h in held] == ["T02"] and t["id"] == "T01" and f["foundation_retry"] is True
    r = kinds(ctx, "task.retry")
    assert len(r) == 1 and r[0]["task"] == "T01" and r[0]["why"].startswith("foundation: ")


def test_promoted_must_foundation_retried(ctx):
    ctx.state["tasks"] = [task("T01", "blocked", priority="must", promoted_from="could"), task("T02", dep_ids=["T01"])]
    next_task(ctx)
    assert ctx.state["tasks"][0]["status"] == "pending"


def test_should_foundation_not_retried_early(ctx):
    ctx.state["tasks"] = [task("T01", "blocked", priority="should"), task("T02", dep_ids=["T01"]),
                          task("T03", dep_ids=[])]
    t, _, held = next_task(ctx)
    assert t["id"] == "T03" and ctx.state["tasks"][0]["status"] == "blocked" and not kinds(ctx, "task.retry")


def test_foundation_without_dependant_not_retried_early(ctx):
    ctx.state["tasks"] = [task("T01", "blocked", priority="must"), task("T03", dep_ids=[])]
    next_task(ctx)
    assert ctx.state["tasks"][0]["status"] == "blocked"


def test_cap_blocked_foundation_not_retried(ctx):
    ctx.state["tasks"] = [task("T01", "blocked", priority="must", blocked_reason="claude cap"),
                          task("T02", dep_ids=["T01"])]
    t, _, held = next_task(ctx)
    assert t is None and ctx.state["tasks"][0]["status"] == "blocked" and held


def run_loop(ctx, monkeypatch, outcomes):
    ran = []

    def fake_run(c, t):
        ran.append(t["id"])
        t["status"] = outcomes.get(t["id"], "passed")
        if t["status"] == "blocked":
            t["notes"].append("no endpoint")
        return t["status"]

    monkeypatch.setattr(orchestrator, "run_task", fake_run)
    monkeypatch.setattr(orchestrator, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(orchestrator, "journey_task", lambda c: False)
    monkeypatch.setattr(orchestrator, "index_update", lambda *a: None)
    monkeypatch.setattr(orchestrator, "requeue_blocked", lambda c: False)  # no time left for end-of-queue retries
    watcher = SimpleNamespace(drain=lambda: [], q=None)
    phase_tasks(ctx, watcher)
    return ran


def test_end_marks_held_blocked(ctx, monkeypatch):
    ctx.state["tasks"] = [task("T01", priority="should"), task("T02", dep_ids=["T01"]),
                          task("T03", dep_ids=["T02"]), task("T04", dep_ids=[])]
    ran = run_loop(ctx, monkeypatch, {"T01": "blocked"})
    assert ran == ["T01", "T04"]
    by = {t["id"]: t for t in ctx.state["tasks"]}
    for i, dep in (("T02", "T01"), ("T03", "T02")):
        assert by[i]["status"] == "blocked" and by[i]["blocked_reason"] == "dependency blocked"
        assert by[i]["notes"][-1] == f"not attempted: depends on blocked {dep}"
    (ctx.run_dir / "events.jsonl").write_text("")
    ctx.cfg["report"] = {"title": "t"}
    rep = report.build(ctx)
    assert rep["not_attempted"] == 2
    assert "Not attempted (dependency blocked): 2" in report.render_md(rep)


def test_must_foundation_retry_runs_in_loop(ctx, monkeypatch):
    ctx.state["tasks"] = [task("T01", priority="must"), task("T02", dep_ids=["T01"]), task("T03", dep_ids=[])]
    calls = {"T01": 0}
    ran = []

    def fake_run(c, t):
        ran.append(t["id"])
        if t["id"] == "T01":
            calls["T01"] += 1
            t["status"] = "blocked" if calls["T01"] == 1 else "passed"
            return t["status"]
        t["status"] = "passed"
        return "passed"

    monkeypatch.setattr(orchestrator, "run_task", fake_run)
    monkeypatch.setattr(orchestrator, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(orchestrator, "journey_task", lambda c: False)
    monkeypatch.setattr(orchestrator, "index_update", lambda *a: None)
    phase_tasks(ctx, SimpleNamespace(drain=lambda: [], q=None))
    assert ran.index("T01", 1) < ran.index("T02") and ran.count("T02") == 1
    assert all(t["status"] == "passed" for t in ctx.state["tasks"])
    assert ctx.state["tasks"][0]["auto_retries"] == 1 and "foundation_retry" not in ctx.state["tasks"][0]


def test_old_state_without_dep_ids_unchanged(ctx, monkeypatch):
    ctx.state["tasks"] = [task("T01", priority="must"), task("T02", deps=[1]), task("T03")]
    ran = run_loop(ctx, monkeypatch, {"T01": "blocked"})
    assert ran == ["T01", "T02", "T03"]
    assert not kinds(ctx, "task.held") and ctx.state["tasks"][0]["status"] == "blocked"
    assert "auto_retries" not in ctx.state["tasks"][0]


def test_foundation_retry_needs_time_left(ctx):
    ctx.stop_new_at = lambda: time.time() + 60  # less than half a task's minutes left
    ctx.state["tasks"] = [task("T01", "blocked", priority="must"), task("T02", dep_ids=["T01"])]
    next_task(ctx)
    assert ctx.state["tasks"][0]["status"] == "blocked" and not kinds(ctx, "task.retry")


def test_held_tasks_given_up_at_time_stop(ctx, monkeypatch):
    ctx.stop_new_at = lambda: time.time() - 1
    ctx.state["tasks"] = [task("T01", "blocked", priority="should"), task("T02", dep_ids=["T01"]),
                          task("T03", dep_ids=["T02"])]
    assert run_loop(ctx, monkeypatch, {}) == []
    by = {t["id"]: t for t in ctx.state["tasks"]}
    assert by["T02"]["blocked_reason"] == by["T03"]["blocked_reason"] == "dependency blocked"
    (ctx.run_dir / "events.jsonl").write_text("")
    ctx.cfg["report"] = {"title": "t"}
    assert report.build(ctx)["not_attempted"] == 2


def test_split_children_keep_the_parents_outside_deps(ctx, monkeypatch):
    from proofline.agent_context import exact_names
    monkeypatch.setattr(orchestrator, "_plan", lambda *a, **k: [
        {"title": "p1", "req_ids": ["R1"], "files": [], "new_files": [], "deps": []},
        {"title": "p2", "req_ids": ["R1"], "files": [], "new_files": [], "deps": [1]}])
    parent = task("T02", "blocked", dep_ids=["T01"], priority="must", promoted_from="could")
    ctx.state["tasks"] = [task("T01", "blocked", produces=["load_rows() in db.py"]), parent]
    a, b = split_task(ctx, parent)
    subs = {t["id"]: t for t in ctx.state["tasks"]}
    assert subs[a]["dep_ids"] == ["T01"] and subs[b]["dep_ids"] == ["T01", a]
    assert all(subs[i]["priority"] == "must" and subs[i]["promoted_from"] == "could" for i in (a, b))
    _, _, held = next_task(ctx)
    assert {h["id"] for h in held} == {a, b}
    assert all("load_rows() in db.py" in exact_names(ctx, subs[i]) for i in (a, b))


def test_human_retry_releases_dependency_blocked_tasks(ctx, monkeypatch):
    from proofline.orchestrator import apply_message
    ctx.state["tasks"] = [task("T01", "blocked"), task("T02", "blocked", dep_ids=["T01"], blocked_reason="dependency blocked"),
                          task("T03", "blocked", dep_ids=["T02"], blocked_reason="dependency blocked"),
                          task("T04", "blocked", dep_ids=["T09"], blocked_reason="dependency blocked")]
    r = {"kind": "task_command", "command": "retry", "targets": ["T01"], "guidance": "g", "read_as": "x",
         "confidence": "high", "fallback": False}
    monkeypatch.setattr(orchestrator.messages, "record", lambda *a, **k: None)
    apply_message(ctx, {"key": "k1", "source": "inbox", "text": "retry T01", "route": r})
    by = {t["id"]: t for t in ctx.state["tasks"]}
    assert [by[i]["status"] for i in ("T01", "T02", "T03", "T04")] == ["pending", "pending", "pending", "blocked"]
    assert "blocked_reason" not in by["T02"]
    t, _, held = next_task(ctx)
    assert t["id"] == "T01" and {h["id"] for h in held} == {"T02", "T03"}


def test_names_skip_a_removed_dependency(ctx):
    from proofline.agent_context import exact_names
    ctx.state["tasks"] = [task("T01", "superseded", produces=["old_name()"]),
                          task("T02", "superseded", produces=["split_name()"], superseded_by=["T03"])]
    assert exact_names(ctx, task("T05", dep_ids=["T01"])) == ""
    assert "split_name()" in exact_names(ctx, task("T05", dep_ids=["T02"]))


def _held(i, dep):
    return task(i, "blocked", [dep], blocked_reason="dependency blocked")


def test_release_follows_the_split():
    tasks = [task("T02", "superseded", superseded_by=["T13", "T14", "T15"]), task("T13", "passed"),
             task("T14", "passed"), task("T15", "blocked"), _held("T03", "T02"), _held("T04", "T03")]
    assert sorted(orchestrator.release_dependants(tasks, "T15")) == ["T03", "T04"]
    for t in tasks[-2:]:
        assert t["status"] == "pending" and "blocked_reason" not in t


def test_release_ignores_unrelated():
    tasks = [task("T02", "superseded", superseded_by=["T15"]), task("T15", "blocked"), _held("T05", "T01")]
    assert orchestrator.release_dependants(tasks, "T15") == []
    assert tasks[2]["status"] == "blocked"
