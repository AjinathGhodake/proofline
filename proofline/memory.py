"""Repo memory across runs: run notes used at least twice are promoted into `<memory.dir>/<key>/notes.md`, and later
runs on the same repo read them back. It is a notes dir like a run's, so it reuses notes.py. Never breaks a run."""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import notes


def default_key(repo) -> str:
    """`<dirname>-<8 hex>`: the hash of the resolved path keeps two repos with the same folder name apart."""
    p = Path(repo).resolve()
    return f"{p.name}-{hashlib.sha1(str(p).encode()).hexdigest()[:8]}"


def path(cfg) -> Path | None:
    m = cfg.get("memory") or {}
    if not m.get("enabled"):
        return None
    key = m.get("key") or (default_key(cfg["run"]["repo"]) if (cfg.get("run") or {}).get("repo") else "")
    if not key or not m.get("dir"):
        return None
    return Path(m["dir"]).expanduser() / str(key)


def load(cfg, cap_tokens: int | None = None) -> str:
    """The memory notes, capped at memory.tokens (or less when the caller's budget is small). A corrupt file reads as empty."""
    p = path(cfg)
    if p is None:
        return ""
    try:
        return notes.read(p, min(int(cfg["memory"].get("tokens", 800)), cap_tokens or 10**9))
    except (OSError, ValueError):
        return ""


def block(cfg, cap_tokens: int | None = None) -> str:
    """The text for a prompt: the lessons under their header, or '' when there are none."""
    text = load(cfg, cap_tokens)
    return f"PROJECT MEMORY (lessons from earlier runs on this repo):\n{text}\n\n" if text else ""


def promote(cfg, run_dir) -> int:
    """Copy the run's notes with a use count >= promote_min into repo memory (a repeat raises the count by one, so
    promoting twice never duplicates a line), then prune it. Returns how many notes were promoted."""
    p = path(cfg)
    if p is None:
        return 0
    m = cfg["memory"]
    try:
        picked = [t for n, t in notes._load(run_dir) if n >= int(m.get("promote_min", 2))]
        for t in picked:
            notes.add(p, t)
        if picked:
            notes.prune(p, int(m.get("keep", 60)))
        return len(picked)
    except (OSError, ValueError):
        return 0
