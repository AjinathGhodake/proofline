from proofline.recovery import dependants


def _task(tid, status, dep_ids):
    return {"id": tid, "title": tid, "status": status, "priority": "must", "produces": [], "consumes": [], "dep_ids": dep_ids, "recovery_used": [], "max_steps": None, "blocked_reason": None}


def test_dependants_pending_only():
    tasks = [
        _task("T1", "blocked", []),
        _task("T2", "pending", ["T1"]),
        _task("T3", "done", ["T1"]),
    ]
    ids = [t["id"] for t in dependants(tasks, "T1")]
    assert ids == ["T2"]
