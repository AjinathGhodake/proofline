"""One model client for any OpenAI-compatible endpoint: egress allowlist, adaptive concurrency,
backoff honoring Retry-After, per-model circuit breaker, fallback chain, response cache, call log."""
from __future__ import annotations

import hashlib
import json
import os
import random
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .protocol import strip_think


class LLMError(Exception):
    pass


class EgressBlocked(LLMError):
    pass


class DeadlineHit(LLMError):
    pass


def _ssl_ctx():
    ctx = ssl.create_default_context()
    if os.path.exists("/etc/ssl/cert.pem"):  # python.org builds ship no CA bundle
        try:
            ctx.load_verify_locations("/etc/ssl/cert.pem")
        except Exception:
            pass
    return ctx


class Limiter:
    def __init__(self, limit: int):
        self.max = max(1, int(limit))
        self.limit = self.max
        self.active = 0
        self.ok = 0
        self.cv = threading.Condition()

    def __enter__(self):
        with self.cv:
            while self.active >= self.limit:
                self.cv.wait()
            self.active += 1

    def __exit__(self, *a):
        with self.cv:
            self.active -= 1
            self.cv.notify_all()

    def throttle(self):
        with self.cv:
            self.limit = max(1, self.limit // 2)
            self.ok = 0

    def success(self):
        with self.cv:
            self.ok += 1
            if self.ok >= 10 and self.limit < self.max:
                self.limit += 1
                self.ok = 0
                self.cv.notify_all()


@dataclass
class Reply:
    text: str
    model: str
    latency: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached: bool = False


def fit(messages: list[dict], budget_tokens: int) -> list[dict]:
    """Trim the longest messages in the middle until the estimate (chars/4) fits."""
    msgs = [dict(m) for m in messages]
    budget = max(1500, budget_tokens)
    total = lambda: sum(len(m["content"]) for m in msgs) // 4
    for _ in range(30):
        if total() <= budget:
            break
        i = max(range(len(msgs)), key=lambda j: len(msgs[j]["content"]))
        c = msgs[i]["content"]
        keep = max(600, len(c) - (total() - budget) * 4 - 400)
        if keep >= len(c):
            break
        msgs[i]["content"] = c[: keep // 2] + "\n...[truncated to fit the context window]...\n" + c[-keep // 2 :]
    return msgs


class LLM:
    def __init__(self, cfg: dict, run_dir, evidence=None, deadline: float | None = None):
        self.m = cfg["models"]
        self.endpoints = {e["name"]: e for e in self.m["endpoints"]}
        self.allow = {urlparse(e["base_url"]).hostname for e in self.m["endpoints"]}
        self.roles = self.m["roles"]
        self.limiter = Limiter(self.m["max_concurrency"])
        self.breaker: dict[str, list] = {}
        self.run_dir = Path(run_dir)
        self.cache = self.run_dir / "cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.tdir = self.run_dir / "transcripts"
        self.tdir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.run_dir / "llm_calls.jsonl"
        self.ev = evidence
        self.ctx = _ssl_ctx()
        self.deadline = deadline
        self.lock = threading.Lock()
        self.recent: list[tuple[float, bool]] = []
        self.n = len(list(self.tdir.glob("*.json")))

    # -- routing
    def models_for(self, role: str) -> list[str]:
        refs = list(self.roles.get(role) or self.roles.get("edit") or [])
        for r in self.roles.values():
            for x in r:
                if x not in refs:
                    refs.append(x)
        return refs

    def degraded(self) -> bool:
        cutoff = time.time() - 300
        rec = [ok for ts, ok in self.recent if ts >= cutoff]
        return len(rec) >= 6 and rec.count(False) / len(rec) > 0.5

    def note_outcome(self, ok: bool):
        """Callers report parse success too, so degraded mode reflects usable answers."""
        with self.lock:
            self.recent.append((time.time(), ok))
            self.recent = self.recent[-200:]

    def chat(self, role: str, messages: list[dict], max_tokens: int | None = None,
             temperature: float | None = None, tag: str = "") -> Reply:
        mt = int(max_tokens or self.m["max_tokens"])
        messages = fit(messages, int(self.m["context_tokens"] * 0.8) - mt)
        last = None
        for ref in self.models_for(role):
            b = self.breaker.get(ref)
            if b and b[1] > time.time():
                continue
            try:
                r = self._call(ref, messages, mt, self.m["temperature"] if temperature is None else temperature, tag)
                self.breaker[ref] = [0, 0]
                return r
            except (EgressBlocked, DeadlineHit):
                raise
            except LLMError as e:
                last = e
                b = self.breaker.setdefault(ref, [0, 0])
                b[0] += 1
                if b[0] >= 3:
                    b[1] = time.time() + 60
                    b[0] = 0
                    if self.ev:
                        self.ev.emit("llm.breaker_open", model=ref, error=str(e)[:200])
        raise LLMError(f"all models failed for role {role}: {last}")

    def _log(self, **rec):
        rec["ts"] = round(time.time(), 3)
        with self.lock:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _call(self, ref, messages, max_tokens, temperature, tag) -> Reply:
        ep_name, model = ref.split("/", 1)
        ep = self.endpoints[ep_name]
        url = ep["base_url"].rstrip("/") + ep.get("path", "/chat/completions")
        host = urlparse(url).hostname
        if host not in self.allow:
            raise EgressBlocked(f"host {host} is not in the endpoint allowlist")
        body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        body.update(ep.get("extra_body") or {})
        key = hashlib.sha256(json.dumps([url, body], sort_keys=True).encode()).hexdigest()
        cp = self.cache / f"{key}.json"
        if cp.exists():
            d = json.loads(cp.read_text())
            self._log(model=ref, tag=tag, ok=True, cached=True, latency=0, prompt_tokens=0, completion_tokens=0)
            return Reply(d["text"], ref, 0.0, cached=True)
        headers = {"Content-Type": "application/json", **(ep.get("headers") or {})}
        api_key = os.environ.get(ep["api_key_env"], "") if ep.get("api_key_env") else ep.get("api_key", "")
        if api_key:
            headers["Authorization"] = "Bearer " + api_key
        data_bytes = json.dumps(body).encode()
        err = None
        for attempt in range(int(self.m["retries"])):
            if self.deadline and time.time() > self.deadline:
                raise DeadlineHit("run deadline reached")
            t0 = time.time()
            wait = min(30.0, 2 ** attempt + random.random())
            try:
                with self.limiter:
                    req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST")
                    kw = {"context": self.ctx} if url.startswith("https") else {}
                    with urllib.request.urlopen(req, timeout=float(self.m["timeout_s"]), **kw) as resp:
                        data = json.loads(resp.read().decode("utf-8", "replace"))
                msg = data["choices"][0]["message"]
                text = strip_think(msg.get("content") or "")
                if not text.strip():
                    raise LLMError("empty content (model may have spent max_tokens on reasoning)")
                usage = data.get("usage") or {}
                lat = time.time() - t0
                self.limiter.success()
                self.note_outcome(True)
                cp.write_text(json.dumps({"text": text}))
                self.n += 1
                (self.tdir / f"{self.n:04d}-{tag or 'call'}.json").write_text(
                    json.dumps({"model": ref, "tag": tag, "messages": messages, "reply": text}, ensure_ascii=False, indent=1))
                pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
                self._log(model=ref, tag=tag, ok=True, cached=False, latency=round(lat, 2), prompt_tokens=pt,
                          completion_tokens=ct, attempt=attempt + 1)
                return Reply(text, ref, lat, pt, ct)
            except urllib.error.HTTPError as e:
                detail = e.read()[:300].decode("utf-8", "replace") if hasattr(e, "read") else ""
                err = f"http {e.code}: {detail}"
                if e.code == 429:
                    self.limiter.throttle()
                    ra = e.headers.get("Retry-After") if e.headers else None
                    if ra:
                        try:
                            wait = min(60.0, float(ra))
                        except ValueError:
                            pass
                elif e.code in (400, 401, 403, 404, 413, 422):
                    self._log(model=ref, tag=tag, ok=False, error=err, attempt=attempt + 1)
                    self.note_outcome(False)
                    raise LLMError(err)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, json.JSONDecodeError,
                    KeyError, IndexError, LLMError) as e:
                err = f"{type(e).__name__}: {e}"
            self.note_outcome(False)
            self._log(model=ref, tag=tag, ok=False, error=str(err)[:300], attempt=attempt + 1, latency=round(time.time() - t0, 2))
            if self.deadline and time.time() + wait > self.deadline:
                raise DeadlineHit("run deadline reached during backoff")
            time.sleep(wait)
        raise LLMError(f"{ref}: {err}")

    def stats(self) -> dict:
        s = {"calls": 0, "ok": 0, "failed": 0, "cached": 0, "prompt_tokens": 0, "completion_tokens": 0,
             "latency_sum": 0.0, "by_model": {}}
        if not self.log_path.exists():
            return s
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            s["calls"] += 1
            bm = s["by_model"].setdefault(r["model"], {"ok": 0, "failed": 0, "tokens": 0})
            if r.get("ok"):
                s["ok"] += 1
                bm["ok"] += 1
                s["cached"] += 1 if r.get("cached") else 0
                s["prompt_tokens"] += r.get("prompt_tokens", 0)
                s["completion_tokens"] += r.get("completion_tokens", 0)
                bm["tokens"] += r.get("prompt_tokens", 0) + r.get("completion_tokens", 0)
                s["latency_sum"] += r.get("latency", 0)
            else:
                s["failed"] += 1
                bm["failed"] += 1
        return s
