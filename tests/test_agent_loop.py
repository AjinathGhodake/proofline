import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from proofline import gates
from proofline.agent import GateResult, check_gates, run_agent
from proofline.config import DEFAULTS, deep_merge
from proofline.llm import Reply
from proofline.orchestrator import Ctx

PYTEST = f"{sys.executable} -m pytest -q -rfE -p no:cacheprovider"
CALC = "def add(a, b):\n    return a + b\n"
SUB_TEST = "import calc\n\n\ndef test_sub():\n    assert calc.subtract(3, 1) == 2\n"
ADD_TEST = "import calc\n\n\ndef test_add_again():\n    assert calc.add(1, 2) == 3\n"
TWO_TEST = SUB_TEST + "\n\ndef test_sub_neg():\n    assert calc.subtract(1, 3) == -2\n"


def act(**kw) -> str:
    return json.dumps(kw)


def write_test_action(content):
    return act(action="write", path="tests/test_sub.py", content=content)


def run_test():
    return act(action="test")


def edit_add_subtract():
    return act(action="edit", path="calc.py", old="    return a + b\n",
               new="    return a + b\n\n\ndef subtract(a, b):\n    return a - b\n")


def bad_edit():
    return act(action="edit", path="calc.py", old="    return a + b\n",
               new="    return a + b\n\n\ndef subtract(a, b):\n    return a + b + 0\n")


def fix_edit():
    return act(action="edit", path="calc.py", old="    return a + b + 0\n", new="    return a - b\n")


def done():
    return act(action="done", summary="added subtract")


def stuck(reason, split=None):
    return act(action="stuck", reason=reason, **({"split": split} if split else {}))


def truncated(text):
    return ("TRUNC", text)


def happy():
    return [write_test_action(SUB_TEST), run_test(), edit_add_subtract(), run_test(), done()]


class FakeLLM:
    def __init__(self):
        self.replies, self.calls = [], []

    def chat(self, role, messages, max_tokens=None, temperature=None, tag="", start_after=None, cache_salt="", until=None):
        self.calls.append({"role": role, "messages": [dict(m) for m in messages], "tag": tag,
                           "start_after": start_after, "cache_salt": cache_salt})
        text, model = self.replies.pop(0)
        fin, self.last_loop_cut = "stop", 0
        if isinstance(text, tuple):
            text, fin, self.last_loop_cut = text[1], "length", 500 if text[0] == "LOOP" else 0
        return Reply(text=text, model=model, latency=0.0, prompt_tokens=10, completion_tokens=5, finish_reason=fin)

    def models_for(self, role):
        return ["a/m", "b/m"]

    def note_outcome(self, ok):
        pass


def _git(root, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", *args], cwd=root, check=True, env=env, capture_output=True, text=True).stdout


@pytest.fixture
def loop_env(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text(CALC)
    (repo / "conftest.py").write_text("")
    (repo / ".gitignore").write_text("__pycache__/\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    cfg = deep_merge(DEFAULTS, {"run": {"repo": str(repo), "run_dir": str(tmp_path / "run")},
                                "exec": {"test": PYTEST, "test_one": PYTEST + " {files}", "lint": ""}})
    ctx = Ctx(cfg)
    ctx.ev.quiet = True
    ctx.tc = {"test": PYTEST, "test_one": PYTEST + " {files}", "lint": "", "lang": "python", "framework": "pytest"}
    t = {"id": "T01", "title": "Add subtract", "steps": "Add subtract(a, b) to calc.py", "req_ids": ["R1"],
         "files": ["calc.py"], "new_files": [], "test_file": "tests/test_sub.py", "status": "running",
         "started_at": time.time(), "notes": [], "kind": "build", "attempts": 0}
    ctx.state = {"requirements": [{"id": "R1", "text": "Provide subtract(a, b)", "acceptance": ["subtract(3, 1) is 2"]}],
                 "stale_tests": [], "tasks": [t]}
    ctx.state["baseline"] = gates.run_tests(ctx)
    ctx.llm = FakeLLM()
    events = []
    emit = ctx.ev.emit

    def record(kind, **data):
        events.append((kind, data))
        return emit(kind, **data)
    ctx.ev.emit = record
    base = ctx.git.head()

    def script(replies, models=None):
        models = models or ["a/m"] * len(replies)
        ctx.llm.replies = list(zip(replies, models))

    def transcript():
        f = sorted((tmp_path / "run" / "transcripts").glob("T01-a*-loop.json"))[-1]
        return json.loads(f.read_text())

    def observations():
        return [m["content"] for m in transcript()["messages"][2:] if m["role"] == "user"]

    return SimpleNamespace(
        ctx=ctx, t=t, base=base, repo=repo, script=script, calls=ctx.llm.calls, observations=observations,
        transcript=transcript, events=lambda kind: [d for k, d in events if k == kind],
        git_log=lambda: _git(repo, "log", "--format=%s").splitlines(),
        worktree_clean_at_base=lambda: ctx.git.head() == base and not _git(repo, "status", "--porcelain").strip())


def far_future():
    return time.time() + 600


def test_happy_path_red_then_edit_then_done_commits(loop_env):
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert loop_env.git_log()[0].startswith("T01 [R1] Add subtract (tests:")
    t = loop_env.t
    assert t["commit"] and t["full_suite_checked"] is True and t["tests_added"] == ["tests/test_sub.py"]
    assert t["history"][-1]["steps"] == 5 and t["history"][-1]["models"] == ["a/m"] and t["last_model"] == "a/m"
    assert "calc.py" in t["history"][-1]["changed"]
    steps = loop_env.events("agent.step")
    assert len(steps) == 5 and steps[0]["action"] == "write" and steps[0]["model"] == "a/m"
    assert all(len(s["args"]) <= 200 for s in steps)
    assert loop_env.transcript()["steps"] == 5


def test_run_made_test_edit_passes_the_gates(loop_env):
    loop_env.ctx.state["tasks"].append({"id": "T00", "status": "passed", "tests_created": ["tests/test_calc.py"]})
    edit = act(action="edit", path="tests/test_calc.py", old="== 3\n", new="== 3\n    assert add(2, 2) == 4\n")
    loop_env.script([edit] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert loop_env.t["updated_run_tests"] == ["tests/test_calc.py"]


def test_run_made_test_may_not_lose_its_assertions(loop_env):
    loop_env.ctx.state["tasks"].append({"id": "T00", "status": "passed", "tests_created": ["tests/test_calc.py"]})
    gut = act(action="edit", path="tests/test_calc.py", old="    assert add(1, 2) == 3\n", new="    # nothing\n    pass\n")
    loop_env.script([gut] + happy() + [stuck("gave up")])
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert any("removes 1 assertions" in o for o in loop_env.observations())


def test_deleting_a_run_made_test_is_refused(loop_env):
    loop_env.ctx.state["tasks"].append({"id": "T00", "status": "passed", "tests_created": ["tests/test_calc.py"]})
    (loop_env.repo / "tests" / "test_calc.py").unlink()
    assert any("deleting a test file" in x for x in gates.anticheat(loop_env.ctx, loop_env.base))


def test_gate_failure_feeds_back_instead_of_restarting(loop_env):
    loop_env.script([write_test_action(SUB_TEST), run_test(), bad_edit(), done(), fix_edit(), done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    obs = loop_env.observations()
    assert "acceptance test" in obs[3]          # the failed gate came back as an observation
    assert obs[3].splitlines()[0].startswith("[")  # starts with a header line, so compaction stubs it well


def test_truncated_reply_gets_smaller_action_hint(loop_env):
    loop_env.script([truncated('{"action":"write","path":"tests/test_sub.py","content":"imp')] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert "cut off" in loop_env.observations()[0]
    assert not (loop_env.repo / "tests" / "test_sub.py").read_text().startswith("imp\n")


def test_three_invalid_replies_switch_model(loop_env):
    loop_env.script(["no json", "still none", "nope"] + happy(), models=["a/m"] * 3 + ["b/m"] * 5)
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert [c["start_after"] for c in loop_env.calls[:4]] == [None, None, None, "a/m"]
    sw = loop_env.events("agent.model_switch")
    assert sw and sw[0]["from"] == "a/m" and sw[0]["to"] == "b/m"
    assert loop_env.t["history"][-1]["models"] == ["a/m", "b/m"] and loop_env.t["last_model"] == "b/m"


def test_start_after_from_task_pins_first_call(loop_env):
    loop_env.t["start_after"] = "a/m"
    loop_env.script(happy(), models=["b/m"] * 5)
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert loop_env.calls[0]["start_after"] == "a/m" and "start_after" not in loop_env.t


def test_step_budget_blocks_with_last_gate_note(loop_env):
    loop_env.ctx.cfg["tasks"]["max_steps"] = 4
    loop_env.script([write_test_action(SUB_TEST), run_test(), bad_edit(), done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    note = loop_env.t["notes"][-1]
    assert "step budget" in note and note.split(":", 1)[1].strip()
    assert "acceptance test" in note
    assert loop_env.worktree_clean_at_base()
    assert loop_env.t["history"][-1]["last_gate"]


def test_already_satisfied_commits_test_only(loop_env):
    loop_env.script([write_test_action(ADD_TEST), run_test(), done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "already-satisfied"
    assert loop_env.git_log()[0] == "T01 [R1] test: Add subtract (already satisfied)"
    assert loop_env.ctx.git("show", "--name-only", "--format=", "HEAD").split() == ["tests/test_sub.py"]


def test_already_green_test_rewritten_to_fail_is_not_committed(loop_env):
    loop_env.ctx.cfg["tasks"]["max_steps"] = 4
    loop_env.ctx.full_suite_now = lambda: False   # no full suite run to catch it by accident
    loop_env.script([write_test_action(ADD_TEST), run_test(), write_test_action(SUB_TEST), done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    assert "already satisfied" not in "\n".join(loop_env.git_log())
    last = loop_env.observations()[-1]
    assert last.startswith("[done refused:") and "acceptance test" in last


@pytest.mark.parametrize("content, reason", [(SUB_TEST, "acceptance test red"), ("def test_x(:\n", "syntax")])
def test_already_satisfied_reruns_gates_before_commit(loop_env, content, reason):
    from proofline.agent import _already_satisfied
    (loop_env.repo / "tests" / "test_sub.py").write_text(content)
    sha, g = _already_satisfied(loop_env.ctx, loop_env.t, loop_env.base, "tests/test_sub.py")
    assert not sha and not g.ok and g.reason == reason
    assert loop_env.ctx.git.head() == loop_env.base


def test_stuck_records_split_proposal(loop_env):
    loop_env.script([write_test_action(SUB_TEST),
                     stuck("too big", split=[{"title": "A", "steps": "a", "files": ["calc.py"]}])])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    assert loop_env.t["split_proposal"][0]["title"] == "A"
    assert "too big" in loop_env.t["notes"][-1]
    assert loop_env.worktree_clean_at_base()


def test_cache_salt_is_per_attempt_and_step(loop_env):
    loop_env.script(happy())
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert [c["cache_salt"] for c in loop_env.calls[:2]] == ["T01:1:0", "T01:1:1"]
    assert [c["tag"] for c in loop_env.calls[:2]] == ["T01-s0", "T01-s1"]


def test_dropping_test_cases_fails_gate(loop_env):   # red with 2 cases, later rewritten to 1
    loop_env.ctx.cfg["tasks"]["max_steps"] = 5
    loop_env.script([write_test_action(TWO_TEST), run_test(), write_test_action(SUB_TEST), edit_add_subtract(), done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    assert "fewer test cases" in loop_env.observations()[-1]


def test_refused_write_emits_event(loop_env):
    loop_env.script([act(action="write", path="calc.py", content="x = 1\n")] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    ref = loop_env.events("agent.refused")
    assert ref and ref[0]["action"] == "write" and "failing test first" in ref[0]["why"]


def test_check_gates_reports_red_acceptance_test(loop_env):
    from proofline.agent_tools import Action, Toolbox
    tb = Toolbox(loop_env.ctx, loop_env.t, loop_env.base, "tests/test_sub.py")
    tb.run(Action("write", {"path": "tests/test_sub.py", "content": SUB_TEST}))
    tb.run(Action("test", {}))
    g = check_gates(loop_env.ctx, loop_env.t, loop_env.base, tb)
    assert isinstance(g, GateResult) and not g.ok and "acceptance test" in g.feedback


def test_history_survives_a_timeout(loop_env):
    from proofline.worker import TaskTimeout
    loop_env.script(happy())
    with pytest.raises(TaskTimeout):
        run_agent(loop_env.ctx, loop_env.t, loop_env.base, time.time() - 1)
    assert loop_env.t["history"][-1]["steps"] == 0


# -- run_task wiring


def test_run_task_counts_attempts_and_keeps_number_on_resume(loop_env, monkeypatch):
    from proofline import agent, worker
    seen = []
    monkeypatch.setattr(agent, "run_agent", lambda ctx, t, base, deadline: seen.append(t["attempt_no"]) or "passed")
    loop_env.ctx.state["hard_stop"] = time.time() + 3600
    worker.run_task(loop_env.ctx, loop_env.t)
    worker.run_task(loop_env.ctx, loop_env.t)
    loop_env.t["resuming"] = True
    worker.run_task(loop_env.ctx, loop_env.t)
    assert seen == [1, 2, 2] and "resuming" not in loop_env.t


def test_run_task_pipeline_worker_uses_old_path(loop_env, monkeypatch):
    from proofline import agent, worker
    monkeypatch.setattr(agent, "run_agent", lambda *a: pytest.fail("agent used"))
    monkeypatch.setattr(worker, "_run", lambda ctx, t, base, kws, deadline: "passed")
    loop_env.ctx.state["hard_stop"] = time.time() + 3600
    loop_env.ctx.cfg["tasks"]["worker"] = "pipeline"
    assert worker.run_task(loop_env.ctx, loop_env.t) == "passed"


@pytest.mark.parametrize("setup, why", [(lambda env: env.t.update(kind="remove"), "removal task"),
                                        (lambda env: env.ctx.tc.update(test=""), "no test command")])
def test_run_task_routes_to_pipeline_when_agent_cannot_work(loop_env, monkeypatch, setup, why):
    from proofline import agent, worker
    ran = []
    monkeypatch.setattr(agent, "run_agent", lambda *a: ran.append("agent") or "passed")
    monkeypatch.setattr(worker, "_run", lambda ctx, t, base, kws, deadline: ran.append("pipeline") or "passed")
    loop_env.ctx.state["hard_stop"] = time.time() + 3600
    setup(loop_env)
    assert worker.run_task(loop_env.ctx, loop_env.t) == "passed"
    assert ran == ["pipeline"] and loop_env.t["notes"][-1] == f"pipeline worker used: {why}"


def test_finish_never_writes_an_empty_last_error(loop_env):
    from proofline.worker import _finish
    _finish(loop_env.ctx, loop_env.t, "blocked", "failed after 3 attempts; last error: ")
    assert loop_env.t["notes"][-1] == "failed after 3 attempts; last error: (none recorded; see the task transcript)"


def test_defaults():
    assert DEFAULTS["tasks"]["worker"] == "agent" and DEFAULTS["tasks"]["max_steps"] == 30


# -- why the previous attempt ended reaches the next one


def _second_opening(env):
    from proofline.orchestrator import requeue_for_retry
    requeue_for_retry(env.t, human=False)
    env.t["attempt_no"] = 2
    n = len(env.calls)
    env.script(happy())
    assert run_agent(env.ctx, env.t, env.base, far_future()) == "passed"
    return env.calls[n]["messages"][1]["content"]


def test_retry_after_stuck_names_the_stuck_reason(loop_env):
    loop_env.script([write_test_action(SUB_TEST), stuck("needs the zebra migration first")])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    assert "zebra migration" in loop_env.t["history"][-1]["ended"]
    loop_env.t["notes"] = []  # the reason must come from the history, not only from the notes
    msg = _second_opening(loop_env)
    assert "zebra migration" in msg and "no result" not in msg


def test_retry_after_step_budget_names_the_last_failure(loop_env):
    loop_env.ctx.cfg["tasks"]["max_steps"] = 3
    loop_env.script([write_test_action(SUB_TEST), run_test(),
                     act(action="edit", path="calc.py", old="def zebra():\n", new="x")])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    ended = loop_env.t["history"][-1]["ended"]
    assert "step budget used up" in ended and "was not found" in ended
    loop_env.ctx.cfg["tasks"]["max_steps"] = 30
    loop_env.t["notes"] = []
    msg = _second_opening(loop_env)
    assert "step budget used up" in msg and "was not found" in msg


@pytest.mark.parametrize("exc, why", [("timeout", "task time budget used up"), ("deadline", "run deadline reached"),
                                      ("llm", "model unavailable")])
def test_history_records_why_an_attempt_was_cut_short(loop_env, exc, why):
    from proofline.llm import DeadlineHit, LLMError
    from proofline.worker import TaskTimeout
    err = {"timeout": TaskTimeout(), "deadline": DeadlineHit("hard stop"), "llm": LLMError("all endpoints down")}[exc]

    def boom(*a, **k):
        raise err
    loop_env.ctx.llm.chat = boom
    with pytest.raises(type(err)):
        run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert why in loop_env.t["history"][-1]["ended"]


def test_loop_cut_reply_is_not_reported_as_the_length_limit(loop_env):
    loop_env.script([("LOOP", '{"action":"write","path":"tests/test_sub.py","content":"ab ab ab')] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    first = loop_env.observations()[0]
    assert "repeat" in first and "length limit" not in first


def test_start_after_pin_is_kept_while_the_attempt_runs(loop_env):
    loop_env.t["start_after"] = "a/m"
    seen = []
    chat = loop_env.ctx.llm.chat

    def watching(*a, **k):
        seen.append(loop_env.t.get("start_after"))
        return chat(*a, **k)
    loop_env.ctx.llm.chat = watching
    loop_env.script(happy(), models=["b/m"] * 5)
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert seen == ["a/m"] * 5 and "start_after" not in loop_env.t


@pytest.mark.parametrize("exc", [SystemExit(143), KeyboardInterrupt()])
def test_stopping_the_run_does_not_end_the_attempt(loop_env, exc):
    loop_env.t["start_after"] = "a/m"

    def stop(*a, **k):
        raise exc
    loop_env.ctx.llm.chat = stop
    with pytest.raises(type(exc)):
        run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert loop_env.t["start_after"] == "a/m" and not loop_env.t.get("history")


def test_history_keeps_only_the_action_that_ran(loop_env):
    """A reply with several actions and made-up results must not stay in the conversation: the model then believes
    the later actions ran."""
    first = write_test_action(SUB_TEST)
    loop_env.script([first + run_test() + "The test now passes." + done()] + happy()[1:])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    said = [m["content"] for m in loop_env.transcript()["messages"] if m["role"] == "assistant"]
    assert json.loads(said[0]) == json.loads(first)
    assert "2 more" in loop_env.observations()[0]


def test_interim_report_files_are_not_counted_against_the_next_task(loop_env):
    """After a checkpoint the factory rewrites factory-logs/; when a previous run committed that folder, every next
    task was refused for changing it (seen live: a finished task used up 60 steps)."""
    logs = loop_env.repo / "factory-logs"
    logs.mkdir()
    (logs / "RUN_REPORT.md").write_text("old\n")
    _git(loop_env.repo, "add", "-f", "factory-logs")
    _git(loop_env.repo, "commit", "-qm", "report of an earlier run")
    (logs / "RUN_REPORT.md").write_text("interim\n" * 2000)
    (logs / "events.jsonl").write_text("{}\n")
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.ctx.git.head(), far_future()) == "passed"
    files = _git(loop_env.repo, "show", "--name-only", "--format=", "HEAD").split()
    assert files and not any(f.startswith("factory-logs") for f in files)
    loop_env.ctx.git("add", "-f", "factory-logs")  # the final report still commits it
    assert loop_env.ctx.git.commit_all("report", logs=True)
    assert "factory-logs/events.jsonl" in _git(loop_env.repo, "show", "--name-only", "--format=", "HEAD").split()


def test_same_refused_edit_three_times_switches_model(loop_env):
    nope = act(action="edit", path="calc.py", old="not in the file", new="x")
    loop_env.script([write_test_action(SUB_TEST), run_test(), nope, act(action="read", path="calc.py"), nope, nope,
                     edit_add_subtract(), done()], models=["a/m"] * 6 + ["b/m"] * 2)
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    sw = loop_env.events("agent.model_switch")
    assert len(sw) == 1 and sw[0]["to"] == "b/m" and "refused 3 times" in sw[0]["why"]
    assert loop_env.calls[6]["start_after"] == "a/m" and loop_env.calls[5]["start_after"] is None
    assert "refused 2 times" in loop_env.observations()[4]


def test_done_is_refused_when_existing_code_was_thrown_away(loop_env):
    body = "def keep():\n" + "".join(f"    value_{i} = {i}\n" for i in range(30)) + "    return value_0\n"
    (loop_env.repo / "calc.py").write_text(CALC + "\n\n" + body)
    _git(loop_env.repo, "commit", "-qam", "more")
    base = loop_env.ctx.git.head()
    sub = "\n\ndef subtract(a, b):\n    return a - b\n"
    loop_env.script([write_test_action(SUB_TEST), run_test(), act(action="write", path="calc.py", content=CALC + sub), done(),
                     act(action="write", path="calc.py", content=CALC + "\n\n" + body + sub), done()])
    assert run_agent(loop_env.ctx, loop_env.t, base, far_future()) == "passed"
    assert "done refused: incomplete" in loop_env.observations()[3] and "existing lines were deleted" in loop_env.observations()[3]
    assert "value_29" in (loop_env.repo / "calc.py").read_text()


# ---------------------------------------------------------------- independent review, core tasks

def reviewed(loop_env, *verdicts):
    """roles.review is set: the fake model answers review calls from `verdicts`, the rest from the script."""
    loop_env.ctx.cfg["models"]["roles"] = {"edit": ["a/m", "b/m"], "review": ["b/m"]}
    plain, left, asked = loop_env.ctx.llm.chat, list(verdicts), []

    def chat(role, messages, **kw):
        if role != "review":
            return plain(role, messages, **kw)
        asked.append(messages[-1]["content"])
        return Reply(text=left.pop(0), model="b/m", latency=0.0, prompt_tokens=1, completion_tokens=1, finish_reason="stop")
    loop_env.ctx.llm.chat = chat
    return asked


OK = '{"verdict": "accept", "problems": []}'
NO = '{"verdict": "reject", "problems": [{"kind": "fake", "file": "calc.py", "problem": "always 0", "fix": "subtract"}]}'


def test_reviewer_objection_goes_back_to_the_agent(loop_env):
    (loop_env.repo / "README.md").write_text("Subtraction must be exact.\n")
    asked = reviewed(loop_env, NO, OK)
    loop_env.script(happy() + [done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert "done refused: review" in loop_env.observations()[4] and "always 0" in loop_env.observations()[4]
    assert "Subtraction must be exact." in asked[0] and "def subtract" in asked[0] and "subtract(3, 1) is 2" in asked[0]
    assert [e["ok"] for e in loop_env.events("review.done")] == [False, True]


def test_an_objection_that_stays_blocks_the_task_for_another_model(loop_env):
    reviewed(loop_env, NO, NO, NO)
    loop_env.script(happy() + [done(), done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    assert "still objects after 3 reviews" in loop_env.t["notes"][-1] and "always 0" in loop_env.t["notes"][-1]
    assert loop_env.worktree_clean_at_base() and "still objects" in loop_env.t["history"][-1]["ended"]


def test_an_unusable_reviewer_does_not_block_work(loop_env):
    reviewed(loop_env, "hm", "hm")
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert loop_env.events("review.skipped")


def test_a_test_that_is_green_at_once_is_reviewed_before_it_is_committed(loop_env):
    reviewed(loop_env, NO, OK)
    loop_env.script([write_test_action(ADD_TEST), run_test(), done(), done()])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "already-satisfied"
    assert "done refused: review" in loop_env.observations()[2]


def test_core_task_starts_on_the_review_model(loop_env):
    reviewed(loop_env, OK)
    loop_env.t["core"] = True
    loop_env.ctx.llm.models_for = lambda role: ["b/m", "a/m"] if role == "review" else ["a/m", "b/m"]
    loop_env.script(happy())
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert loop_env.calls[0]["start_after"] == "a/m"  # the next one is b/m


def test_new_type_errors_are_refused_and_old_ones_are_not(loop_env):
    old = "src/a.ts(3,1): error TS1: old one"
    (loop_env.repo / "types.txt").write_text(old + "\n")
    _git(loop_env.repo, "add", "-A")
    _git(loop_env.repo, "commit", "-qm", "types")
    ctx = loop_env.ctx
    ctx.tc["typecheck"] = "cat types.txt; exit 2"
    ctx.state["type_baseline"] = {k: len(v) for k, v in gates.type_errors(ctx).items()}
    assert gates.new_type_errors(ctx) == []
    (loop_env.repo / "types.txt").write_text("src/a.ts(9,1): error TS1: old one\napps/api typecheck: src/b.ts(2,5): error TS2: new one\n")
    assert gates.new_type_errors(ctx) == ["src/b.ts:2: TS2: new one"]  # the old one only moved
    base = ctx.git.head()
    loop_env.script(happy() + [write_test_action(SUB_TEST), act(action="stuck", reason="x")])
    assert run_agent(ctx, loop_env.t, base, far_future()) == "blocked"
    assert "done refused: type errors" in loop_env.observations()[4] and "new one" in loop_env.observations()[4]


# ---------------------------------------------------------------- batched reads, note, task token cap

def test_a_batch_of_reads_runs_in_one_turn(loop_env):
    batch = json.dumps([{"action": "read", "path": "calc.py"}, {"action": "grep", "pattern": "add"}])
    loop_env.script([batch] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert len(loop_env.calls) == 6
    first = loop_env.observations()[0]
    assert "[read calc.py" in first and "[grep add" in first
    assert first.splitlines()[0].startswith("[read calc.py") and "[grep add" in first.splitlines()[0]  # kept when cleared
    said = [m["content"] for m in loop_env.transcript()["messages"] if m["role"] == "assistant"]
    assert json.loads(said[0]) == json.loads(batch)  # the assistant message is the list of what ran


def test_a_batch_holding_an_edit_runs_nothing(loop_env):
    batch = json.dumps([{"action": "read", "path": "calc.py"}, json.loads(edit_add_subtract())])
    loop_env.script([batch] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    first = loop_env.observations()[0]
    assert first.startswith("[invalid reply]") and "one at a time" in first and "[read calc.py" not in first
    assert loop_env.events("agent.step")[0]["action"] == "invalid"


def test_note_action_adds_a_run_note_under_the_ladder(loop_env):
    loop_env.script([act(action="note", text="tests run with pytest -q")] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future(), ladder=True) == "passed"
    assert "tests run with pytest -q" in (loop_env.ctx.run_dir / "notes.md").read_text()
    assert loop_env.observations()[0].startswith("noted")


def test_note_is_an_unknown_action_for_the_default_worker(loop_env):
    loop_env.script([act(action="note", text="tests run with pytest -q")] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    first = loop_env.observations()[0]
    assert first.startswith("[invalid reply]") and "unknown action 'note'" in first and "note," not in first
    assert not (loop_env.ctx.run_dir / "notes.md").exists()
    opening = loop_env.calls[0]["messages"][1]["content"]
    assert '"action": "note"' not in opening and '"action": "plan"' in opening


def test_the_ladder_opening_offers_the_note_action(loop_env):
    from proofline.agent_context import opening_from_pack
    from proofline.pack import build
    text = opening_from_pack(loop_env.ctx, loop_env.t, "tests/test_sub.py", build(loop_env.ctx, loop_env.t, 12000))
    assert '"action": "note"' in text


def test_a_loop_rung_transcript_is_named_by_its_role(loop_env):
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future(), role="fast", ladder=True) == "passed"
    names = sorted(p.name for p in (loop_env.ctx.run_dir / "transcripts").glob("*.json"))
    assert names == ["T01-a1-fast-loop.json"]


def test_the_default_worker_keeps_the_transcript_name(loop_env):
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert [p.name for p in (loop_env.ctx.run_dir / "transcripts").glob("*.json")] == ["T01-a1-loop.json"]


@pytest.mark.parametrize("final", [True, False])
def test_task_token_cap_ends_the_attempt(loop_env, final):
    loop_env.ctx.cfg["tasks"]["max_task_tokens"] = 1000
    chat = loop_env.ctx.llm.chat

    def pricey(*a, **k):
        r = chat(*a, **k)
        return Reply(text=r.text, model=r.model, latency=0.0, prompt_tokens=600, completion_tokens=5,
                     finish_reason=r.finish_reason)
    loop_env.ctx.llm.chat = pricey
    loop_env.script(happy())
    notes = list(loop_env.t["notes"])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future(), final=final) == "blocked"
    assert len(loop_env.calls) == 2
    assert "task token cap" in loop_env.t["history"][-1]["ended"]
    assert loop_env.worktree_clean_at_base()
    if final:
        assert "task token cap" in loop_env.t["notes"][-1]
    else:  # a ladder rung: the ladder escalates, nothing is finished here
        assert loop_env.t["notes"] == notes


def test_no_task_token_cap_by_default():
    assert DEFAULTS["tasks"]["max_task_tokens"] is None


def test_agent_steps_share_a_prefix(loop_env):
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    for prev, nxt in zip(loop_env.calls, loop_env.calls[1:]):  # no compaction at this size: earlier turns are never rewritten
        assert nxt["messages"][:len(prev["messages"])] == prev["messages"]


# ---------------------------------------------------------------- check action

def _check(env):
    from proofline.agent_tools import Action, Toolbox
    return Toolbox(env.ctx, env.t, env.base, "tests/test_sub.py").run(Action("check", {}))


def test_check_reports_only_new_type_errors(loop_env):
    ctx = loop_env.ctx
    (loop_env.repo / "types.txt").write_text("src/a.ts(3,1): error TS1: old one\n")
    ctx.tc["typecheck"] = "cat types.txt; exit 2"
    ctx.state["type_baseline"] = {k: len(v) for k, v in gates.type_errors(ctx).items()}
    (loop_env.repo / "types.txt").write_text("src/a.ts(9,1): error TS1: old one\nsrc/b.ts(2,5): error TS2: new one\n")
    obs = _check(loop_env)
    assert obs.text == "src/b.ts:2: TS2: new one" and len(obs.text) <= 2000
    (loop_env.repo / "types.txt").write_text("".join(f"src/c{i}.ts({i},1): error TS9: {'x' * 150}\n" for i in range(1, 40)))
    assert len(_check(loop_env).text) <= 2000


def test_check_clean_and_unconfigured(loop_env):
    ctx = loop_env.ctx
    ctx.tc.pop("typecheck", None)
    assert _check(loop_env).text == "no type check configured; use the test action"
    (loop_env.repo / "types.txt").write_text("")
    ctx.tc["typecheck"] = "cat types.txt"
    ctx.state["type_baseline"] = {}
    assert _check(loop_env).text == "type check passed (cat types.txt)"
    ctx.tc["typecheck"] = "echo boom: missing tsc; exit 3"
    text = _check(loop_env).text
    assert "\n" not in text and "exit 3" in text and "boom: missing tsc" in text
    ctx.tc["typecheck"] = "python3 -c \"print('A' * 1000 + 'END')\"; exit 4"
    text = _check(loop_env).text
    assert "\n" not in text and "exit 4" in text and text.endswith("A" * 296 + "END") and "A" * 297 not in text


def test_check_with_no_baseline_does_not_list_errors(loop_env):
    ctx = loop_env.ctx
    (loop_env.repo / "types.txt").write_text("src/b.ts(2,5): error TS2: new one\nsrc/c.ts(1,1): error TS3: another\n")
    ctx.tc["typecheck"] = "cat types.txt; exit 2"
    ctx.state.pop("type_baseline", None)
    obs = _check(loop_env)
    assert obs.ok and "no baseline was recorded" in obs.text and "2 errors" in obs.text and "src/b.ts" not in obs.text
    assert gates.new_type_errors(ctx) == []


def test_run_refusal_points_to_check(loop_env):
    from proofline.agent_tools import Action, Toolbox
    obs = Toolbox(loop_env.ctx, loop_env.t, loop_env.base, "tests/test_sub.py").run(Action("run", {"cmd": "curl http://example.com"}))
    assert "command not allowed" in obs.text and "check action" in obs.text


def test_openings_name_the_checks_the_factory_runs(loop_env):
    from proofline.agent_context import opening_from_pack, opening_message
    from proofline.pack import build
    ctx = loop_env.ctx
    ctx.tc["typecheck"] = "pnpm -r typecheck"
    want = f"CHECKS THE FACTORY RUNS: type check: pnpm -r typecheck; tests: {PYTEST} tests/test_sub.py"
    assert want in opening_message(ctx, loop_env.t, "tests/test_sub.py")
    assert want in opening_from_pack(ctx, loop_env.t, "tests/test_sub.py", build(ctx, loop_env.t, 12000))
    ctx.tc.pop("typecheck")
    assert "type check: none;" in opening_message(ctx, loop_env.t, "tests/test_sub.py")
    assert '"action": "check"' in opening_message(ctx, loop_env.t, "tests/test_sub.py")


# ---------------------------------------------------------------- find action and symbol read

TS_SRC = ("export function generateTankPlan(a: number) {\n  return a * 2;\n}\n\n"
          "export function total(xs: number[]) {\n  return xs.length;\n}\n")


def _find_env(env, files=None):
    from proofline.index import build
    for rel, text in (files or {"a.ts": TS_SRC}).items():
        (env.repo / rel).write_text(text)
    env.ctx.index = build(env.repo, sorted(files or {"a.ts": 1}))
    return env


def _tool(env, **args):
    from proofline.agent_tools import Action, Toolbox
    tb = getattr(env, "_tb", None) or Toolbox(env.ctx, env.t, env.base, "tests/test_sub.py")
    env._tb = tb
    return tb.run(Action(args.pop("action"), args))


def test_find_returns_definitions(loop_env):
    _find_env(loop_env)
    obs = _tool(loop_env, action="find", name="generateTankPlan")
    assert obs.text.splitlines()[-1] == "a.ts:1-3 function generateTankPlan" and len(obs.text) <= 1500


def test_find_text_search(loop_env):
    _find_env(loop_env, {"a.ts": TS_SRC, "b.ts": "export function safePlanRevenue() {\n  return 1;\n}\n"})
    obs = _tool(loop_env, action="find", text="safe plan revenue")
    assert "b.ts" in obs.text and "safePlanRevenue" in obs.text and len(obs.text.splitlines()) <= 6


def test_find_unknown_name(loop_env):
    _find_env(loop_env)
    obs = _tool(loop_env, action="find", name="generateTankPlans")
    assert obs.text.startswith("no indexed function/class named generateTankPlans") and "generateTankPlan" in obs.text
    assert _tool(loop_env, action="find", name="zzzqqq").text.startswith("no indexed function/class named zzzqqq")


def test_find_without_index(loop_env):
    loop_env.ctx.index = None
    assert _tool(loop_env, action="find", name="x").text == "code index not available; use grep"


def test_read_symbol(loop_env):
    _find_env(loop_env)
    obs = _tool(loop_env, action="read", path="a.ts", symbol="total")
    assert obs.text.splitlines()[1:4] == ["   5| export function total(xs: number[]) {", "   6|   return xs.length;", "   7| }"]
    assert "[read a.ts 5-7 of 7]" in obs.text.splitlines()[0]
    assert "no definition" in _tool(loop_env, action="read", path="a.ts", symbol="nope").text
    (loop_env.repo / ".env").write_text("A=1\n")
    assert not _tool(loop_env, action="read", path=".env", symbol="A").ok


def test_read_symbol_lists_duplicates_and_caps(loop_env):
    dup = "export function dup() {\n  return 1;\n}\n\nexport function dup(a: number) {\n  return a;\n}\n"
    big = "export function huge() {\n" + "  x;\n" * 300 + "}\n"
    _find_env(loop_env, {"a.ts": dup, "big.ts": big})
    text = _tool(loop_env, action="read", path="a.ts", symbol="dup").text
    assert "1-3" in text and "5-7" in text and "start" in text and "  return" not in text
    assert "6| " in _tool(loop_env, action="read", path="a.ts", symbol="dup", start=5, end=7).text
    obs = _tool(loop_env, action="read", path="big.ts", symbol="huge")
    assert len(obs.text.splitlines()) <= 203 and "more" in obs.text


def test_symbol_lookup_follows_edits(loop_env):
    _find_env(loop_env)
    tb = _tool(loop_env, action="ls", dir=".") and loop_env._tb
    (loop_env.repo / "a.ts").write_text("// pad\n// pad\n" + TS_SRC)
    tb.changed.append("a.ts")
    assert _tool(loop_env, action="find", name="total").text.splitlines()[-1] == "a.ts:7-9 function total"
    assert "[read a.ts 7-9 of 9]" in _tool(loop_env, action="read", path="a.ts", symbol="total").text
    (loop_env.repo / "c.ts").write_text("export function fresh() {\n  return 1;\n}\n")
    tb.changed.append("c.ts")
    assert "c.ts:1-3 function fresh" in _tool(loop_env, action="find", name="fresh").text


def test_find_skips_env_files(loop_env):
    (loop_env.repo / "a").mkdir(exist_ok=True)
    _find_env(loop_env, {"a.ts": TS_SRC, ".env.json": '{"safePlanRevenue": "secret"}\n',
                         "a/.env.ts": "export function hello() {\n  return 1;\n}\n"})
    text = _tool(loop_env, action="find", text="safe plan revenue safePlanRevenue hello").text
    assert ".env" not in text
    obs = _tool(loop_env, action="find", name="hello")
    assert ".env" not in obs.text and obs.text.startswith("no indexed function/class named hello")
    (loop_env.repo / ".env.ts").write_text("export function leaked() {\n  return 1;\n}\n")
    _tool(loop_env, action="ls", dir=".")
    loop_env._tb.changed.append(".env.ts")
    assert ".env" not in _tool(loop_env, action="find", name="leaked").text


def test_symbol_read_numbers_lines_like_the_parser(loop_env):
    src = "// a\x0c b\n// \u2028 c\nexport function odd() {\n  return 1;\n}\n"
    _find_env(loop_env, {"a.ts": src})
    found = _tool(loop_env, action="find", name="odd").text.splitlines()[-1]
    assert found == "a.ts:3-5 function odd"
    out = _tool(loop_env, action="read", path="a.ts", symbol="odd").text.splitlines()
    assert out[0] == "[read a.ts 3-5 of 5]" and out[1].endswith("export function odd() {") and out[3].endswith("}")


def test_find_falls_back_to_a_text_scan_for_unindexed_definitions(loop_env):
    src = ("export class Svc {\n  run() {\n    return 1;\n  }\n}\n"
           "export default {\n  computeTotal: (a: number) => a,\n}\n"
           "const pick = <T>(x: T) => x;\n")
    _find_env(loop_env, {"a.ts": src, "b.ts": "export const x = 1;\n", ".env.ts": "const computeTotal = (a) => a;\n"})
    obs = _tool(loop_env, action="find", name="computeTotal")
    assert obs.text.startswith("no indexed function/class named computeTotal; text matches:")
    assert "a.ts:7: computeTotal: (a: number) => a," in obs.text and ".env" not in obs.text
    assert "a.ts:9:" in _tool(loop_env, action="find", name="pick").text
    assert "closest names" not in obs.text


def test_find_caps_rows_and_names_what_it_used(loop_env):
    files = {f"m{i}.ts": "export function same() {\n  return 1;\n}\n" for i in range(13)}
    _find_env(loop_env, files)
    obs = _tool(loop_env, action="find", name="same")
    assert len([l for l in obs.text.splitlines() if " function same" in l]) == 10 and obs.text.endswith("(+3 more)")
    both = _tool(loop_env, action="find", name="same", text="whatever words")
    assert "used \"name\"" in both.text.splitlines()[0] and "m0.ts:1-3 function same" in both.text


def test_find_and_read_forgive_field_name_slips(loop_env):
    _find_env(loop_env)
    for n in ("Planner.generateTankPlan", "generateTankPlan()", "this.generateTankPlan()"):
        assert _tool(loop_env, action="find", name=n).text.splitlines()[-1] == "a.ts:1-3 function generateTankPlan"
    assert "[read a.ts 5-7 of 7]" in _tool(loop_env, action="read", path="a.ts", name="total").text
    obs = _tool(loop_env, action="read", symbol="total")
    assert not obs.ok and "use find to get the path" in obs.text


def test_read_symbol_on_unparsed_files_says_to_read_by_lines(loop_env):
    big = "export function huge() {\n" + "  x;\n" * 60_000 + "}\n"
    _find_env(loop_env, {"a.ts": TS_SRC, "big.ts": big, "notes.md": "# total\n"})
    for p in ("big.ts", "notes.md"):
        obs = _tool(loop_env, action="read", path=p, symbol="total")
        assert "symbols are not indexed for this file; read by start/end or grep" in obs.text and "use find" not in obs.text
    assert "use find" in _tool(loop_env, action="read", path="a.ts", symbol="nope").text


def test_find_text_search_splits_camel_case(loop_env):
    _find_env(loop_env, {"a.ts": TS_SRC, "b.ts": "export function safePlanRevenue() {\n  return 1;\n}\n"})
    obs = _tool(loop_env, action="find", text="planRevenue")
    assert "b.ts: safePlanRevenue" in obs.text


def test_find_closest_names_skip_env_files(loop_env):
    _find_env(loop_env, {"a.ts": TS_SRC, ".env.ts": "export function secretPlanner() {\n  return 1;\n}\n"})
    obs = _tool(loop_env, action="find", name="secretPlaner")
    assert "secretPlanner" not in obs.text and ".env" not in obs.text


def test_check_crash_and_no_baseline_say_what_to_do_next(loop_env):
    ctx = loop_env.ctx
    ctx.tc["typecheck"] = "echo boom; exit 3"
    assert "the gate does not count type errors when the check crashes; go on with the test action" in _check(loop_env).text
    (loop_env.repo / "types.txt").write_text("src/b.ts(2,5): error TS2: new one\n")
    ctx.tc["typecheck"] = "cat types.txt; exit 2"
    ctx.state.pop("type_baseline", None)
    assert "go on with the test action" in _check(loop_env).text


def test_agent_budget_respects_the_smallest_endpoint_context(loop_env, monkeypatch):
    from proofline import agent
    ctx = loop_env.ctx
    ctx.cfg["models"].update(context_tokens=32768, max_tokens=1000)
    ctx.cfg["tasks"]["context_tokens"] = 40000
    ctx.llm.endpoints = {"a": {"context_tokens": 8000}, "b": {}}
    assert agent.context_budget(ctx, "edit") == int(8000 * 0.8) - 1024
    ctx.llm.endpoints = {"a": {}, "b": {}}
    assert agent.context_budget(ctx, "edit") == int(32768 * 0.8) - 1024
    seen = []
    real = agent.compact
    monkeypatch.setattr(agent, "compact", lambda m, b, **kw: seen.append(b) or real(m, b, **kw))
    ctx.llm.endpoints = {"b": {"context_tokens": 6000}}
    loop_env.script(happy())
    run_agent(ctx, loop_env.t, loop_env.base, time.time() + 600)
    assert seen and set(seen) == {int(6000 * 0.8) - 1024}


def test_opening_tells_the_model_to_find_before_grep(loop_env):
    from proofline.agent_context import opening_message
    text = opening_message(loop_env.ctx, loop_env.t, "tests/test_sub.py")
    assert "Use it before grep" in text and "indexed when this task started" in text


def test_find_text_fallback_ranks_definitions_above_call_sites(loop_env):
    callers = "".join(f"export function c{i}(s: any) {{\n  return s.onChange({i});\n}}\n" for i in range(14))
    callers += "const x = new onChange();\n"
    defs = ("export default {\n  onChange: (e: Event) => e,\n}\n"
            "export const api = { load() { return 1; } };\nexport function onChange(e: Event) {\n  return e;\n}\n")
    _find_env(loop_env, {"a_callers.ts": callers, "z_defs.ts": defs})
    obs = _tool(loop_env, action="find", name="onChange")
    assert obs.text.splitlines()[-1] == "z_defs.ts:5-7 function onChange"  # the indexed definition wins outright
    (loop_env.repo / "z_defs.ts").write_text(defs.split("export const")[0])
    loop_env.ctx.index.update(loop_env.repo, ["z_defs.ts"])
    rows = _tool(loop_env, action="find", name="onChange").text.splitlines()
    assert rows[1] == "z_defs.ts:2: onChange: (e: Event) => e,"
    assert not any("s.onChange(" in r for r in rows) and "a_callers.ts:43: const x = new onChange();" in rows[2]
    (loop_env.repo / "z_defs.ts").write_text("// none\n")
    loop_env.ctx.index.update(loop_env.repo, ["z_defs.ts"])
    (loop_env.repo / "a_callers.ts").write_text(callers.replace("const x = new onChange();\n", ""))
    loop_env.ctx.index.update(loop_env.repo, ["a_callers.ts"])
    only_calls = _tool(loop_env, action="find", name="onChange").text
    assert "a_callers.ts:2: return s.onChange(0);" in only_calls and only_calls.endswith("(+4 more)")


def test_find_batches():
    from proofline.agent_tools import parse_actions
    acts = parse_actions('[{"action":"find","name":"a"},{"action":"read","path":"x"},{"action":"grep","pattern":"p"},{"action":"ls"}]')
    assert [a.name for a in acts] == ["find", "read", "grep", "ls"]


def ls():
    return act(action="ls")


def test_budget_hint_in_last_five_steps(loop_env):
    loop_env.ctx.cfg["tasks"]["max_steps"] = 8
    loop_env.script([ls()] * 3 + happy())
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    obs = loop_env.observations()
    assert "4 steps left" in obs[3]
    assert not any("steps left" in o for o in obs[:2])


def test_wander_guard_fires_once(loop_env):
    loop_env.ctx.cfg["tasks"]["max_steps"] = 10
    loop_env.script([ls()] * 6 + happy())
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert len([o for o in loop_env.observations() if "stop exploring" in o]) == 1
    assert len(loop_env.events("hook.wander_guard")) == 1


def test_pre_task_and_post_task_hooks_run(loop_env):
    from proofline import worker
    calls = []
    loop_env.ctx.hooks.add("pre_task", lambda c, t: calls.append("pre"))
    loop_env.ctx.hooks.add("post_task", lambda c, t, status: calls.append("post:" + status))
    loop_env.ctx.cfg["tasks"]["worker"] = "agent"
    loop_env.ctx.state["hard_stop"] = far_future() + 3600
    loop_env.script(happy())
    assert worker.run_task(loop_env.ctx, loop_env.t) == "passed"
    assert calls == ["pre", "post:passed"]


def test_pre_action_block_reaches_the_model(loop_env):
    from proofline.hooks import Hooks
    cfg = deep_merge(loop_env.ctx.cfg, {"hooks": [{"event": "pre_action", "match": "^edit$", "cmd": "echo frozen >&2; exit 2"}]})
    loop_env.ctx.hooks = Hooks(cfg)
    loop_env.script([write_test_action(SUB_TEST), run_test(), edit_add_subtract(), stuck("frozen")])
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "blocked"
    assert "frozen" in loop_env.observations()[2]
    assert (loop_env.repo / "calc.py").read_text() == CALC


def test_review_is_told_about_run_made_test_edits(loop_env):
    loop_env.ctx.state["tasks"].append({"id": "T00", "status": "passed", "tests_created": ["tests/test_calc.py"]})
    asked = reviewed(loop_env, OK)
    edit = act(action="edit", path="tests/test_calc.py", old="== 3\n", new="== 3\n    assert add(2, 2) == 4\n")
    loop_env.script([edit] + happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert ("This change edits tests written by earlier tasks of this run: tests/test_calc.py. Reason given: added "
            "subtract. Reject it if it weakens what those tests check.") in asked[0]
    assert loop_env.t["done_summary"] == "added subtract"


def test_review_without_run_made_test_edits_has_no_such_line(loop_env):
    asked = reviewed(loop_env, OK)
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert "earlier tasks of this run" not in asked[0]


def test_a_read_batch_gets_one_budget_hint(loop_env):
    loop_env.ctx.cfg["tasks"]["max_steps"] = 6
    batch = json.dumps([{"action": "ls"}, {"action": "ls", "dir": "."}, {"action": "read", "path": "calc.py"}])
    loop_env.script([ls(), ls(), batch] + happy())
    run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future())
    assert loop_env.observations()[2].count("steps left") == 1


def test_review_is_told_migrations_are_generated(loop_env):
    loop_env.ctx.tc["migrations"] = [{"dir": "", "config": "drizzle.config.ts", "out": "drizzle",
                                      "journal": "drizzle/meta/_journal.json", "cmd": "npx drizzle-kit generate"}]
    asked = reviewed(loop_env, OK)
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert 'DATABASE MIGRATIONS ARE GENERATED: "npx drizzle-kit generate"' in asked[0]
    assert "Never reject a change for a migration's file name or number." in asked[0]


def test_review_without_migrations_has_no_migration_rule(loop_env):
    asked = reviewed(loop_env, OK)
    loop_env.script(happy())
    assert run_agent(loop_env.ctx, loop_env.t, loop_env.base, far_future()) == "passed"
    assert "MIGRATIONS ARE GENERATED" not in asked[0]
