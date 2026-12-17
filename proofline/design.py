"""A short design shared by every task, written once after the requirements by one weak-model call: decisions, data
shapes, interface names. On any failure it is empty and the run goes on."""
from __future__ import annotations

from .spec import Invalid, ask_json, prompt, render_reqs

CAPS = {"decisions": 10, "data": 10, "interfaces": 25, "conventions": 8}
KINDS = ("function", "endpoint", "component", "type", "table")
STR_MAX, MD_MAX, OVERVIEW_MAX = 300, 6000, 4000


def _s(v, n=STR_MAX) -> str:
    return " ".join(str(v if v is not None else "").split())[:n]


def _list(obj, key):
    v = obj.get(key)
    return v if isinstance(v, list) else []


def _named(obj, key, field):
    """A list of entries, also when a weak model keyed them by name: {"Loan": "id, amount"} or {"f": {...}}."""
    v = obj.get(key)
    if isinstance(v, dict):
        return [{**x, "name": k} if isinstance(x, dict) else {"name": k, field: x} for k, x in v.items()]
    return _list(obj, key)


def empty() -> dict:
    return {"decisions": [], "data": [], "interfaces": [], "conventions": []}


def validate_design(obj) -> dict:
    if not isinstance(obj, dict):
        raise Invalid("design must be a JSON object")
    d = {"decisions": [_s(x) for x in _list(obj, "decisions") if _s(x)][:CAPS["decisions"]],
         "data": [{"name": _s(x.get("name")), "shape": _s(x.get("shape"))}
                  for x in _named(obj, "data", "shape") if isinstance(x, dict) and _s(x.get("name"))][:CAPS["data"]],
         "interfaces": [{"name": _s(x.get("name")), "kind": _s(x.get("kind")).lower() if _s(x.get("kind")).lower() in KINDS else "function",
                         "signature": _s(x.get("signature")), "file": _s(x.get("file"))}
                        for x in _named(obj, "interfaces", "signature") if isinstance(x, dict) and _s(x.get("name"))][:CAPS["interfaces"]],
         "conventions": [_s(x) for x in _list(obj, "conventions") if _s(x)][:CAPS["conventions"]]}
    if not any(d.values()):
        raise Invalid("design is empty")
    return d


def make_design(ctx, reqs: list[dict], analysis_text: str, overview: str = "") -> dict:
    try:
        d = ask_json(ctx, "plan", prompt("design", requirements=render_reqs(reqs), analysis=analysis_text or "(none)",
                            overview=overview[:OVERVIEW_MAX] or "(none)"),
                     validate_design, "design", tries=1)  # one call per run
        ctx.ev.emit("design.done", decisions=len(d["decisions"]), data=len(d["data"]), interfaces=len(d["interfaces"]))
        return d
    except Exception as e:  # the design must never stop a run
        ctx.ev.emit("design.fallback", reason=f"{type(e).__name__}: {e}"[:300])
        return empty()


def design_md(d: dict) -> str:
    """The design as Markdown; empty when there is none."""
    if not d or not any(d.values()):
        return ""
    out = ["# Design (shared by every task: use these exact names)", "", "## Decisions"]
    out += [f"- {x}" for x in d.get("decisions", [])] or ["- (none)"]
    out += ["", "## Data"]
    out += [f"- {x['name']}: {x['shape']}" for x in d.get("data", [])] or ["- (none)"]
    out += ["", "## Interfaces"]
    out += [f"- {x['name']} ({x['kind']}): {x['signature']} [{x['file']}]" for x in d.get("interfaces", [])] or ["- (none)"]
    out += ["", "## Conventions"]
    out += [f"- {x}" for x in d.get("conventions", [])] or ["- (none)"]
    return "\n".join(out + [""])[:MD_MAX]
