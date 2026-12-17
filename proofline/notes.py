"""Run notes: short lessons learned during a run (a command that works, a trap in the repo). They are shared by every
task and sit in the stable prefix of the context pack, so a note is added once and read back in a fixed order."""
from __future__ import annotations

import re
from pathlib import Path

_LINE = re.compile(r"^- \[(\d+)\] (.+)$")
NOTE_MAX = 300  # characters: one note longer than the read cap would push out every other note, then itself


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _load(run_dir) -> list[list]:
    """[count, text] per line, oldest first."""
    try:
        raw = (Path(run_dir) / "notes.md").read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        m = _LINE.match(line)
        if m:
            out.append([int(m.group(1)), m.group(2)])
    return out


def add(run_dir, line: str) -> None:
    """Add one note. The same note again (ignoring case and spacing) only raises its use count."""
    text = " ".join(str(line).split())[:NOTE_MAX]
    if not text:
        return
    rows = _load(run_dir)
    for row in rows:
        if _norm(row[1]) == _norm(text):
            row[0] += 1
            break
    else:
        rows.append([1, text])
    p = Path(run_dir) / "notes.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"- [{n}] {t}\n" for n, t in rows), encoding="utf-8")


def read(run_dir, cap_tokens: int = 1500) -> str:
    """The notes as '- text' lines in the order they were added; while over the cap (characters // 4), the
    least-used note goes first, the oldest among equals."""
    rows = [[n, i, t] for i, (n, t) in enumerate(_load(run_dir))]
    size = lambda: sum(len(r[2]) + 3 for r in rows) // 4  # noqa: E731
    while rows and size() > cap_tokens:
        rows.remove(min(rows, key=lambda r: (r[0], r[1])))
    return "\n".join(f"- {r[2]}" for r in rows)


def prune(run_dir, keep: int) -> None:
    """Keep the `keep` most-used notes, in their original order. Ties go the way `read` evicts them: the oldest first."""
    rows = _load(run_dir)
    if len(rows) <= keep:
        return
    ranked = sorted(range(len(rows)), key=lambda i: (rows[i][0], i), reverse=True)[:max(0, keep)]
    kept = [rows[i] for i in sorted(ranked)]
    (Path(run_dir) / "notes.md").write_text("".join(f"- [{n}] {t}\n" for n, t in kept), encoding="utf-8")
