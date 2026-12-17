"""The context pack: everything a cheap model needs to try a task in one call. The stable part (project docs and run
notes) comes first and is the same for every task, so the provider's prompt cache hits; the task part follows."""
from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from . import memory, notes
from .agent_context import _read, design_text, exact_names, nearest_test, project_docs, scout_text
from .repo import file_context, keywords
from .toolchain import is_test_path

MAX_NEW_FILES = 3
NOTES_TOKENS = 1500


class Pack(NamedTuple):
    text: str
    prefix: str
    fits: bool
    files: list[str]


def _tokens(s: str) -> int:
    return len(s) // 4


def _cap(s: str, n: int) -> str:
    return s if len(s) <= n else s[:max(0, n - 40)] + "\n[cut to fit the context budget]\n"


def _left(budget_tokens: int, *parts: str) -> int:
    """Characters still free under the budget."""
    return max(0, budget_tokens * 4 - sum(len(p) for p in parts))


def _prefix(ctx, budget_tokens: int) -> str:
    docs = project_docs(ctx)
    cap = budget_tokens  # a quarter of the budget in characters
    if len(docs) > cap:
        docs = docs[:cap] + "\n[cut: read the files for the rest]"
    run_dir = getattr(ctx, "run_dir", None)
    lessons = notes.read(run_dir, min(NOTES_TOKENS, budget_tokens // 8)) if run_dir else ""
    mem = memory.block(getattr(ctx, "cfg", None) or {}, budget_tokens // 8)
    text = f"PROJECT DOCS:\n{docs}\n\n{mem}RUN NOTES (lessons from earlier tasks in this run):\n{lessons or '(none yet)'}\n\n"
    text = text[:budget_tokens * 2]  # never more than half the budget; the rule depends on the budget only
    design = design_text(ctx)[:budget_tokens]  # a quarter of the budget in characters; prepended after the cut so the run notes survive
    return (f"DESIGN (shared by every task; use these exact names):\n{design}\n" if design else "") + text


def build(ctx, t: dict, budget_tokens: int) -> Pack:
    from .orchestrator import clarifications
    from .worker import _reqs_for, agent_rules, component_docs

    root = Path(ctx.root)
    prefix = _prefix(ctx, budget_tokens)
    new = list(t.get("new_files") or [])
    targets = [f for f in dict.fromkeys(t.get("files") or []) if (root / f).is_file()]
    sizes = {f: (root / f).stat().st_size for f in targets}
    fits = len(new) <= MAX_NEW_FILES and sum(sizes.values()) // 4 <= budget_tokens
    task_text = " ".join(str(v) for v in t.values() if isinstance(v, (str, list)))
    kws = keywords(task_text)

    reqs = "\n".join(f"{r['id']}: {r['text']}\n" + "\n".join(f"  - {a}" for a in r.get("acceptance", []))
                     for r in _reqs_for(ctx, t)[:3])
    head = f"TASK: {_cap(str(t.get('title', '')), 400)}\n{_cap(str(t.get('steps', '')), budget_tokens // 3)}\n"
    if new:
        head += _cap(f"FILES THIS TASK CREATES (they do not exist yet): {', '.join(new)}\n", 600)
    head += f"\nREQUIREMENTS AND ACCEPTANCE:\n{_cap(reqs, budget_tokens // 3)}\n"  # each part capped on its own, so the requirements always come through
    names = exact_names(ctx, t)
    head += ("\n" + _cap(names, budget_tokens // 4)) if names else ""  # after the requirements: the cap below cuts names first
    head = _cap(head, budget_tokens)  # a quarter of the budget in characters
    all_files = list(t.get("files") or []) + new
    rules = (agent_rules(ctx, all_files, task_text) or component_docs(ctx, all_files, task_text) or "")[:budget_tokens]
    extra = rules
    notes_g = list(dict.fromkeys(list(t.get("guidance") or []) + list(ctx.state.get("guidance_all") or [])))
    if notes_g:
        extra += "\nGUIDANCE FROM EARLIER RUNS AND THE HUMAN:\n" + "\n".join(f"- {g}" for g in notes_g) + "\n"
    extra += clarifications(ctx)
    hist = t.get("history") or []
    if hist:
        rows = [f"- attempt {h.get('attempt_no')}: {h.get('steps', 0)} steps; changed {', '.join(h.get('changed') or []) or 'nothing'}; "
                f"ended: {h.get('ended') or h.get('last_gate') or 'no result'}" for h in hist]
        keep, used = [], 0
        for r in reversed(rows):  # the newest attempts matter most
            r = _cap(r, 600)
            if used + len(r) > budget_tokens // 2:
                break
            keep.insert(0, r)
            used += len(r) + 1
        if keep:
            extra += "\nEARLIER ATTEMPTS AT THIS TASK (do not repeat what failed):\n" + "\n".join(keep) + "\n"
    if t.get("retry_context"):
        extra += "\nRETRY: " + _cap(str(t["retry_context"]), budget_tokens) + "\n"
    task_part = head + scout_text(t) + _cap(extra, budget_tokens)  # another quarter; the scout brief is capped at the source

    # target files: whole while they fit, else the ranges around the task's keywords
    files_txt, shown = "\nTARGET FILES:\n", []
    for f in targets:
        room = _left(budget_tokens, prefix, task_part, files_txt) - 400
        if room < 500:
            break
        files_txt += file_context(root, f, kws, min(room, 40000)) + "\n"
        shown.append(f)
    task_part += files_txt

    idx = getattr(ctx, "index", None)
    if idx is not None:
        lines = []
        for f in targets:
            if f in idx:
                syms = ", ".join(f"{s.name} ({s.start}-{s.end})" for s in idx.symbols_top_first(f)[:25])
                users = ", ".join(idx.importers(f)[:3])
                lines.append(f"{f}: {syms or '(no symbols)'}" + (f"\n  used by: {users}" if users else ""))
        for f, _score in idx.search(task_text, 6):
            if f not in targets and not is_test_path(f):
                lines.append(f"{f}: {', '.join(idx.symbol_names(f, 12)) or '(no symbols)'}")
        sect = "\nCODE INDEX (symbols with line spans; likely related files):\n" + "\n".join(lines) + "\n" if lines else ""
        if sect and len(sect) <= _left(budget_tokens, prefix, task_part) - 300:
            task_part += sect

    near = next((f for f in all_files if not is_test_path(f)), "")
    if near:
        ex, helpers = nearest_test(ctx, near)
        if ex:
            sect = ""
            for p, cap in [(ex, 2500)] + [(h, 1500) for h in helpers[:3]]:
                chunk = f"### {p}\n```\n{_read(ctx, p, cap)}\n```\n"
                if len(sect) + len(chunk) > _left(budget_tokens, prefix, task_part) - 100:
                    break
                sect += chunk
            if sect:
                task_part += "\nNEAREST EXISTING TEST AND ITS HELPERS:\n" + sect
    text = (prefix + task_part)[:budget_tokens * 4]  # the ceiling holds for any input
    return Pack(text, prefix, fits, shown)
