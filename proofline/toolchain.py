"""Detect how to install, test and lint the target repo; parse test output from common frameworks."""
from __future__ import annotations

import json
import posixpath
import re
import shlex
import shutil
import tomllib
from pathlib import Path

TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__)(/|$)|(^|/)spec/.+_spec\.rb$|(^|/)test_[^/]+\.py$|_test\.(py|go)$|"
    r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)[^/]*Tests?\.(java|kt|cs)$|(^|/)src/test/|(^|/)conftest\.py$")


def is_test_path(p: str) -> bool:
    return bool(TEST_PATH.search(p))


def _read(root: Path, name: str) -> str:
    try:
        return (root / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def detect(root, ex: dict) -> dict:
    """Returns a toolchain dict. Any field set in exec config (not 'auto') wins."""
    root = Path(root)
    docker = ex.get("mode") == "docker"
    tc = {"lang": "unknown", "framework": "unknown", "install": "", "test": "", "test_one": "", "lint": "",
          "py": "python" if docker else ".venv/bin/python", "migrations": []}
    if (root / "package.json").exists():
        pkg = {}
        try:
            pkg = json.loads(_read(root, "package.json"))
        except json.JSONDecodeError:
            pass
        deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
        script = (pkg.get("scripts") or {}).get("test", "")
        fw = ("vitest" if "vitest" in script or "vitest" in deps else
              "jest" if "jest" in script or "jest" in deps else
              "mocha" if "mocha" in script or "mocha" in deps else
              "node:test" if "node --test" in script else "npm")
        if (root / "pnpm-lock.yaml").exists():
            inst = "npx -y pnpm install --frozen-lockfile || npx -y pnpm install"
        elif (root / "yarn.lock").exists():
            inst = "npx -y yarn install --frozen-lockfile || npx -y yarn install"
        elif (root / "package-lock.json").exists():
            inst = "npm ci --no-audit --no-fund || npm install --no-audit --no-fund"
        else:
            inst = "npm install --no-audit --no-fund"
        one = {"vitest": "npx vitest run {files}", "jest": "npx jest --ci {files}", "mocha": "npx mocha {files}",
               "node:test": "node --test {files}"}.get(fw, "npm test --silent -- {files}")
        has_eslint = any(k.startswith("eslint") for k in deps) or any((root / f).exists() for f in (
            ".eslintrc", ".eslintrc.js", ".eslintrc.json", ".eslintrc.cjs", "eslint.config.js", "eslint.config.mjs"))
        tc.update(lang="node", framework=fw, install=inst,
                  test="npm test --silent" if script else one.replace(" {files}", ""), test_one=one,
                  lint="npx eslint {files}" if has_eslint else "",
                  typecheck="npm run typecheck --silent" if (pkg.get("scripts") or {}).get("typecheck") else "")
        pkgs = _workspace_packages(root)
        if pkgs and (root / "pnpm-lock.yaml").exists():
            # pnpm monorepo: run each package's own test script (it may load env, start setup), filtered to the files.
            fws = {d: _pkg_framework(root / d) for d in pkgs}
            if fw == "npm":
                fw = next((f for f in fws.values() if f != "npm"), "npm")
            tc.update(framework=fw, test="CI=1 pnpm test" if script else "CI=1 pnpm -r --if-present test",
                      test_one="{pnpm_pkgs}", workspace=[d for d in pkgs if fws[d] != "npm"] or pkgs)
            if any('"typecheck"' in _read(root / d, "package.json") for d in pkgs):
                tc["typecheck"] = "pnpm -r --no-bail --if-present run typecheck"  # every package, also after one fails
        tc["migrations"] = _drizzle_setups(root, pkgs, (root / "pnpm-lock.yaml").exists())
    elif any((root / f).exists() for f in ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "Pipfile")) \
            or list(root.glob("*.py")):
        py = tc["py"]
        if docker:
            parts = ["pip install -q pytest"]
            if (root / "requirements.txt").exists():
                parts.append("pip install -q -r requirements.txt")
            for extra in ("requirements-dev.txt", "requirements_dev.txt", "requirements-test.txt"):
                if (root / extra).exists():
                    parts.append(f"pip install -q -r {extra}")
            if (root / "pyproject.toml").exists() or (root / "setup.py").exists():
                parts.append("(pip install -q -e . || pip install -q .)")
        else:
            uvp = f"uv pip install -q -p {py}"
            parts = ["uv venv -q --allow-existing .venv", f"{uvp} pytest"]
            if (root / "requirements.txt").exists():
                parts.append(f"{uvp} -r requirements.txt")
            for extra in ("requirements-dev.txt", "requirements_dev.txt", "requirements-test.txt"):
                if (root / extra).exists():
                    parts.append(f"{uvp} -r {extra}")
            if (root / "pyproject.toml").exists() or (root / "setup.py").exists():
                parts.append(f"({uvp} -e . || {uvp} .)")
        base = f"{py} -m pytest -q -rfE -p no:cacheprovider"
        lint = f"{py} -m ruff check {{files}}" if "ruff" in _read(root, "pyproject.toml") else ""
        try:
            xdist = has_xdist(str(root))
        except Exception:  # detection must never break the toolchain: keep the plain command
            xdist = False
        tc.update(lang="python", framework="pytest", install=" && ".join(parts),
                  test=base + (" -n auto" if xdist else ""),
                  test_one=base + " {files}", lint=lint)
    elif (root / "pom.xml").exists():
        tc.update(lang="java", framework="maven", install="mvn -q -B -DskipTests install",
                  test="mvn -q -B test", test_one="mvn -q -B test -Dtest={classes} -Dsurefire.failIfNoSpecifiedTests=false")
    elif (root / "build.gradle").exists() or (root / "build.gradle.kts").exists():
        gw = "./gradlew" if (root / "gradlew").exists() else "gradle"
        tc.update(lang="java", framework="gradle", install=f"{gw} assemble -q", test=f"{gw} test --console=plain",
                  test_one=f"{gw} test --console=plain --tests {{classes}}")
    elif (root / "go.mod").exists():
        tc.update(lang="go", framework="go", install="go mod download", test="go test ./...",
                  test_one="go test {pkgs}", lint="go vet ./...")
    for k in ("install", "test", "test_one", "lint", "typecheck"):
        v = ex.get(k)
        if v and v != "auto":
            tc[k] = v
        elif v == "":
            tc[k] = ""
    mg = ex.get("migrate_gen", "auto")
    if mg == "":
        tc["migrations"] = []
    elif mg != "auto":
        if not tc["migrations"] and (root / "drizzle").is_dir():
            tc["migrations"] = [{"dir": "", "config": "", "out": "drizzle", "journal": "drizzle/meta/_journal.json", "cmd": ""}]
        for m in tc["migrations"]:
            m["cmd"] = mg
    return tc


_DRIZZLE_CONFIGS = ("drizzle.config.ts", "drizzle.config.js", "drizzle.config.mjs", "drizzle.config.cjs", "drizzle.config.mts")


def _drizzle_setups(root: Path, pkgs: list[str], pnpm: bool) -> list[dict]:
    """Drizzle migration setups: root and workspace packages that have a drizzle config and drizzle-kit."""
    out = []
    for d in ["", *pkgs]:
        base = root / d if d else root
        cfg = next((c for c in _DRIZZLE_CONFIGS if (base / c).exists()), None)
        try:
            pkg = json.loads(_read(base, "package.json"))
        except json.JSONDecodeError:
            pkg = {}
        if not cfg or "drizzle-kit" not in {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}:
            continue
        m = re.search(r"\bout\s*:\s*[\"']([^\"']+)[\"']", _read(base, cfg))
        rel = posixpath.normpath(m.group(1)) if m else "drizzle"
        if rel.startswith(("/", "..")) or rel == ".":  # absolute or escaping the package: use the default
            rel = "drizzle"
        o = posixpath.normpath(posixpath.join(d, rel))
        name = next((k for k, v in (pkg.get("scripts") or {}).items() if "drizzle-kit generate" in str(v)), None)
        if name and pnpm:
            cmd = f"pnpm --filter ./{d} run {name}" if d else f"pnpm run {name}"
        elif name:
            cmd = f"npm --prefix {d} run {name}" if d else f"npm run {name}"
        else:
            # one plain command: the agent's run action refuses shell operators such as `cd x &&`
            cmd = ("npx drizzle-kit generate" if not d else f"pnpm --filter ./{d} exec drizzle-kit generate" if pnpm
                   else f"npm --prefix {d} exec -- drizzle-kit generate")
        out.append({"dir": d, "config": posixpath.join(d, cfg), "out": o, "journal": posixpath.join(o, "meta/_journal.json"), "cmd": cmd})
    return out


def _workspace_packages(root: Path) -> list[str]:
    """Package dirs of a pnpm/npm workspace (relative), from pnpm-workspace.yaml or package.json workspaces."""
    globs = []
    ws = root / "pnpm-workspace.yaml"
    if ws.exists():
        globs = re.findall(r"^\s*-\s*['\"]?([^'\"\n#]+?)['\"]?\s*$", ws.read_text(encoding="utf-8", errors="replace"), re.M)
    else:
        try:
            w = json.loads(_read(root, "package.json")).get("workspaces") or []
            globs = w.get("packages", []) if isinstance(w, dict) else w
        except (json.JSONDecodeError, AttributeError):
            globs = []
    out = []
    for g in globs:
        if g.startswith("!"):
            continue
        for d in sorted(root.glob(g.rstrip("/"))):
            if (d / "package.json").exists() and "node_modules" not in d.parts:
                out.append(str(d.relative_to(root)))
    return out


def _pkg_framework(d: Path) -> str:
    try:
        pkg = json.loads((d / "package.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "npm"
    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
    script = (pkg.get("scripts") or {}).get("test", "")
    return "vitest" if "vitest" in script or "vitest" in deps else "jest" if "jest" in script or "jest" in deps else "npm"


_XDIST_LINE = re.compile(r"^\s*pytest[-_.]xdist(?![\w-])", re.I | re.M)


def has_xdist(root: str) -> bool:
    """True if pytest-xdist is declared in pyproject.toml extras or dependency groups, requirements*.txt or setup.cfg."""
    base = Path(root)
    try:
        data = tomllib.loads(_read(base, "pyproject.toml"))
        groups = [*((data.get("project") or {}).get("optional-dependencies") or {}).values(),
                  *(data.get("dependency-groups") or {}).values()]
        for g in groups:
            if isinstance(g, list) and any(isinstance(r, str) and _XDIST_LINE.match(r) for r in g):
                return True
        for p in sorted(base.glob("requirements*.txt")):
            if _XDIST_LINE.search(p.read_text(encoding="utf-8", errors="replace")):
                return True
        return bool(_XDIST_LINE.search(_read(base, "setup.cfg")))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def test_one_cmd(tc: dict, files: list[str]) -> str:
    tpl = tc.get("test_one") or tc.get("test") or ""
    if tpl == "{pnpm_pkgs}":
        ws = sorted(tc.get("workspace") or [], key=len, reverse=True)
        owners: dict[str, list[str]] = {}
        for f in files:
            d = next((w for w in ws if f.startswith(w.rstrip("/") + "/")), None)
            if d:  # vitest/jest filters match paths relative to the package, not the repo
                owners.setdefault(d, []).append(f[len(d.rstrip("/")) + 1:])
        if not owners:
            return tc.get("test") or ""
        cmds = [f"CI=1 pnpm --filter ./{d} run test " + " ".join(shlex.quote(x) for x in fs) for d, fs in owners.items()]
        if len(cmds) == 1:
            return cmds[0]
        return "rc=0; " + " ".join(f"{c} || rc=1;" for c in cmds) + " exit $rc"
    if "{classes}" in tpl:
        classes = ",".join(Path(f).stem for f in files)
        return tpl.replace("{classes}", classes)
    if "{pkgs}" in tpl:
        pkgs = " ".join(sorted({"./" + str(Path(f).parent) for f in files}))
        return tpl.replace("{pkgs}", pkgs)
    if "{files}" in tpl:
        return tpl.replace("{files}", " ".join(shlex.quote(f) for f in files))
    return tpl


def wrap(cmd: str, root, ex: dict, container: str | None) -> tuple[str, dict]:
    """Return (command, extra env). Docker mode runs inside a long-lived container with the repo mounted."""
    if ex.get("mode") == "docker" and container:
        return f"docker exec -w /w {container} sh -c {shlex.quote(cmd)}", {"DOCKER_CONTEXT": ex.get("docker_context") or "desktop-linux"}
    return cmd, {}


def have(binary: str) -> bool:
    return shutil.which(binary) is not None


# --------------------------------------------------------------- result parsing

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def parse_results(out: str, code: int) -> dict:
    r = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "failing": [], "parsed": False, "code": code}
    out = ANSI.sub("", out)
    # vitest, one summary per package when a workspace runs them (pnpm may prefix lines with "<pkg> test: ")
    vt = re.findall(r"^(?:\S+ [\w:.-]+: )?\s*Tests\s+(\d+ (?:failed|passed|skipped|todo).*\(\d+\))\s*$", out, re.M)
    if vt:
        for line in vt:
            for n, k in re.findall(r"(\d+) (failed|passed|skipped|todo)", line):
                r[{"todo": "skipped"}.get(k, k)] += int(n)
        r["failing"] = sorted(set(x.strip() for x in re.findall(
            r"^(?:\S+ [\w:.-]+: )?\s*(?:×|✗|FAIL)\s+(.+?)(?:\s+\d+ms)?$", out, re.M)))[:200]
        r["parsed"] = True
        return r
    tail = "\n".join(out.splitlines()[-60:])
    # pytest summary: "3 failed, 10 passed, 1 skipped in 0.5s"
    m = re.findall(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)", tail)
    if m and re.search(r"(passed|failed|error).* in [\d.]+s", tail):
        for n, k in m:
            k = "errors" if k.startswith("error") else k
            if k in r:
                r[k] += int(n)
        r["failing"] = sorted(set(re.findall(r"^(?:FAILED|ERROR)\s+(\S+)", out, re.M)))
        r["parsed"] = True
        return r
    if "no tests ran" in tail:
        r["parsed"] = True
        return r
    # jest: "Tests:       1 failed, 4 passed, 5 total"
    m = re.search(r"^Tests:\s+(.*)$", tail, re.M)
    if m:
        for n, k in re.findall(r"(\d+) (failed|passed|skipped|todo)", m.group(1)):
            r[{"todo": "skipped"}.get(k, k)] += int(n)
        r["failing"] = sorted(set(x.strip() for x in re.findall(r"^\s*● (.+?)$", out, re.M) if "›" in x or True))[:200]
        r["parsed"] = True
        return r
    # vitest: "Tests  1 failed | 4 passed (5)"
    m = re.search(r"^\s*Tests\s+(.*\(\d+\))\s*$", tail, re.M)
    if m:
        for n, k in re.findall(r"(\d+) (failed|passed|skipped|todo)", m.group(1)):
            r[{"todo": "skipped"}.get(k, k)] += int(n)
        r["failing"] = sorted(set(x.strip() for x in re.findall(r"^\s*(?:×|✗|FAIL)\s+(.+?)(?:\s+\d+ms)?$", out, re.M)))[:200]
        r["parsed"] = True
        return r
    # mocha
    mp, mf = re.search(r"(\d+) passing", tail), re.search(r"(\d+) failing", tail)
    if mp or mf:
        r["passed"] = int(mp.group(1)) if mp else 0
        r["failed"] = int(mf.group(1)) if mf else 0
        r["failing"] = sorted(set(re.findall(r"^\s+\d+\) (.+)$", out, re.M)))[:200]
        r["parsed"] = True
        return r
    # node:test TAP
    mp, mf = re.search(r"^# pass (\d+)", tail, re.M), re.search(r"^# fail (\d+)", tail, re.M)
    if mp or mf:
        r["passed"] = int(mp.group(1)) if mp else 0
        r["failed"] = int(mf.group(1)) if mf else 0
        r["failing"] = sorted(set(re.findall(r"^not ok \d+ - (.+)$", out, re.M)))[:200]
        r["parsed"] = True
        return r
    # maven / gradle surefire
    ms = re.findall(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)", out)
    if ms:
        t, f, e, s = (int(x) for x in ms[-1])
        r.update(passed=t - f - e - s, failed=f, errors=e, skipped=s, parsed=True)
        r["failing"] = sorted(set(re.findall(r"^\[ERROR\]\s+(\w[\w.]*[.#]\w+)", out, re.M)))[:200]
        return r
    # go
    if re.search(r"^(ok|FAIL|---)\s", out, re.M):
        r["failing"] = sorted(set(re.findall(r"--- FAIL: (\S+)", out)))
        r["failed"] = len(r["failing"])
        r["passed"] = len(re.findall(r"--- PASS: ", out)) or len(re.findall(r"^ok\s", out, re.M))
        r["parsed"] = True
        return r
    return r
