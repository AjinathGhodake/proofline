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
