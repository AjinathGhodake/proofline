from proofline.spec import order_by_priority, order_cheapest_first, task_priority


def T(title, prio=None, deps=(), files=("a.py", "b.py")):
    t = {"title": title, "req_ids": [], "files": list(files), "new_files": [], "deps": list(deps)}
    if prio:
        t["priority"] = prio
    return t


def titles(ts):
    return [t["title"] for t in ts]


def test_tiers_order():
    out = order_by_priority([T("c", "could"), T("m", "must"), T("s", "should")])
    assert titles(out) == ["m", "s", "c"]


def test_dependency_promoted():
    out = order_by_priority([T("c", "could"), T("m", "must", deps=[1])])
    assert titles(out) == ["c", "m"]
    assert out[0]["priority"] == "must" and out[0]["promoted_from"] == "could"
    assert "promoted_from" not in out[1]


def test_deps_remapped_after_reorder():
    out = order_by_priority([T("c", "could"), T("s", "should"), T("m", "must", deps=[1])])
    assert titles(out) == ["c", "m", "s"]
    assert out[1]["deps"] == [1]
    out = order_by_priority([T("c", "could"), T("m", "must"), T("x", "should", deps=[1])])
    assert titles(out) == ["m", "c", "x"]
    assert out[2]["deps"] == [2]


def test_same_priority_is_todays_order():
    mk = lambda: [T("a", "should"), T("b", "should", deps=[1]), T("c", "should", files=("x.py",)), T("d", "should")]
    assert titles(order_by_priority(mk())) == titles(order_cheapest_first(mk()))


def test_old_state_without_priority():
    mk = lambda: [T("a"), T("b", deps=[1]), T("c", files=("x.py",))]
    assert titles(order_by_priority(mk())) == titles(order_cheapest_first(mk()))
    out = order_by_priority([T("c", "could"), T("n")])
    assert titles(out) == ["n", "c"]


def test_task_priority():
    reqs = [{"id": "R1", "priority": "could"}, {"id": "R2", "priority": "must"}, {"id": "R3"}]
    assert task_priority({"req_ids": ["R1", "R2"]}, reqs) == "must"
    assert task_priority({"req_ids": ["R3"]}, reqs) == "should"
    assert task_priority({"req_ids": ["R9"]}, reqs) == "should"
