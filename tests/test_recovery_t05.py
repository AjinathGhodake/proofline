from proofline.recovery import MENU, NO_ATTEMPT, allowed_options


def test_time_short_allows_only_no_attempt_options():
    t = {'id': 'T1', 'recovery_used': []}
    cfg = {'tasks': {}}
    stop_at = 10000.0
    max_minutes = 10
    # 200s before stop_at, window is 300s: time is short
    short = allowed_options(t, [t], cfg, 9800.0, stop_at, max_minutes)
    assert short == [o for o in MENU if o in NO_ATTEMPT]
    # 400s before stop_at: time is not short, nothing is restricted
    normal = allowed_options(t, [t], cfg, 9600.0, stop_at, max_minutes)
    assert normal == list(MENU)
