"""Hook registry: pre/post task and pre/post agent action. Built-ins (Python callables) run first,
then operator shell hooks from cfg["hooks"]. A hook never raises into the run: failures emit hook.error.
Shell hooks get JSON on stdin (event, task, action, args, ok, text, status); exit 2 on pre_action blocks,
exit 0 stdout is appended to the post_action observation, anything else is ignored."""
from __future__ import annotations

import json
import re
import subprocess
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .agent_tools import Action, Observation

EVENTS = ("pre_task", "post_task", "pre_action", "post_action")
OUT_MAX, TEXT_MAX, TIMEOUT_S = 1000, 2000, 10


def _err(ctx, event: str, cmd: str, why: str):
    try:
        ctx.ev.emit("hook.error", event=event, cmd=cmd[:120], why=why)
    except Exception:
        pass


class Hooks:
    def __init__(self, cfg: dict):
        self.fns: dict[str, list[Callable]] = {e: [] for e in EVENTS}
        # entries with an unknown event or no cmd are skipped silently: nothing to emit to yet
        self.shell = [h for h in (cfg.get("hooks") or []) if isinstance(h, dict) and h.get("event") in EVENTS and h.get("cmd")]

    def add(self, event: str, fn: Callable) -> None:
        self.fns[event].append(fn)

    def _call(self, ctx, event: str, *args):
        """Built-ins in order; yields each non-None result. One that raises is reported and skipped."""
        for fn in self.fns[event]:
            try:
                r = fn(ctx, *args)
            except Exception as e:
                _err(ctx, event, getattr(fn, "__name__", "builtin"), f"{type(e).__name__}: {e}")
                continue
            yield r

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

    def post_action(self, ctx, t, a: Action, obs: Observation, st: dict) -> Observation:
        from .agent_tools import Observation
        for r in self._call(ctx, "post_action", t, a, obs, st):
            if r is not None:
                obs = r
        for h, p in self._shell(ctx, "post_action", t, a, obs):
            if p.returncode:
                _err(ctx, "post_action", h["cmd"], f"exit {p.returncode}")
                continue
            out = (p.stdout or "").strip()[:OUT_MAX]
            if out:
                obs = Observation(obs.text + "\n" + out, obs.ok, obs.header)
        return obs


_EMPTY = Hooks({})


def get(ctx) -> Hooks:
    """ctx.hooks, or a shared empty registry for stubs that have none."""
    return getattr(ctx, "hooks", None) or _EMPTY
