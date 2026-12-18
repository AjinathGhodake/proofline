from proofline.recovery import allowed_options


def _cfg(recovery="auto", cap=3):
    return {"tasks": {"recovery": recovery, "recovery_max_per_task": cap}}


def _task(used=()):
    return {"id": "T1", "status": "blocked", "priority": "must", "produces": [], "consumes": [],
            "dep_ids": [], "recovery_used": list(used), "max_steps": None, "blocked_reason": "tests red"}


def test_recovery_off_allows_nothing():
    assert allowed_options(_task(), [], _cfg(recovery="off"), 0.0, 10000.0, 30) == []


def test_cap_of_decisions_per_task():
    t = _task(used=["split", "rewrite", "more_steps"])
    assert allowed_options(t, [], _cfg(cap=3), 0.0, 10000.0, 30) == []
    t2 = _task(used=["split", "rewrite"])
    assert allowed_options(t2, [], _cfg(cap=3), 0.0, 10000.0, 30) != []
