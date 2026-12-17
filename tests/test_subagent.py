import json

from proofline.agent import run_agent
from proofline.agent_context import STUB, opening_message
from tests.test_agent_loop import CALC, act, far_future, happy, loop_env  # noqa: F401  (loop_env is a fixture)


def scout(q="where is add?"):
    return act(action="scout", question=q)


def answer(text="calc.py:1 add(a, b)"):
    return act(action="answer", text=text)


def scout_transcript(env, k=1):
    f = env.ctx.run_dir / "transcripts" / f"T01-a1-scout{k}.json"
    return json.loads(f.read_text())


def test_scout_answers_and_parent_finishes(loop_env):
    loop_env.script([scout(), act(action="find", name="add"), answer()] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    first = loop_env.observations()[0]
    assert first.startswith("[scout answer]") and "calc.py:1" in first
    assert loop_env.t["history"][-1]["steps"] == 6  # the scout's two steps are not the parent's
    assert (loop_env.ctx.run_dir / "transcripts" / "T01-a1-scout1.json").exists()
    assert [c["role"] for c in loop_env.calls[:3]] == ["edit", "fast", "fast"]
    ev = loop_env.events("agent.scout")
    assert ev and ev[0]["task"] == "T01" and ev[0]["steps"] == 2 and ev[0]["answered"] is True and ev[0]["tokens"] == 20


def test_scout_without_answer_does_not_end_the_task(loop_env):
    loop_env.ctx.cfg["tasks"]["scout_steps"] = 2
    loop_env.script([scout(), act(action="ls", dir="."), act(action="ls", dir=".")] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert loop_env.observations()[0].startswith("[scout: no answer after 2 steps]")


def test_scout_cannot_edit(loop_env):
    bad = act(action="edit", path="calc.py", old="a + b", new="a - b")
    loop_env.script([scout(), bad, answer(), act(action="stuck", reason="x")])
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert loop_env.t["history"][-1]["changed"] == []
    assert (loop_env.repo / "calc.py").read_text() == CALC
    assert any(m["role"] == "user" and "scout can only" in m["content"] for m in scout_transcript(loop_env)["messages"])


def test_scouts_per_attempt_cap(loop_env):
    loop_env.ctx.cfg["tasks"]["scouts_per_attempt"] = 1
    loop_env.script([scout(), answer(), scout("again?")] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    obs = loop_env.observations()
    assert obs[0].startswith("[scout answer]") and "no scouts left" in obs[1]
    assert len(loop_env.calls) == 8 and [c["role"] for c in loop_env.calls].count("fast") == 1
    assert loop_env.t["history"][-1]["steps"] == 7


def test_scout_answer_is_pinned(loop_env):
    (loop_env.repo / "big.txt").write_text("\n".join(f"line {i} " + "x" * 70 for i in range(200)))
    loop_env.ctx.cfg["tasks"].update({"context_tokens": 2000, "max_steps": 30})
    reads = [act(action="read", path="big.txt", start=1, end=200)] * 20
    loop_env.script([scout(), answer("PINNED-ANSWER calc.py:1")] + reads + [act(action="stuck", reason="x")])
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    last = loop_env.calls[-1]["messages"]
    assert any("PINNED-ANSWER calc.py:1" in m["content"] for m in last)
    assert any(m["content"].endswith(STUB) for m in last)  # compaction did clear other results
    assert not any("pin" in m for m in last)


def test_scout_off_hides_the_action(loop_env):
    loop_env.ctx.cfg["tasks"]["scouts_per_attempt"] = 0
    assert '"action": "scout"' not in opening_message(loop_env.ctx, loop_env.t, "tests/test_sub.py")
    loop_env.ctx.cfg["tasks"]["scouts_per_attempt"] = 3
    assert '"action": "scout"' in opening_message(loop_env.ctx, loop_env.t, "tests/test_sub.py")
    loop_env.ctx.cfg["tasks"]["scouts_per_attempt"] = 0
    loop_env.script([scout()] + happy())
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert "unknown action 'scout'" in loop_env.observations()[0]


def test_scout_goes_through_the_action_hooks(loop_env):
    from proofline.agent_tools import Observation
    seen = []
    H = loop_env.ctx.hooks = __import__("proofline.hooks", fromlist=["Hooks"]).Hooks({}, builtins=False)
    H.add("pre_action", lambda c, t, a, st: Observation("blocked by hook", False) if a.name == "scout" else None)
    H.add("post_action", lambda c, t, a, obs, st: seen.append(a.name))
    loop_env.script([scout()] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert loop_env.observations()[0].startswith("blocked by hook") and seen[0] == "scout"
    assert not [c for c in loop_env.calls if c["role"] == "fast"]


def test_scout_model_error_does_not_end_the_parent(loop_env):
    from proofline.llm import LLMError
    orig = loop_env.ctx.llm.chat

    def chat(role, messages, **kw):
        if role == "fast":
            raise LLMError("boom")
        return orig(role, messages, **kw)
    loop_env.ctx.llm.chat = chat
    loop_env.script([scout()] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert loop_env.observations()[0].startswith("[scout: model error after 0 steps]")
    assert loop_env.events("agent.scout")[0]["answered"] is False
    assert any("boom" in m["content"] for m in scout_transcript(loop_env)["messages"])


def test_scout_answer_keeps_its_lines(loop_env):
    loop_env.script([scout(), answer("a.py:1  \n\n\n\nb.py:2")] + happy())
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert loop_env.observations()[0] == "[scout answer]\na.py:1\n\nb.py:2"


def _scout_first_env(env, on=True):
    from proofline import worker  # noqa: F401
    env.ctx.cfg["tasks"].update(worker="agent", scout_first=on)
    env.ctx.state["hard_stop"] = far_future() + 3600
    env.t["attempt_no"] = 0


def test_scout_first_brief_reaches_the_opening(loop_env):
    from proofline import worker
    _scout_first_env(loop_env)
    loop_env.script([answer("edit calc.py add subtract below add")] + happy())
    assert worker.run_task(loop_env.ctx, loop_env.t) == "passed"
    assert [c["role"] for c in loop_env.calls[:2]] == ["fast", "edit"]
    opening = loop_env.transcript()["messages"][1]["content"]
    assert "WHAT A SCOUT FOUND" in opening and "edit calc.py add subtract below add" in opening
    assert loop_env.t["scout_brief_attempt"] == 1 and "scout_tokens" not in loop_env.t  # charged to the loop
    assert (loop_env.ctx.run_dir / "transcripts" / "T01-a1-scout0.json").exists()


def test_scout_first_off_by_default(loop_env):
    from proofline import worker
    _scout_first_env(loop_env, on=False)
    loop_env.script(happy())
    assert worker.run_task(loop_env.ctx, loop_env.t) == "passed"
    assert loop_env.calls[0]["role"] == "edit" and not loop_env.events("agent.scout")
    assert "scout_brief" not in loop_env.t and "WHAT A SCOUT FOUND" not in loop_env.transcript()["messages"][1]["content"]


def test_scout_first_failure_leaves_no_brief_and_does_not_retry(loop_env):
    from proofline import worker
    _scout_first_env(loop_env)
    loop_env.ctx.cfg["tasks"]["scout_steps"] = 1
    loop_env.script([act(action="ls", dir=".")] + happy())
    assert worker.run_task(loop_env.ctx, loop_env.t) == "passed"
    assert "scout_brief" not in loop_env.t and loop_env.t["scout_brief_attempt"] == 1
    assert "WHAT A SCOUT FOUND" not in loop_env.transcript()["messages"][1]["content"]
    loop_env.ctx.hooks.pre_task(loop_env.ctx, loop_env.t)  # same attempt: no second scout
    assert len(loop_env.events("agent.scout")) == 1


def test_scout_first_skips_removals_and_other_workers(loop_env):
    _scout_first_env(loop_env)
    loop_env.t["kind"] = "remove"
    loop_env.ctx.hooks.pre_task(loop_env.ctx, loop_env.t)
    loop_env.t["kind"] = "build"
    loop_env.ctx.cfg["tasks"]["worker"] = "pipeline"
    loop_env.ctx.hooks.pre_task(loop_env.ctx, loop_env.t)
    assert not loop_env.calls and "scout_brief_attempt" not in loop_env.t


def test_scout_first_budget_stop_blocks_the_task_not_the_run(loop_env):
    from proofline import worker
    from proofline.llm import BudgetExceeded
    _scout_first_env(loop_env)

    def boom(*a, **k):
        raise BudgetExceeded("cap")
    loop_env.ctx.llm.chat = boom
    assert worker.run_task(loop_env.ctx, loop_env.t) == "blocked"
    assert not loop_env.events("hook.error")


def test_scout_first_brief_is_capped(loop_env):
    from proofline import worker
    from proofline.hooks import BRIEF_MAX
    _scout_first_env(loop_env)
    loop_env.script([answer("x" * 4000)] + happy())
    assert worker.run_task(loop_env.ctx, loop_env.t) == "passed"
    assert len(loop_env.t["scout_brief"]) == BRIEF_MAX


def test_scout_first_new_attempt_drops_a_stale_brief(loop_env):
    _scout_first_env(loop_env)
    loop_env.ctx.cfg["tasks"]["scout_steps"] = 1
    loop_env.t.update(attempt_no=2, scout_brief="old brief", scout_brief_attempt=1)
    loop_env.script([act(action="ls", dir=".")])
    loop_env.ctx.hooks.pre_task(loop_env.ctx, loop_env.t)
    assert "scout_brief" not in loop_env.t and loop_env.t["scout_brief_attempt"] == 2


def test_pre_task_scout_tokens_count_toward_the_task_cap(loop_env):
    loop_env.ctx.cfg["tasks"]["max_task_tokens"] = 5
    loop_env.t["scout_tokens"] = 50
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    assert not loop_env.calls and "task token cap" in loop_env.t["history"][-1]["ended"]
    assert "scout_tokens" not in loop_env.t


def test_scout_first_keeps_to_the_task_deadline(loop_env):
    from proofline import worker
    _scout_first_env(loop_env)
    loop_env.ctx.cfg["tasks"]["max_minutes"] = 0  # the task's deadline is now
    assert worker.run_task(loop_env.ctx, loop_env.t) == "blocked"
    assert not loop_env.calls and "_deadline" not in loop_env.t
    assert "task time budget used up" in loop_env.t["notes"][-1]


def test_wander_guard_offers_a_scout_only_when_one_is_left(loop_env):
    from proofline.hooks import wander_guard
    from proofline.agent_tools import Action, Observation
    st = {"max_steps": 10, "step": 6, "changed": [], "scouts": 0, "scouts_max": 0}
    o = wander_guard(loop_env.ctx, loop_env.t, Action("ls", {}), Observation("x"), st)
    assert "stop exploring" in o.text and "scout" not in o.text
    st = {"max_steps": 10, "step": 6, "changed": [], "scouts": 1, "scouts_max": 3}
    assert "ask a scout" in wander_guard(loop_env.ctx, loop_env.t, Action("ls", {}), Observation("x"), st).text
    st = {"max_steps": 10, "step": 6, "changed": [], "scouts": 3, "scouts_max": 3}
    assert "scout" not in wander_guard(loop_env.ctx, loop_env.t, Action("ls", {}), Observation("x"), st).text


def test_wander_guard_without_scouts_in_the_loop(loop_env):
    loop_env.ctx.cfg["tasks"].update(max_steps=10, scouts_per_attempt=0)
    loop_env.script([act(action="ls", dir=".")] * 6 + happy())
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    nudge = [o for o in loop_env.observations() if "stop exploring" in o]
    assert len(nudge) == 1 and "scout" not in nudge[0]


def test_two_loop_rungs_of_one_attempt_share_the_scout_cap(loop_env):
    loop_env.ctx.cfg["tasks"]["scouts_per_attempt"] = 1
    loop_env.t["attempt_no"] = 1
    loop_env.script([scout(), answer(), act(action="stuck", reason="x")])
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future(), final=False, ladder=True)
    assert loop_env.t["scouts_used"] == {"attempt": 1, "count": 1}
    loop_env.script([scout("again?"), act(action="stuck", reason="x")])
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future(), final=False, ladder=True)
    assert "no scouts left" in loop_env.observations()[0]
    loop_env.t["attempt_no"] = 2  # a new attempt gets a fresh cap
    loop_env.script([scout(), answer(), act(action="stuck", reason="x")])
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future(), final=False, ladder=True)
    assert loop_env.t["scouts_used"] == {"attempt": 2, "count": 1}


def test_pinned_scout_message_holds_only_the_answer(loop_env):
    from proofline.agent_tools import Observation
    loop_env.ctx.hooks.add("post_action", lambda c, t, a, obs, st: Observation(obs.text + "\n[HOOK HINT]", obs.ok, obs.header))
    (loop_env.repo / "big.txt").write_text("\n".join(f"line {i} " + "x" * 70 for i in range(200)))
    loop_env.ctx.cfg["tasks"].update({"context_tokens": 2000, "max_steps": 30})
    reads = [act(action="read", path="big.txt", start=1, end=200)] * 20
    loop_env.script([scout(), answer("PINNED calc.py:1")] + reads + [act(action="stuck", reason="x")])
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    msgs = loop_env.transcript()["messages"]
    i = next(k for k, m in enumerate(msgs) if m["role"] == "user" and m["content"].startswith("[scout answer]"))
    assert msgs[i]["content"] == "[scout answer]\nPINNED calc.py:1" and msgs[i].get("pin") is True
    assert msgs[i + 1]["role"] == "user" and "[HOOK HINT]" in msgs[i + 1]["content"] and not msgs[i + 1].get("pin")
    last = loop_env.calls[-1]["messages"]
    assert any(m["content"] == "[scout answer]\nPINNED calc.py:1" for m in last)
    hint = [m["content"] for m in last if m["content"].startswith("[HOOK HINT]")]
    assert hint and hint[0].endswith(STUB)  # the hint was cleared with the old results
