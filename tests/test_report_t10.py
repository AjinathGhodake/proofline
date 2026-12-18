from pathlib import Path
from types import SimpleNamespace

from proofline import report


def _ctx(tmp_path: Path, runs: list[float]):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "events.jsonl").write_text("", encoding="utf-8")
    state = {"full_suite_runs": runs}
    return SimpleNamespace(state=state, cfg={"report": {"title": "Demo"}}, run_dir=str(run_dir), root=str(tmp_path))


def test_build_reads_full_suite_runs_from_state(tmp_path):
    r = report.build(_ctx(tmp_path, [60.0, 90.0]))
    assert r["full_suite_runs"] == [60.0, 90.0]


def test_render_md_summary_shows_full_suite_checks(tmp_path):
    r = report.build(_ctx(tmp_path, [60.0, 90.0]))
    md = report.render_md(r)
    assert "full-suite checks: 2 runs, 2.5 min" in md


def test_render_html_summary_shows_full_suite_checks(tmp_path):
    r = report.build(_ctx(tmp_path, [60.0, 90.0]))
    page = report.render_html(r)
    assert "full-suite checks: 2 runs, 2.5 min" in page
