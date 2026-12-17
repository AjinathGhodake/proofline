"""Hook registry: pre/post task and pre/post agent action. Built-ins (Python callables) run first,
then operator shell hooks from cfg["hooks"]. A hook never raises into the run: failures emit hook.error.
Shell hooks get JSON on stdin (event, task, action, args, ok, text, status); exit 2 on pre_action blocks,
exit 0 stdout is appended to the post_action observation, anything else is ignored."""
from __future__ import annotations

import json
import re
import subprocess
from typing import TYPE_CHECKING, Callable

from .llm import BudgetExceeded, DeadlineHit

if TYPE_CHECKING:
    from .agent_tools import Action, Observation

EVENTS = ("pre_task", "post_task", "pre_action", "post_action")
OUT_MAX, TEXT_MAX, TIMEOUT_S = 1000, 2000, 10


def _err(ctx, event: str, cmd: str, why: str):
    try:
        ctx.ev.emit("hook.error", event=event, cmd=cmd[:120], why=why)
    except Exception:
        pass


STEPS_LEFT_AT = 5


def budget_hint(ctx, t, a, obs, st):
    """Last few steps: tell a weak model to wrap up. Needs st step and max_steps; without them, inert."""
    left = int(st.get("max_steps", 0) or 0) - int(st.get("step", 0) or 0)
    if st.get("max_steps") and left <= STEPS_LEFT_AT:
        from .agent_tools import Observation
        return Observation(obs.text + f"\n[{left} steps left: finish the change and call done, or call stuck with a split]",
                           obs.ok, obs.header)


SCOUT_Q = ("List the files, functions and line ranges this task must change or add, the exact names and signatures it must use, "
           "and the nearest existing test to copy. Task: {title}. Steps: {steps}")
BRIEF_MAX = 1500


def scout_first(ctx, t):
    """Opt-in (tasks.scout_first): one read-only scout before the loop, once per attempt; its answer becomes
    t["scout_brief"] for the opening message. A failed scout leaves no brief and does not retry in this attempt.
    It keeps to the task's deadline (t["_deadline"], set by run_task around the pre_task hooks)."""
    cfg = ctx.cfg["tasks"]
    if not cfg.get("scout_first") or cfg.get("worker", "agent") not in ("agent", "ladder"):
        return
    if t.get("kind") == "remove" or not ctx.tc.get("test"):  # the pipeline worker runs these, not the loop
        return
    n = t.get("attempt_no", 1)
    if t.get("scout_brief_attempt") == n:
        return
    from .agent_tools import Toolbox
    from .subagent import run_scout
    from .worker import guess_test_file
    t["scout_brief_attempt"] = n
    t.pop("scout_brief", None)  # an earlier attempt's brief is stale
    tb = Toolbox(ctx, t, ctx.git.head(), guess_test_file(ctx, t, t["files"]))
    obs, tokens = run_scout(ctx, t, tb, SCOUT_Q.format(title=t.get("title", ""), steps=t.get("steps", "")), f"{t['id']}-a{n}-scout0",
                             t.get("_deadline"))
    t["scout_tokens"] = int(t.get("scout_tokens") or 0) + tokens
    if obs.ok:
        brief = obs.text.partition("\n")[2][:BRIEF_MAX].strip()  # the text after the "[scout answer]" header
        if brief:
            t["scout_brief"] = brief


def wander_guard(ctx, t, a, obs, st):
    """Once per attempt: half the steps gone and only the test file touched, so stop exploring."""
    if st.get("wander_warned") or not st.get("max_steps") or int(st.get("step", 0)) < int(st["max_steps"]) // 2:
        return None
    if [c for c in (st.get("changed") or []) if c != st.get("test_file")]:
        return None
    st["wander_warned"] = True
    ctx.ev.emit("hook.wander_guard", task=(t or {}).get("id"), step=st.get("step"))
    from .agent_tools import Observation
    ask = "; ask a scout if one question still blocks you" if int(st.get("scouts", 0)) < int(st.get("scouts_max", 0) or 0) else ""
    return Observation(obs.text + f"\n[half your steps are used and no code is changed yet: stop exploring, make the change now{ask}]",
                       obs.ok, obs.header)


class Hooks:
    def __init__(self, cfg: dict, builtins: bool = True):
        self.fns: dict[str, list[Callable]] = {e: [] for e in EVENTS}
        if builtins:  # the shared empty registry for stubs skips them, so it stays inert
            self.add("post_action", wander_guard)
            self.add("post_action", budget_hint)
            self.add("pre_task", scout_first)
        # entries with an unknown event or no cmd are skipped silently: nothing to emit to yet
        self.shell = [h for h in (cfg.get("hooks") or []) if isinstance(h, dict) and h.get("event") in EVENTS and h.get("cmd")]

    def add(self, event: str, fn: Callable) -> None:
        self.fns[event].append(fn)

    def _try(self, ctx, event: str, fn, *args):
        """One built-in; if it raises it is reported and None comes back. A pre_task built-in may spend model calls,
        so the run-level stops (deadline, spending cap) pass through to run_task, which handles them."""
        try:
            return fn(ctx, *args)
        except Exception as e:
            if event == "pre_task" and isinstance(e, (DeadlineHit, BudgetExceeded)):
                raise
            _err(ctx, event, getattr(fn, "__name__", "builtin"), f"{type(e).__name__}: {e}")

    def _call(self, ctx, event: str, *args):
        """Built-ins in order, with the same args; yields each result."""
        for fn in self.fns[event]:
            yield self._try(ctx, event, fn, *args)

    def _shell(self, ctx, event: str, t: dict, a=None, obs=None, status=None):
        """Yields (exit code, stdout, stderr) per matching shell hook that ran; failures are reported."""
        key = a.name if a is not None else str((t or {}).get("id", ""))
        for h in self.shell:
            if h["event"] != event:
                continue
            try:
                if h.get("match") and not re.search(h["match"], key):
                    continue
                payload = json.dumps({
                    "event": event, "task": (t or {}).get("id"),
                    "action": a.name if a is not None else None, "args": a.args if a is not None else {},
                    "ok": obs.ok if obs is not None else None, "text": (obs.text[:TEXT_MAX] if obs is not None else ""),
                    "status": status}, default=str)
                p = subprocess.run(h["cmd"], shell=True, cwd=ctx.root, input=payload, capture_output=True, text=True,
                                   timeout=h.get("timeout_s", TIMEOUT_S))
            except subprocess.TimeoutExpired:
                _err(ctx, event, h["cmd"], "timeout")
                continue
            except (OSError, re.error, TypeError, ValueError) as e:
                _err(ctx, event, h["cmd"], f"{type(e).__name__}: {e}")
                continue
            yield h, p

    def pre_task(self, ctx, t) -> None:
        list(self._call(ctx, "pre_task", t))
        for h, p in self._shell(ctx, "pre_task", t):
            if p.returncode:
                _err(ctx, "pre_task", h["cmd"], f"exit {p.returncode}")

    def post_task(self, ctx, t, status: str) -> None:
        list(self._call(ctx, "post_task", t, status))
        for h, p in self._shell(ctx, "post_task", t, status=status):
            if p.returncode:
                _err(ctx, "post_task", h["cmd"], f"exit {p.returncode}")

    def pre_action(self, ctx, t, a: Action, st: dict) -> Observation | None:
        from .agent_tools import Observation
        for r in self._call(ctx, "pre_action", t, a, st):
            if r is not None:
                return r
        for h, p in self._shell(ctx, "pre_action", t, a):
            if p.returncode == 2:
                return Observation((p.stderr or "").strip()[:OUT_MAX] or "blocked by hook", False)
            if p.returncode:
                _err(ctx, "pre_action", h["cmd"], f"exit {p.returncode}")
        return None

    def post_action(self, ctx, t, a: Action, obs: Observation, st: dict, builtins: bool = True,
                    shell: bool = True) -> Observation:
        """builtins/shell=False skip that kind: a read batch runs shell hooks per item and built-ins once on the whole."""
        from .agent_tools import Observation
        for fn in self.fns["post_action"] if builtins else []:  # chained: each built-in sees the observation the last one produced
            r = self._try(ctx, "post_action", fn, t, a, obs, st)
            if r is None:
                continue
            if isinstance(r, Observation):
                obs = r
            else:
                _err(ctx, "post_action", "builtin", f"returned {type(r).__name__}, not an Observation")
        for h, p in self._shell(ctx, "post_action", t, a, obs) if shell else []:
            if p.returncode:
                _err(ctx, "post_action", h["cmd"], f"exit {p.returncode}")
                continue
            out = (p.stdout or "").strip()[:OUT_MAX]
            if out:
                obs = Observation(obs.text + "\n" + out, obs.ok, obs.header)
        return obs


_EMPTY = Hooks({}, builtins=False)


def get(ctx) -> Hooks:
    """ctx.hooks, or a shared empty registry for stubs that have none."""
    return getattr(ctx, "hooks", None) or _EMPTY
