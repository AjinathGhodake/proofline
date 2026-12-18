from proofline.recovery import MENU, allowed_options


def test_menu_order_and_used_removed():
    t = {"id": "T1", "status": "pending", "priority": "must", "produces": [], "consumes": [],
         "dep_ids": [], "recovery_used": ["rewrite"], "max_steps": None, "blocked_reason": None}
    cfg = {"tasks": {"recovery": "auto", "recovery_ask": ["drop_must", "reinterpret"],
                     "recovery_max_per_task": 3, "max_steps": 40}}
    got = allowed_options(t, [t], cfg, now=0, stop_at=10000, max_minutes=30)
    assert "rewrite" not in got
    assert got == [o for o in MENU if o != "rewrite"]
