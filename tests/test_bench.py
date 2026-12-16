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
