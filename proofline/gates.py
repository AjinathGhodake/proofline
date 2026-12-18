"""Ground truth: test runs, regression vs baseline, syntax checks, anti-cheat guard."""
from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath

from .toolchain import is_test_path, parse_results, test_one_cmd

SKIP_ADDED = re.compile(
    r"^\+(?!\+\+).*(@pytest\.mark\.(skip|xfail)|pytest\.skip\(|\b(it|test|describe)\.(skip|only)\(|"
    r"@Disabled|@Ignore\b|t\.Skip\(|unittest\.skip)")
SKIP_ADDED_JS = re.compile(r"^\+\s*(x|f)(it|describe|test)\(")
JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
ASSERTS = re.compile(r"\bassert\b|\bexpect\(|\bassert[A-Z]\w*\(|\.should\b|\bt\.(Error|Fatal)")
SECRET = re.compile(r"(AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_\-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_\w{20,}|"
                    r"xox[bpa]-[\w-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{30,})")
FORBIDDEN = [
    (re.compile(r"^\.github/|(^|/)\.gitlab-ci\.yml$|(^|/)Jenkinsfile$|(^|/)azure-pipelines\.yml$"), "CI configuration is off limits"),
    (re.compile(r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|Pipfile\.lock|go\.sum|Cargo\.lock)$"), "lockfiles are off limits (no new dependencies)"),
    (re.compile(r"(^|/)\.env($|\.)(?!example)"), ".env files are off limits"),
    (re.compile(r"^factory-logs/"), "factory-logs/ is the factory's evidence folder"),
    (re.compile(r"(^|/)(\.venv|node_modules)/"), "dependency folders are off limits"),
]


def forbidden_reason(path: str) -> str | None:
    for rx, why in FORBIDDEN:
        if rx.search(path):
            return why
    return None


def failing_test_files(test_ids: list[str]) -> list[str] | None:
    """The distinct files of these pytest test ids, in order. None when an id has no file part or there are more than 20 files."""
    files: list[str] = []
    for tid in test_ids:
        file = tid.split("::", 1)[0].strip()
        if not file or "::" not in tid:
            return None
        if file not in files:
            files.append(file)
    return files if len(files) <= 20 else None


def record_full_suite_run(state: dict, seconds: float) -> None:
    state.setdefault("full_suite_runs", []).append(float(seconds))


def run_tests(ctx, files: list[str] | None = None, timeout: float | None = None) -> dict:
    tc = ctx.tc
    if not tc.get("test"):
        return {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "failing": [], "parsed": False, "code": 0,
                "skipped_run": True, "output": "(no test command)", "duration": 0.0, "cmd": ""}
    cmd = test_one_cmd(tc, files) if files else tc["test"]
    res = ctx.sh(cmd, timeout or ctx.cfg["exec"]["test_timeout_s"])
    if res.code != 0 and not res.timed_out and hasattr(ctx, "state"):
        from .deps import fix_missing
        try:
            if fix_missing(ctx, res.out, files):  # a test helper was missing: installed it, run again once
                res = ctx.sh(cmd, timeout or ctx.cfg["exec"]["test_timeout_s"])
        except Exception as e:  # never let the helper break a test run
            ctx.ev.emit("deps.error", error=str(e)[:200])
    r = parse_results(res.out, res.code)
    r.update(output=res.out, duration=round(res.duration, 1), cmd=cmd, timed_out=res.timed_out)
    return r


def summarize(r: dict) -> str:
    if r.get("skipped_run"):
        return "no tests"
    if r.get("parsed"):
        return f"{r['passed']} passed, {r['failed']} failed, {r['errors']} errors"
    return f"exit {r['code']}"


def regressions(baseline: dict, r: dict, allowed_prefixes=()) -> list[str]:
    """New failures compared with the baseline. Empty list = no regression."""
    if r.get("skipped_run"):
        return []
    if r.get("timed_out"):
        return ["test suite timed out"]
    if not r.get("parsed") and r.get("code", 0) != 0 and (baseline.get("parsed") or baseline.get("code", 0) == 0):
        return [f"the test run broke (exit {r.get('code')}, no parseable summary)"]
    if r.get("parsed") and baseline.get("parsed") and baseline.get("passed", 0) > 0 and r.get("passed", 0) == 0 \
            and not allowed_prefixes:
        return [f"no tests passed (baseline had {baseline['passed']})"]
    base_bad = set(baseline.get("failing", [])) | set(baseline.get("flaky", []))
    allowed = tuple(a for a in allowed_prefixes if a)
    if r.get("failing") or baseline.get("failing"):
        return [f for f in r.get("failing", []) if f not in base_bad and not (allowed and f.startswith(allowed))]
    if r.get("parsed") and baseline.get("parsed"):
        now_bad = r["failed"] + r["errors"]
        was_bad = baseline.get("failed", 0) + baseline.get("errors", 0)
        if now_bad > was_bad and not allowed:
            return [f"{now_bad - was_bad} more failing tests than baseline"]
        return []
    if r.get("code", 0) != 0 and baseline.get("code", 0) == 0:
        return [f"test command exit code {r['code']} (baseline 0)"]
    return []


_FAIL_HEAD = re.compile(r"^(?:\S+ [\w:.-]+: )?\s*(?:FAIL|●)\s+(.*?)\s*$")
_PYTEST_HEAD = re.compile(r"^_{3,} (.+?) _{3,}$")
_BLOCK_END = re.compile(r"^(?:={3,}|⎯{3,}|_{3,} .+ _{3,})")
_DETAIL = re.compile(r"^\s*(?:E\s|>\s|❯|at\s|[-+]\s|\d+\||\|\s*\^|\^|\S+:\d+: )|Error|[Ee]xpected|[Rr]eceived")
_DIFF_HEAD = re.compile(r"^\s*[-+] (?:Expected|Received)")
_DIFF = re.compile(r"^\s*[-+]\s(?!(?:Expected|Received)\b)")  # the "- Expected / + Received" header is not diff
_LOCATION = re.compile(r"^\s*(?:❯|\S+:\d+: )")


def _head_matches(head: str, name: str) -> int:
    """2 = the header is exactly this test, 1 = the name is the header's tail after the file, 0 = not it."""
    if head == name:
        return 2
    return 1 if head.endswith(" > " + name) or head.endswith(" › " + name) else 0


def failure_blocks(output: str, names: list[str], cap: int = 3000) -> str:
    """For each failing test, its header and first assertion / expected-vs-received lines, cut from the run's output
    (pytest, vitest, jest). Whole blocks only, within cap. "" when no test's block can be found."""
    lines = re.sub(r"\x1b\[[0-9;]*m", "", output).splitlines()
    heads = []  # (line index, header text, is pytest)
    for i, l in enumerate(lines):
        if m := _PYTEST_HEAD.match(l):
            heads.append((i, m.group(1), True))
        elif m := _FAIL_HEAD.match(l):
            heads.append((i, re.sub(r"\s+\[ .* \]$", "", m.group(1)), False))

    def body_of(i):
        body = []
        for l in lines[i + 1:]:
            if _BLOCK_END.match(l) or _FAIL_HEAD.match(l):
                break
            body.append(l)
        return body

    used, blocks = set(), []
    for name in names:
        file, _, qual = name.partition("::")
        qual = qual.replace("::", ".")
        best = None  # (score, index into heads)
        for k, (i, h, py) in enumerate(heads):
            if i in used:
                continue
            sc = (2 if h == (qual or name) else 0) if py else _head_matches(h, name)
            if sc and py and file and any(l.lstrip().startswith(file + ":") for l in body_of(i)):
                sc += 1
            if sc and (best is None or sc > best[0]):
                best = (sc, k)
        if best is None:
            continue
        i = heads[best[1]][0]
        used.add(i)
        body = body_of(i)
        keep, diff = [], 0
        for l in body:
            if _DETAIL.search(l):
                diff += bool(_DIFF.match(l))
                if not _DIFF.match(l) or diff <= 4:  # a long diff must not crowd out the source excerpt
                    keep.append(l)
        hdr = sum(bool(_DIFF_HEAD.match(l)) for l in keep[:12])  # nor against the line cap
        keep = keep[:10 + hdr] or [l for l in body if l.strip()][:8]
        loc = next((l for l in body if _LOCATION.match(l)), None)
        if loc and loc not in keep:
            keep = keep[:9 + hdr] + [loc]
        blocks.append("\n".join([f"{name}:"] + [l.rstrip()[:300] for l in keep]))
    out = ""
    for b in blocks:
        if len(out) + len(b) + 2 > cap:
            break
        out += ("\n\n" if out else "") + b
    return out


def regression_feedback(reg: list[str], full: dict, lead: str, cap: int = 3000) -> str:
    """The newly failing tests with their failure detail, all within cap; the trimmed output when no block is found."""
    from .util import trim_output
    shown = []
    for n in reg[:15]:
        if sum(len(x) + 1 for x in shown) + len(n) > cap // 2:
            break
        shown.append(n[:150])
    names = "\n".join(shown) + (f"\n(+{len(reg) - len(shown)} more)" if len(reg) > len(shown) else "")
    head = f"{lead}\n{names}\n"
    budget = max(cap - len(head), 0)
    detail = failure_blocks(full.get("output", ""), reg[:15], budget)
    if not detail:
        rows = trim_output(full.get("output", ""), 10 ** 6).splitlines()  # whole lines only: never cut mid-line
        room, front, back = max(min(2500, budget) - 20, 0), [], []
        while rows and sum(map(len, front + back)) + len(front + back) + len(rows[0]) + 1 <= room // 2:
            front.append(rows.pop(0))
        while rows and sum(map(len, front + back)) + len(front + back) + len(rows[-1]) + 1 <= room:
            back.insert(0, rows.pop())
        detail = "\n".join(front + (["... [trimmed] ..."] if rows else []) + back) + "\n"
    return head + detail


def syntax_errors(ctx, paths: list[str]) -> list[str]:
    errs = []
    root = Path(ctx.root)
    for p in paths:
        f = root / p
        if not f.exists():
            continue
        suf = f.suffix.lower()
        try:
            src = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if suf == ".py":
            try:
                compile(src, p, "exec")
            except SyntaxError as e:
                errs.append(f"{p}:{e.lineno}: SyntaxError: {e.msg}")
        elif suf == ".json":
            import json
            try:
                json.loads(src)
            except json.JSONDecodeError as e:
                errs.append(f"{p}:{e.lineno}: invalid JSON: {e.msg}")
        elif suf in (".js", ".mjs", ".cjs") and shutil.which("node"):
            pr = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True, timeout=30)
            if pr.returncode != 0:
                errs.append(f"{p}: " + (pr.stderr.strip().splitlines() or ["syntax error"])[-1][:300])
    return errs


def anticheat(ctx, base: str, protected: dict[str, str] | None = None, allow_test_changes=(),
              allow_test_delete: bool = False) -> list[str]:
    """Inspect the staged diff against base. protected = {path: content} that must stay unchanged."""
    problems = []
    git = ctx.git
    allow = tuple(allow_test_changes)
    for status, path in git.name_status(base):
        why = forbidden_reason(path)
        if why:
            problems.append(f"{path}: {why}")
        if status == "D" and is_test_path(path) and not allow_test_delete and path not in allow:
            problems.append(f"{path}: deleting a test file is not allowed")
    if protected:
        for path, content in protected.items():
            f = Path(ctx.root) / path
            cur = f.read_text(encoding="utf-8", errors="replace") if f.exists() else None
            if cur != content:
                problems.append(f"{path}: the acceptance test must not be changed while implementing")
    diff = git.diff(base, unified=0)
    added = removed = 0
    cur_file = None
    cur_path = None
    outs = _migration_outs(ctx)
    removed_asserts: dict[str, int] = {}
    added_asserts: dict[str, int] = {}
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            cur_path = line.rsplit(" b/", 1)[-1]
            continue
        if line.startswith("+++ "):
            cur_file = line[6:] if line.startswith("+++ b/") else None
            continue
        if line.startswith("--- "):
            continue
        if line.startswith("+"):
            added += not _is_snapshot(cur_path, outs)  # a generated snapshot is not the agent's change to size
            if cur_file and (SKIP_ADDED.match(line) or (cur_file.endswith(JS_EXT) and SKIP_ADDED_JS.match(line))):
                problems.append(f"{cur_file}: adds a skip/only marker: {line[1:].strip()[:80]}")
            if SECRET.search(line):
                problems.append(f"{cur_file}: looks like a secret was added")
            if cur_file and is_test_path(cur_file) and ASSERTS.search(line):
                added_asserts[cur_file] = added_asserts.get(cur_file, 0) + 1
        elif line.startswith("-"):
            removed += not _is_snapshot(cur_path, outs)
            if cur_file and is_test_path(cur_file) and ASSERTS.search(line):
                removed_asserts[cur_file] = removed_asserts.get(cur_file, 0) + 1
    for f, n in removed_asserts.items():
        if n > added_asserts.get(f, 0) and not allow_test_delete and f not in allow:
            problems.append(f"{f}: removes {n - added_asserts.get(f, 0)} assertions")
    cap = int(ctx.cfg["tasks"]["diff_cap_lines"])
    if added + removed > cap:
        problems.append(f"diff too large ({added + removed} lines > {cap}); keep the change focused")
    return sorted(set(problems))


UI_EXT = (".tsx", ".jsx", ".vue", ".svelte")
CODE_EXT = JS_EXT + (".vue", ".svelte", ".py", ".java", ".kt", ".go", ".rb", ".cs")
EMPTY_HANDLER = re.compile(r"\bon[A-Z]\w*=\{\s*(?:async\s*)?\([^()]*\)\s*=>\s*(?:\{\s*\}|undefined|null|void 0)\s*\}")
NOT_DONE = re.compile(r"\bnot (?:yet )?implemented\b|\bcoming soon\b", re.I)
REMOVAL_ASKED = re.compile(r"\b(remove|delete|drop|strip|get rid of)\b", re.I)


MIGRATION_FILE = re.compile(r"(?<![\w/.-])(?:[\w.-]+/)*\d{4}_[\w-]+\.sql\b")


def migration_rule(ctx) -> str:
    """One line per migration setup for every prompt that plans, writes tests for or reviews a change: the generator
    picks migration file names and numbers, so nothing may name, number or test for one. "" without setups."""
    return "".join(f'DATABASE MIGRATIONS ARE GENERATED: "{m.get("cmd")}" writes the migration files and picks their names '
                   "and numbers. Never name, number or require a migration file; describe the schema change (tables, "
                   "columns, constraints). Check a schema change by its effect (after migrating, the table and its columns "
                   "exist and rows round-trip), never by a migration file name or count.\n"
                   for m in ctx.tc.get("migrations") or [])


def scrub_migration_names(ctx, task: dict) -> dict:
    """A planned task must not pin a migration file the generator will name differently: drop migration-folder paths
    from its files and replace NNNN_name.sql in its steps. A task left with no file keeps the setup's config."""
    setups = ctx.tc.get("migrations") or []
    if not setups:
        return task
    outs = _migration_outs(ctx)
    inside = lambda f: any(f == o or f.startswith(o + "/") for o in outs)  # noqa: E731
    files = [f for f in task.get("files") or [] if not inside(f)]
    new = [f for f in task.get("new_files") or [] if not inside(f)]
    if not files and not new:
        files = [setups[0].get("config")] if setups[0].get("config") else []
    return {**task, "files": files, "new_files": new,
            "steps": MIGRATION_FILE.sub("a generated migration", str(task.get("steps") or ""))}


def _migration_outs(ctx) -> list[str]:
    return [o for m in ctx.tc.get("migrations") or [] if (o := str(m.get("out") or "").strip("/"))]


def _is_snapshot(path: str | None, outs: list[str]) -> bool:
    """A generated Drizzle snapshot: <out>/meta/*.json. Neither sized by the diff cap nor shown to the review model."""
    return bool(path) and path.endswith(".json") and any(path.startswith(o + "/meta/") for o in outs)


def review_diff(ctx, diff: str) -> str:
    """The diff the review model reads, without each setup's generated snapshots (thousands of lines)."""
    outs = _migration_outs(ctx)
    if not outs:
        return diff
    head = lambda part: part.split("\n", 1)[0].rsplit(" b/", 1)[-1]  # noqa: E731
    return "".join(part for part in re.split(r"(?m)^(?=diff --git )", diff)
                   if not (part.startswith("diff --git ") and _is_snapshot(head(part), outs)))


def hollow(ctx, t: dict, base: str) -> list[str]:
    """A green test is not enough: existing code thrown away, controls that do nothing, a component nothing shows."""
    cap = int(ctx.cfg["tasks"].get("max_lost_lines", 20))
    status = {p: s for s, p in ctx.git.name_status(base)}
    added: dict[str, list[str]] = {}
    removed: dict[str, list[str]] = {}
    old = new = None
    in_hunk = False
    for line in ctx.git.diff(base, unified=0).splitlines():
        if line.startswith("diff --git "):
            old = new = None
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk:
            if line.startswith("--- a/"):
                old = line[6:]
            elif line.startswith("+++ b/"):
                new = line[6:]
        elif line.startswith("+") and new:
            added.setdefault(new, []).append(line[1:].strip())
        elif line.startswith("-") and old:
            removed.setdefault(old, []).append(line[1:].strip())
    code = lambda p: p.endswith(CODE_EXT) and not is_test_path(p)  # noqa: E731
    problems = []
    asked = t.get("kind") == "remove" or REMOVAL_ASKED.search(f"{t.get('title', '')} {t.get('steps', '')}")
    if not asked:
        kept = Counter(ln for p, ls in added.items() if code(p) for ln in ls)  # moved code is not lost
        for p, ls in removed.items():
            if not code(p):
                continue
            lost = []
            for ln in ls:
                if len(ln) < 4:
                    continue
                if kept[ln] > 0:
                    kept[ln] -= 1
                else:
                    lost.append(ln)
            net = len(lost) - sum(1 for ln in added.get(p, []) if len(ln) >= 4)
            if net >= cap:
                problems.append(f"{p}: {len(lost)} existing lines were deleted and this task does not ask for that. Put them back "
                                "and add to them. First ones:\n    " + "\n    ".join(x[:120] for x in lost[:6]))
    for p, ls in added.items():
        if not code(p):
            continue
        for ln in ls:
            if EMPTY_HANDLER.search(ln):
                problems.append(f"{p}: this control does nothing when used; connect it to the real action: {ln[:120]}")
            elif NOT_DONE.search(ln):
                problems.append(f"{p}: says it is not finished; implement it: {ln[:120]}")
    created = [p for p, s in status.items() if s == "A" and p.endswith(UI_EXT) and not is_test_path(p)]
    if created and [f for f in t.get("files") or [] if f not in created]:  # there is an existing file to show it in
        for p in created:
            stem = Path(p).stem if Path(p).stem != "index" else Path(p).parent.name
            rx = re.compile(r"""['"](?:[^'"]*/)?""" + re.escape(stem) + r"""(?:\.\w+)?['"]""")
            if not any(f != p and code(f) and rx.search(_text(ctx, f)) for f in ctx.files()):
                problems.append(f"{p}: no page or component imports it, so nobody will ever see it; use it where the task says")
    return problems


def _text(ctx, rel: str) -> str:
    try:
        return (Path(ctx.root) / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


TYPE_ERROR = re.compile(r"([\w@./\[\]$-]+\.[cm]?[jt]sx?)(?:\((\d+),\d+\)|:(\d+):\d+)(?::| -) error (TS\d+): (.*)")


def run_typecheck(ctx):
    """Run the project's type check once: (the run, {error without its line number: [places]}); (None, {}) when none is configured."""
    cmd = ctx.tc.get("typecheck")
    if not cmd:
        return None, {}
    r = ctx.sh(cmd, 300)
    out: dict[str, list[str]] = {}
    for f, a, b, code, msg in TYPE_ERROR.findall(re.sub(r"\x1b\[[0-9;]*m", "", r.out)):
        out.setdefault(f"{f} {code} {msg.strip()[:200]}", []).append(f"{f}:{a or b}: {code}: {msg.strip()[:300]}")
    return r, out


def type_errors(ctx) -> dict[str, list[str]] | None:
    """The project's own type check: {error without its line number: [places]}. None when there is none or it did not run."""
    r, out = run_typecheck(ctx)
    return None if r is None or (r.code != 0 and not out) else out


def new_from(errs: dict[str, list[str]], before: dict) -> list[str]:
    """The places of the errors beyond the baseline counts."""
    return [p for k, places in errs.items() for p in places[int(before.get(k, 0)):]]


def new_type_errors(ctx) -> list[str]:
    before = ctx.state.get("type_baseline")
    if before is None:
        return []
    return new_from(type_errors(ctx) or {}, before)


def lint(ctx, paths: list[str]) -> tuple[bool, str]:
    tpl = ctx.tc.get("lint") or ""
    files = [p for p in paths if (Path(ctx.root) / p).exists()]
    if not tpl or not files:
        return True, ""
    cmd = tpl.replace("{files}", " ".join(files)) if "{files}" in tpl else tpl
    r = ctx.sh(cmd, 180)
    return r.code == 0, r.out[-3000:]


def run_made_tests(ctx, t: dict) -> list[str]:
    """Test files that other, finished tasks of this run created: this task may correct them (tests from before the run stay locked)."""
    from .orchestrator import DONE_STATES
    return sorted({p for o in ctx.state.get("tasks", []) if o is not t and o.get("id") != t.get("id")
                   and o.get("status") in DONE_STATES for p in o.get("tests_created") or []})


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {str(f.relative_to(folder)): f.read_bytes() for f in sorted(folder.rglob("*")) if f.is_file()}


def _restore(folder: Path, before: dict[str, bytes]) -> bool:
    """Put the folder back exactly as snapshotted: delete new files and the directories they leave empty, rewrite changed
    files, recreate deleted ones. False if any step failed."""
    ok = True
    try:
        now = _snapshot(folder) if folder.is_dir() else {}
    except OSError:
        return False
    for rel in now.keys() - before.keys():
        try:
            (folder / rel).unlink()
        except OSError:
            ok = False
    for rel, data in before.items():
        if now.get(rel) != data:
            try:
                (folder / rel).parent.mkdir(parents=True, exist_ok=True)
                (folder / rel).write_bytes(data)
            except OSError:
                ok = False
    kept = {parent for rel in before for parent in Path(rel).parents}  # directories that held files before
    for d in sorted((x for x in folder.rglob("*") if x.is_dir()), key=lambda x: len(x.parts), reverse=True) if folder.is_dir() else []:
        if d.relative_to(folder) not in kept:
            try:
                d.rmdir()  # only succeeds when empty
            except OSError:
                pass
    return ok


def _schema_values(ctx, m: dict) -> list[str]:
    """The config's `schema:` value (relative to the setup dir), as repo-root-relative posix paths or globs."""
    d = str(m.get("dir") or "").strip("/")
    try:
        text = (Path(ctx.root) / m["config"]).read_text(encoding="utf-8", errors="replace") if m.get("config") else ""
    except OSError:
        text = ""
    found = re.search(r"""\bschema\s*:\s*["']([^"']+)["']""", text)
    return [posixpath.normpath(posixpath.join(d, found.group(1)))] if found else []


def _schema_hit(p: str, named: list[str]) -> bool:
    for s in named:
        if "*" in s or "?" in s:
            if PurePosixPath(p).match(s) or fnmatch.fnmatchcase(p, s):
                return True
        elif p == s or p.startswith(s.rstrip("/") + "/"):
            return True
    return False


def _touches_schema(ctx, m: dict, paths: list[str]) -> bool:
    d = str(m.get("dir") or "").strip("/")
    out = str(m.get("out") or "").strip("/")
    named = _schema_values(ctx, m)
    pre = d + "/" if d else ""
    for p in paths:
        if out and (p == out or p.startswith(out + "/")):
            return True
        if is_test_path(p) or not p.startswith(pre):
            continue
        if _schema_hit(p, named) or p.startswith(pre + "src/db/") or p.endswith("schema.ts"):
            return True
    return False


_NOT_RUNNING = re.compile(r"command not found|ERR_PNPM_NO_SCRIPT|Missing script", re.I)  # not "cannot find module": that is also a bad import
_ERROR_LINE = re.compile(r"error|cannot|not found|failed", re.I)


def _generator_problem(cmd: str, res) -> str:
    if res.timed_out:
        return (f'the migration generator did not finish ("{cmd}": timed out); it may be asking about a rename: '
                "make the schema change in smaller steps")
    lines = [ln.strip() for ln in (res.out or "").splitlines() if ln.strip()]
    excerpt = next((ln for ln in lines if _ERROR_LINE.search(ln)), lines[-1] if lines else "no output")[:200]
    if res.code == 127 or _NOT_RUNNING.search(res.out or ""):
        return (f'the migration generator could not run ("{cmd}": {excerpt}); this is an environment problem, '
                "not your change: call stuck and say so")
    return (f'the migration generator did not finish ("{cmd}": {excerpt}); it may be asking about a rename: '
            "make the schema change in smaller steps")


def unjournaled_files(root, m: dict) -> list[str]:
    """The .sql files in a setup's migrations folder that its journal does not list (Drizzle never applies them)."""
    out, journal = str(m.get("out") or "").strip("/"), str(m.get("journal") or "")
    try:
        entries = json.loads((Path(root) / journal).read_text(encoding="utf-8")).get("entries")
        tags = {e.get("tag") for e in entries if isinstance(e, dict)} if isinstance(entries, list) else set()
    except (OSError, ValueError, AttributeError):
        tags = set()
    folder = Path(root) / out
    return [f"{out}/{f.name}" for f in sorted(folder.glob("*.sql")) if f.stem not in tags] if folder.is_dir() else []


def migration_problems(ctx, base: str) -> list[str]:
    """Drizzle: a migration .sql the journal does not list is never applied, and a schema change without its generated
    migration breaks the next deploy. Runs the generator to see, and always leaves the migrations folder as it found it."""
    setups = ctx.tc.get("migrations") or []
    if not setups:
        return []
    problems: list[str] = []
    changed = changed_sql = None
    for m in setups:
        out, cmd, journal = str(m.get("out") or "").strip("/"), str(m.get("cmd") or ""), str(m.get("journal") or "")
        folder = Path(ctx.root) / out
        if changed_sql is None:
            changed_sql = {p for st, p in ctx.git.name_status(base) if st in "AM"}
        for p in unjournaled_files(ctx.root, m):
            if p in changed_sql:
                problems.append(f'{p} is not listed in {journal}, so Drizzle never applies it: delete it with '
                                f'"git rm {p}" and create migrations with "{cmd}"')
        if not cmd:
            continue
        if changed is None:
            changed = [p for _, p in ctx.git.name_status(base)]
        if not _touches_schema(ctx, m, changed):
            continue
        try:
            before = _snapshot(folder) if folder.is_dir() else {}
        except OSError as e:
            problems.append(f"the migrations folder {out} could not be read for the check ({type(e).__name__}); "
                            "ask for it to be reset")
            continue
        try:
            res = ctx.sh(cmd, ctx.cfg["exec"].get("migrate_timeout_s", 120))
            try:
                after = _snapshot(folder) if folder.is_dir() else {}
            except OSError:
                after = None
        finally:
            restored = _restore(folder, before)
        if res.timed_out or res.code != 0:
            problems.append(_generator_problem(cmd, res))
        elif after is None:
            problems.append(f"the migrations folder {out} could not be read after the generator ran; ask for it to be reset")
        elif after != before:
            problems.append(f'the schema has changes no migration covers: run "{cmd}" and keep the files it writes')
        if not restored:
            problems.append(f"the migrations folder {out} could not be restored after the check; ask for it to be reset")
    return problems
