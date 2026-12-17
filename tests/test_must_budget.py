import pytest

from proofline import spec
from proofline.spec import Invalid, apply_priority_answer, enforce_must_budget


class Ev:
    def __init__(self):
        self.events = []

    def emit(self, kind, **kw):
        self.events.append((kind, kw))


class Ctx:
    def __init__(self):
        self.ev = Ev()
        self.cfg = {}


def reqs(n, musts):
    return [{"id": f"R{i}", "text": f"t{i}", "acceptance": [], "why": "because",
             "priority": "must" if i in musts else "should"} for i in range(1, n + 1)]


def fake_ask(monkeypatch, result):
    calls = []

    def ask(ctx, role, user, validate, tag, tries=3, max_tokens=None):
        calls.append(tag)
        if isinstance(result, Exception):
            raise result
        return validate(result)
    monkeypatch.setattr(spec, "ask_json", ask)
    return calls


def test_under_budget_no_call(monkeypatch):
    calls = fake_ask(monkeypatch, Invalid("x"))
    rs = reqs(10, {1, 2})
    before = [dict(r) for r in rs]
    assert enforce_must_budget(Ctx(), rs, 0.4) == before and not calls


def test_over_budget_keeps_ranked_top(monkeypatch):
    calls = fake_ask(monkeypatch, {"order": ["R5", "R2", "R9", "R1", "R3"]})
    ctx = Ctx()
    rs = enforce_must_budget(ctx, reqs(14, set(range(1, 14))), 0.4)
    assert calls == ["rank_must"]
    assert {r["id"] for r in rs if r["priority"] == "must"} == {"R5", "R2", "R9", "R1", "R3"}
    demoted = [r for r in rs if r["id"] in {"R4", "R6", "R13"}]
    assert all(r["priority"] == "should" and r["why"].startswith("(was must") for r in demoted)
    assert rs[13]["priority"] == "should" and not rs[13]["why"].startswith("(was")  # R14 was never must
    ev = [kw for k, kw in ctx.ev.events if k == "spec.must_budget"][0]
    assert ev["before"] == 13 and ev["after"] == 5 and len(ev["demoted"]) == 8 and not ev["fallback"]


def test_over_budget_llm_fails_falls_back_to_spec_order(monkeypatch):
    fake_ask(monkeypatch, Invalid("bad"))
    ctx = Ctx()
    rs = enforce_must_budget(ctx, reqs(14, set(range(1, 14))), 0.4)
    assert [r["id"] for r in rs if r["priority"] == "must"] == ["R1", "R2", "R3", "R4", "R5"]
    assert [kw for k, kw in ctx.ev.events if k == "spec.must_budget"][0]["fallback"] is True


def test_share_zero_is_off(monkeypatch):
    calls = fake_ask(monkeypatch, {"order": []})
    rs = enforce_must_budget(Ctx(), reqs(10, set(range(1, 11))), 0)
    assert all(r["priority"] == "must" for r in rs) and not calls


def test_human_answer_still_overrides(monkeypatch):
    fake_ask(monkeypatch, {"order": ["R1", "R2", "R3", "R4", "R5"]})
    rs = enforce_must_budget(Ctx(), reqs(14, set(range(1, 14))), 0.4)
    assert rs[6]["priority"] == "should"
    apply_priority_answer(rs, "R7 must")
    assert rs[6]["priority"] == "must"


def _spec_prompt(monkeypatch, share):
    seen = []
    monkeypatch.setattr(spec, "ask_json", lambda ctx, role, user, validate, tag, **kw: seen.append(user) or {})
    ctx = Ctx()
    ctx.cfg = {"spec": {"must_share": share}}
    spec.make_requirements(ctx, "brief", "overview")
    return seen[0]


def test_must_share_zero_drops_the_rule(monkeypatch):
    assert "At most" not in _spec_prompt(monkeypatch, 0)
    assert "At most 40% of the requirements" in _spec_prompt(monkeypatch, 0.4)
