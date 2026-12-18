"""One task as an agent loop: the model acts one JSON action at a time, code runs the tools and, on done, the gates."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from . import gates, hooks
from .agent_context import _helpers, _package_dir, _read, compact, opening_message, project_docs
from .agent_tools import ACTIONS, Observation, Toolbox, first_action_end, parse_actions
from .llm import DeadlineHit, LLMError
from .protocol import ParseError
from .spec import Invalid, ask_json, prompt, system
from .subagent import run_scout
from .toolchain import is_test_path
from .util import trim_output, write_json
from .worker import TEST_CASE, TaskTimeout, _check_time, _finish, _green, _reqs_for, _restore, commit_message, env_hint, guess_test_file

MAX_INVALID = 3
MAX_SAME_REFUSED = 3  # the same refused edit/write/run this many times: another model takes over
GATE_OUT = 3000


@dataclass
class GateResult:
    ok: bool
    reason: str
    feedback: str
    summary: str = ""
    full_checked: bool = False


def _fail(reason: str, feedback: str) -> GateResult:
    return GateResult(False, reason, feedback)


def check_gates(ctx, t: dict, base: str, tb: Toolbox) -> GateResult:
    """Today's gates in today's order (see worker._run): syntax, anti-cheat, acceptance test cases kept, the acceptance
    test green, the full suite against the baseline when it is due, lint."""
    removal = t.get("kind") == "remove"
    stale = list(ctx.state.get("stale_tests", []))
    changed = [p for s, p in ctx.git.name_status(base) if s != "D"]
    syn = gates.syntax_errors(ctx, changed)
    if syn:
        return _fail("syntax", "the change has syntax errors:\n" + "\n".join(syn[:10]))
    made = gates.run_made_tests(ctx, t)
    allow = stale + [tb.test_file] + (ctx.stale_test_files(t) if removal else [])
    if t.get("allow_test_edits") and not removal:
        edited = [p for s, p in ctx.git.name_status(base) if s == "M" and is_test_path(p) and p != tb.test_file]
        if edited:
            t["updated_existing_tests"] = edited
    # run-made tests may be corrected but are not in `allow`: deleting one or dropping its assertions stays a problem
    t["updated_run_tests"] = [p for s, p in ctx.git.name_status(base) if s == "M" and p in made and p != tb.test_file]
    problems = gates.anticheat(ctx, base, protected=None, allow_test_changes=allow, allow_test_delete=removal)
    if problems:
        return _fail("guard", "the change fails these checks:\n" + "\n".join(problems[:10]))
    mig = gates.migration_problems(ctx, base)
    if mig:
        return _fail("migrations", "the database migrations are not right:\n" + "\n".join(mig[:5]))
    hollow = gates.hollow(ctx, t, base)
    if hollow:
        return _fail("incomplete", "the change is not a finished, working feature:\n" + "\n".join(hollow[:10]))
    types = gates.new_type_errors(ctx)
    if types:
        return _fail("type errors", "your change adds type errors (the project's own type check):\n" + "\n".join(types[:12]))
    for p, old in tb.red_snapshot.items():
        f = Path(ctx.root) / p
        now = f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""
        old_n, new_n = len(TEST_CASE.findall(old)), len(TEST_CASE.findall(now))
        if new_n < old_n:
            return _fail("test cases dropped", f"{p} has fewer test cases than when it ran red ({old_n} -> {new_n}); "
                                               "put the dropped cases back and make the code pass them")
    test_res = None
    if ctx.tc.get("test"):
        if not (tb.red_seen or tb.already_green):
            return _fail("no red test", f"the acceptance test {tb.test_file} has not run red yet: write it, run the test "
                                        "action until it fails on an assertion, then change the code")
        test_res = gates.run_tests(ctx, [tb.test_file])
        if not _green(test_res, ctx.state.get("baseline", {}).get("failing", [])):
            out = test_res.get("output", "")
            return _fail("acceptance test red", f"the acceptance test still fails ({gates.summarize(test_res)}):\n"
                         + trim_output(out, GATE_OUT) + env_hint(out))
    full = None
    if ctx.full_suite_now():
        started = time.monotonic()
        full = gates.run_tests(ctx)
        gates.record_full_suite_run(ctx.state, time.monotonic() - started)
    if full is not None:
        reg = gates.regressions(ctx.state["baseline"], full, stale + (ctx.stale_test_files(t) if removal else []))
        if reg:
            return _fail("regression", gates.regression_feedback(reg, full, "your change broke tests that passed before:"))
    ok, lint_out = gates.lint(ctx, changed)
    if not ok:
        if ctx.cfg["exec"]["lint_blocking"]:
            return _fail("lint", "lint failed:\n" + lint_out[-2000:])
        t.setdefault("notes", []).append("lint warnings (non-blocking)")
    return GateResult(True, "", "", gates.summarize(full or test_res or {"skipped_run": True}), full is not None)


def run_tests_note(t: dict, summary: str) -> str:
    """The review line on tests written earlier in this run that the change edits; "" when it edits none."""
    made = t.get("updated_run_tests") or []
    return (f"This change edits tests written by earlier tasks of this run: {', '.join(made)}. Reason given: "
            f"{' '.join(str(summary).split())[:500] or '(none)'}. Reject it if it weakens what those tests check.\n") if made else ""


def _migration_review_note(ctx) -> str:
    rule = gates.migration_rule(ctx)
    return rule + "Never reject a change for a migration's file name or number.\n" if rule else ""


def review(ctx, t: dict, base: str, test_file: str, summary: str = "") -> list[str]:
    """Another model reads the change against the requirement and the project's docs. Returns what must be fixed.
    summary is the done action's, which is the only reason given for editing a run-made test."""
    root = Path(ctx.root)
    changed = [p for s, p in ctx.git.name_status(base) if s != "D"]
    imported = [h for p in changed for h in _helpers(ctx, p, _package_dir(root, p))]
    near = list(dict.fromkeys(changed + imported + [f for f in t.get("files") or []]))[:12]
    reqs = "\n".join(f"{r['id']}: {r['text']}\n" + "\n".join(f"  - {a}" for a in r.get("acceptance", [])) for r in _reqs_for(ctx, t))
    later = "; ".join(x["title"] for x in ctx.state.get("tasks", []) if x.get("status") == "pending") or "(none)"
    user = prompt("review", task=t.get("title", ""), steps=t.get("steps", ""), requirements=reqs, later=later,
                  run_tests=run_tests_note(t, summary) + _migration_review_note(ctx), docs=project_docs(ctx), diff=gates.review_diff(ctx, ctx.git.diff(base, unified=3))[:24000],
                  sources="\n".join(f"### {p}\n```\n{_read(ctx, p, 9000)}\n```" for p in near))

    def valid(obj):
        if str(obj.get("verdict")).lower() not in ("accept", "reject"):
            raise Invalid('"verdict" must be "accept" or "reject"')
        bad = [p for p in obj.get("problems") or [] if isinstance(p, dict) and p.get("problem")]
        if str(obj["verdict"]).lower() == "accept":
            return []
        if not bad:
            raise Invalid('a "reject" needs at least one problem')
        return [f"[{p.get('kind', '')}] {p.get('file', '')}: {p['problem']} Fix: {p.get('fix', '')}"[:700] for p in bad[:6]]
    strong = t.get("core") and t.get("rung") and getattr(ctx.llm, "strong_available", lambda: False)()
    if strong:  # a core task is never committed unreviewed because the strong model failed or hit the cap
        try:
            return ask_json(ctx, "strong", user, valid, f"{t['id']}-review", tries=2)
        except DeadlineHit:
            raise
        except (Invalid, LLMError) as e:
            ctx.ev.emit("review.fallback", task=t["id"], error=str(e)[:300])
    return ask_json(ctx, "review", user, valid, f"{t['id']}-review", tries=2)


def _review_gate(ctx, t: dict, base: str, test_file: str, st: dict, summary: str = "") -> GateResult | None:
    """None = go on and commit. An unusable reviewer never blocks work; an objection that stays is put on record."""
    limit = int(ctx.cfg["tasks"].get("review_rounds") or 0)
    if not limit or not (ctx.cfg["models"].get("roles") or {}).get("review"):
        return None
    try:
        problems = review(ctx, t, base, test_file, summary)
    except (Invalid, LLMError) as e:
        ctx.ev.emit("review.skipped", task=t["id"], error=str(e)[:300])
        return None
    st["reviews"] = st.get("reviews", 0) + 1
    ctx.ev.emit("review.done", task=t["id"], round=st["reviews"], ok=not problems, problems=problems)
    if not problems:
        return None
    if st["reviews"] >= limit:  # not passed: the retry ladder gives it to another model, then splits it
        return _fail("review exhausted", f"the reviewer still objects after {st['reviews']} reviews: " + " | ".join(problems))
    return _fail("review", "an independent reviewer found that this does not really work yet:\n- " + "\n- ".join(problems))


def _already_satisfied(ctx, t: dict, base: str, test_file: str) -> tuple[str, GateResult]:
    """The acceptance test was green before any code change: commit it alone, as worker._run does, after the gates
    that apply to a test-only change (syntax, anti-cheat, the test green again, the full suite when due)."""
    syn = gates.syntax_errors(ctx, [test_file])
    if syn:
        return "", _fail("syntax", "the acceptance test has syntax errors:\n" + "\n".join(syn[:10]))
    problems = gates.anticheat(ctx, base, protected=None,
                               allow_test_changes=list(ctx.state.get("stale_tests", [])) + [test_file])
    if problems:
        return "", _fail("guard", "the change fails these checks:\n" + "\n".join(problems[:10]))
    r = gates.run_tests(ctx, [test_file])
    if not _green(r, ctx.state.get("baseline", {}).get("failing", [])):
        out = r.get("output", "")
        return "", _fail("acceptance test red", f"the acceptance test fails now ({gates.summarize(r)}):\n"
                         + trim_output(out, GATE_OUT) + env_hint(out))
    full = gates.run_tests(ctx) if ctx.full_suite_now() else None
    reg = gates.regressions(ctx.state["baseline"], full, ctx.state.get("stale_tests", [])) if full is not None else []
    if reg:
        return "", _fail("regression", gates.regression_feedback(
            reg, full, "the acceptance test is green, but adding it broke tests that passed before:"))
    sha = ctx.git.commit_all(commit_message(t, already=True))
    if not sha:
        return "", _fail("no change", "nothing to commit: write the acceptance test, run it, then call done")
    return sha, GateResult(True, "", "", gates.summarize(full or r), full is not None)


def _next_model(ctx, ref: str, role: str = "edit") -> str:
    refs = list(ctx.llm.models_for(role)) if hasattr(ctx.llm, "models_for") else []
    return refs[(refs.index(ref) + 1) % len(refs)] if ref in refs else ""


def _split(raw) -> list[dict]:
    out = []
    for s in raw if isinstance(raw, list) else []:
        if isinstance(s, dict) and str(s.get("title") or "").strip():
            files = s.get("files") if isinstance(s.get("files"), list) else []
            out.append({"title": str(s["title"])[:120], "steps": str(s.get("steps") or "")[:800],
                        "files": [str(f) for f in files][:10]})
    return out


def _cut_short(e: Exception) -> str:
    """Why an exception ended the attempt, in the words run_task's notes use."""
    if isinstance(e, TaskTimeout):
        return "task time budget used up"
    if isinstance(e, DeadlineHit):
        return "run deadline reached"
    if isinstance(e, LLMError):
        return f"model unavailable: {e}"[:300]
    return f"internal error: {type(e).__name__}: {e}"[:300]


def context_budget(ctx, role: str) -> int:
    """The size compact() keeps the conversation under: below the models' and tasks' context_tokens and below the
    smallest context_tokens of the endpoints serving this role, so the cache-stable compaction always acts before
    llm.fit() would cut into the opening message on every call (and move the cut, losing the prompt cache)."""
    tcfg, mcfg = ctx.cfg["tasks"], ctx.cfg["models"]
    mt = max(int(mcfg["max_tokens"]), int(mcfg.get("min_max_tokens", 1024)))  # what llm.chat reserves for the reply
    budget = min(int(int(mcfg["context_tokens"]) * 0.8) - mt, int(tcfg.get("context_tokens") or 10 ** 9))
    eps = getattr(ctx.llm, "endpoints", None) or {}
    for ref in (ctx.llm.models_for(role) if hasattr(ctx.llm, "models_for") else []):
        ep = eps.get(ref.split("/", 1)[0]) or {}
        if ep.get("context_tokens"):
            budget = min(budget, int(int(ep["context_tokens"]) * 0.8) - mt)
    return budget


def run_agent(ctx, t: dict, base: str, deadline: float, role: str = "edit", opening: str | None = None,
              final: bool = True, ladder: bool = False) -> str:
    """role: the model chain the loop uses; opening: the first user message instead of opening_message(...);
    final=False (a ladder rung that is not the last): a blocked end is only recorded, the caller ends the task;
    ladder=True (a ladder loop rung): the note action is offered, and review rounds count against the task attempt's
    total in t["review_rounds_used"] (shared with the one-shot, repair and other loop rungs)."""
    tid, attempt_no = t["id"], t.get("attempt_no", 1)
    tcfg = ctx.cfg["tasks"]
    max_steps = int(tcfg.get("max_steps", 30))
    keep_recent = int(tcfg.get("keep_recent_tokens") or 0) or None
    token_cap = int(tcfg.get("max_task_tokens") or 0) or None
    budget = context_budget(ctx, role)
    test_file = guess_test_file(ctx, t, t["files"])
    t["test_file"] = test_file
    existed = (Path(ctx.root) / test_file).exists()
    t["attempts"] = t.get("attempts", 0) + 1
    tb = Toolbox(ctx, t, base, test_file)
    messages = [system(), {"role": "user", "content": opening or opening_message(ctx, t, test_file)}]
    tpath = Path(ctx.run_dir) / "transcripts" / (f"{tid}-a{attempt_no}-loop.json" if role == "edit"
                                                  else f"{tid}-a{attempt_no}-{role}-loop.json")
    if role == "edit" and t.get("core") and not t.get("start_after") and hasattr(ctx.llm, "models_for"):  # the central rules: the review model
        strong, refs = list(ctx.llm.models_for("review"))[:1], list(ctx.llm.models_for("edit"))
        if strong and strong[0] in refs[1:]:
            t["start_after"] = refs[refs.index(strong[0]) - 1]
    pin = t.get("start_after")  # kept until the attempt ends, so a resume after a crash starts on the same model
    models: list[str] = []
    scouts_max = int(tcfg.get("scouts_per_attempt") or 0)
    used = t.get("scouts_used") or {}
    if used.get("attempt") != attempt_no:  # the cap is per task attempt, shared by the ladder's loop rungs
        used = {"attempt": attempt_no, "count": 0}
    t["scouts_used"] = used
    # a pre-task scout's tokens count toward this attempt's token cap, charged once (to its first loop)
    st = {"step": 0, "last_gate": "", "last_fail": "", "ended": "", "recorded": False,
          "prompt_tokens": int(t.pop("scout_tokens", 0) or 0),
          "reviews": t.get("review_rounds_used", 0) if ladder else 0, "max_steps": max_steps,
          "changed": tb.changed, "test_file": test_file, "scouts": used["count"], "scouts_max": scouts_max}
    H = hooks.get(ctx)

    def act_with_hooks(b, builtins=True):
        """One tool action between the pre_action and post_action hooks; a pre_action block replaces the run."""
        o = H.pre_action(ctx, t, b, st)
        return H.post_action(ctx, t, b, o if o is not None else tb.run(b), st, builtins=builtins)
    actions = tuple(x for x in ACTIONS if (ladder or x != "note") and (scouts_max or x != "scout"))  # only the ladder reads run notes
    pinned = ""  # a scout answer: its own message, kept whole by compact(); what hooks add goes in the next, unpinned

    def scout(b):
        """A scout between the same hooks as a tool action (its own child steps get none). A pre_action block or the
        per-attempt cap costs the parent this turn but starts no scout. Returns (observation, answer to pin): the
        answer alone is pinned, so a hint a post_action hook added is not carried for the rest of the attempt."""
        blocked = H.pre_action(ctx, t, b, st)
        question = str(b.args.get("question") or "").strip()
        if blocked is not None:
            o = blocked
        elif not question:
            o = Observation('[scout refused]\nsend {"action": "scout", "question": "..."} with a question', ok=False)
        elif st["scouts"] >= scouts_max:
            o = Observation(f"[scout refused]\nno scouts left: this attempt used all {scouts_max}; read the code yourself", ok=False)
        else:
            st["scouts"] = used["count"] = st["scouts"] + 1
            o, tokens = run_scout(ctx, t, tb, question, f"{tid}-a{attempt_no}-scout{st['scouts']}", deadline)
            st["prompt_tokens"] += tokens
        hooked = H.post_action(ctx, t, b, o, st)
        if blocked is None and o.ok and hooked.text.startswith(o.text):  # only an answer is ok
            return Observation(hooked.text[len(o.text):].lstrip("\n"), hooked.ok, hooked.header), o.text
        return hooked, ""
    invalid = 0
    refused: dict[tuple, int] = {}

    def record():
        if not st["recorded"]:
            st["recorded"] = True
            t.pop("start_after", None)
            t.setdefault("history", []).append({"attempt_no": attempt_no, "models": list(models), "steps": st["step"],
                                                "changed": list(tb.changed), "last_gate": st["last_gate"],
                                                "ended": st["ended"] or st["last_gate"]})

    def end(status: str, note: str, sha=None) -> str:
        st["ended"] = st["ended"] or note
        record()
        if status == "blocked" and not final:
            return status
        return _finish(ctx, t, status, note, sha)

    def commit_done(sha: str, g: GateResult, status: str, note: str, summary: str) -> str:
        t["test_result"] = g.summary
        t["done_summary"] = summary
        t["full_suite_checked"] = g.full_checked
        t["tests_added"] = [test_file]
        t["tests_created"] = [] if existed else [test_file]
        return end(status, note, sha)

    def logged(rep, action: str, args: str, ok: bool, chars: int):
        ctx.ev.emit("agent.step", task=tid, step=st["step"], action=action, args=args, ok=ok, obs_chars=chars,
                    model=rep.model, tokens=rep.prompt_tokens + rep.completion_tokens)
        write_json(tpath, {"task": tid, "attempt_no": attempt_no, "test_file": test_file, "steps": st["step"],
                           "models": models, "messages": messages})

    try:
        while st["step"] < max_steps:
            if token_cap and st["prompt_tokens"] > token_cap:
                _restore(ctx, base, None)
                st["ended"] = (f"task token cap: {st['prompt_tokens']} prompt tokens over {st['step']} calls passed "
                               f"{token_cap}; last failure: {st['last_fail'] or st['last_gate'] or 'none recorded'}")
                return end("blocked", st["ended"])
            step = st["step"]
            _check_time(deadline)
            ctx.beat(f"{tid} step {step + 1}")
            rep = ctx.llm.chat(role, compact(messages, budget, protect_tokens=keep_recent), tag=f"{tid}-s{step}",
                               cache_salt=f"{tid}:{attempt_no}:{step}", start_after=pin, until=first_action_end)
            st["step"] = step + 1
            st["prompt_tokens"] += int(rep.prompt_tokens or 0)
            if rep.model and rep.model not in models:
                models.append(rep.model)
            t["last_model"] = rep.model
            messages.append({"role": "assistant", "content": rep.text})
            action, args, a, why = "invalid", "", None, ""
            if rep.truncated:
                action = "truncated"
            else:
                try:
                    batch = parse_actions(rep.text, actions)
                    a = batch[0]
                except ParseError as e:
                    why = str(e)
            if a is None:
                invalid += 1
                if rep.truncated and getattr(ctx.llm, "last_loop_cut", 0):
                    header = "[reply cut off]"
                    text = (f"{header}\nYour reply started repeating itself, so it was cut there and nothing ran. "
                            "Send one short JSON action, without repeating text.")
                elif rep.truncated:
                    header = "[reply cut off]"
                    text = (f"{header}\nYour reply was cut off at the length limit before the action was complete, so "
                            "nothing ran. Send a smaller action: change a few lines with edit instead of rewriting a "
                            "whole file, or write a big file in parts.")
                else:
                    header = "[invalid reply]"
                    text = f"{header}\n{why}. Reply with one JSON action and nothing else."
                if invalid >= MAX_INVALID:
                    ctx.ev.emit("agent.model_switch", task=tid, **{"from": rep.model, "to": _next_model(ctx, rep.model, role)},
                                why=f"{invalid} invalid replies in a row")
                    pin, invalid = rep.model, 0
                obs = Observation(text, ok=False, header=header)
            elif len(batch) > 1:  # reads only (parse_actions refuses anything else in a list): all of them, one message
                invalid = 0
                ran = [{"action": b.name, **b.args} for b in batch]
                messages[-1]["content"] = json.dumps(ran, ensure_ascii=False)
                action, args = "+".join(b.name for b in batch), json.dumps(ran, ensure_ascii=False)[:200]
                parts = [act_with_hooks(b, builtins=False) for b in batch]  # shell hooks per item
                header = " ".join(o.header or o.text.splitlines()[0][:120] for o in parts)  # the line a cleared result keeps
                obs = Observation(header + "\n\n" + "\n\n".join(o.text for o in parts), ok=all(o.ok for o in parts),
                                  header=header)
                obs = H.post_action(ctx, t, batch[-1], obs, st, shell=False)  # built-ins once, on the whole batch
                if batch[-1].note:
                    obs.text += f"\n[note: {batch[-1].note}]"
            else:
                invalid = 0
                # only what ran stays in the conversation: extra actions and made-up results would be believed later
                messages[-1]["content"] = json.dumps({"action": a.name, **a.args}, ensure_ascii=False)
                action, args = a.name, json.dumps(a.args, ensure_ascii=False)[:200]
                if a.name == "stuck":
                    reason = str(a.args.get("reason") or "no reason given").strip()[:300]
                    split = _split(a.args.get("split"))
                    if split:
                        t["split_proposal"] = split
                    _restore(ctx, base, None)
                    logged(rep, action, args, True, 0)
                    return end("blocked", f"agent stuck: {reason}")
                if a.name == "done":
                    summary = " ".join(str(a.args.get("summary") or "").split())[:500]
                    if tb.already_green and not [c for c in tb.changed if c != test_file]:
                        ctx.beat(f"{tid} review")
                        sha, g = "", _review_gate(ctx, t, base, test_file, st, summary)  # a weak test is green at once too
                        if g is None:
                            sha, g = _already_satisfied(ctx, t, base, test_file)
                        if g.ok:
                            logged(rep, action, args, True, 0)
                            return commit_done(sha, g, "already-satisfied",
                                               "behaviour already present; acceptance test added", summary)
                    else:
                        g = check_gates(ctx, t, base, tb)
                        if g.ok:
                            ctx.beat(f"{tid} review")
                            g = _review_gate(ctx, t, base, test_file, st, summary) or g
                        if g.ok:
                            sha = ctx.git.commit_all(commit_message(t, g.summary))
                            if sha:
                                logged(rep, action, args, True, 0)
                                return commit_done(sha, g, "passed", f"agent: {st['step']} steps", summary)
                            g = _fail("no change", "your edits changed nothing; make the change the task asks for")
                    st["last_gate"] = " ".join(f"{g.reason}: {g.feedback}".split())[:300]
                    if g.reason == "review exhausted":
                        _restore(ctx, base, None)
                        st["ended"] = " ".join(g.feedback.split())[:600]
                        return end("blocked", st["ended"])
                    header = f"[done refused: {g.reason}]"
                    obs = Observation(f"{header}\n{g.feedback}\nFix this, then call done again.", ok=False, header=header)
                elif a.name == "scout":
                    obs, pinned = scout(a)
                else:
                    obs = act_with_hooks(a)
                    if not obs.ok and a.name in ("edit", "write", "run"):
                        ctx.ev.emit("agent.refused", task=tid, action=a.name, why=obs.text.splitlines()[0][:300])
                        key = (a.name, str(a.args.get("path") or a.args.get("cmd")), str(a.args.get("old") or "").strip())
                        refused[key] = refused.get(key, 0) + 1
                        if refused[key] >= 2:
                            obs.text += (f"\n[this same {a.name} has now been refused {refused[key]} times: sending it again "
                                         "cannot work, so do something different]")
                        if refused[key] >= MAX_SAME_REFUSED:
                            refused[key] = 0
                            ctx.ev.emit("agent.model_switch", task=tid, **{"from": rep.model, "to": _next_model(ctx, rep.model, role)},
                                        why=f"the same {a.name} was refused {MAX_SAME_REFUSED} times")
                            pin = rep.model
                if a.note:
                    obs.text += f"\n[note: {a.note}]"
            if not obs.ok:
                st["last_fail"] = " ".join(" ".join(obs.text.splitlines()[:3]).split())[:300]
            if tb.todo and action != "plan":
                obs.text += "\n[your plan]\n" + "\n".join(f"- {x}" for x in tb.todo)
            if pinned:
                messages.append({"role": "user", "content": pinned, "pin": True})
            if obs.text or not pinned:
                messages.append({"role": "user", "content": obs.text})
            logged(rep, action, args, obs.ok, len(pinned) + len(obs.text))
            pinned = ""
        _restore(ctx, base, None)
        st["ended"] = (f"step budget used up after {st['step']} steps; last failure: "
                       f"{st['last_fail'] or st['last_gate'] or 'none recorded'}")
        return end("blocked", f"step budget used up after {st['step']} steps: "
                              f"{st['last_gate'] or 'no gate result recorded'}")
    except Exception as e:
        st["ended"] = st["ended"] or _cut_short(e)
        raise
    except (SystemExit, KeyboardInterrupt):  # the run was stopped, not the attempt: a resume picks it up again
        st["recorded"] = True
        raise
    finally:
        record()
        if ladder:
            t["review_rounds_used"] = st["reviews"]

