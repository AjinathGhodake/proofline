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


def test_prune_cut_moves_in_blocks_so_the_prompt_prefix_repeats():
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
    assert texts == ["opening", "[assistant]\nact1", "[user]\nobs1", "[assistant]\n"]
    row = json.loads((tmp_path / "run" / "llm_calls.jsonl").read_text().splitlines()[0])
    assert row["cache_read"] == 90 and row["cache_write"] == 4
