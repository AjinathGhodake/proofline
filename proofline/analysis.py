"""Analysis of the existing system, run once before the spec: one weak-model call, with a facts-only fallback
built from the file list and the code index (no LLM) so the run never stops here."""
from __future__ import annotations

from collections import Counter

from .spec import Invalid, ask_json, prompt
from .toolchain import is_test_path

CAPS = {"areas": 12, "reuse": 10, "risks": 8, "gaps": 8, "questions": 5}
STR_MAX, SUMMARY_MAX, MD_MAX = 300, 800, 6000


def _s(v, n=STR_MAX) -> str:
    return " ".join(str(v if v is not None else "").split())[:n]


def _list(obj, key):
    v = obj.get(key)
    return v if isinstance(v, list) else []


def validate_analysis(obj) -> dict:
    if not isinstance(obj, dict):
        raise Invalid("analysis must be a JSON object")
    a = {"summary": _s(obj.get("summary"), SUMMARY_MAX),
         "areas": [{"path": _s(x.get("path")), "role": _s(x.get("role"))}
                   for x in ({"path": y} if isinstance(y, str) else y for y in _list(obj, "areas"))  # a bare path from a weak model
                   if isinstance(x, dict) and _s(x.get("path"))][:CAPS["areas"]],
         "reuse": [{"what": _s(x.get("what")), "where": _s(x.get("where"))}
                   for x in _list(obj, "reuse") if isinstance(x, dict) and _s(x.get("what"))][:CAPS["reuse"]]}
    for k in ("risks", "gaps", "questions"):
        a[k] = [_s(x) for x in _list(obj, k) if _s(x)][:CAPS[k]]
    if not (a["summary"] or a["areas"] or a["reuse"] or a["risks"] or a["gaps"] or a["questions"]):
        raise Invalid("analysis is empty")
    return a


def facts_only(ctx) -> dict:
    files = ctx.files()
    tests = [f for f in files if is_test_path(f)]
    src = [f for f in files if not is_test_path(f)]
    top = Counter(f.split("/", 1)[0] if "/" in f else "(root)" for f in src)
    syms = sum(len(ctx.index.symbols(f)) for f in src) if getattr(ctx, "index", None) else 0
    summary = (f"Facts only (no model analysis): {len(src)} source files, {len(tests)} test files"
               + (f", {syms} indexed symbols" if syms else "") + ".")
    risks = [] if tests else ["No test files were found, so changes have nothing existing to check against."]
    return {"summary": summary[:SUMMARY_MAX],
            "areas": [{"path": p, "role": f"{n} source file{'s' if n != 1 else ''}"}
                      for p, n in top.most_common(CAPS["areas"])],
            "reuse": [], "risks": risks, "gaps": [], "questions": []}


def analyse(ctx, brief: str, overview: str) -> dict:
    try:
        a = ask_json(ctx, "plan", prompt("analysis", brief=brief, overview=overview), validate_analysis, "analysis")
    except Exception as e:  # the analysis must never stop a run
        ctx.ev.emit("analysis.fallback", reason=f"{type(e).__name__}: {e}"[:300])
        return facts_only(ctx)
    ctx.ev.emit("analysis.done", areas=len(a["areas"]), risks=len(a["risks"]), questions=len(a["questions"]))
    return a


def analysis_md(a: dict) -> str:
    out = ["# Analysis of the existing system", "", "## Summary", a.get("summary") or "(none)", "", "## Areas"]
    out += [f"- {x['path']}: {x['role']}" for x in a.get("areas", [])] or ["- (none)"]
    out += ["", "## Reuse"]
    out += [f"- {x['what']} ({x['where']})" for x in a.get("reuse", [])] or ["- (none)"]
    for title, key in (("Risks", "risks"), ("Gaps", "gaps"), ("Open questions", "questions")):
        out += ["", f"## {title}"]
        out += [f"- {x}" for x in a.get(key, [])] or ["- (none)"]
    return "\n".join(out + [""])[:MD_MAX]
