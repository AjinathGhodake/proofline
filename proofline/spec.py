"""Requirements (stable IDs), change-request diffs and task planning. LLM output is always schema-checked."""
from __future__ import annotations

import math
import re
from pathlib import Path
from string import Template

from . import gates
from .llm import BudgetExceeded, DeadlineHit, LLMError
from .protocol import ParseError, extract_json

PROMPTS = Path(__file__).parent / "prompts"


def prompt(name: str, **kw) -> str:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    kw.setdefault("example_path", "path/to/file.ext")
    if "edit_format" not in kw:
        fmt = (PROMPTS / "edit_format.md").read_text(encoding="utf-8")
        kw["edit_format"] = Template(fmt).safe_substitute(example_path=kw["example_path"])
    return Template(text).safe_substitute(**{k: ("" if v is None else str(v)) for k, v in kw.items()})


def system() -> dict:
    return {"role": "system", "content": prompt("system")}


class Invalid(Exception):
    pass


def ask_json(ctx, role: str, user: str, validate, tag: str, tries: int = 3, max_tokens: int | None = None):
    """Ask, salvage-parse, validate; feed the exact error back. Raises Invalid after `tries`."""
    msgs = [system(), {"role": "user", "content": user}]
    last = "no reply"
    cap = int(ctx.cfg["models"]["max_tokens"])
    start_after = None
    for i in range(tries):
        try:
            rep = ctx.llm.chat(role, msgs, max_tokens=max_tokens, tag=f"{tag}-{i + 1}", start_after=start_after)
            if rep.truncated:  # cut off at the token limit: once more with a bigger budget, then on another model
                bigger = min((max_tokens or cap) * 2, cap)
                if bigger > (max_tokens or cap):  # already at the cap: a repeat call would be identical
                    rep = ctx.llm.chat(role, msgs, max_tokens=bigger, tag=f"{tag}-{i + 1}")
                if rep.truncated:
                    rep = ctx.llm.chat(role, msgs, max_tokens=max_tokens, tag=f"{tag}-{i + 1}", start_after=rep.model)
        except LLMError as e:
            last = str(e)
            ctx.ev.emit("llm.error", tag=tag, error=last[:300])
            continue
        try:
            obj = extract_json(rep.text)
            out = validate(obj)
            ctx.llm.note_outcome(True)
            return out
        except (ParseError, Invalid, KeyError, TypeError, ValueError, AttributeError) as e:
            last = f"{type(e).__name__}: {e}"
            ctx.llm.note_outcome(False)
            ctx.ev.emit("llm.invalid_output", tag=tag, attempt=i + 1, error=last[:300])
            msgs = msgs[:2] + [{"role": "assistant", "content": rep.text[:6000]},
                               {"role": "user", "content": f"Your reply was invalid: {last}\nReply again with ONLY the JSON in the requested shape."}]
    raise Invalid(f"{tag}: {last}")


# ------------------------------------------------------------------ requirements

PRIORITIES = ("must", "should", "could")


_PRIO_WORDS = {**{w: "must" for w in ("high", "critical", "p0", "p1", "essential")},
               **{w: "could" for w in ("low", "nice", "nice to have", "nice-to-have", "optional", "p3")}}


def norm_priority(x) -> str:
    x = str(x or "").strip().lower()
    return x if x in PRIORITIES else _PRIO_WORDS.get(x, "should")  # weak models answer in their own words


_PRIO_CLAUSE = re.compile(r"^\s*(R\d+)\s*(?:->|=>|[:=\-]|to\b)?\s*(must|should|could)\s*\.?\s*$", re.I)


_OK_CLAUSE = re.compile(r"^\s*(ok|okay|yes|y|looks good|lgtm|fine|approved|confirm|confirmed)\s*[.!]*\s*$", re.I)


def priority_clauses(text: str) -> tuple[list[tuple[str, str]], list[str], bool]:
    """Split a reply on newlines, commas and semicolons. A clause is a priority statement only when all of it is
    `R3 could`; an `ok` clause confirms; everything else stays answer text. Returns the (id, level) pairs, the
    other clauses and whether an `ok` clause was there."""
    pairs, rest, ok = [], [], False
    for c in re.split(r"[\n,;]+", text or ""):
        m = _PRIO_CLAUSE.match(c)
        if m:
            pairs.append((m.group(1).upper(), m.group(2).lower()))
        elif _OK_CLAUSE.match(c):
            ok = True
        elif c.strip():
            rest.append(c.strip())
    return pairs, rest, ok


def without_priority_clauses(text: str) -> str:
    """The reply with its `R3 could` clauses taken out, `ok`/`yes` kept: what answers the open questions."""
    return ", ".join(c.strip() for c in re.split(r"[\n,;]+", text or "") if c.strip() and not _PRIO_CLAUSE.match(c))


def apply_priority_answer(reqs: list[dict], answer: str) -> tuple[list[dict], list[str]]:
    """Read clauses like `R3 could` / `r5: MUST` from a person's reply and set those requirements' priorities in
    place. Returns the changes ({id, from, to}) and the ids that match no requirement."""
    by_id = {r["id"].upper(): r for r in reqs}
    changes, unknown = [], []
    for rid, level in priority_clauses(answer)[0]:
        r = by_id.get(rid)
        if r is None:
            if rid not in unknown:
                unknown.append(rid)
            continue
        old = norm_priority(r.get("priority"))
        if old != level:
            changes.append({"id": rid, "from": old, "to": level})
        r["priority"] = level
    return changes, unknown


def _norm_req(r: dict, i: int) -> dict:
    rid = str(r.get("id") or f"R{i}").strip().upper()
    if not re.fullmatch(r"R\d+", rid):
        rid = f"R{i}"
    text = str(r.get("text") or r.get("description") or r.get("requirement") or "").strip()
    if not text:
        raise Invalid(f"requirement {rid} has no text")
    acc = r.get("acceptance") or r.get("acceptance_criteria") or []
    if isinstance(acc, str):
        acc = [acc]
    return {"id": rid, "text": text, "acceptance": [str(a).strip() for a in acc if str(a).strip()][:6] or [f"WHEN used THEN {text}"],
            "priority": norm_priority(r.get("priority")), "why": str(r.get("why") or "").strip()[:200]}


def _text_key(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


def validate_reqs(obj) -> dict:
    if isinstance(obj, list):
        obj = {"requirements": obj}
    reqs = obj.get("requirements")
    if not isinstance(reqs, list) or not reqs:
        raise Invalid('expected {"requirements":[...]} with at least one item')
    out, seen, texts = [], set(), set()
    for i, r in enumerate(reqs, 1):
        if not isinstance(r, dict):
            raise Invalid("each requirement must be an object")
        n = _norm_req(r, i)
        t = _text_key(n["text"])
        if t in texts:  # a looping model repeats the same requirements; keep the first copy
            continue
        texts.add(t)
        if n["id"] in seen:
            n["id"] = f"R{i}"
        seen.add(n["id"])
        out.append(n)
    assumptions = [str(a) for a in (obj.get("assumptions") or []) if str(a).strip()]
    return {"requirements": out[:20], "assumptions": assumptions[:20]}


def bullets_fallback(brief: str) -> dict:
    items = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", l).strip() for l in brief.splitlines()
             if re.match(r"^\s*(?:[-*•]|\d+[.)])\s+\S", l)]
    if not items:
        items = [brief.strip()[:2000]]
    return {"requirements": [{"id": f"R{i}", "text": t, "acceptance": [f"WHEN the feature is used THEN {t}"],
                              "priority": "should", "why": ""}
                             for i, t in enumerate(items[:15], 1)],
            "assumptions": ["Requirements were taken verbatim from the brief (model output was not usable)."]}


def make_requirements(ctx, brief: str, overview: str) -> dict:
    share = float((ctx.cfg.get("spec") or {}).get("must_share", 0.4))
    must_rule = (f' At most {round(share * 100)}% of the requirements may be "must": rank them and keep "must" for '
                 'the ones the problem statement cannot do without.') if share > 0 else ""
    try:
        return ask_json(ctx, "plan", prompt("spec", brief=brief, overview=overview, must_rule=must_rule),
                        validate_reqs, "spec")
    except Invalid as e:
        ctx.ev.emit("spec.fallback", reason=str(e)[:300])
        return bullets_fallback(brief)


def enforce_must_budget(ctx, reqs: list[dict], share: float, brief: str = "") -> list[dict]:
    """A weak model marks nearly everything "must", which makes priority meaningless. Over the budget, one cheap
    ranking call keeps the top ones; the rest become "should". Mutates and returns reqs."""
    if share <= 0:
        return reqs
    musts = [r for r in reqs if norm_priority(r.get("priority")) == "must"]
    keep_n = max(1, math.floor(share * len(reqs)))
    if len(musts) <= keep_n:
        return reqs
    ids = [r["id"] for r in musts]

    def validate(obj):
        order = obj.get("order") if isinstance(obj, dict) else None
        if not isinstance(order, list):
            raise Invalid('reply needs {"order": [...]}')
        return [str(i).strip().upper() for i in order]

    listing = "\n".join(f"{r['id']}: {r['text']} \u2014 {r.get('why', '')}" for r in musts)
    fallback = False
    try:
        order = ask_json(ctx, "plan", prompt("rank_must", brief=brief[:1500], musts=listing), validate,
                         "rank_must", tries=1)
    except (BudgetExceeded, DeadlineHit):
        raise
    except (Invalid, LLMError) as e:
        ctx.ev.emit("spec.rank_must_failed", error=str(e)[:300])
        order, fallback = ids, True
    ranked = [i for i in dict.fromkeys(order) if i in ids]
    ranked += [i for i in ids if i not in ranked]
    keep = set(ranked[:keep_n])
    demoted = []
    for r in musts:
        if r["id"] not in keep:
            r["priority"] = "should"
            r["why"] = ("(was must; over the must budget) " + r.get("why", ""))[:200]
            demoted.append(r["id"])
    ctx.ev.emit("spec.must_budget", before=len(musts), after=len(keep), demoted=demoted, fallback=fallback)
    return reqs


def render_reqs(reqs: list[dict]) -> str:
    out = []
    for r in reqs:
        st = f" [{r['status']}]" if r.get("status") and r["status"] != "unchanged" else ""
        out.append(f"{r['id']} [{norm_priority(r.get('priority'))}]{st}: {r['text']}")
        out += [f"  - {a}" for a in r.get("acceptance", [])]
    return "\n".join(out)


def requirements_md(reqs: list[dict], version: int, assumptions=()) -> str:
    lines = [f"# Requirements v{version}", ""]
    for r in reqs:
        st = f" _{r['status']}_" if r.get("status") else ""
        lines.append(f"## {r['id']} [{norm_priority(r.get('priority')).upper()}]{st}")
        lines.append(r["text"])
        if r.get("why"):
            lines.append(f"_Why: {r['why']}_")
        lines += [f"- {a}" for a in r.get("acceptance", [])]
        lines.append("")
    assumed, asked = split_questions(assumptions)
    if assumed:
        lines += ["## Assumptions", *[f"- {a}" for a in assumed], ""]
    if asked:
        lines += ["## Questions for you", *[f"- {q}" for q in asked], ""]
    return "\n".join(lines)


QUESTION_PREFIX = "Analysis question: "


def split_questions(assumptions) -> tuple[list[str], list[str]]:
    """The assumptions, and the analysis's open questions (kept in the same state list with a prefix) apart."""
    assumed = [a for a in assumptions or [] if not str(a).startswith(QUESTION_PREFIX)]
    asked = [str(a)[len(QUESTION_PREFIX):] for a in assumptions or [] if str(a).startswith(QUESTION_PREFIX)]
    return assumed, asked


def diff_requirements(ctx, reqs: list[dict], cr_text: str, version: int) -> dict:
    nxt = max([int(r["id"][1:]) for r in reqs] + [0]) + 1
    known = {r["id"] for r in reqs}

    def validate(obj):
        if isinstance(obj, list):
            obj = {"requirements": obj}
        items = obj.get("requirements")
        if not isinstance(items, list) or not items:
            raise Invalid('expected {"requirements":[...]}')
        out, seen_ids, seen_texts = [], set(), set()
        for i, r in enumerate(items, 1):
            if not isinstance(r, dict):
                continue
            st = str(r.get("status", "unchanged")).lower().strip()
            if st not in ("unchanged", "modified", "removed", "added"):
                raise Invalid(f"bad status {st!r}")
            if st == "removed" and not (r.get("text") or "").strip():
                r["text"] = next((x["text"] for x in reqs if x["id"] == str(r.get("id")).upper()), "removed")
            n = _norm_req(r, nxt + i)
            n["status"] = st
            old = next((x for x in reqs if x["id"] == n["id"]), None)
            if old and "priority" not in r:  # a changed requirement keeps its priority unless the model gives a new one
                n["priority"] = norm_priority(old.get("priority"))
                n["why"] = n["why"] or old.get("why", "")
            if st != "added" and n["id"] not in known:
                n["status"] = "added"
            tk = _text_key(n["text"])
            if (n["status"] != "added" and n["id"] in seen_ids) or (n["status"] == "added" and tk in seen_texts):
                continue  # repeated by a looping model
            seen_ids.add(n["id"])
            seen_texts.add(tk)
            out.append(n)
        ids = {r["id"] for r in out}
        for r in reqs:  # anything the model dropped stays unchanged
            if r["id"] not in ids:
                out.insert(0, {**r, "priority": norm_priority(r.get("priority")), "status": "unchanged"})
        nid = nxt
        for r in out:  # renumber added ones so they never collide
            if r["status"] == "added" and r["id"] in known:
                r["id"] = f"R{nid}"
                nid += 1
            if r["status"] == "added":
                nid = max(nid, int(r["id"][1:]) + 1)
        return {"requirements": out, "summary": str(obj.get("summary") or "")[:300]}

    try:
        return ask_json(ctx, "plan", prompt("cr", version=version, requirements=render_reqs(reqs), cr=cr_text, next=nxt),
                        validate, "cr-diff")
    except Invalid as e:
        ctx.ev.emit("cr.fallback", reason=str(e)[:300])
        return {"requirements": [{**r, "priority": norm_priority(r.get("priority")), "status": "unchanged"} for r in reqs] +
                [{"id": f"R{nxt}", "text": cr_text.strip()[:2000], "status": "added", "priority": "should", "why": "",
                  "acceptance": ["WHEN the change request is implemented THEN its described behaviour works"]}],
                "summary": "Change request added as one new requirement (model output was not usable)."}


# ------------------------------------------------------------------ planning

def _split_names(text: str) -> list[str]:
    """One string of names, split on `;`, newlines and the commas outside brackets (`subtract(a, b)` stays whole)."""
    out, cur, depth = [], "", 0
    for ch in text:
        depth = max(0, depth + (ch in "([{<") - (ch in ")]}>"))
        if ch in ";\n" or (ch == "," and not depth):
            out.append(cur)
            cur, depth = "", 0
        else:
            cur += ch
    return out + [cur]


def _names(x) -> list[str]:
    """The names a task consumes or produces: at most 6 strings of at most 200 characters; anything else is dropped.
    A weak model's single string of names is split first."""
    if isinstance(x, str):
        x = _split_names(x)
    return [s[:200] for s in (v.strip() for v in x if isinstance(v, str)) if s][:6] if isinstance(x, list) else []


def plan_md(tasks: list[dict], reqs: list[dict]) -> str:
    """The plan for people to read: one section per task, with the names it consumes and produces."""
    lines = ["# Plan", ""]
    for i, t in enumerate(tasks, 1):
        tag = (norm_priority(t["priority"]) if t.get("priority") else task_priority(t, reqs)).upper()
        promo = f" (promoted from {t['promoted_from']})" if t.get("promoted_from") else ""
        lines.append(f"### {t.get('id') or f'T{i:02d}'} [{tag}]{promo} {t.get('title', '')}")
        deps = t.get("dep_ids") or t.get("deps") or []
        lines += [f"Requirements: {', '.join(t.get('req_ids') or []) or '-'}",
                  f"Files: {', '.join(t.get('files') or []) or '-'}",
                  f"New files: {', '.join(t.get('new_files') or []) or '-'}",
                  f"Test file: {t.get('test_file') or '-'}",
                  f"Depends on: {', '.join(str(d) for d in deps) or '-'}"]
        for label, key in (("Consumes", "consumes"), ("Produces", "produces")):
            lines.append(f"{label}: " + ("; ".join(t.get(key) or []) or "-"))
        lines += [f"Steps: {t.get('steps', '')}", ""]
    return "\n".join(lines)


def plan_tasks(ctx, reqs: list[dict], files: list[str], repo_map: str, test_examples: list[str],
               extra: str = "", max_tasks: int = 12, docs: str = "(none)") -> list[dict]:
    existing = set(files)
    req_ids = {r["id"] for r in reqs}

    def resolve(p: str) -> str | None:
        p = (p or "").strip().strip("`")
        while p.startswith("./"):
            p = p[2:]
        if p in existing:
            return p
        hits = [f for f in existing if f.endswith("/" + p) or Path(f).name == p]
        return hits[0] if len(hits) == 1 else None

    def validate(obj):
        if isinstance(obj, list):
            obj = {"tasks": obj}
        items = obj.get("tasks")
        if not isinstance(items, list) or not items:
            raise Invalid('expected {"tasks":[...]} with at least one task')
        out = []
        for i, t in enumerate(items[:max_tasks], 1):
            title = str(t.get("title") or "").strip()
            if not title:
                raise Invalid(f"task {i} has no title")
            rids = [str(x).upper() for x in (t.get("requirements") or []) if str(x).upper() in req_ids]
            if not rids:
                rids = [reqs[min(i, len(reqs)) - 1]["id"]]
            fs, new = [], []
            for f in t.get("files") or []:
                r = resolve(f)
                if r:
                    fs.append(r)
                elif f:
                    new.append(str(f).strip())
            for f in t.get("new_files") or []:
                r = resolve(f)
                (fs if r else new).append(r or str(f).strip())
            bad = [f for f in new if f.startswith("/") or ".." in Path(f).parts]
            if bad:
                raise Invalid(f"task {i}: invalid paths {bad}")
            if not fs and not new:
                raise Invalid(f"task {i} lists no files; use paths from the map")
            tf = str(t.get("test_file") or "").strip()
            iface = {k: _names(t.get(k)) for k in ("consumes", "produces")}
            deps = [int(d) for d in (t.get("depends_on") or []) if str(d).isdigit() and 0 < int(d) < i]
            out.append({"title": title, "req_ids": rids, "files": fs[:4], "new_files": new[:3],
                        "test_file": resolve(tf) or tf, "steps": str(t.get("steps") or title)[:1500], "deps": deps,
                        **iface, **({"core": True} if t.get("core") is True else {})})
        return out

    user = prompt("plan", requirements=render_reqs(reqs), extra=extra, map=repo_map, docs=docs,
                  framework=ctx.tc.get("framework"), test_examples=", ".join(test_examples[:8]) or "(none)",
                  max_tasks=max_tasks, migrations=gates.migration_rule(ctx))
    try:
        tasks = [gates.scrub_migration_names(ctx, t) for t in ask_json(ctx, "plan", user, validate, "plan", max_tokens=6000)]
    except Invalid as e:
        ctx.ev.emit("plan.fallback", reason=str(e)[:300])
        tasks = [{"title": r["text"][:120], "req_ids": [r["id"]], "files": [], "new_files": [], "test_file": "",
                  "steps": r["text"], "deps": []} for r in reqs]
    for t in tasks:
        t["priority"] = task_priority(t, reqs)
    return order_by_priority(tasks)


def order_cheapest_first(tasks: list[dict]) -> list[dict]:
    """Topological order on deps. The model's own order usually encodes undeclared dependencies, so it is
    kept; a task is only pulled forward when it is small (<=1 file) and has no deps."""
    n = len(tasks)
    done, order = set(), []
    while len(order) < n:
        ready = [i for i in range(n) if i not in done and all((d - 1) in done for d in tasks[i]["deps"])]
        if not ready:
            ready = [i for i in range(n) if i not in done]
        first = min(ready)
        small = [j for j in ready if not tasks[j]["deps"] and len(tasks[j]["files"]) + len(tasks[j]["new_files"]) <= 1
                 and j <= first + 1]
        i = min(small) if small else first
        done.add(i)
        order.append(tasks[i])
    return order


def task_priority(task: dict, reqs: list[dict]) -> str:
    """The highest priority among the task's requirements; `should` when none is known."""
    by_id = {r["id"]: norm_priority(r.get("priority")) for r in reqs}
    found = [by_id[i] for i in task.get("req_ids") or [] if i in by_id]
    return min(found, key=PRIORITIES.index) if found else "should"


def order_by_priority(tasks: list[dict]) -> list[dict]:
    """Must, then should, then could, keeping dependencies. `deps` are 1-based positions in the input list and are
    re-pointed at the new positions. A dependency of a more important task moves up with it (`promoted_from`
    records its own tier). Inside a tier the order is order_cheapest_first."""
    rank = [PRIORITIES.index(norm_priority(t.get("priority"))) for t in tasks]
    eff = list(rank)
    for i in range(len(tasks) - 1, -1, -1):  # deps point at earlier tasks, so one backwards pass reaches all
        for d in tasks[i]["deps"]:
            if 0 < d <= len(tasks) and eff[d - 1] > eff[i]:
                eff[d - 1] = eff[i]
    pos = {id(t): i for i, t in enumerate(tasks)}
    ordered = sorted(order_cheapest_first(tasks), key=lambda t: eff[pos[id(t)]])  # stable: keeps the topological order
    new_pos = {pos[id(t)]: n for n, t in enumerate(ordered, 1)}
    for t in ordered:
        i = pos[id(t)]
        if eff[i] != rank[i]:
            t["priority"], t["promoted_from"] = PRIORITIES[eff[i]], PRIORITIES[rank[i]]
        t["deps"] = [new_pos[d - 1] for d in t["deps"] if 0 < d <= len(tasks)]
    return ordered
