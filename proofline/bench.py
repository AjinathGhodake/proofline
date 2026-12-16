"""One summary row per run, so every efficiency change is judged against the same numbers."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .util import read_json

HEADER = ("| Run | Tasks passed | Prompt tokens | Completion tokens | Cache read | Cost (USD) | Unpriced calls "
          "| Wall time | Strong calls |\n|---|---|---|---|---|---|---|---|---|\n")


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


def bench_row(run_dir: Path, strong=None) -> dict:
    """Summarise <run_dir>/llm_calls.jsonl and report.json. Missing keys (older logs) count as 0 / None."""
    run_dir = Path(run_dir)
    rep = read_json(run_dir / "report.json", {}) or {}
    row = {"tasks_passed": rep.get("tasks_done", 0), "tasks_total": rep.get("tasks_total", 0),
           "prompt_tokens": 0, "completion_tokens": 0, "cache_read": 0, "cost_usd": 0.0,
           "unpriced_calls": 0, "wall_s": _wall_s(rep), "strong_calls": 0, "by_phase": {}}
    path = run_dir / "llm_calls.jsonl"
    lines = path.read_text().splitlines() if path.exists() else []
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
        if _is_strong(c.get("model") or "", strong):
            row["strong_calls"] += 1
        ph = row["by_phase"].setdefault(re.sub(r"\d+", "#", c.get("tag") or ""),
                                        {"calls": 0, "prompt_tokens": 0, "cost_usd": 0.0})
        ph["calls"] += 1
        ph["prompt_tokens"] += pt
        ph["cost_usd"] += cost or 0.0
    row["cost_usd"] = round(row["cost_usd"], 4)
    for ph in row["by_phase"].values():
        ph["cost_usd"] = round(ph["cost_usd"], 4)
    return row


def format_row(label: str, row: dict) -> str:
    s = row["wall_s"]
    return (f"| {label} | {row['tasks_passed']}/{row['tasks_total']} | {row['prompt_tokens']:,} "
            f"| {row['completion_tokens']:,} | {row['cache_read']:,} | ${row['cost_usd']:.2f} "
            f"| {row['unpriced_calls']} | {s // 60}m {s % 60:02d}s | {row['strong_calls']} |")
