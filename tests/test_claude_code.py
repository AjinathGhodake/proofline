"""Claude Code endpoint kind: `claude -p` is a model in the role chain (a fake `claude` script stands in)."""
import json
import os
import stat

from proofline.llm import LLM, LLMError

FAKE = """#!/usr/bin/env bash
echo "$@" > "$FAKE_ARGS"
cat > "$FAKE_STDIN"
if [ -n "$FAKE_FAIL" ]; then echo '{"is_error":true,"result":"Not logged in /login"}'; exit 1; fi
echo '{"result":"hi from claude","is_error":false,"total_cost_usd":0.01,"usage":{"input_tokens":2,"cache_creation_input_tokens":8,"output_tokens":3}}'
"""


def make(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("FAKE_ARGS", str(tmp_path / "args"))
    monkeypatch.setenv("FAKE_STDIN", str(tmp_path / "stdin"))
    cfg = {"models": {"endpoints": [{"name": "cc", "kind": "claude_code", "command": str(exe), "effort": "low"}],
                      "roles": {"plan": ["cc/haiku"], "edit": ["cc/sonnet"]}, "max_concurrency": 1, "timeout_s": 30,
                      "max_tokens": 100, "context_tokens": 32768, "retries": 2, "temperature": 0.2}}
    return LLM(cfg, tmp_path / "run")


def test_claude_code_model(tmp_path, monkeypatch):
    llm = make(tmp_path, monkeypatch)
    r = llm.chat("plan", [{"role": "system", "content": "SYS"}, {"role": "user", "content": "do it"}])
    assert r.text == "hi from claude" and r.model == "cc/haiku" and r.prompt_tokens == 10 and r.completion_tokens == 3
    args = (tmp_path / "args").read_text()
    assert "--model haiku" in args and "--tools" in args and "--system-prompt SYS" in args and "--effort low" in args
    assert (tmp_path / "stdin").read_text() == "do it"
    llm.chat("edit", [{"role": "user", "content": "x"}])
    assert "--model sonnet" in (tmp_path / "args").read_text()
    again = llm.chat("plan", [{"role": "system", "content": "SYS"}, {"role": "user", "content": "do it"}])
    assert again.cached
    rows = [json.loads(x) for x in (tmp_path / "run" / "llm_calls.jsonl").read_text().splitlines()]
    assert rows[0]["cost_usd"] == 0.01


def test_claude_code_not_logged_in_fails_fast(tmp_path, monkeypatch):
    llm = make(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_FAIL", "1")
    try:
        llm.chat("plan", [{"role": "user", "content": "x"}])
        assert False
    except LLMError as e:
        assert "http 401" in str(e)


def test_claude_code_missing_binary(tmp_path):
    cfg = {"models": {"endpoints": [{"name": "cc", "kind": "claude_code", "command": "no-such-claude-xyz"}],
                      "roles": {"plan": ["cc/haiku"], "edit": ["cc/haiku"]}, "max_concurrency": 1, "timeout_s": 30,
                      "max_tokens": 100, "context_tokens": 32768, "retries": 2, "temperature": 0.2}}
    llm = LLM(cfg, tmp_path / "run")
    try:
        llm.chat("plan", [{"role": "user", "content": "x"}])
        assert False
    except LLMError as e:
        assert "not installed" in str(e)
