"""Context for the per-task agent loop: the opening message, the nearest existing test with its helpers, compaction."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import gates, memory
from .spec import prompt
from .toolchain import is_test_path, test_one_cmd

STUB = "[elided; repeat the action if you need it again]"
SAVED = "[old text left out here:"
MAX_HELPERS = 3
_TEST_NAME = re.compile(r"(\.(test|spec)\.[cm]?[jt]sx?$)|(^test_[^/]*\.py$)|(_test\.(py|go)$)|(Tests?\.(java|kt|cs)$)")
_IMPORT = re.compile(r"""(?:\bfrom\s+|\bimport\s+|\brequire\(\s*|\bimport\(\s*)['"]([^'"]+)['"]""")
_JS_EXT = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json")


def _is_test_file(p: str) -> bool:
    return is_test_path(p) and bool(_TEST_NAME.search(p.rsplit("/", 1)[-1]))


def _package_dir(root: Path, near: str) -> str:
    """Nearest ancestor of `near` that holds a package manifest, other than the repo root; else the repo root ('')."""
    parts = Path(near).parts[:-1]
    for i in range(len(parts), 0, -1):
        d = "/".join(parts[:i])
        if any((root / d / m).exists() for m in ("package.json", "pyproject.toml", "setup.py", "pom.xml", "build.gradle")):
            return d
    return ""


def nearest_test(ctx, near: str) -> tuple[str, list[str]]:
    """The existing test closest to `near` (same package and suffix, a page test for *Page.tsx, deepest shared folder)
    and the repo-local files it imports (relative paths and the '@/' alias for the package's src/), at most 3."""
    root = Path(ctx.root)
    suffix = Path(near).suffix
    pkg = _package_dir(root, near)
    inside = (lambda f: f == pkg or f.startswith(pkg + "/")) if pkg else (lambda f: True)
    tests = [f for f in ctx.files() if _is_test_file(f) and Path(f).suffix == suffix and inside(f)]
    if not tests:
        return "", []
    near_dir = Path(near).parent.parts
    want_page = Path(near).stem.endswith("Page")

    def score(f: str):
        shared = 0
        for a, b in zip(near_dir, Path(f).parent.parts):
            if a != b:
                break
            shared += 1
        page = want_page and Path(f).name.split(".")[0].endswith("Page")
        return (not page, -shared, f)

    best = sorted(tests, key=score)[0]
    return best, _helpers(ctx, best, pkg)


def resolve_import(spec: str, importer: str, pkg: str, files) -> str | None:
    """The repo file a JS/TS import spec ('./x', '../x', '@/x') names from `importer`, if it is in `files`."""
    if spec.startswith("@/"):
        base = f"{pkg}/src/{spec[2:]}" if pkg else f"src/{spec[2:]}"
    elif spec.startswith("."):
        base = str((Path(importer).parent / spec).as_posix())
    else:
        return None
    parts: list[str] = []
    for seg in base.split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg not in ("", "."):
            parts.append(seg)
    base = "/".join(parts)
    cands = [base + e for e in _JS_EXT] + [f"{base}/index{e}" for e in _JS_EXT[1:]]
    m = re.search(r"\.([cm]?)js(x?)$", base)
    if m:  # TypeScript's ESM style: './helpers.js' names the file helpers.ts
        stem = base[:m.start()]
        cands += [f"{stem}.{m.group(1)}ts{m.group(2)}", f"{stem}.tsx"]
    return next((c for c in cands if c in files), None)


def _helpers(ctx, test: str, pkg: str) -> list[str]:
    root, files = Path(ctx.root), set(ctx.files())
    try:
        text = (root / test).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[str] = []
    for spec in _IMPORT.findall(text):
        hit = resolve_import(spec, test, pkg, files)
        if hit and hit != test and hit not in out:
            out.append(hit)
        if len(out) >= MAX_HELPERS:
            break
    return out


def _read(ctx, rel: str, cap: int) -> str:
    try:
        return (Path(ctx.root) / rel).read_text(encoding="utf-8", errors="replace")[:cap]
    except OSError:
        return ""


def project_docs(ctx) -> str:
    """The project's own docs (context.docs_globs), whole files while they fit in context.docs_max_chars."""
    c = ctx.cfg.get("context") or {}
    left, out, seen = int(c.get("docs_max_chars") or 24000), [], set()
    for g in c.get("docs_globs") or []:
        for f in sorted(Path(ctx.root).glob(g)):
            rel = str(f.relative_to(ctx.root))
            if rel in seen or not f.is_file() or left < 200:
                continue
            seen.add(rel)
            text = _read(ctx, rel, 10 ** 6)
            if len(text) > left:
                text = text[:left] + f"\n[cut: read {rel} for the rest]"
            left -= len(text)
            out.append(f"### {rel}\n{text.strip()}")
    return "\n\n".join(out) or "(none)"


NOTE_ACTION = ('- {"action": "note", "text": "tests run with pytest -q"}   save one short lesson every later task in this run '
               'should know (a command that works, a trap in this repo); not a status update\n')


SCOUT_ACTION = ('- {"action": "scout", "question": "where is the tank plan validated, and what calls it?"}   ask a helper that '
                'only reads the repo (it cannot change anything); it explores on its own, not using your steps, and its short '
                'answer stays in your notes. Use it for one narrow question instead of reading many files yourself\n')


def scout_action(ctx) -> str:
    """The scout line for the opening message; "" when tasks.scouts_per_attempt is 0."""
    return SCOUT_ACTION if int(ctx.cfg["tasks"].get("scouts_per_attempt") or 0) > 0 else ""


def checks_line(ctx, test_file: str) -> str:
    line = (f"CHECKS THE FACTORY RUNS: type check: {ctx.tc.get('typecheck') or 'none'}; "
            f"tests: {test_one_cmd(ctx.tc, [test_file]) or '(use the test action)'}\n")
    for m in ctx.tc.get("migrations") or []:
        line += (f"DATABASE MIGRATIONS: edit the schema (see {m.get('config')}) then run \"{m.get('cmd')}\"; never write or "
                 f"edit migration SQL or the journal by hand; delete a broken migration file with \"git rm <path>\". "
                 f"Test a schema change by its effect, never by a migration file name or count.\n")
        bad = gates.unjournaled_files(ctx.root, m)
        if bad:
            line += (f" Known broken (not in the journal, Drizzle never applies them): {', '.join(bad)}; if your task changes the "
                     f"database, remove them with \"git rm <path>\" and run \"{m.get('cmd')}\".\n")
    return line


def design_text(ctx) -> str:
    """The shared design as Markdown for a prompt, or "" when the run has none."""
    from .design import design_md
    return design_md((getattr(ctx, "state", None) or {}).get("design") or {})


def exact_names(ctx, t: dict) -> str:
    """The names the task must use: what it produces and consumes, plus what its dependencies produce. "" when none."""
    by_id = {x.get("id"): x for x in (getattr(ctx, "state", None) or {}).get("tasks") or []}
    own = [("This task produces", t.get("produces")), ("This task consumes", t.get("consumes"))]
    deps = [(f"Built by {d}", by_id[d].get("produces")) for d in t.get("dep_ids") or [] if d in by_id
            and not (by_id[d].get("status") == "superseded" and not by_id[d].get("superseded_by"))]  # removed by a change
    rows = [f"{label}:\n" + "\n".join(f"- {n}" for n in names) for label, names in own + deps if names]
    return ("USE THESE EXACT NAMES (do not rename them or invent others for the same thing):\n" + "\n".join(rows) + "\n") if rows else ""


def run_tests_line(ctx, t: dict) -> str:
    """The RULES line naming tests earlier tasks of this run wrote, which this task may correct. "" when there are none."""
    made = gates.run_made_tests(ctx, t)
    return ("- These tests were written by earlier tasks of this run and may be corrected if they contradict an older "
            "test or the docs (say why in done's summary): " + ", ".join(made) + "\n") if made else ""


def scout_text(t: dict) -> str:
    """The brief a pre-task scout found, for the opening message and the context pack; "" when there is none."""
    return f"\nWHAT A SCOUT FOUND (check before relying on it):\n{t['scout_brief']}\n" if t.get("scout_brief") else ""


def opening_message(ctx, t: dict, test_file: str) -> str:
    from .orchestrator import clarifications
    from .repo import repo_map
    from .worker import _reqs_for, agent_rules, component_docs

    design = design_text(ctx)
    files = list(t.get("files") or []) + list(t.get("new_files") or [])
    new = [f for f in t.get("new_files") or [] if not (Path(ctx.root) / f).exists()]
    look = [f for f in files if f not in new]
    task_text = " ".join(str(v) for v in t.values() if isinstance(v, (str, list)))
    near = next((f for f in files if not is_test_path(f)), test_file)
    ex_path, helpers = nearest_test(ctx, near)
    if ex_path == test_file:
        ex_path, helpers = "", []
    example = f"### {ex_path}\n```\n{_read(ctx, ex_path, 2500)}\n```" if ex_path else "(no existing tests of this type)"
    help_txt = "\n".join(f"### {h}\n```\n{_read(ctx, h, 1500)}\n```" for h in helpers) or "(none)"
    reqs = "\n".join(f"{r['id']}: {r['text']}\n" + "\n".join(f"  - {a}" for a in r.get("acceptance", []))
                     for r in _reqs_for(ctx, t)[:3])
    rules = agent_rules(ctx, files, task_text) or component_docs(ctx, files, task_text)  # the first includes the second
    notes = list(dict.fromkeys(list(t.get("guidance") or []) + list(ctx.state.get("guidance_all") or [])))
    guidance = ("\nGUIDANCE FROM EARLIER RUNS AND THE HUMAN:\n" + "\n".join(f"- {g}" for g in notes) + "\n") if notes else ""
    guidance += clarifications(ctx)
    names = exact_names(ctx, t)
    guidance += ("\n" + names) if names else ""
    guidance += scout_text(t)
    hist = t.get("history") or []
    history = ("\nEARLIER ATTEMPTS AT THIS TASK (do not repeat what failed):\n" + "\n".join(
        f"- attempt {h.get('attempt_no')}: models {', '.join(h.get('models') or [])}; {h.get('steps', 0)} steps; "
        f"changed {', '.join(h.get('changed') or []) or 'nothing'}; ended: {h.get('ended') or h.get('last_gate') or 'no result'}"
        for h in hist) + "\n") if hist else ""
    if t.get("retry_context"):
        history += "\nRETRY: " + t["retry_context"] + "\n"
    return prompt("agent", task=t.get("title", ""), steps=t.get("steps", ""), requirements=reqs,
                  files=", ".join(look) or "(none named; use grep and ls)",
                  new_files=(f"\nFILES THIS TASK CREATES (they do not exist yet, so do not look for them): {', '.join(new)}"
                             if new else ""), test_file=test_file,
                  test_cmd=test_one_cmd(ctx.tc, [test_file]) or "(use the test action)", example_test=example,
                  helpers=help_txt, docs=memory.block(getattr(ctx, "cfg", None) or {}) + (f"{design}\n" if design else "") + project_docs(ctx), repo_map=repo_map(ctx.root, ctx.files(), is_test_path, 6000), rules=rules, run_tests=run_tests_line(ctx, t),
                  guidance=guidance, history=history, note_action="", scout_action=scout_action(ctx), checks=checks_line(ctx, test_file))


def opening_from_pack(ctx, t: dict, test_file: str, pack, why: str = "") -> str:
    """The opening of a ladder loop rung: the context pack first (its stable prefix keeps the provider's cache warm),
    then the agent's instructions with their context sections pointing at the pack instead of gathered again, then
    why the previous rung failed (one line, never its transcript)."""
    new = [f for f in t.get("new_files") or [] if not (Path(ctx.root) / f).exists()]
    look = [f for f in list(t.get("files") or []) + list(t.get("new_files") or []) if f not in new]
    above = "(in the context above)"
    text = pack.text + "\n\n" + prompt(
        "agent", task=t.get("title", ""), steps=above, requirements=above,
        files=", ".join(look) or "(none named; use grep and ls)",
        new_files=(f"\nFILES THIS TASK CREATES (they do not exist yet, so do not look for them): {', '.join(new)}"
                   if new else ""), test_file=test_file,
        test_cmd=test_one_cmd(ctx.tc, [test_file]) or "(use the test action)", example_test=above, helpers=above,
        docs=above, repo_map="(use ls and grep)", rules="", run_tests=run_tests_line(ctx, t), guidance="", history="", note_action=NOTE_ACTION,
        scout_action=scout_action(ctx), checks=checks_line(ctx, test_file))
    if why:
        text += "\n\nThe previous rung failed because: " + " ".join(str(why).split())[:300] + "\n"
    return text


def _short_action(text: str) -> str:
    """An old action without the long file text it carried: the file itself holds that now."""
    if len(text) < 1200:
        return text
    try:
        obj = json.loads(text)
    except ValueError:
        return text[:600] + " " + STUB
    return json.dumps({k: f"{SAVED} {len(v)} characters]" if isinstance(v, str) and len(v) > 300 else v
                       for k, v in obj.items()}, ensure_ascii=False) if isinstance(obj, dict) else text


def _cleared(m: dict) -> str:
    """A message as it stands once cleared: an action without its long file text, a result reduced to its header."""
    if m["role"] == "assistant":
        return _short_action(m["content"])
    if m["content"].endswith(STUB):
        return m["content"]
    return f"{m['content'].splitlines()[0] if m['content'] else ''} {STUB}"


def compact(messages: list[dict], budget_tokens: int, keep_last: int = 6, protect_tokens: int | None = None,
            low_water: float = 0.6) -> list[dict]:
    """Keep the system and opening messages and the last `keep_last` verbatim. Nothing changes while the conversation
    is under `budget_tokens` (size estimated as characters // 4); once it goes over, old tool results are cleared,
    oldest first, in one pass down to `low_water * budget_tokens`. The cleared messages then stay the same while the
    conversation grows back to the budget, many turns, so the provider's cache holds that prefix.
    With `protect_tokens` (tasks.keep_recent_tokens) the same rule also applies to the messages after the cleared
    ones, with it as the budget, whatever the total size.
    A message marked `"pin": True` is never cleared and counts at full size; `pin` is dropped from the result, so it
    never reaches a provider.
    The result depends only on `messages`: where the cut stood after each earlier turn is worked out again by
    replaying the conversation turn by turn, so no state is kept between calls."""
    full = [len(m["content"]) for m in messages]
    short = full[:2] + [full[i] if m.get("pin") else len(_cleared(m)) for i, m in enumerate(messages[2:], 2)]
    cut = 2
    for n in range(3, len(messages) + 1):  # the conversation as it was when it held n messages
        limit = max(2, n - keep_last)
        recent = lambda: sum(full[cut:n]) // 4  # noqa: E731
        total = lambda: (sum(full[:2]) + sum(short[2:cut])) // 4 + recent()  # noqa: E731
        if total() <= budget_tokens and not (protect_tokens and recent() > protect_tokens):
            continue
        while cut < limit and (total() > low_water * budget_tokens
                               or (protect_tokens and recent() > low_water * protect_tokens)):
            cut += 1
    keep = lambda i, m: i < 2 or i >= cut or m.get("pin")  # noqa: E731
    return [{k: v for k, v in m.items() if k != "pin"} | ({} if keep(i, m) else {"content": _cleared(m)})
            for i, m in enumerate(messages)]
