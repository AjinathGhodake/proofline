from pathlib import Path

from proofline import hooks
from proofline.agent_tools import Action, Observation
from proofline.hooks import Hooks


class _Ev:
    def __init__(self):
        self.events = []

    def emit(self, kind, **data):
        self.events.append((kind, data))


class _Ctx:
    def __init__(self, tmp_path, hooks_cfg):
        self.root = Path(tmp_path)
        self.ev = _Ev()
        self.cfg = {"hooks": hooks_cfg}
        self.hooks = Hooks(self.cfg)


T = {"id": "T01"}


def _errors(ctx):
    return [e for e in ctx.ev.events if e[0] == "hook.error"]


def test_builtin_post_action_appends(tmp_path):
    ctx = _Ctx(tmp_path, [])
    ctx.hooks.add("post_action", lambda c, t, a, obs, st: Observation(obs.text + "\nX"))
    out = ctx.hooks.post_action(ctx, T, Action("edit", {}), Observation("ok"), {})
    assert out.text.endswith("\nX")


def test_builtin_that_raises_is_skipped(tmp_path):
    ctx = _Ctx(tmp_path, [])

    def boom(c, t, a, obs, st):
        raise RuntimeError("x")
    ctx.hooks.add("post_action", boom)
    assert ctx.hooks.post_action(ctx, T, Action("edit", {}), Observation("ok"), {}).text == "ok"
    assert len(_errors(ctx)) == 1


def test_shell_pre_action_exit2_blocks(tmp_path):
    ctx = _Ctx(tmp_path, [{"event": "pre_action", "match": "^edit$", "cmd": "echo no >&2; exit 2"}])
    r = ctx.hooks.pre_action(ctx, T, Action("edit", {}), {})
    assert isinstance(r, Observation) and r.ok is False and "no" in r.text
    assert ctx.hooks.pre_action(ctx, T, Action("read", {}), {}) is None


def test_shell_hook_reads_json_stdin(tmp_path):
    cmd = """python3 -c "import json,sys; d=json.load(sys.stdin); print(d['action'], d['task'])\""""
    ctx = _Ctx(tmp_path, [{"event": "post_action", "cmd": cmd}])
    out = ctx.hooks.post_action(ctx, T, Action("edit", {}), Observation("ok"), {})
    assert out.text.endswith("edit T01")


def test_shell_hook_timeout_is_ignored(tmp_path):
    ctx = _Ctx(tmp_path, [{"event": "post_action", "cmd": "sleep 5", "timeout_s": 1}])
    out = ctx.hooks.post_action(ctx, T, Action("edit", {}), Observation("ok"), {})
    assert out.text == "ok" and len(_errors(ctx)) == 1


def test_shell_hook_nonzero_is_ignored(tmp_path):
    ctx = _Ctx(tmp_path, [{"event": "pre_action", "cmd": "exit 1"}])
    assert ctx.hooks.pre_action(ctx, T, Action("edit", {}), {}) is None
    assert len(_errors(ctx)) == 1


def test_shell_output_is_capped(tmp_path):
    ctx = _Ctx(tmp_path, [{"event": "post_action", "cmd": "python3 -c \"print('x'*5000)\""}])
    out = ctx.hooks.post_action(ctx, T, Action("edit", {}), Observation("ok"), {})
    assert len(out.text) - len("ok\n") <= 1000


def test_task_events_use_task_id_and_status(tmp_path):
    cmd = """python3 -c "import json,sys; d=json.load(sys.stdin); open('seen','w').write(str(d['status'])+str(d['action']))\""""
    ctx = _Ctx(tmp_path, [{"event": "post_task", "match": "^T01$", "cmd": cmd}])
    ctx.hooks.post_task(ctx, T, "done")
    assert (tmp_path / "seen").read_text() == "doneNone"


def test_unknown_event_entry_ignored(tmp_path):
    ctx = _Ctx(tmp_path, [{"event": "bogus", "cmd": "exit 2"}])
    assert ctx.hooks.shell == []


def test_get_without_hooks_attr():
    assert hooks.get(object()).pre_action(object(), T, Action("edit", {}), {}) is None


def test_builtins_chain_and_non_observation_is_ignored(tmp_path):
    ctx = _Ctx(tmp_path, [])
    ctx.hooks.add("post_action", lambda c, t, a, obs, st: Observation(obs.text + "\nA"))
    ctx.hooks.add("post_action", lambda c, t, a, obs, st: obs.text + "\nB")  # a str: ignored, reported
    ctx.hooks.add("post_action", lambda c, t, a, obs, st: Observation(obs.text + "\nC"))
    out = ctx.hooks.post_action(ctx, T, Action("edit", {}), Observation("ok"), {})
    assert out.text == "ok\nA\nC" and len(_errors(ctx)) == 1
