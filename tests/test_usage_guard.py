"""Usage guard: old tool results are cleared outside a protected recent window; a plan limit waits, it does not fail."""
import json
import stat
from datetime import datetime
from zoneinfo import ZoneInfo

from proofline.agent_context import STUB, compact
from proofline.llm import LIMIT_TEXT, LLM, limit_cool_s


def conv(n):
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "OPENING " * 100}]
    for i in range(n):
        msgs.append({"role": "assistant", "content": json.dumps({"action": "read", "path": f"f{i}.ts"})})
        msgs.append({"role": "user", "content": f"[read f{i}.ts]\n" + "line of code\n" * 200})
    return msgs


def test_prune_clears_old_results_even_when_under_budget():
    msgs = conv(20)
    total = sum(len(m["content"]) for m in msgs) // 4
    out = compact(msgs, budget_tokens=total * 10, protect_tokens=3000)
    assert sum(len(m["content"]) for m in out) < sum(len(m["content"]) for m in msgs) / 3
    assert out[1] == msgs[1] and out[-1] == msgs[-1] and out[-6:] == msgs[-6:]
    assert out[5]["content"].endswith(STUB)
    assert compact(msgs, total * 10) == msgs  # without protect_tokens: unchanged behaviour


def test_prune_cut_holds_so_the_prompt_prefix_repeats():
    a, b = compact(conv(30), 10 ** 6, protect_tokens=3000), compact(conv(31), 10 ** 6, protect_tokens=3000)
    same = sum(1 for x, y in zip(a, b) if x == y)
    assert same >= 40


def test_limit_text_and_reset_time():
    msg = "You've hit your 5-hour limit · resets 5:30pm (Asia/Kolkata) · out of usage credits"
    assert LIMIT_TEXT.search(msg)
    now = datetime(2026, 12, 15, 16, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert limit_cool_s(msg, now=now) == 90 * 60 + 60
    late = datetime(2026, 12, 15, 18, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert limit_cool_s(msg, now=late) == 6 * 3600.0  # capped
    assert limit_cool_s("no time here") == 600.0


FAKE = """#!/usr/bin/env bash
cat > /dev/null
n=$(cat "$COUNT" 2>/dev/null || echo 0); echo $((n+1)) > "$COUNT"
if [ "$n" -lt 2 ]; then echo '{"is_error":true,"result":"You have hit your 5-hour limit. Out of usage credits."}'; exit 1; fi
echo '{"result":"back again","is_error":false,"usage":{"input_tokens":1,"output_tokens":1}}'
"""


def test_all_models_at_the_plan_limit_wait_and_carry_on(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("COUNT", str(tmp_path / "count"))
    cfg = {"models": {"endpoints": [{"name": "cc", "kind": "claude_code", "command": str(exe), "limit_cool_s": 1}],
                      "roles": {"plan": ["cc/haiku"], "edit": ["cc/haiku"]}, "max_concurrency": 1, "timeout_s": 30,
                      "max_tokens": 100, "context_tokens": 32768, "retries": 2, "temperature": 0.2}}
    beats = []
    llm = LLM(cfg, tmp_path / "run")
    llm.beat = beats.append
    r = llm.chat("plan", [{"role": "user", "content": "x"}])
    assert r.text == "back again"
    assert int((tmp_path / "count").read_text()) == 3  # two limited calls, then the one that worked
    assert any("usage limit" in str(b) for b in beats)


FAKE_STREAM = """#!/usr/bin/env bash
echo "$@" > "$ARGS"
cat > "$STDIN"
echo '{"type":"system","subtype":"init"}'
echo '{"type":"result","subtype":"success","is_error":false,"result":"streamed ok","total_cost_usd":0.5,"usage":{"input_tokens":1,"cache_creation_input_tokens":4,"cache_read_input_tokens":90,"output_tokens":2}}'
"""


def test_blocks_mode_sends_one_text_block_per_turn(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(FAKE_STREAM)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ARGS", str(tmp_path / "args"))
    monkeypatch.setenv("STDIN", str(tmp_path / "stdin"))
    cfg = {"models": {"endpoints": [{"name": "cc", "kind": "claude_code", "command": str(exe), "blocks": True}],
                      "roles": {"plan": ["cc/haiku"], "edit": ["cc/haiku"]}, "max_concurrency": 1, "timeout_s": 30,
                      "max_tokens": 100, "context_tokens": 32768, "retries": 2, "temperature": 0.2}}
    llm = LLM(cfg, tmp_path / "run")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "opening"},
            {"role": "assistant", "content": "act1"}, {"role": "user", "content": "obs1"}]
    r = llm.chat("plan", msgs)
    assert r.text == "streamed ok"
    args = (tmp_path / "args").read_text()
    assert "--input-format stream-json" in args and "--output-format stream-json" in args
    sent = json.loads((tmp_path / "stdin").read_text())
    texts = [b["text"] for b in sent["message"]["content"]]
    assert texts == ["opening", "[assistant]\nact1", "[user]\nobs1"]
    row = json.loads((tmp_path / "run" / "llm_calls.jsonl").read_text().splitlines()[0])
    assert row["cache_read"] == 90 and row["cache_write"] == 4


def test_claude_code_blocks_are_a_prefix_of_the_next_call(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(FAKE_STREAM)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ARGS", str(tmp_path / "args"))
    monkeypatch.setenv("STDIN", str(tmp_path / "stdin"))
    cfg = {"models": {"endpoints": [{"name": "cc", "kind": "claude_code", "command": str(exe), "blocks": True}],
                      "roles": {"plan": ["cc/haiku"], "edit": ["cc/haiku"]}, "max_concurrency": 1, "timeout_s": 30,
                      "max_tokens": 100, "context_tokens": 32768, "retries": 2, "temperature": 0.2}}
    llm = LLM(cfg, tmp_path / "run")

    def sent(turns):
        llm.chat("plan", [{"role": "system", "content": "SYS"}] + turns)
        return [b["text"] for b in json.loads((tmp_path / "stdin").read_text())["message"]["content"]]

    u1, a1, u2, a2, u3 = [{"role": r, "content": c} for r, c in
                          (("user", "open"), ("assistant", "act1"), ("user", "obs1"), ("assistant", "act2"), ("user", "obs2"))]
    first, second = sent([u1, a1, u2]), sent([u1, a1, u2, a2, u3])
    assert second[:len(first)] == first
    assert "[assistant]\n" not in first + second


# -- fast / strong roles and the run budget
import pytest

from proofline.llm import BudgetExceeded, usage_fields

COST_SCRIPT = """#!/usr/bin/env bash
cat > /dev/null
echo '{"result":"ok from NAME","is_error":false,"total_cost_usd":COST,"usage":{"input_tokens":1,"output_tokens":1}}'
"""


class Ev:
    def __init__(self):
        self.events = []

    def emit(self, kind, /, **data):
        self.events.append((kind, data))


def budget_llm(tmp_path, cost=0.0, **limits):
    exes = {}
    tmp_path.mkdir(parents=True, exist_ok=True)
    for name in ("cc", "fx"):
        exe = tmp_path / name
        exe.write_text(COST_SCRIPT.replace("NAME", name).replace("COST", str(cost if name == "cc" else 0)))
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        exes[name] = str(exe)
    cfg = {"models": {"endpoints": [{"name": "cc", "kind": "claude_code", "command": exes["cc"]},
                                    {"name": "fx", "kind": "claude_code", "command": exes["fx"]}],
                      "roles": {"plan": ["fx/m"], "edit": ["fx/m"], "fast": ["fx/m"], "strong": ["cc/opus"]},
                      "max_concurrency": 1, "timeout_s": 30, "max_tokens": 100, "context_tokens": 32768,
                      "retries": 2, "temperature": 0.2, **limits}}
    ev = Ev()
    return LLM(cfg, tmp_path / "run", evidence=ev), ev


MSG = [{"role": "user", "content": "x"}]


def test_strong_call_cap_stops_strong_but_not_fast(tmp_path):
    llm, ev = budget_llm(tmp_path, max_strong_calls=2)
    for i in range(2):
        assert llm.chat("strong", [{"role": "user", "content": f"q{i}"}]).text == "ok from cc"
    assert llm.strong_available() is False
    with pytest.raises(BudgetExceeded):
        llm.chat("strong", MSG)
    assert llm.chat("fast", MSG).text == "ok from fx"
    assert [d["limit"] for k, d in ev.events if k == "llm.budget_reached"] == ["max_strong_calls"]  # once


def test_max_usd_makes_strong_unavailable(tmp_path):
    llm, ev = budget_llm(tmp_path, cost=0.02, max_usd=0.01)
    assert llm.strong_available() is True
    llm.chat("strong", MSG)
    assert llm.spent_usd() == pytest.approx(0.02)
    assert llm.strong_available() is False
    assert [d["limit"] for k, d in ev.events if k == "llm.budget_reached"] == ["max_usd"]


def test_no_caps_means_no_limit(tmp_path):
    llm, _ = budget_llm(tmp_path, cost=5.0)
    for i in range(3):
        llm.chat("strong", [{"role": "user", "content": f"q{i}"}])
    assert llm.strong_available() is True


def test_in_flight_call_that_crosses_the_cap_returns_normally(tmp_path):
    llm, _ = budget_llm(tmp_path, cost=0.5, max_usd=0.01)
    assert llm.chat("strong", MSG).text == "ok from cc"  # crosses the cap mid-call, still returned
    with pytest.raises(BudgetExceeded):
        llm.chat("strong", [{"role": "user", "content": "again"}])


def test_fast_never_falls_back_to_a_strong_model_after_the_budget_is_gone(tmp_path):
    llm, _ = budget_llm(tmp_path, max_strong_calls=1)
    llm.chat("strong", MSG)
    assert not llm.m.get("strict_roles")
    assert all(r != "cc/opus" for r in llm.models_for("fast"))
    assert all(r != "cc/opus" for r in llm.models_for("plan"))
    # a strong model counts as strong whichever role asked for it
    llm2, _ = budget_llm(tmp_path / "b", max_strong_calls=1)
    llm2.roles["fast"] = ["cc/opus"]
    llm2.chat("fast", MSG)
    assert llm2.strong_available() is False


def test_before_the_budget_fast_still_has_strong_as_a_backup(tmp_path):
    llm, _ = budget_llm(tmp_path, max_strong_calls=5)
    assert "cc/opus" in llm.models_for("fast")


def test_role_fallbacks(tmp_path):
    llm, _ = budget_llm(tmp_path, strict_roles=True)
    del llm.roles["fast"], llm.roles["strong"]
    llm.roles["review"] = ["fx/r"]
    assert llm.models_for("fast") == ["fx/m"]       # fast falls back to edit
    assert llm.models_for("strong") == ["fx/r"]     # strong falls back to review
    del llm.roles["review"]
    llm.roles["plan"] = ["fx/p"]
    assert llm.models_for("strong") == ["fx/p"]     # then plan


def test_cached_replays_cost_nothing_and_are_not_strong_calls(tmp_path):
    llm, _ = budget_llm(tmp_path, cost=0.3, max_strong_calls=2)
    llm.chat("strong", MSG)
    llm.chat("strong", MSG)  # identical prompt: served from the cache
    assert llm.spent_usd() == pytest.approx(0.3)
    assert llm.strong_available() is True


def test_running_totals_do_not_reparse_the_log(tmp_path, monkeypatch):
    llm, _ = budget_llm(tmp_path, cost=0.1)
    llm.chat("strong", MSG)
    monkeypatch.setattr(llm, "stats", lambda: pytest.fail("re-parsed the log"))
    assert llm.spent_usd() == pytest.approx(0.1)
    assert llm.strong_available() is True


def test_a_resumed_run_keeps_counting_and_tolerates_a_torn_last_line(tmp_path):
    llm, _ = budget_llm(tmp_path, cost=0.4, max_strong_calls=1)
    llm.chat("strong", MSG)
    with open(llm.log_path, "a") as f:
        f.write('{"model": "cc/opus", "ok": tr')  # half-written
    again, _ = budget_llm(tmp_path, cost=0.4, max_strong_calls=1)  # same run dir
    assert again.spent_usd() == pytest.approx(0.4)
    assert again.strong_available() is False


def test_price_entry_without_in_or_out_counts_as_zero():
    f = usage_fields({"prompt_tokens": 1000, "completion_tokens": 1000}, "e/m", {"e/m": {"cache_read": 0.1}})
    assert f["cost_usd"] == 0 and f["unpriced"] is False


def test_config_defaults_have_no_cap():
    from proofline.config import DEFAULTS
    assert DEFAULTS["models"]["max_usd"] is None and DEFAULTS["models"]["max_strong_calls"] is None
