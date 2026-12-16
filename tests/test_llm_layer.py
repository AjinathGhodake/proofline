"""Model-call layer: finish reason, reasoning deltas, cache salt, start_after, empty-reply demotion."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

from proofline.llm import LLM, Reply, usage_fields


def server(kind, hits, bodies=None, replies=None, stream=None, finish="stop"):
    """kind: label recorded in hits. replies: plain JSON replies, last one repeats. stream: SSE deltas."""
    replies = list(replies or [{"content": "hello", "finish_reason": "stop"}])

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            hits.append(kind)
            if bodies is not None:
                bodies.append(body)
            self.send_response(200)
            if stream is not None:
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for d in stream:
                    self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": d}]}).encode() + b"\n\n")
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
                return
            rep = replies.pop(0) if len(replies) > 1 else replies[0]
            out = json.dumps({"choices": [{"message": {"content": rep["content"]}, "finish_reason": rep.get("finish_reason")}],
                              "usage": rep.get("usage") or {"prompt_tokens": 3, "completion_tokens": 1}}).encode()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out)
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def cfg_for(servers, roles):
    return {"models": {"endpoints": [{"name": n, "base_url": f"http://127.0.0.1:{s.server_port}/v1"} for n, s in servers.items()],
                       "roles": roles, "max_concurrency": 1, "retries": 6, "retries_before_fallback": 2,
                       "timeout_s": 5, "temperature": 0.1, "max_tokens": 50, "context_tokens": 8000}}


def make_llm(tmp_path, replies=None, stream=None, finish="stop", hits=None, bodies=None):
    s = server("a", hits if hits is not None else [], bodies, replies, stream, finish)
    return LLM(cfg_for({"a": s}, {"edit": ["a/m"], "plan": ["a/m"]}), tmp_path)


def two_models(tmp_path, first_empty=False):
    hits = []
    a = server("a", hits, replies=[{"content": "", "finish_reason": "stop"}] if first_empty else None)
    b = server("b", hits)
    return LLM(cfg_for({"a": a, "b": b}, {"edit": ["a/m", "b/m"]}), tmp_path), hits


def last_log(tmp_path):
    return json.loads((tmp_path / "llm_calls.jsonl").read_text().splitlines()[-1])


def test_length_reply_is_returned_marked_and_not_cached(tmp_path):
    llm = make_llm(tmp_path, replies=[{"content": "half a fi", "finish_reason": "length"}])
    r = llm.chat("edit", [{"role": "user", "content": "x"}])
    assert r.truncated and r.text == "half a fi"
    assert list((tmp_path / "cache").glob("*.json")) == []
    assert last_log(tmp_path)["finish_reason"] == "length"


def test_stop_reply_is_cached_per_salt(tmp_path):
    hits = []
    llm = make_llm(tmp_path, replies=[{"content": "a", "finish_reason": "stop"}] * 3, hits=hits)
    llm.chat("edit", [{"role": "user", "content": "x"}], cache_salt="T01:1:0")
    llm.chat("edit", [{"role": "user", "content": "x"}], cache_salt="T01:1:0")
    llm.chat("edit", [{"role": "user", "content": "x"}], cache_salt="T01:2:0")
    assert len(hits) == 2


def test_reasoning_deltas_are_not_reply_text(tmp_path):
    llm = make_llm(tmp_path, stream=[{"reasoning": "thinking..."}, {"content": "{\"ok\": true}"}], finish="stop")
    r = llm.chat("edit", [{"role": "user", "content": "x"}])
    assert r.text == '{"ok": true}' and r.finish_reason == "stop"
    assert last_log(tmp_path)["reasoning_chars"] == 11


def test_streamed_length_finish_is_truncated(tmp_path):
    llm = make_llm(tmp_path, stream=[{"content": "cut o"}], finish="length")
    assert llm.chat("edit", [{"role": "user", "content": "x"}]).truncated


def test_start_after_skips_to_next_model(tmp_path):
    llm, hits = two_models(tmp_path)
    r = llm.chat("edit", [{"role": "user", "content": "x"}], start_after="a/m")
    assert r.model == "b/m"


def test_two_empty_replies_demote_model(tmp_path, monkeypatch):
    import proofline.llm as m
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    llm, hits = two_models(tmp_path, first_empty=True)
    llm.chat("edit", [{"role": "user", "content": "x"}])
    llm.chat("edit", [{"role": "user", "content": "y"}])
    assert llm.breaker["a/m"][1] - time.time() > 250   # demote_s default 300
    llm.chat("edit", [{"role": "user", "content": "z"}])
    assert hits.count("a") == 2 * 2                      # retries_before_fallback=2 per call, not called on the 3rd


def test_max_tokens_floor(tmp_path):
    seen = []
    llm = make_llm(tmp_path, replies=[{"content": "ok", "finish_reason": "stop"}], bodies=seen)
    llm.chat("plan", [{"role": "user", "content": "x"}], max_tokens=400)
    assert seen[-1]["max_tokens"] == 1024


def test_ask_json_retries_truncated_reply_with_larger_budget():
    from proofline.spec import ask_json
    calls = []

    class FakeLLM:
        def chat(self, role, msgs, max_tokens=None, tag="", start_after=None, **kw):
            calls.append((max_tokens, start_after))
            if len(calls) == 1:
                return Reply('{"a":', "a/m", 0.0, finish_reason="length")
            return Reply('{"a": 1}', "a/m", 0.0, finish_reason="stop")

        def note_outcome(self, ok):
            pass

    ctx = SimpleNamespace(llm=FakeLLM(), cfg={"models": {"max_tokens": 4096}}, ev=SimpleNamespace(emit=lambda *a, **k: None))
    assert ask_json(ctx, "edit", "q", lambda o: o["a"], "t", max_tokens=1000) == 1
    assert calls == [(1000, None), (2000, None)]


def test_ask_json_second_truncation_moves_to_another_model():
    from proofline.spec import ask_json
    calls = []

    class FakeLLM:
        def chat(self, role, msgs, max_tokens=None, tag="", start_after=None, **kw):
            calls.append((max_tokens, start_after))
            return Reply('{"a":' if len(calls) < 3 else '{"a": 2}', "a/m", 0.0,
                         finish_reason="length" if len(calls) < 3 else "stop")

        def note_outcome(self, ok):
            pass

    ctx = SimpleNamespace(llm=FakeLLM(), cfg={"models": {"max_tokens": 4096}}, ev=SimpleNamespace(emit=lambda *a, **k: None))
    assert ask_json(ctx, "edit", "q", lambda o: o["a"], "t", max_tokens=3000) == 2
    assert calls == [(3000, None), (4096, None), (3000, "a/m")]


def test_ask_json_skips_identical_retry_when_budget_is_at_cap():
    from proofline.spec import ask_json
    calls = []

    class FakeLLM:
        def chat(self, role, msgs, max_tokens=None, tag="", start_after=None, **kw):
            calls.append((max_tokens, start_after))
            ok = len(calls) == 2
            return Reply('{"a": 3}' if ok else '{"a":', "a/m", 0.0, finish_reason="stop" if ok else "length")

        def note_outcome(self, ok):
            pass

    ctx = SimpleNamespace(llm=FakeLLM(), cfg={"models": {"max_tokens": 4096}}, ev=SimpleNamespace(emit=lambda *a, **k: None))
    assert ask_json(ctx, "edit", "q", lambda o: o["a"], "t") == 3
    assert calls == [(None, None), (None, "a/m")]


def test_reasoning_deltas_refresh_the_heartbeat(tmp_path):
    llm = make_llm(tmp_path)
    beats = []
    llm.beat = beats.append
    lines = [b"data: " + json.dumps({"choices": [{"delta": {"reasoning": "hmm"}}]}).encode() + b"\n",
             b"data: [DONE]\n"]
    llm._stream(lines, time.time(), [], {}, time.time() - 30, 900, 0, 800)
    assert beats == ["streaming model reply"]


def test_concurrent_calls_keep_their_own_transcripts(tmp_path):
    """The watcher thread (router) and the orchestrator may call the model at once: every call gets its own
    transcript file, and each llm_calls row points at the transcript of that call."""
    import sys

    class Echo(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"choices": [{"message": {"content": "re:" + body["messages"][-1]["content"],
                                                       "reasoning": "x" * len(body["messages"][-1]["content"])},
                                           "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out)
    s = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    cfg = cfg_for({"a": s}, {"plan": ["a/m"]})
    cfg["models"]["max_concurrency"] = 4
    llm = LLM(cfg, tmp_path)
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        def work(w):
            for i in range(25):
                msg = f"w{w}-{i}" + "y" * (w * 7 + i)
                llm.chat("plan", [{"role": "user", "content": msg}], tag=f"w{w}-{i}")
        ths = [threading.Thread(target=work, args=(w,)) for w in range(4)]
        [t.start() for t in ths]
        [t.join() for t in ths]
    finally:
        sys.setswitchinterval(old)
        s.shutdown()
    rows = [json.loads(x) for x in (tmp_path / "llm_calls.jsonl").read_text().splitlines()]
    assert len(rows) == 100 and len({r["transcript"] for r in rows}) == 100
    assert len(list((tmp_path / "transcripts").glob("*.json"))) == 100
    for r in rows:
        tr = json.loads((tmp_path / "transcripts" / r["transcript"]).read_text())
        assert tr["tag"] == r["tag"] and tr["reply"] == "re:" + tr["messages"][-1]["content"]
        assert r["reasoning_chars"] == len(tr["messages"][-1]["content"])  # its own reasoning, not another call's


def test_stream_is_cut_after_the_first_action(tmp_path):
    from proofline.agent_tools import first_action_end
    parts = ['{"action": "ls", ', '"dir": "src"}', '{"action": "test"}', "[test: 1 passed]"]
    llm = make_llm(tmp_path, stream=[{"content": c} for c in parts])
    msgs = [{"role": "user", "content": "x"}]
    r = llm.chat("edit", msgs, until=first_action_end)
    assert r.text == '{"action": "ls", "dir": "src"}' and r.finish_reason == "stop"
    assert llm.chat("edit", msgs, cache_salt="2").text == "".join(parts)  # other calls are left whole


def test_usage_fields_openrouter_cost():
    u = {"prompt_tokens": 1000, "completion_tokens": 100, "cost": 0.0012,
         "prompt_tokens_details": {"cached_tokens": 800}}
    f = usage_fields(u, "openrouter/deepseek/deepseek-chat", {})
    assert f == {"cache_read": 800, "cache_write": 0, "cost_usd": 0.0012, "unpriced": False}


def test_usage_fields_deepseek_native_cache_and_price_table():
    u = {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_cache_hit_tokens": 600}
    f = usage_fields(u, "ds/deepseek-chat", {"ds/deepseek-chat": {"in": 0.3, "out": 1.2, "cache_read": 0.03}})
    assert f["cache_read"] == 600 and not f["unpriced"]
    assert abs(f["cost_usd"] - (400 * 0.3 + 600 * 0.03 + 100 * 1.2) / 1e6) < 1e-9


def test_usage_fields_missing_usage_is_unpriced():
    assert usage_fields({}, "x/y", {}) == {"cache_read": 0, "cache_write": 0, "cost_usd": None, "unpriced": True}


def test_openrouter_call_asks_for_cost_and_logs_it(tmp_path):
    bodies = []
    usage = {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.002, "prompt_tokens_details": {"cached_tokens": 4}}
    s = server("a", [], bodies, [{"content": "hi", "finish_reason": "stop", "usage": usage}])
    cfg = cfg_for({"a": s}, {"edit": ["a/m"]})
    cfg["models"]["endpoints"][0]["base_url"] += "/openrouter.ai"
    llm = LLM(cfg, tmp_path)
    llm.chat("edit", [{"role": "user", "content": "x"}])
    assert bodies[0]["usage"] == {"include": True}
    r = last_log(tmp_path)
    assert r["cost_usd"] == 0.002 and r["cache_read"] == 4 and r["unpriced"] is False
    llm.chat("edit", [{"role": "user", "content": "x"}])  # served from the response cache: free
    assert last_log(tmp_path)["cost_usd"] == 0 and llm.spent_usd() == 0.002
    assert llm.stats()["cache_read"] == 4


def test_unpriced_call_is_logged_unpriced(tmp_path):
    llm = make_llm(tmp_path)
    llm.chat("edit", [{"role": "user", "content": "x"}])
    r = last_log(tmp_path)
    assert r["cost_usd"] is None and r["unpriced"] is True and llm.stats()["unpriced"] == 1


def test_no_usage_with_a_price_is_estimated_and_still_unpriced(tmp_path):
    llm = make_llm(tmp_path, stream=[{"content": "x" * 40}])
    llm.m["prices"] = {"a/m": {"in": 1.0, "out": 2.0}}
    llm.chat("edit", [{"role": "user", "content": "y" * 400}])
    r = last_log(tmp_path)
    assert r["estimated_tokens"] and r["unpriced"] is True
    assert abs(r["cost_usd"] - (r["prompt_tokens"] * 1.0 + r["completion_tokens"] * 2.0) / 1e6) < 1e-9 and r["cost_usd"] > 0
    assert llm.spent_usd() == r["cost_usd"]
