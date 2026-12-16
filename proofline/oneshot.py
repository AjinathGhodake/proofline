"""The one-shot and repair rungs: one cheap call over the context pack returns the acceptance test and the code change
together. The test goes in alone first and must run red; only then the code goes in and today's gates decide."""
from __future__ import annotations

from . import gates
from .agent import GateResult, _fail, _review_gate, check_gates
from .agent_tools import Action, Toolbox
from .llm import DeadlineHit, LLMError
from .pack import Pack
from .protocol import PLACEHOLDERS, apply_edits, parse_edits
from .spec import prompt, system
from .toolchain import is_test_path
from .worker import _check_time, _restore, guess_test_file


def run_oneshot(ctx, t: dict, base: str, deadline: float, pack: Pack, repair: str = "") -> GateResult:
    """One `fast` call; on success the change stays in the working tree for the caller to commit, on failure the tree
    is back at base. repair = the gate output of the previous reply, which is sent back after it (same prefix)."""
    tid, attempt_no = t["id"], t.get("attempt_no", 1)
    rung = "repair" if repair else "oneshot"
    test_file = guess_test_file(ctx, t, t["files"])
    t["test_file"] = test_file
    messages = [system(), {"role": "user", "content": pack.text + "\n\n" + prompt(
        "oneshot", test_file=test_file, framework=ctx.tc.get("framework"))}]
    if repair:
        if not t.get("oneshot_reply"):
            return _fail("no reply to repair", "the repair rung needs the reply of an earlier one-shot call")
        messages += [{"role": "assistant", "content": t["oneshot_reply"]},
                     {"role": "user", "content": f"That change failed the gates:\n{repair}\n\nReply again with the "
                                                 "complete test and code change as edit blocks, fixed."}]
    _check_time(deadline)
    ctx.beat(f"{tid} {rung}")
    try:
        rep = ctx.llm.chat("fast", messages, tag=f"{tid}-{rung}", cache_salt=f"{tid}:{attempt_no}:{rung}")
    except DeadlineHit:
        raise
    except LLMError as e:
        return _done(ctx, t, base, rung, "", _fail(f"model unavailable: {e}"[:300], str(e)[:1000]))
    t["oneshot_reply"] = rep.text
    if rep.truncated:
        return _done(ctx, t, base, rung, rep.model, _fail("reply cut off", "the reply was cut off at the length "
                                                                          "limit, so nothing was applied"))
    edits = parse_edits(rep.text)
    ctx.llm.note_outcome(bool(edits))
    bad = [f"{e.path}: {why}" for e in edits if e.path and (why := gates.forbidden_reason(e.path))]
    if bad:
        return _done(ctx, t, base, rung, rep.model, _fail("guard", "the change fails these checks:\n" + "\n".join(bad[:10])))
    vague = [e.path for e in edits if not e.path or e.path.strip("`*") in PLACEHOLDERS]
    if vague:
        return _done(ctx, t, base, rung, rep.model, _fail("edits did not apply", "edit blocks without a real file path: "
                                                          + ", ".join(repr(v) for v in vague[:5])))
    tests = [e for e in edits if is_test_path(e.path)]
    code = [e for e in edits if not is_test_path(e.path)]
    if not tests:
        return _done(ctx, t, base, rung, rep.model, _fail("no acceptance test", f"the reply has no test edit: write the "
                                                                                f"acceptance test in {test_file} first"))
    paths = list(dict.fromkeys(e.path for e in tests))
    if test_file not in paths:  # the model named another test file: that one is the acceptance test
        test_file = t["test_file"] = paths[0]
    tb = Toolbox(ctx, t, base, test_file)
    applied, errs = apply_edits(ctx.root, tests)
    if errs:
        return _done(ctx, t, base, rung, rep.model, _fail("edits did not apply", "\n".join(errs[:10])))
    tb.changed = list(applied)
    obs = tb.run(Action("test", {}))  # classifies the run as the agent loop does: red_seen / already_green / snapshot
    if tb.already_green:
        return _done(ctx, t, base, rung, rep.model, _fail("test passes before the change", f"the acceptance test passes "
                                                          f"before any code change, so it does not test the task:\n{obs.text}"))
    if not tb.red_seen:
        return _done(ctx, t, base, rung, rep.model, _fail("test did not load", obs.text))
    applied, errs = apply_edits(ctx.root, code)
    if errs:
        return _done(ctx, t, base, rung, rep.model, _fail("edits did not apply", "\n".join(errs[:10])))
    tb.changed += [p for p in applied if p not in tb.changed]
    g = check_gates(ctx, t, base, tb)
    if g.ok:
        ctx.beat(f"{tid} review")
        g = _review_gate(ctx, t, base, test_file, {}) or g
    return _done(ctx, t, base, rung, rep.model, g)


def _done(ctx, t: dict, base: str, rung: str, model: str, g: GateResult) -> GateResult:
    if g.ok:
        t.pop("oneshot_reply", None)
    else:
        _restore(ctx, base, None)
    ctx.ev.emit(f"task.{rung}", task=t["id"], model=model, ok=g.ok, reason=g.reason)
    return g
