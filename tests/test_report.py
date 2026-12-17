from types import SimpleNamespace

from proofline import report


def _ctx(tmp_path, reqs, tasks, **st_extra):
    rd = tmp_path / "run"
    rd.mkdir(exist_ok=True)
    (rd / "events.jsonl").write_text("")
    st = {"tasks": tasks, "crs": [], "requirements": reqs, **st_extra}
    return SimpleNamespace(state=st, run_dir=rd, cfg={"report": {"title": "t"}}, root=tmp_path)


def _req(i, p):
    return {"id": i, "text": f"req {i}", "acceptance": [], "priority": p}


def _task(i, rid, status):
    return {"id": i, "title": i, "status": status, "req_ids": [rid]}


def _counts(tmp_path, **extra):
    reqs = [_req("R1", "must"), _req("R2", "must"), _req("R3", "could")]
    tasks = [_task("T1", "R1", "passed"), _task("T2", "R2", "blocked")]
    return report.build(_ctx(tmp_path, reqs, tasks, **extra))


def test_report_priorities_counts(tmp_path):
    p = _counts(tmp_path, priorities_confirmed=True)["priorities"]
    assert p["must"] == {"total": 2, "passed": 1}
    assert p["could"] == {"total": 1, "passed": 0}
    assert p["should"] == {"total": 0, "passed": 0} and p["confirmed"] is True


def test_report_md_priorities_section(tmp_path):
    md = report.render_md(_counts(tmp_path, priorities_confirmed=False))
    assert "## Priorities" in md and "MUST 1/2 delivered" in md and "COULD 0/1 delivered" in md
    assert "Priorities confirmed by a person: no" in md
    assert "Priorities" in report.render_html(_counts(tmp_path))


def test_old_run_without_priority_keys_still_reports(tmp_path):
    r = report.build(_ctx(tmp_path, [{"id": "R1", "text": "x"}], [_task("T1", "R1", "passed")]))
    assert r["priorities"]["should"] == {"total": 1, "passed": 1} and r["priorities"]["confirmed"] is False
    assert "Priorities confirmed by a person: no" in report.render_md(r)


def test_pack_includes_analysis(tmp_path):
    (tmp_path / "run" / "spec").mkdir(parents=True)
    (tmp_path / "run" / "spec" / "analysis.md").write_text("# Analysis\n")
    c = _ctx(tmp_path, [], [], toolchain={})
    report.write_pack(c)
    assert (tmp_path / "factory-logs" / "spec" / "analysis.md").read_text() == "# Analysis\n"


def test_run_test_corrections_reported_with_reason_only_when_done(tmp_path):
    fix = {"updated_run_tests": ["tests/test_a.py"], "done_summary": "T01's test expected the old rounding"}
    tasks = [_task("T1", "R1", "passed") | fix, _task("T2", "R1", "blocked") | {"updated_run_tests": ["tests/test_b.py"]}]
    r = report.build(_ctx(tmp_path, [_req("R1", "must")], tasks))
    assert r["tasks"][1]["updated_run_tests"] is None
    md = report.render_factory_md(r)
    assert "T1 corrected tests written earlier in this run: tests/test_a.py (reason given: T01's test expected the old rounding)" in md
    assert "tests/test_b.py" not in md
