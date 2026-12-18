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
    if repair:  # the same first two messages as the one-shot call, so the provider's cache hits
        if not (t.get("oneshot_reply") and t.get("oneshot_user")):
            return _fail("no reply to repair", "the repair rung needs the reply of an earlier one-shot call")
        test_file = t["test_file"]
        user = t["oneshot_user"]
    else:
        test_file = guess_test_file(ctx, t, t["files"])
        t["test_file"] = test_file
        user = t["oneshot_user"] = pack.text + "\n\n" + prompt("oneshot", test_file=test_file,
                                                                framework=ctx.tc.get("framework"),
                                                                migrations=gates.migration_rule(ctx))
    messages = [system(), {"role": "user", "content": user}]
    if repair:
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
    # the acceptance test is a NEW test file: an existing test edited here gets no allowance from the gates
    new_tests = [e for e in edits if is_test_path(e.path) and not ctx.git("ls-tree", "--name-only", base, "--",
                                                                            e.path, check=False).strip()]
    paths = list(dict.fromkeys(e.path for e in new_tests))
    if not paths:
        return _done(ctx, t, base, rung, rep.model, _fail("no acceptance test", f"the reply has no new test file: write "
                                                                                f"the acceptance test in {test_file}"))
    if test_file not in paths:  # the model named another new test file: that one is the acceptance test
        test_file = paths[0]
    tests = [e for e in new_tests if e.path == test_file]
    rest = [e for e in edits if not any(e is x for x in tests)]
    tb = Toolbox(ctx, t, base, test_file)
    # any other test file (an existing test, a conftest.py, a second new test) under the agent loop's write rule
    refused = [o.text for p in dict.fromkeys(e.path for e in rest if is_test_path(e.path))
               if (o := tb._gate_write(p))]
    if refused:
        return _done(ctx, t, base, rung, rep.model, _fail("guard", "the change fails these checks:\n"
                                                          + "\n".join(refused[:10])))
    try:
        applied, errs = apply_edits(ctx.root, tests)
        if errs:
            return _done(ctx, t, base, rung, rep.model, _fail("edits did not apply", "\n".join(errs[:10])))
        tb.changed = list(applied)
        obs = tb.run(Action("test", {}))  # classifies the run as the agent loop does: red_seen / already_green / snapshot
        if tb.already_green:
            return _done(ctx, t, base, rung, rep.model, _fail("test passes before the change", "the acceptance test "
                         f"passes before any code change, so it does not test the task:\n{obs.text}"))
        if not tb.red_seen:
            return _done(ctx, t, base, rung, rep.model, _fail("test did not load", obs.text))
        applied, errs = apply_edits(ctx.root, rest)
        if errs:
            return _done(ctx, t, base, rung, rep.model, _fail("edits did not apply", "\n".join(errs[:10])))
        tb.changed += [p for p in applied if p not in tb.changed]
        g = check_gates(ctx, t, base, tb)
        if g.ok:
            ctx.beat(f"{tid} review")
            rounds = {"reviews": t.get("review_rounds_used", 0)}  # counted per task attempt, across one-shot and repair
            g = _review_gate(ctx, t, base, test_file, rounds) or g
            t["review_rounds_used"] = rounds.get("reviews", 0)
        if g.ok:
            t["test_file"] = test_file
        return _done(ctx, t, base, rung, rep.model, g)
    except BaseException:
        _restore(ctx, base, None)
        raise


def _done(ctx, t: dict, base: str, rung: str, model: str, g: GateResult) -> GateResult:
    if g.ok:
        t.pop("oneshot_reply", None)
        t.pop("oneshot_user", None)
    else:
        _restore(ctx, base, None)
    ctx.ev.emit(f"task.{rung}", task=t["id"], model=model, ok=g.ok, reason=g.reason)
    return g
