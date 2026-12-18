from proofline.report import full_suite_summary


def test_full_suite_summary_two_runs():
    assert full_suite_summary([60.0, 90.0]) == "full-suite checks: 2 runs, 2.5 min"
