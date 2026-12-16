"""One summary row per run, so every efficiency change is judged against the same numbers."""
from __future__ import annotations

import json
import re
import statistics
from pathlib import Path

from .util import read_json, write_json

DOCS = Path(__file__).resolve().parent.parent / "docs"
DONE_STATES = ("passed", "already-satisfied")
HEADER = ("| Run | Tasks passed | Prompt tokens | Completion tokens | Cache read | Cost (USD) | Unpriced calls "
          "| Wall time | Median time per passed task | Strong calls |\n|---|---|---|---|---|---|---|---|---|---|\n")


def _wall_s(rep: dict) -> int:
    a, b = rep.get("started_at"), rep.get("finished_at")
    if a and b:
        return int(b - a)
    m = re.match(r"(\d+)m (\d+)s", rep.get("wall_time") or "")
    return int(m.group(1)) * 60 + int(m.group(2)) if m else 0


def _is_strong(model: str, strong) -> bool:
    if strong:
        return any(model == s or s.endswith("/" + model) or model.endswith("/" + s) for s in strong)
    return model.startswith("cc/")


def _task_median_s(run_dir: Path) -> int | None:
    """Median seconds per passed task, from state.json (the last attempt's started_at to finished_at)."""
    tasks = (read_json(run_dir / "state.json", {}) or {}).get("tasks") or []
    secs = [t["finished_at"] - t["started_at"] for t in tasks
            if t.get("status") in DONE_STATES and t.get("started_at") and t.get("finished_at")]
    return int(statistics.median(secs)) if secs else None


def bench_row(run_dir: Path, strong=None) -> dict:
    """Summarise <run_dir>/llm_calls.jsonl, report.json and state.json. Missing keys (older logs) count as 0 / None.
    Raises FileNotFoundError when report.json or llm_calls.jsonl is missing: that is not a finished run."""
    run_dir = Path(run_dir)
    for name in ("report.json", "llm_calls.jsonl"):
        if not (run_dir / name).exists():
            raise FileNotFoundError(f"{run_dir / name} not found: no finished run to benchmark there")
    rep = read_json(run_dir / "report.json", {}) or {}
    row = {"tasks_passed": rep.get("tasks_done", 0), "tasks_total": rep.get("tasks_total", 0),
           "prompt_tokens": 0, "completion_tokens": 0, "cache_read": 0, "cost_usd": 0.0,
           "unpriced_calls": 0, "wall_s": _wall_s(rep), "task_median_s": _task_median_s(run_dir),
           "strong_calls": 0, "by_phase": {}, "by_model": {}}
    lines = (run_dir / "llm_calls.jsonl").read_text().splitlines()
    for line in lines:
        try:
            c = json.loads(line)
        except ValueError:
            continue
        pt, cost = c.get("prompt_tokens") or 0, c.get("cost_usd")
        row["prompt_tokens"] += pt
        row["completion_tokens"] += c.get("completion_tokens") or 0
        row["cache_read"] += c.get("cache_read") or 0
        row["cost_usd"] += cost or 0.0
        if cost is None and c.get("unpriced"):
            row["unpriced_calls"] += 1
        if c.get("ok", True) and not c.get("cached") and _is_strong(c.get("model") or "", strong):
            row["strong_calls"] += 1  # as the run budget counts them: failed and cached calls are not strong calls
        m = row["by_model"].setdefault(c.get("model") or "", {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                                                              "cost_usd": 0.0})
        m["calls"] += 1
        m["prompt_tokens"] += pt
        m["completion_tokens"] += c.get("completion_tokens") or 0
        m["cost_usd"] += cost or 0.0
        ph = row["by_phase"].setdefault(re.sub(r"\d+", "#", c.get("tag") or ""),
                                        {"calls": 0, "prompt_tokens": 0, "cost_usd": 0.0})
        ph["calls"] += 1
        ph["prompt_tokens"] += pt
        ph["cost_usd"] += cost or 0.0
    row["cost_usd"] = round(row["cost_usd"], 4)
    for ph in [*row["by_phase"].values(), *row["by_model"].values()]:
        ph["cost_usd"] = round(ph["cost_usd"], 4)
    return row


def _mins(s: int | None) -> str:
    return "n/a" if s is None else f"{s // 60}m {s % 60:02d}s"


def format_row(label: str, row: dict) -> str:
    return (f"| {label} | {row['tasks_passed']}/{row['tasks_total']} | {row['prompt_tokens']:,} "
            f"| {row['completion_tokens']:,} | {row['cache_read']:,} | ${row['cost_usd']:.2f} "
            f"| {row['unpriced_calls']} | {_mins(row['wall_s'])} | {_mins(row.get('task_median_s'))} "
            f"| {row['strong_calls']} |")


def write_bench(docs: Path, label: str, row: dict) -> str:
    """Append the row to <docs>/bench.md and write the whole breakdown (by phase, by model) to
    <docs>/bench/<label-slug>.json, linked from the row's Run cell. Returns the row as written."""
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "run"
    write_json(Path(docs) / "bench" / f"{slug}.json", {"label": label, **row})
    line = format_row(f"{label} ([details](bench/{slug}.json))", row)
    doc = Path(docs) / "bench.md"
    new = not doc.exists()
    with doc.open("a") as f:
        if new:
            f.write(HEADER)
        f.write(line + "\n")
    return line
