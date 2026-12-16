import time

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


def test_the_code_goes_in_only_after_the_test_ran_red(loop_env):
    g, _ = _run(loop_env, file_block("tests/test_sub.py", SUB_TEST) + "\n" + BAD_CODE)
    assert not g.ok and g.reason == "acceptance test red"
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
