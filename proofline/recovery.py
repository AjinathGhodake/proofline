"""Recovery decisions for blocked tasks: which options the factory may offer."""

MENU = ('rewrite', 'split', 'more_steps', 'fix_base', 'replan_later', 'defer', 'drop', 'reinterpret')
NO_ATTEMPT = ('drop', 'defer', 'replan_later')


def allowed_options(t, tasks, cfg, now, stop_at, max_minutes):
    """Return the recovery options allowed for task t, in MENU order. An empty list means none."""
    if cfg["tasks"]["recovery"] == "off":
        return []
    if len(t["recovery_used"]) >= cfg["tasks"]["recovery_max_per_task"]:
        return []
    return list(MENU)
