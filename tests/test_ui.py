"""The factory UI: live progress while a reply streams, the snapshot, and the read-only server."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from proofline.llm import LLM


def slow_stream_server(chunks, gap):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for c in chunks:
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": c}}]}).encode() + b"\n\n")
                self.wfile.flush()
                time.sleep(gap)
            self.wfile.write(b"data: [DONE]\n\n")
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def test_live_json_written_and_cleared(tmp_path):
    srv = slow_stream_server(["abcd" * 10, "efgh" * 10, "ijkl" * 10, "mnop" * 10], 0.6)
    cfg = {"models": {"endpoints": [{"name": "event", "base_url": f"http://127.0.0.1:{srv.server_port}/v1",
                                     "api_key": "llm_SECRET123"}],
                      "roles": {"edit": ["event/qwen3-coder-next"]}, "max_concurrency": 1, "retries": 1,
                      "timeout_s": 5, "temperature": 0.1, "max_tokens": 50, "context_tokens": 8000}}
    llm = LLM(cfg, tmp_path)
    seen, stop = [], threading.Event()

    def watch():
        while not stop.is_set():
            p = tmp_path / "live.json"
            if p.exists():
                try:
                    seen.append(p.read_text())
                except OSError:
                    pass
            time.sleep(0.05)
    w = threading.Thread(target=watch)
    w.start()
    r = llm.chat("edit", [{"role": "user", "content": "hi"}], tag="T2-edit1")
    stop.set()
    w.join()
    srv.shutdown()
    assert r.text.startswith("abcd")
    assert seen, "live.json must exist while the reply streams"
    last = json.loads(seen[-1])
    assert last["tag"] == "T2-edit1" and last["model"] == "event/qwen3-coder-next"
    assert last["chars"] > 0 and last["est_tokens"] == last["chars"] // 4
    assert all("SECRET" not in s and "Authorization" not in s for s in seen)
    assert not (tmp_path / "live.json").exists(), "live.json must be removed when the call ends"
