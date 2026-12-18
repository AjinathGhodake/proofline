"""Recovery rules for blocked tasks. Pure: no I/O, no imports from orchestrator or ladder."""

MENU = ('rewrite', 'split', 'more_steps', 'fix_base', 'replan_later', 'defer', 'drop', 'reinterpret')
NO_ATTEMPT = ('drop', 'defer', 'replan_later')
