"""The ladder worker: each task climbs oneshot -> repair -> fast_loop -> strong_loop and ends blocked after the last
rung, so most tasks finish with one cheap call and the strong (Claude) models are used only when the cheaper rungs
failed and the run budget allows. The ladder ends the task exactly once: a loop rung that passes commits and finishes
through run_agent as today; every other end is the ladder's."""
from __future__ import annotations

from . import notes
from .agent import run_agent
from .agent_context import opening_from_pack
from .llm import BudgetExceeded
from .oneshot import run_oneshot
from .pack import build
from .worker import _finish, _safe_restore, commit_message, guess_test_file

RUNGS = ("oneshot", "repair", "fast_loop", "strong_loop")
CAP = "claude cap reached"
DONE = ("passed", "already-satisfied")
_KEYS = ("rung", "rung_why", "rung_gate", "rung_feedback", "oneshot_user", "oneshot_reply")


def _start(ctx, t: dict, pack) -> str:
    if t.get("rung") in RUNGS:  # a resume after a crash: continue on the rung that was running
        return t["rung"]
    for k in _KEYS + ("review_rounds_used", "blocked_reason"):  # a new attempt
        t.pop(k, None)
    if t.get("core") and ctx.cfg["tasks"].get("core_starts_strong"):
        return "strong_loop"
    if not pack.fits:
        ctx.ev.emit("pack.skip", task=t["id"], files=pack.files)
        return "fast_loop"
    return "oneshot"


def _tokens(ctx) -> int:
    return int(getattr(ctx.llm, "tokens_used", 0) or 0)


def _end(ctx, t: dict, status: str, note: str, sha=None) -> str:
    for k in _KEYS:
        t.pop(k, None)
    return _finish(ctx, t, status, note, sha)


def _learned(ctx, t: dict, base: str, rung: str):
    """A rung passed after an earlier one failed a gate: one run note on what fixed it, for the tasks after this one."""
    gate = t.get("rung_gate")
    if not gate:
        return
    changed = ", ".join(p for _s, p in ctx.git.name_status(base) if p != t.get("test_file"))[:120] or "the code"
    notes.add(ctx.run_dir, f"{gate}: fixed on the {rung} rung by changing {changed}"[:240])


def run_ladder(ctx, t: dict, base: str, deadline: float) -> str:
    tid = t["id"]
    pack = build(ctx, t, int(ctx.cfg["tasks"].get("pack_tokens") or 12000))
    try:
        for rung in RUNGS[RUNGS.index(_start(ctx, t, pack)):]:
            t["rung"] = rung
            ctx.save()  # before the rung starts, so a resume continues here
            before = _tokens(ctx)
            why = t.get("rung_why", "")
            if rung in ("oneshot", "repair"):
                g = run_oneshot(ctx, t, base, deadline, pack, repair=t.get("rung_feedback", "") if rung == "repair" else "")
                sha = ""
                if g.ok:
                    sha = ctx.git.commit_all(commit_message(t, g.summary))
                    if not sha:
                        _safe_restore(ctx, base)
                        g.ok, g.reason, g.feedback = False, "no change", "the change committed nothing"
                ctx.ev.emit("ladder.rung", task=tid, rung=rung, ok=g.ok, reason=g.reason, tokens=_tokens(ctx) - before)
                if g.ok:
                    tf = t["test_file"]
                    existed = bool(ctx.git("ls-tree", "--name-only", base, "--", tf, check=False).strip())
                    t.update(test_result=g.summary, full_suite_checked=g.full_checked, tests_added=[tf],
                             tests_created=[] if existed else [tf])  # a file already at base is never a stale test
                    _learned(ctx, t, base, rung)
                    return _end(ctx, t, "passed", f"ladder: {rung}", sha)
                t["rung_why"], t["rung_feedback"] = g.reason, g.feedback[:6000]
                t["rung_gate"] = g.reason
                continue
            strong = rung == "strong_loop"
            if strong and not ctx.llm.strong_available():
                ctx.ev.emit("ladder.rung", task=tid, rung=rung, ok=False, reason=CAP, tokens=0)
                t["blocked_reason"] = CAP
                return _end(ctx, t, "blocked", f"{CAP}; last rung: {why or 'none'}")
            test_file = guess_test_file(ctx, t, t["files"])
            try:
                status = run_agent(ctx, t, base, deadline, role="strong" if strong else "fast",
                                   opening=opening_from_pack(ctx, t, test_file, pack, why), final=False, ladder=True)
            except BudgetExceeded:
                if not strong:
                    raise
                _safe_restore(ctx, base)
                ctx.ev.emit("ladder.rung", task=tid, rung=rung, ok=False, reason=CAP, tokens=_tokens(ctx) - before)
                t["blocked_reason"] = CAP
                return _end(ctx, t, "blocked", f"{CAP}; last rung: {why or 'none'}")
            last = (t.get("history") or [{}])[-1]
            ok = status in DONE
            ctx.ev.emit("ladder.rung", task=tid, rung=rung, ok=ok, reason="" if ok else (last.get("ended") or "")[:300],
                        tokens=_tokens(ctx) - before)
            if ok:  # run_agent committed and finished the task
                _learned(ctx, t, base, rung)
                for k in _KEYS:
                    t.pop(k, None)
                ctx.save()
                return status
            t["rung_why"] = last.get("ended") or "no result recorded"
            t["rung_gate"] = (last.get("last_gate") or "").split(":", 1)[0]
        return _end(ctx, t, "blocked", f"ladder: every rung failed; last: {t.get('rung_why') or 'no result recorded'}"[:600])
    except Exception:  # the attempt ended (time, model outage, a bug): a new attempt climbs from the start again
        for k in _KEYS:
            t.pop(k, None)
        raise
