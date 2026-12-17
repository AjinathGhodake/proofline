import time

import pytest

from proofline import ladder, pack as pack_mod
from proofline.agent import GateResult
from proofline.llm import BudgetExceeded, Reply
from proofline.worker import run_task
from tests.test_agent_loop import NO, OK, happy, loop_env, stuck  # noqa: F401  (loop_env is a fixture)
from tests.test_oneshot import BAD_CODE, GOOD, SUB_TEST, file_block
from tests.test_retry_split import blocked_task, orch_ctx, put  # noqa: F401  (orch_ctx is a fixture)

BAD = file_block("tests/test_sub.py", SUB_TEST) + "\n" + BAD_CODE


def laddered(env, strong=True, worker="ladder"):
    env.ctx.cfg["tasks"]["worker"] = worker
    env.ctx.state["hard_stop"] = time.time() + 7200  # run_task's deadline
    env.ctx.llm.strong_available = lambda: strong
    return env


def far():
    return time.time() + 600


def rungs(env):
    return [e["rung"] for e in env.events("ladder.rung")]


def terminal(env):
    return [k for k in ("passed", "blocked", "already-satisfied") for _ in env.events(f"task.{k}")]


def test_one_shot_pass_is_one_fast_call_and_a_commit(loop_env):
    laddered(loop_env).script([GOOD])
    assert run_task(loop_env.ctx, loop_env.t) == "passed"
    assert [c["role"] for c in loop_env.calls] == ["fast"]
    assert loop_env.git_log()[0].startswith("T01 [R1] Add subtract (tests:")
    t = loop_env.t
    assert t["status"] == "passed" and t["commit"] and t["tests_added"] == ["tests/test_sub.py"]
    assert t["tests_created"] == ["tests/test_sub.py"] and t["full_suite_checked"] is True
    assert "rung" not in t and "oneshot_reply" not in t
    assert rungs(loop_env) == ["oneshot"] and terminal(loop_env) == ["passed"]
    ev = loop_env.events("ladder.rung")[0]
    assert ev["task"] == "T01" and ev["ok"] is True and "tokens" in ev and "reason" in ev


def test_fast_loop_passes_after_one_shot_and_repair_fail(loop_env):
    laddered(loop_env).script([BAD, BAD] + happy())
    assert run_task(loop_env.ctx, loop_env.t) == "passed"
    assert rungs(loop_env) == ["oneshot", "repair", "fast_loop"]
    assert [e["ok"] for e in loop_env.events("ladder.rung")] == [False, False, True]
    assert {c["role"] for c in loop_env.calls} == {"fast"}
    assert terminal(loop_env) == ["passed"]  # the failed rungs never ended the task
    opening = loop_env.calls[2]["messages"][1]["content"]
    assert "ACTIONS (one per reply" in opening           # the agent's instructions survive
    assert "previous rung failed because: acceptance test red" in opening
    assert "That change failed the gates" not in opening  # never the earlier transcript


def test_fast_rungs_fail_and_the_strong_cap_is_reached(loop_env):
    laddered(loop_env, strong=False).script([BAD, BAD, stuck("cannot do it")])
    assert run_task(loop_env.ctx, loop_env.t) == "blocked"
    t = loop_env.t
    assert "claude cap reached" in t["notes"][-1] and t["blocked_reason"] == "claude cap reached"
    assert rungs(loop_env) == ["oneshot", "repair", "fast_loop", "strong_loop"]
    assert all(c["role"] != "strong" for c in loop_env.calls)
    assert terminal(loop_env) == ["blocked"] and "rung" not in t
    assert loop_env.worktree_clean_at_base()


def test_budget_hit_during_the_strong_loop_is_the_cap(loop_env):
    laddered(loop_env).script([BAD, BAD, stuck("cannot do it")])
    plain = loop_env.ctx.llm.chat

    def chat(role, messages, **kw):
        if role == "strong":
            raise BudgetExceeded("run budget reached (max_usd): no more strong calls")
        return plain(role, messages, **kw)
    loop_env.ctx.llm.chat = chat
    assert run_task(loop_env.ctx, loop_env.t) == "blocked"
    assert "claude cap reached" in loop_env.t["notes"][-1] and loop_env.t["blocked_reason"] == "claude cap reached"
    assert terminal(loop_env) == ["blocked"] and loop_env.worktree_clean_at_base()


def test_every_rung_fails_ends_blocked_once(loop_env):
    laddered(loop_env).script([BAD, BAD, stuck("fast cannot"), stuck("strong cannot")])
    assert run_task(loop_env.ctx, loop_env.t) == "blocked"
    assert [c["role"] for c in loop_env.calls] == ["fast", "fast", "fast", "strong"]
    assert terminal(loop_env) == ["blocked"] and "strong cannot" in loop_env.t["notes"][-1]
    assert "blocked_reason" not in loop_env.t  # an ordinary block: the orchestrator may retry or split it


def test_repair_fixing_a_red_test_adds_a_run_note(loop_env):
    laddered(loop_env).script([BAD, GOOD])
    assert run_task(loop_env.ctx, loop_env.t) == "passed"
    lines = (loop_env.ctx.run_dir / "notes.md").read_text().splitlines()
    assert any(line.split("] ", 1)[1].startswith("acceptance test red:") for line in lines)


def test_resume_at_the_fast_loop_makes_no_one_shot_call(loop_env):
    laddered(loop_env).script(happy())
    loop_env.t["rung"] = "fast_loop"
    assert ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far()) == "passed"
    assert not any(c["tag"].endswith(("-oneshot", "-repair")) for c in loop_env.calls)
    assert rungs(loop_env) == ["fast_loop"]


def test_rung_is_saved_before_each_rung_starts(loop_env):
    laddered(loop_env).script([BAD, GOOD])
    seen, save = [], loop_env.ctx.save

    def spy():
        seen.append(loop_env.t.get("rung"))
        save()
    loop_env.ctx.save = spy
    ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far())
    assert seen[:2] == ["oneshot", "repair"]


def test_a_pack_that_does_not_fit_skips_to_the_fast_loop(loop_env, monkeypatch):
    laddered(loop_env).script(happy())
    real = pack_mod.build
    monkeypatch.setattr(ladder, "build", lambda ctx, t, n: real(ctx, t, n)._replace(fits=False))
    assert ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far()) == "passed"
    assert loop_env.events("pack.skip") and rungs(loop_env) == ["fast_loop"]


def test_core_task_starts_strong_only_when_configured(loop_env):
    laddered(loop_env).script(happy())
    loop_env.t["core"] = True
    loop_env.ctx.cfg["tasks"]["core_starts_strong"] = True
    assert ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far()) == "passed"
    assert rungs(loop_env) == ["strong_loop"] and {c["role"] for c in loop_env.calls} == {"strong"}


def test_core_task_climbs_from_one_shot_by_default_and_fast_loop_is_not_pinned(loop_env):
    laddered(loop_env).script([BAD, BAD] + happy())
    loop_env.t["core"] = True
    loop_env.ctx.llm.models_for = lambda role: ["b/m", "a/m"] if role == "review" else ["a/m", "b/m"]
    assert ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far()) == "passed"
    assert rungs(loop_env)[0] == "oneshot"
    assert all(c["start_after"] is None for c in loop_env.calls if c["role"] == "fast")


def test_core_review_uses_strong_while_available(loop_env):
    laddered(loop_env).script([GOOD])
    loop_env.t["core"] = True
    loop_env.ctx.cfg["models"]["roles"] = {"edit": ["a/m"], "review": ["b/m"]}
    plain, roles = loop_env.ctx.llm.chat, []

    def chat(role, messages, **kw):
        if "-review" in kw.get("tag", ""):
            roles.append(role)
            return Reply(text=OK, model="b/m", latency=0.0, finish_reason="stop")
        return plain(role, messages, **kw)
    loop_env.ctx.llm.chat = chat
    assert ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far()) == "passed"
    assert roles == ["strong"]


def test_review_rounds_count_across_one_shot_and_repair(loop_env):
    laddered(loop_env).script([GOOD, GOOD, stuck("no"), stuck("no")])
    loop_env.ctx.cfg["models"]["roles"] = {"edit": ["a/m"], "review": ["b/m"]}
    loop_env.ctx.cfg["tasks"]["review_rounds"] = 2
    plain = loop_env.ctx.llm.chat

    def chat(role, messages, **kw):
        if role == "review":
            return Reply(text=NO, model="b/m", latency=0.0, finish_reason="stop")
        return plain(role, messages, **kw)
    loop_env.ctx.llm.chat = chat
    ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far())
    reasons = [e["reason"] for e in loop_env.events("ladder.rung")]
    assert reasons[:2] == ["review", "review exhausted"]


def test_agent_worker_still_runs_the_agent_loop_on_edit(loop_env):
    laddered(loop_env, worker="agent").script(happy())
    assert run_task(loop_env.ctx, loop_env.t) == "passed"
    assert {c["role"] for c in loop_env.calls} == {"edit"}
    assert not loop_env.events("ladder.rung")


def test_cap_blocked_task_is_not_auto_retried(orch_ctx):
    t = put(orch_ctx, blocked_task(blocked_reason="claude cap reached"))
    assert not orchestrator_requeue(orch_ctx) and t["status"] == "blocked" and not t.get("auto_retries")


def orchestrator_requeue(ctx):
    from proofline.orchestrator import requeue_blocked
    return requeue_blocked(ctx)


@pytest.mark.parametrize("why", ["", "acceptance test red"])
def test_opening_from_pack_keeps_the_agent_instructions(loop_env, why):
    from proofline.agent_context import opening_from_pack
    p = pack_mod.build(loop_env.ctx, loop_env.t, 12000)
    text = opening_from_pack(loop_env.ctx, loop_env.t, "tests/test_sub.py", p, why)
    assert text.startswith(p.text) and "ACTIONS (one per reply" in text and "tests/test_sub.py" in text
    assert ("previous rung failed because: acceptance test red" in text) == bool(why)


def test_an_acceptance_test_that_existed_at_base_is_not_recorded_as_created(loop_env, monkeypatch):
    laddered(loop_env)

    def fake_oneshot(ctx, t, base, deadline, pack, repair=""):
        (loop_env.repo / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef subtract(a, b):\n    return a - b\n")
        t["test_file"] = "tests/test_calc.py"  # already in the repo at base
        return GateResult(True, "", "", "1 passed", True)
    monkeypatch.setattr(ladder, "run_oneshot", fake_oneshot)
    assert ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far()) == "passed"
    assert loop_env.t["tests_added"] == ["tests/test_calc.py"] and loop_env.t["tests_created"] == []


@pytest.mark.parametrize("strong_fails", ["cap", "invalid"])
def test_core_review_falls_back_to_the_review_role_when_strong_fails(loop_env, strong_fails):
    laddered(loop_env).script([GOOD, GOOD, stuck("no"), stuck("no")])
    loop_env.t["core"] = True
    loop_env.ctx.cfg["models"]["roles"] = {"edit": ["a/m"], "review": ["b/m"]}
    plain, roles = loop_env.ctx.llm.chat, []

    def chat(role, messages, **kw):
        if "-review" in kw.get("tag", ""):
            roles.append(role)
            if role == "strong":
                if strong_fails == "cap":
                    raise BudgetExceeded("run budget reached (max_usd): no more strong calls")
                return Reply(text="not json", model="c/m", latency=0.0, finish_reason="stop")
            return Reply(text=NO, model="b/m", latency=0.0, finish_reason="stop")
        return plain(role, messages, **kw)
    loop_env.ctx.llm.chat = chat
    ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far())
    assert roles[:3] == ["strong", "strong", "review"]
    assert loop_env.events("ladder.rung")[0]["reason"] == "review"  # the objection counts: nothing committed unreviewed
    assert not loop_env.events("review.skipped")


def test_core_review_is_skipped_only_when_the_review_role_fails_too(loop_env):
    laddered(loop_env).script([GOOD])
    loop_env.t["core"] = True
    loop_env.ctx.cfg["models"]["roles"] = {"edit": ["a/m"], "review": ["b/m"]}
    plain, roles = loop_env.ctx.llm.chat, []

    def chat(role, messages, **kw):
        if "-review" in kw.get("tag", ""):
            roles.append(role)
            raise BudgetExceeded("no more calls")
        return plain(role, messages, **kw)
    loop_env.ctx.llm.chat = chat
    assert ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far()) == "passed"
    assert roles == ["strong", "strong", "review", "review"] and loop_env.events("review.skipped")


@pytest.mark.parametrize("worker", ["agent", "ladder"])
def test_budget_exceeded_reaching_run_task_is_the_cap_not_an_outage(loop_env, worker):
    laddered(loop_env, worker=worker)

    def chat(role, messages, **kw):
        raise BudgetExceeded("run budget reached (max_usd): no more calls")
    loop_env.ctx.llm.chat = chat
    if worker == "ladder":
        loop_env.t["rung"] = "fast_loop"  # the loop rungs let the error through to run_task
    assert run_task(loop_env.ctx, loop_env.t) == "blocked"
    t = loop_env.t
    assert t["blocked_reason"] == "claude cap reached" and "claude cap reached" in t["notes"][-1]
    assert not t.get("requeues") and loop_env.worktree_clean_at_base()


def test_review_rounds_count_across_the_loop_rungs_too(loop_env):
    laddered(loop_env).script([GOOD, GOOD] + happy() + [stuck("no")])
    loop_env.ctx.cfg["models"]["roles"] = {"edit": ["a/m"], "review": ["b/m"]}
    loop_env.ctx.cfg["tasks"]["review_rounds"] = 3
    plain = loop_env.ctx.llm.chat

    def chat(role, messages, **kw):
        if "-review" in kw.get("tag", ""):
            return Reply(text=NO, model="b/m", latency=0.0, finish_reason="stop")
        return plain(role, messages, **kw)
    loop_env.ctx.llm.chat = chat
    ladder.run_ladder(loop_env.ctx, loop_env.t, loop_env.base, far())
    assert [e["round"] for e in loop_env.events("review.done")] == [1, 2, 3]
    fast = [e for e in loop_env.events("ladder.rung") if e["rung"] == "fast_loop"][0]
    assert "after 3 reviews" in fast["reason"]  # the third review of the attempt, not the fast loop's first


def test_the_default_worker_counts_review_rounds_per_run_agent_call(loop_env):
    from proofline.agent import run_agent
    loop_env.t["review_rounds_used"] = 5  # left over: the default worker does not read it
    loop_env.ctx.cfg["models"]["roles"] = {"edit": ["a/m"], "review": ["b/m"]}
    loop_env.script(happy())
    plain = loop_env.ctx.llm.chat

    def chat(role, messages, **kw):
        if "-review" in kw.get("tag", ""):
            return Reply(text=OK, model="b/m", latency=0.0, finish_reason="stop")
        return plain(role, messages, **kw)
    loop_env.ctx.llm.chat = chat
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far()) == "passed"
    assert [e["round"] for e in loop_env.events("review.done")] == [1]


def test_scout_brief_reaches_every_rung_through_the_pack(loop_env):
    from proofline.agent_context import opening_from_pack
    loop_env.t["scout_brief"] = "calc.py:1 add; put subtract below it"
    p = pack_mod.build(loop_env.ctx, loop_env.t, 12000)
    assert "WHAT A SCOUT FOUND" in p.text  # the one-shot and repair rungs send the pack
    text = opening_from_pack(loop_env.ctx, loop_env.t, "tests/test_sub.py", p)
    assert text.count("WHAT A SCOUT FOUND") == 1  # through the pack, not a second time in the instructions
