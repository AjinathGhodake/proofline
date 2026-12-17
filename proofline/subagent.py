"""The scout: a read-only child loop the task agent hands one question. It explores in its own conversation and step
budget on the fast role and returns a short answer; the parent pins that answer so compaction never clears it."""
from __future__ import annotations

import re
from pathlib import Path

from .agent_context import compact
from .agent_tools import ACTIONS, Observation, Toolbox, first_action_end, parse_actions
from .llm import BudgetExceeded, DeadlineHit, LLMError
from .protocol import ParseError
from .spec import prompt, system
from .util import write_json
from .worker import _check_time

SCOUT_ACTIONS = ("read", "grep", "ls", "find", "answer")
SCOUT_ANSWER_MAX = 1500
REFUSED = "[refused]\na scout can only read, grep, ls, find and answer; nothing ran. Look further or send your answer."


def _tidy(text: str) -> str:
    """The answer with its lines kept: trailing spaces and runs of blank lines collapsed, capped."""
    return re.sub(r"\n{3,}", "\n\n", "\n".join(x.rstrip() for x in text.strip().splitlines()))[:SCOUT_ANSWER_MAX]


def run_scout(ctx, t: dict, tb: Toolbox, question: str, tag: str, deadline: float | None = None) -> tuple[Observation, int]:
    """One scout: up to tasks.scout_steps model turns, reads only (through the parent's Toolbox, so the same limits and
    path rules apply). A model error ends the scout with no answer, never the parent's attempt; a run-level stop
    (deadline, budget) and the task's time budget still propagate. Returns the observation for the parent and the prompt tokens spent. Nothing it does changes the repo."""
    from .agent import context_budget  # agent imports this module

    steps = int(ctx.cfg["tasks"].get("scout_steps") or 8)
    budget = context_budget(ctx, "fast")
    messages = [system(), {"role": "user", "content": prompt(
        "scout", question=question, task=t.get("title", ""),
        files=", ".join(list(t.get("files") or []) + list(t.get("new_files") or [])) or "(none named)")}]
    tpath = Path(ctx.run_dir) / "transcripts" / f"{tag}.json"
    tokens, n, answer, models, failed = 0, 0, "", [], False
    while n < steps and not answer:
        if deadline is not None:
            _check_time(deadline)
        try:
            rep = ctx.llm.chat("fast", compact(messages, budget), tag=f"{tag}-s{n}", cache_salt=f"{tag}:{n}",
                               until=first_action_end)
        except (DeadlineHit, BudgetExceeded):
            raise
        except LLMError as e:
            failed = True
            messages.append({"role": "user", "content": f"[model error] {str(e)[:300]}"})
            write_json(tpath, {"task": t.get("id"), "tag": tag, "question": question, "steps": n, "models": models,
                               "messages": messages})
            break
        n += 1
        tokens += int(rep.prompt_tokens or 0)
        if rep.model and rep.model not in models:
            models.append(rep.model)
        messages.append({"role": "assistant", "content": rep.text})
        if rep.truncated:
            reply = "[reply cut off]\nYour reply was cut off before the action was complete, so nothing ran. Send a smaller action."
        else:
            try:
                batch = parse_actions(rep.text, ACTIONS + ("answer",))  # all names, so a refusal can say why
            except ParseError as e:
                batch, reply = [], f"[invalid reply]\n{e}. A scout can only read, grep, ls, find and answer; one JSON action per reply."
            else:
                if any(b.name not in SCOUT_ACTIONS for b in batch):
                    reply = REFUSED
                elif batch[0].name == "answer":
                    answer = _tidy(str(batch[0].args.get("text") or ""))
                    reply = "" if answer else '[refused]\n"answer" needs a "text"; send it again.'
                else:
                    parts = [tb.run(b) for b in batch]
                    reply = "\n\n".join(o.text for o in parts)
        if reply:
            messages.append({"role": "user", "content": reply})
        write_json(tpath, {"task": t.get("id"), "tag": tag, "question": question, "steps": n, "models": models,
                           "messages": messages})
    ctx.ev.emit("agent.scout", task=t.get("id"), steps=n, tokens=tokens, answered=bool(answer))
    if answer:
        return Observation(f"[scout answer]\n{answer}", ok=True, header="[scout answer]"), tokens
    header = f"[scout: model error after {n} steps]" if failed else f"[scout: no answer after {n} steps]"
    return Observation(f"{header}\nThe scout found nothing to report. Ask a narrower question or look yourself.",
                       ok=False, header=header), tokens
