"""Recovery rules: which options the factory may offer for a blocked or stuck task. Pure functions. The caller passes
in the config and the clock, so this module never imports the orchestrator."""
from __future__ import annotations

from . import ladder

MENU = ('rewrite', 'split', 'more_steps', 'fix_base', 'replan_later', 'defer', 'drop', 'reinterpret')
NO_ATTEMPT = ('drop', 'defer', 'replan_later')


def allowed_options(t: dict, tasks: list[dict], cfg, now: float, stop_at: float, max_minutes: float) -> list[str]:
    tcfg = cfg["tasks"] if "tasks" in cfg else {}
    if tcfg.get("recovery") == "off":  # recovery off: no option is offered, as before
        return []
    cap = int(tcfg.get("recovery_max_per_task") or 3)
    used = list(t.get("recovery_used") or [])
    if len(used) >= cap:  # this task has used its recovery decisions
        return []
    if t.get("blocked_reason") == ladder.CAP:  # the Claude cap is hit: only options that spend no model call
        return [o for o in MENU if o in NO_ATTEMPT]
    if now > stop_at - max_minutes * 60 * 0.5:  # time is short: only options that spend no model call
        return [o for o in MENU if o in NO_ATTEMPT]
    return [o for o in MENU if o not in used]


def dependants(tasks: list[dict], tid: str) -> list[dict]:
    return [t for t in tasks if t.get("status") == "pending" and tid in (t.get("dep_ids") or [])]


def consumers(tasks: list[dict], t: dict) -> list[dict]:
    produced = set(t.get("produces") or [])
    return [u for u in tasks if u.get("id") != t.get("id") and produced & set(u.get("consumes") or [])]
