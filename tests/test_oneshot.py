import time

import pytest

from proofline import gates, oneshot
from proofline.llm import LLMError
from proofline.oneshot import run_oneshot
from proofline.pack import build
from tests.test_agent_loop import ADD_TEST, SUB_TEST, loop_env  # noqa: F401  (loop_env is a fixture)


def file_block(path, content):
    return f"FILE: {path}\n```\n{content}```\n"


SUB_CODE = ("calc.py\n<<<<<<< SEARCH\n    return a + b\n=======\n    return a + b\n\n\ndef subtract(a, b):\n"
            "    return a - b\n>>>>>>> REPLACE\n")
BAD_CODE = ("calc.py\n<<<<<<< SEARCH\n    return a + b\n=======\n    return a + b\n\n\ndef subtract(a, b):\n"
            "    return a + b\n>>>>>>> REPLACE\n")
GOOD = file_block("tests/test_sub.py", SUB_TEST) + "\n" + SUB_CODE


def _run(env, reply, repair="", model="cheap/m"):
    env.script([reply], [model])
    pack = build(env.ctx, env.t, 12000)
    return run_oneshot(env.ctx, env.t, env.base, time.time() + 600, pack, repair=repair), pack


def test_test_and_code_in_one_reply_passes_the_gates(loop_env):
    g, pack = _run(loop_env, GOOD)
    assert g.ok is True, g
    call = loop_env.calls[0]
    assert call["role"] == "fast" and call["tag"] == "T01-oneshot"
    assert call["messages"][0]["role"] == "system"
    assert call["messages"][1]["content"].startswith(pack.text)
    assert "T01" in call["cache_salt"] and "oneshot" in call["cache_salt"]
    # the change is left for the caller to commit
    assert len(loop_env.git_log()) == 1
    assert "def subtract" in (loop_env.repo / "calc.py").read_text()
    assert loop_env.t["test_file"] == "tests/test_sub.py"


def test_code_without_a_test_is_refused_and_restored(loop_env):
    g, _ = _run(loop_env, SUB_CODE)
    assert not g.ok and g.reason == "no acceptance test"
    assert loop_env.worktree_clean_at_base()


def test_a_test_green_at_base_is_refused(loop_env):
    g, _ = _run(loop_env, file_block("tests/test_sub.py", ADD_TEST) + "\n" + SUB_CODE)
    assert not g.ok and g.reason == "test passes before the change"
    assert loop_env.worktree_clean_at_base()


def test_the_code_goes_in_only_after_the_test_ran_red(loop_env, monkeypatch):
    seen, real = [], gates.run_tests

    def spy(ctx, files=None, timeout=None):
        seen.append((files, (loop_env.repo / "calc.py").read_text()))
        return real(ctx, files, timeout)
    monkeypatch.setattr(gates, "run_tests", spy)
    g, _ = _run(loop_env, file_block("tests/test_sub.py", SUB_TEST) + "\n" + BAD_CODE)
    assert not g.ok and g.reason == "acceptance test red"
    files, calc_at_red_run = seen[0]
    assert files == ["tests/test_sub.py"] and "def subtract" not in calc_at_red_run
    assert loop_env.worktree_clean_at_base()


def test_a_lockfile_edit_fails_the_guard_and_nothing_is_committed(loop_env):
    g, _ = _run(loop_env, GOOD + "\n" + file_block("uv.lock", "version = 1\n"))
    assert not g.ok and g.reason == "guard" and "uv.lock" in g.feedback
    assert loop_env.worktree_clean_at_base()
    assert len(loop_env.git_log()) == 1


def test_a_cut_off_reply_applies_nothing(loop_env):
    g, _ = _run(loop_env, ("TRUNC", GOOD))
    assert not g.ok and g.reason == "reply cut off"
    assert loop_env.worktree_clean_at_base()


def test_a_test_at_another_test_path_becomes_the_acceptance_test(loop_env):
    g, _ = _run(loop_env, file_block("tests/test_subtract.py", SUB_TEST) + "\n" + SUB_CODE)
    assert g.ok is True, g
    assert loop_env.t["test_file"] == "tests/test_subtract.py"


def test_model_error_is_a_failed_rung(loop_env):
    def boom(*a, **k):
        raise LLMError("all endpoints down")
    loop_env.ctx.llm.chat = boom
    pack = build(loop_env.ctx, loop_env.t, 12000)
    g = run_oneshot(loop_env.ctx, loop_env.t, loop_env.base, time.time() + 600, pack)
    assert not g.ok and "all endpoints down" in g.reason
    assert loop_env.worktree_clean_at_base()


def test_repair_keeps_the_first_two_messages_and_adds_the_gate_output(loop_env):
    first = file_block("tests/test_sub.py", SUB_TEST) + "\n" + BAD_CODE
    g, pack = _run(loop_env, first)
    assert not g.ok
    g2, _ = _run(loop_env, GOOD, repair=g.feedback)
    assert g2.ok is True, g2
    one, two = loop_env.calls
    assert two["messages"][:2] == one["messages"][:2]
    assert two["messages"][2] == {"role": "assistant", "content": first}
    assert two["messages"][3]["role"] == "user" and g.feedback in two["messages"][3]["content"]
    assert two["tag"] == "T01-repair" and "repair" in two["cache_salt"] and two["cache_salt"] != one["cache_salt"]


def test_an_edit_on_the_placeholder_path_is_refused(loop_env):
    g, _ = _run(loop_env, GOOD + "\n" + file_block("path/to/file.ext", "x = 1\n"))
    assert not g.ok and g.reason == "edits did not apply"
    assert loop_env.worktree_clean_at_base()


def test_rewriting_an_existing_test_is_not_an_acceptance_test(loop_env):
    weakened = "import calc\n\n\ndef test_sub():\n    assert calc.subtract(3, 1) == 2\n"
    g, _ = _run(loop_env, file_block("tests/test_calc.py", weakened) + "\n" + SUB_CODE)
    assert not g.ok and g.reason == "no acceptance test"
    assert loop_env.worktree_clean_at_base()


def test_an_existing_test_weakened_next_to_a_new_test_fails_the_guard(loop_env):
    weakened = "from calc import add\n\n\ndef test_add():\n    pass\n"
    g, _ = _run(loop_env, GOOD + "\n" + file_block("tests/test_calc.py", weakened))
    assert not g.ok and g.reason == "guard"
    assert loop_env.worktree_clean_at_base()


def test_repair_after_another_test_path_keeps_the_prefix(loop_env):
    first = file_block("tests/test_subtract.py", SUB_TEST) + "\n" + BAD_CODE
    g, _ = _run(loop_env, first)
    assert not g.ok
    g2, _ = _run(loop_env, file_block("tests/test_subtract.py", SUB_TEST) + "\n" + SUB_CODE, repair=g.feedback)
    assert g2.ok is True, g2
    one, two = loop_env.calls
    assert two["messages"][:2] == one["messages"][:2]
    assert loop_env.t["test_file"] == "tests/test_subtract.py"


def test_an_exception_after_the_first_write_restores_the_tree(loop_env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("gate crashed")
    monkeypatch.setattr(oneshot, "check_gates", boom)
    with pytest.raises(RuntimeError):
        _run(loop_env, GOOD)
    assert loop_env.worktree_clean_at_base()


def test_an_existing_test_rewritten_to_a_tautology_fails_the_guard(loop_env):
    # same assertion count, so the anti-cheat gate alone does not see it: the write guard of the agent loop must
    weakened = "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == add(1, 2)\n"
    g, _ = _run(loop_env, GOOD + "\n" + file_block("tests/test_calc.py", weakened))
    assert not g.ok and g.reason == "guard" and "tests/test_calc.py" in g.feedback
    assert loop_env.worktree_clean_at_base()
    assert "assert add(1, 2) == 3" in (loop_env.repo / "tests" / "test_calc.py").read_text()


def test_a_new_conftest_fails_the_guard(loop_env):
    g, _ = _run(loop_env, GOOD + "\n" + file_block("tests/conftest.py", "import pytest\n"))
    assert not g.ok and g.reason == "guard" and "tests/conftest.py" in g.feedback
    assert loop_env.worktree_clean_at_base()


def test_an_extra_new_test_file_fails_the_guard(loop_env):
    extra = "from calc import add\n\n\ndef test_more():\n    assert add(2, 2) == 4\n"
    g, _ = _run(loop_env, GOOD + "\n" + file_block("tests/test_more.py", extra))
    assert not g.ok and g.reason == "guard" and "tests/test_more.py" in g.feedback
    assert loop_env.worktree_clean_at_base()


def test_existing_test_edits_pass_when_the_task_allows_them(loop_env):
    loop_env.t["allow_test_edits"] = True
    kept = "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n    assert add(0, 0) == 0\n"
    g, _ = _run(loop_env, GOOD + "\n" + file_block("tests/test_calc.py", kept))
    assert g.ok is True, g


# ---------------------------------------------------------------- exact gate feedback

BREAKS_ADD = ("calc.py\n<<<<<<< SEARCH\n    return a + b\n=======\n    return a - b\n\n\ndef subtract(a, b):\n"
              "    return a - b\n>>>>>>> REPLACE\n")


def test_regression_feedback_names_tests_and_assertions(loop_env):
    g, _ = _run(loop_env, file_block("tests/test_sub.py", SUB_TEST) + "\n" + BREAKS_ADD)
    assert not g.ok and g.reason == "regression"
    assert "tests/test_calc.py::test_add" in g.feedback
    assert "E       assert -1 == 3" in g.feedback and ">       assert add(1, 2) == 3" in g.feedback
    assert "passed in" not in g.feedback  # not the summary tail
    assert len(g.feedback) <= 3000


def test_type_error_feedback_lists_new_errors(loop_env):
    ctx = loop_env.ctx
    (loop_env.repo / "types.txt").write_text("")
    ctx.tc["typecheck"] = "cat types.txt"
    ctx.state["type_baseline"] = {}
    noisy = ("calc.py\n<<<<<<< SEARCH\n    return a + b\n=======\n    return a + b\n\n\ndef subtract(a, b):\n"
             "    return a - b\n>>>>>>> REPLACE\n")
    (loop_env.repo / "types.txt").write_text("")
    real = ctx.sh

    def sh(cmd, timeout=None, *a, **k):
        if cmd == "cat types.txt":
            from types import SimpleNamespace
            return SimpleNamespace(out="Found 1 error\nnoise line\ncalc.ts(4,9): error TS2322: Type 'string' is not assignable to type 'number'.\n",
                                   code=2, timed_out=False, duration=0.0)
        return real(cmd, timeout, *a, **k)
    ctx.sh = sh
    g, _ = _run(loop_env, file_block("tests/test_sub.py", SUB_TEST) + "\n" + noisy)
    assert not g.ok and g.reason == "type errors"
    assert "calc.ts:4: TS2322: Type 'string' is not assignable to type 'number'." in g.feedback
    assert "noise line" not in g.feedback and "Found 1 error" not in g.feedback


VITEST_OUT = """ RUN  v1
 ❯ src/a.test.ts (2 tests | 1 failed) 5ms
   × adds 2ms
   ✓ other

⎯⎯⎯⎯⎯⎯⎯ Failed Tests 1 ⎯⎯⎯⎯⎯⎯⎯

 FAIL  src/a.test.ts > math > adds
AssertionError: expected 3 to be 4 // Object.is equality

- Expected
+ Received

- 4
+ 3

 ❯ src/a.test.ts:6:19

⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯
 Tests  1 failed | 1 passed (2)
"""


def test_failure_blocks_read_vitest_and_fall_back_when_nothing_matches():
    r = gates.parse_results(VITEST_OUT, 1)
    out = gates.failure_blocks(VITEST_OUT, r["failing"])
    assert "expected 3 to be 4" in out and "+ Received" in out and "src/a.test.ts:6:19" in out
    assert "Tests  1 failed" not in out
    fb = gates.regression_feedback(["ghost test"], {"output": "plain\ntail\n"}, "broke:")
    assert fb == "broke:\nghost test\nplain\ntail\n"


def _py(*cases):
    """A pytest failure section: cases are (header, file, assertion line)."""
    out = ["=== FAILURES ==="]
    for h, f, a in cases:
        out += [f"___ {h} ___", "", f">       assert x", f"E       {a}", "", f"{f}:3: AssertionError", ""]
    return "\n".join(out) + "\n=== short test summary info ===\n"


def test_failure_blocks_pick_the_exact_test_not_a_longer_name():
    out = _py(("test_add_more", "tests/t.py", "assert 3 == 9"), ("test_add", "tests/t.py", "assert 1 == 2"))
    got = gates.failure_blocks(out, ["tests/t.py::test_add"])
    assert "assert 1 == 2" in got and "assert 3 == 9" not in got


def test_failure_blocks_tell_same_named_tests_apart_by_file_and_class():
    out = _py(("test_add", "tests/a.py", "assert 'A' == 1"), ("TestK.test_add", "tests/b.py", "assert 'B' == 2"),
              ("test_add", "tests/c.py", "assert 'C' == 3"))
    got = gates.failure_blocks(out, ["tests/c.py::test_add", "tests/b.py::TestK::test_add", "tests/a.py::test_add"])
    blocks = got.split("\n\n")
    assert "'C' == 3" in blocks[0] and "'B' == 2" in blocks[1] and "'A' == 1" in blocks[2]


def test_failure_blocks_vitest_matches_the_whole_name_and_dedupes_tree_and_header():
    out = ("\x1b[31m FAIL \x1b[39m src/a.test.ts > suite > adds more\nAssertionError: expected 9 to be 8\n\n"
           " FAIL  src/a.test.ts > suite > adds\nAssertionError: expected 1 to be 2\n\n - Expected\n + Received\n"
           + "".join(f"\n - {i}" for i in range(20)) + "\n\n   4| it('adds', () => {\n   5|   expect(1).toBe(2)\n"
           "     |             ^\n ❯ src/a.test.ts:5:15\n\n")
    got = gates.failure_blocks(out, ["suite > adds", "src/a.test.ts > suite > adds"])
    assert got.count("expected 1 to be 2") == 1 and "expected 9" not in got
    assert "5|   expect(1).toBe(2)" in got
    assert "     |             ^" in got
    assert "src/a.test.ts:5:15" in got  # the location survives a long diff


def test_regression_feedback_stays_within_the_cap_with_many_regressions():
    names = [f"tests/t.py::test_case_number_{i}" for i in range(40)]
    out = _py(*[(n.split("::")[1], "tests/t.py", "assert " + "x" * 120 + " == 1") for n in names])
    fb = gates.regression_feedback(names, {"output": out}, "your change broke tests that passed before:")
    assert len(fb) <= 3000 and "test_case_number_0" in fb and "more)" in fb
    src = set(out.splitlines())
    assert all(l in src or l.startswith("tests/t.py::") or l.endswith(":") or l.startswith("(+") for l in fb.splitlines())


def test_regression_feedback_fallback_tail_is_cut_at_a_line_end():
    out = "\n".join(f"line {i} " + "z" * 40 for i in range(300))
    fb = gates.regression_feedback(["ghost"], {"output": out}, "broke:", cap=500)
    assert len(fb) <= 500 and all(l in set(out.splitlines()) or l in ("broke:", "ghost", "... [trimmed] ...") for l in fb.splitlines())


def test_failure_blocks_match_a_bare_pytest_name_exactly():
    out = _py(("test_add_more", "t.py", "assert 3 == 9"), ("test_add", "t.py", "assert 1 == 2"))
    got = gates.failure_blocks(out, ["test_add"])
    assert "assert 1 == 2" in got and "assert 3 == 9" not in got


def test_failure_blocks_do_not_count_the_expected_received_header_against_the_diff_cap():
    out = ("FAIL src/a.test.ts > plan > sizes\nAssertionError: expected [ 1, 2 ] to deeply equal [ 1, 3 ]\n\n"
           "- Expected\n+ Received\n\n  [\n    1,\n-   3,\n+   2,\n-   4,\n+   5,\n  ]\n\n ❯ src/a.test.ts:6:19\n"
           "⎯⎯⎯⎯⎯⎯⎯⎯\n")
    got = gates.failure_blocks(out, ["src/a.test.ts > plan > sizes"])
    assert "- Expected" in got and "+ Received" in got
    assert all(x in got for x in ("-   3,", "+   2,", "-   4,", "+   5,")) and "src/a.test.ts:6:19" in got
