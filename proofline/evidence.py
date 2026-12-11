"""Hash-chained, append-only event log. Safe across processes (orchestrator + watchdog) via flock."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from .util import clock

GENESIS = "0" * 64


def digest(prev: str, rec: dict) -> str:
    body = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((prev + body).encode("utf-8")).hexdigest()


def _last_record(f) -> dict | None:
    f.seek(0, os.SEEK_END)
    size = f.tell()
    if size == 0:
        return None
    f.seek(max(0, size - 65536))
    lines = [l for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]
    return json.loads(lines[-1]) if lines else None


class Evidence:
    def __init__(self, run_dir, quiet: bool = False):
        self.path = Path(run_dir) / "events.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self.quiet = quiet

    def emit(self, kind: str, **data) -> dict:
        data = json.loads(json.dumps(data, default=str, ensure_ascii=False))
        with open(self.path, "a+b") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                last = _last_record(f)
                prev = last["hash"] if last else GENESIS
                seq = last["seq"] + 1 if last else 1
                rec = {"seq": seq, "ts": round(time.time(), 3), "pid": os.getpid(), "kind": kind, "data": data, "prev": prev}
                rec["hash"] = digest(prev, rec)
                f.seek(0, os.SEEK_END)
                f.write((json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
        if not self.quiet:
            short = ", ".join(f"{k}={v}" for k, v in data.items() if not isinstance(v, (dict, list)))[:160]
            print(f"[{clock(rec['ts'])}] #{seq} {kind} {short}", flush=True)
        return rec

    def head(self) -> str:
        with open(self.path, "rb") as f:
            last = _last_record(f)
        return last["hash"] if last else GENESIS

    def records(self) -> list[dict]:
        return [json.loads(l) for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]


def verify_chain(path) -> dict:
    prev = GENESIS
    n = 0
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        rec = json.loads(line)
        h = rec.pop("hash", None)
        if rec.get("prev") != prev:
            return {"ok": False, "n": n, "error": f"line {i}: prev hash does not link"}
        if digest(prev, rec) != h:
            return {"ok": False, "n": n, "error": f"line {i}: hash mismatch (record edited)"}
        prev = h
        n += 1
    return {"ok": True, "n": n, "head": prev}
