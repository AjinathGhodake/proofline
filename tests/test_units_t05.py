from proofline.gates import record_full_suite_run


def test_appends_duration_as_float_in_order():
    state = {}
    record_full_suite_run(state, 12)
    record_full_suite_run(state, 3.5)
    assert state["full_suite_runs"] == [12.0, 3.5]
    assert all(isinstance(s, float) for s in state["full_suite_runs"])


def test_keeps_existing_runs():
    state = {"full_suite_runs": [1.0]}
    record_full_suite_run(state, 2.25)
    assert state["full_suite_runs"] == [1.0, 2.25]
