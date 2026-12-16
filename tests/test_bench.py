import json

from proofline.bench import bench_row, format_row


def _run(tmp_path, calls, report):
    (tmp_path / "llm_calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    (tmp_path / "report.json").write_text(json.dumps(report))
    return tmp_path


def _call(tag, model="ep/small", pt=100, cost=None, **kw):
    return {"model": model, "tag": tag, "ok": True, "cached": False, "latency": 1.0, "prompt_tokens": pt,
            "completion_tokens": 10, "ts": 1.0, "cost_usd": cost, **kw}


def test_bench_row_sums_and_groups(tmp_path):
    rd = _run(tmp_path, [
        _call("T01-s0", cost=1.5, cache_read=40), _call("T01-s1", cost=0.5),
        _call("plan-1", model="cc/opus", pt=300, cost=2.0), _call("T01-review-1", cost=None, unpriced=True),
    ], {"tasks_done": 1, "tasks_total": 12, "wall_time": "6m 07s"})
    row = bench_row(rd)
    assert row["by_phase"]["T#-s#"]["calls"] == 2
    assert row["by_phase"]["T#-s#"]["prompt_tokens"] == 200
    assert row["tasks_passed"] == 1 and row["tasks_total"] == 12
    assert row["cost_usd"] == 4.0
    assert row["prompt_tokens"] == 600 and row["cache_read"] == 40
    assert row["unpriced_calls"] == 1
    assert row["strong_calls"] == 1
    assert row["wall_s"] == 367


def test_strong_from_roles_and_old_logs(tmp_path):
    old = {"model": "ep/big", "tag": "plan-1", "prompt_tokens": 5, "completion_tokens": 1}
    rd = _run(tmp_path, [old], {"tasks_done": 0, "tasks_total": 1, "started_at": 10, "finished_at": 70})
    row = bench_row(rd, strong=["ep/big"])
    assert row["strong_calls"] == 1 and row["cost_usd"] == 0 and row["unpriced_calls"] == 0
    assert row["wall_s"] == 60


def test_format_row(tmp_path):
    rd = _run(tmp_path, [_call("plan-1", cost=1.0)], {"tasks_done": 1, "tasks_total": 12, "wall_time": "6m 07s"})
    out = format_row("Baseline X", bench_row(rd))
    assert out.startswith("| Baseline X |")
    assert "1/12" in out and "6m 07s" in out and "\n" not in out


def test_strong_calls_skip_failed_and_cached_calls(tmp_path):
    rd = _run(tmp_path, [_call("plan-1", model="cc/opus"), _call("plan-2", model="cc/opus", ok=False),
                         _call("plan-3", model="cc/opus", cached=True)], {"tasks_done": 0, "tasks_total": 1})
    assert bench_row(rd)["strong_calls"] == 1


def test_median_wall_time_per_passed_task(tmp_path):
    rd = _run(tmp_path, [_call("plan-1")], {"tasks_done": 2, "tasks_total": 4})
    tasks = [{"id": "T01", "status": "passed", "started_at": 100, "finished_at": 160},
             {"id": "T02", "status": "already-satisfied", "started_at": 100, "finished_at": 130},
             {"id": "T03", "status": "passed", "started_at": 50, "finished_at": 250},
             {"id": "T04", "status": "blocked", "started_at": 0, "finished_at": 9000},
             {"id": "T05", "status": "pending"}]
    (rd / "state.json").write_text(json.dumps({"tasks": tasks}))
    row = bench_row(rd)
    assert row["task_median_s"] == 60
    assert "1m 00s" in format_row("x", row)


def test_median_is_absent_without_passed_tasks(tmp_path):
    rd = _run(tmp_path, [_call("plan-1")], {"tasks_done": 0, "tasks_total": 1})
    row = bench_row(rd)
    assert row["task_median_s"] is None and "| n/a |" in format_row("x", row)


def test_per_model_totals(tmp_path):
    rd = _run(tmp_path, [_call("T01-s0", cost=1.0), _call("T01-s1", cost=0.5), _call("plan-1", model="cc/opus", pt=300)],
              {"tasks_done": 0, "tasks_total": 1})
    m = bench_row(rd)["by_model"]
    assert m["ep/small"] == {"calls": 2, "prompt_tokens": 200, "completion_tokens": 20, "cost_usd": 1.5}
    assert m["cc/opus"]["calls"] == 1


def test_write_bench_appends_the_row_and_writes_the_breakdown(tmp_path):
    from proofline.bench import write_bench
    (tmp_path / "run").mkdir()
    rd = _run(tmp_path / "run", [_call("T01-s0", cost=1.0)], {"tasks_done": 1, "tasks_total": 2})
    docs = tmp_path / "docs"
    docs.mkdir()
    line = write_bench(docs, "Step 3: Ladder (16 Dec)", bench_row(rd))
    detail = docs / "bench" / "step-3-ladder-16-dec.json"
    data = json.loads(detail.read_text())
    assert data["label"] == "Step 3: Ladder (16 Dec)" and data["by_phase"]["T#-s#"]["calls"] == 1
    assert data["by_model"]["ep/small"]["calls"] == 1
    md = (docs / "bench.md").read_text()
    assert md.startswith("| Run |") and md.rstrip().endswith(line) and "bench/step-3-ladder-16-dec.json" in line


def _cli_cfg(monkeypatch, run_dir):
    from proofline import bench, cli
    monkeypatch.setattr(bench, "DOCS", run_dir / "docs")  # never the repo's own docs/bench.md
    monkeypatch.setattr(cli, "_cfg", lambda p: {"run": {"run_dir": str(run_dir)}, "models": {"roles": {}}})
    return cli


def test_benchrow_refuses_a_run_without_report_or_calls(tmp_path, monkeypatch, capsys):
    import argparse
    import pytest
    cli = _cli_cfg(monkeypatch, tmp_path)
    (tmp_path / "llm_calls.jsonl").write_text("")
    with pytest.raises(SystemExit) as e:
        cli.cmd_benchrow(argparse.Namespace(config="x.yaml", label="L"))
    assert e.value.code != 0 and "report.json" in str(e.value.code)
    (tmp_path / "llm_calls.jsonl").unlink()
    (tmp_path / "report.json").write_text("{}")
    with pytest.raises(SystemExit) as e:
        cli.cmd_benchrow(argparse.Namespace(config="x.yaml", label="L"))
    assert e.value.code != 0 and "llm_calls.jsonl" in str(e.value.code)
    assert not (tmp_path / "docs").exists()
