"""Recovery rules for blocked tasks. Pure functions: no I/O, no orchestrator import."""

MENU = ('rewrite', 'split', 'more_steps', 'fix_base', 'replan_later', 'defer', 'drop', 'reinterpret')
NO_ATTEMPT = ('drop', 'defer', 'replan_later')


def allowed_options(t, tasks, cfg, now, stop_at, max_minutes):
    tc = cfg.get("tasks", {})
    if tc.get("recovery", "auto") == "off":
        return []
    used = set(t.get("recovery_used") or [])
    if len(used) >= tc.get("recovery_max_per_task", 3):
        return []
    pool = NO_ATTEMPT if now > stop_at - max_minutes * 60 * 0.5 else MENU
    return [o for o in MENU if o in pool and o not in used]


def dependants(tasks, tid):
    return [x for x in tasks if tid in (x.get("dep_ids") or [])]


def consumers(tasks, t):
    produced = set(t.get("produces") or [])
    return [x for x in tasks if produced & set(x.get("consumes") or [])]
