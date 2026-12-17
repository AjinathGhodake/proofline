"""A code index built once with regexes (no LLM, no embeddings): symbols with line spans, resolved imports, a test map
and BM25 keyword search. Updated per commit, so the model gets the right code up front instead of grepping for it."""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import NamedTuple

from .agent_context import _IMPORT, _is_test_file, _package_dir, resolve_import
from .repo import SYMBOLS

MAX_BYTES = 200_000
_PY_FROM = re.compile(r"^\s*from\s+(\.*)([\w.]*)\s+import\b", re.M)
_PY_IMPORT = re.compile(r"^\s*import\s+([\w.]+(?:\s*,\s*[\w.]+)*)", re.M)
_JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;", re.M)
_GO_IMPORT = re.compile(r'^\s*(?:import\s+)?(?:\w+\s+)?"([\w./-]+)"\s*$', re.M)
_IDENT = re.compile(r"[A-Za-z_]\w{2,}")
_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte")


class Symbol(NamedTuple):
    name: str
    kind: str
    start: int
    end: int


def _terms(ident: str) -> list[str]:
    parts = [p.lower() for p in _PART.findall(ident)]
    whole = ident.lower()
    return parts + [whole] if len(parts) > 1 else parts or [whole]


_JS_KINDS = ("function", "class", "function", "route", "route", "interface", "type", "enum", "const")
_METHOD = re.compile(r"(?:(?:public|private|protected|static|readonly|async|override|abstract|get|set)\s+)*\*?\s*(\w+)\s*"
                     r"(?:<[^>\n]*>\s*)?(?:\(|(?::(?:[^=\n]|=>)*)?=\s*(?:async\s*)?\()")  # the type may hold "=>"
_NOT_METHOD = {"if", "for", "while", "switch", "catch", "return", "constructor", "super", "function", "new", "typeof",
               "await", "do", "else", "try", "with", "throw", "delete", "void", "yield"}
_DECL = re.compile(r"(?:export|const|let|function|class|interface|type|enum|def)\b|@")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _methods(lines: list[str], start: int, indent: int) -> list[tuple]:
    """The methods of a JS/TS class whose header is on line `start` (1-based): lines at the body's own indent that
    open a method (name(...) or name = (...) =>), keywords left out."""
    body = []
    for i in range(start, len(lines)):
        if lines[i].strip() and _indent(lines[i]) <= indent:
            break
        body.append(i)
    inner = min((_indent(lines[i]) for i in body if lines[i].strip()), default=0)
    out = []
    for i in body:
        ln = lines[i]
        if ln.strip() and _indent(ln) == inner and (m := _METHOD.match(ln.strip())) and m.group(1) not in _NOT_METHOD:
            out.append((m.group(1), "method", i + 1, inner))
    return out


def _parse_symbols(text: str, suffix: str) -> list[Symbol]:
    rx = SYMBOLS.get(suffix)
    if not rx:
        return []
    rows = text.split("\n")
    lines = len(rows)
    found = []
    for m in rx.finditer(text):
        k = next((i for i, g in enumerate(m.groups()) if g), None)
        if k is None:
            continue
        name = m.group(k + 1)
        head = m.group(0)
        if suffix in _JS:
            kind = _JS_KINDS[k]
        else:
            kind = "route" if re.match(r"\s*(?:router|app)\.", head) else \
                "class" if re.search(r"\b(?:class|interface|enum|record|type)\s", head) else "function"
        off = m.start() + len(head) - len(head.lstrip())
        start = text.count("\n", 0, off) + 1
        indent = off - (text.rfind("\n", 0, off) + 1)
        found.append((name, kind, start, indent))
        if suffix in _JS and kind == "class":
            found += _methods(rows, start, indent)
    found.sort(key=lambda f: f[2])
    out = []
    for i, (name, kind, start, indent) in enumerate(found[:200]):
        end = lines
        for _n, _k, s2, ind2 in found[i + 1:]:
            if ind2 <= indent:
                end = s2 - 1
                break
        for j in range(start, end):  # stop at a dedent ("}" of the enclosing class) or a new declaration at this level
            ln = rows[j]
            if ln.strip() and (_indent(ln) < indent and ln.lstrip()[0] in "})" or
                               _indent(ln) <= indent and _DECL.match(ln.lstrip())):
                end = j
                break
        while end > start and not rows[end - 1].strip():
            end -= 1
        out.append(Symbol(name, kind, start, max(end, start)))
    return out


def _raw_imports(text: str, suffix: str) -> list[str]:
    if suffix == ".py":
        out = [d + m for d, m in _PY_FROM.findall(text)]
        for g in _PY_IMPORT.findall(text):
            out += [x.strip() for x in g.split(",")]
        return out
    if suffix in _JS:
        return _IMPORT.findall(text)
    if suffix in (".java", ".kt"):
        return _JAVA_IMPORT.findall(text)
    if suffix == ".go":
        return _GO_IMPORT.findall(text)
    return []


class Index:
    def __init__(self, files: dict[str, dict] | None = None):
        self.files: dict[str, dict] = files or {}
        self._cache: dict = {}

    def __contains__(self, path: str) -> bool:
        return path in self.files

    # -- build
    def _add(self, root: Path, path: str):
        entry = {"symbols": [], "imports": [], "ids": [], "terms": {}}
        self.files[path] = entry
        p = root / path
        try:
            if p.stat().st_size > MAX_BYTES:
                return
            text = p.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return
        if "\0" in text:
            return
        suffix = p.suffix.lower()
        if suffix in _JS:
            entry["pkg"] = _package_dir(root, path)
        syms = _parse_symbols(text, suffix)
        idents = Counter(_IDENT.findall(text))
        terms: Counter = Counter()
        for ident, n in idents.items():
            for t in _terms(ident):
                terms[t] += n
        for part in re.split(r"[/._-]", path):
            for t in _terms(part) if part else []:
                terms[t] += 3
        for s in syms:
            for t in _terms(s.name):
                terms[t] += 3
        entry.update(symbols=[list(s) for s in syms], imports=sorted(set(_raw_imports(text, suffix))),
                     ids=sorted(idents)[:3000], terms=dict(terms))

    def update(self, root, changed: list[str]) -> None:
        root = Path(root)
        for path in changed:
            if (root / path).is_file():
                self._add(root, path)
            else:
                self.files.pop(path, None)
        self._cache = {}

    # -- derived views
    def _resolved(self) -> dict[str, list[str]]:
        if "resolved" in self._cache:
            return self._cache["resolved"]
        names = set(self.files)
        by_last: dict[str, list[str]] = defaultdict(list)
        for f in names:
            by_last[Path(f).stem].append(f)
        out: dict[str, list[str]] = {}
        for f, e in self.files.items():
            hits: list[str] = []
            suffix = Path(f).suffix.lower()
            for spec in e["imports"]:
                hit = None
                if suffix == ".py":
                    dots = len(spec) - len(spec.lstrip("."))
                    mod = spec.lstrip(".").replace(".", "/")
                    if dots:
                        base = Path(f).parent
                        for _ in range(dots - 1):
                            base = base.parent
                        base = (base / mod).as_posix().lstrip("./") if mod else base.as_posix()
                        cands = [base + ".py", base + "/__init__.py"]
                    else:
                        cands = [mod + ".py", mod + "/__init__.py"] if mod else []
                    hit = next((c for c in cands if c in names), None)
                    if not hit and mod and not dots:
                        key = Path(mod).name
                        hit = next((c for c in sorted(by_last.get(key, []) + by_last.get("__init__", []))
                                    if c.endswith(".py") and (c.endswith("/" + mod + ".py") or c.endswith("/" + mod + "/__init__.py"))), None)
                elif suffix in _JS:
                    hit = resolve_import(spec, f, e.get("pkg", ""), names)
                elif suffix in (".java", ".kt"):
                    rel = spec.replace(".", "/")
                    hit = next((c for c in names if c.endswith("/" + rel + suffix) or c == rel + suffix), None)
                elif suffix == ".go":
                    hit = next((c for c in sorted(names) if c.endswith(".go") and not c.endswith("_test.go")
                                and ("/" + Path(c).parent.as_posix() + "/").endswith("/" + spec.strip("/") + "/")), None)
                if hit and hit != f and hit not in hits:
                    hits.append(hit)
            out[f] = hits
        self._cache["resolved"] = out
        return out

    def symbols(self, path: str) -> list[Symbol]:
        return [Symbol(*s) for s in self.files.get(path, {}).get("symbols", [])]

    def definitions(self, name: str) -> list[tuple[str, Symbol]]:
        return [(f, s) for f in sorted(self.files) for s in self.symbols(f) if s.name == name]

    def symbols_top_first(self, path: str) -> list[Symbol]:
        """A file's symbols with methods after everything else, so a class's methods never crowd out the file's
        top-level names in a capped list."""
        return sorted(self.symbols(path), key=lambda s: s.kind == "method")

    def symbol_names(self, path: str, limit: int = 25) -> list[str]:
        out: list[str] = []
        for s in self.symbols_top_first(path):
            if s.name not in out:
                out.append(s.name)
        return out[:limit]

    def imports(self, path: str) -> list[str]:
        return list(self._resolved().get(path, []))

    def importers(self, path: str) -> list[str]:
        return sorted(f for f, hits in self._resolved().items() if path in hits)

    def references(self, name: str) -> list[str]:
        return sorted(f for f, e in self.files.items() if name in e["ids"])

    def tests_for(self, path: str) -> list[str]:
        if _is_test_file(path):
            return []
        stem = Path(path).stem.lower()
        suffix = Path(path).suffix
        out = {f for f in self.importers(path) if _is_test_file(f)}
        for f in self.files:
            if not _is_test_file(f) or Path(f).suffix != suffix:
                continue
            name = Path(f).name.lower()
            if name in (f"test_{stem}{suffix}", f"{stem}_test{suffix}") or name.startswith(stem + ".test.") \
                    or name.startswith(stem + ".spec."):
                out.add(f)
        return sorted(out)

    def search(self, text: str, k: int = 10) -> list[tuple[str, float]]:
        q = [t for tok in _IDENT.findall(text) + re.findall(r"\b\w{2}\b", text) for t in _terms(tok)]
        if not q or not self.files:
            return []
        if "bm25" not in self._cache:
            df: Counter = Counter()
            for e in self.files.values():
                df.update(e["terms"].keys())
            lens = {f: sum(e["terms"].values()) for f, e in self.files.items()}
            self._cache["bm25"] = (df, lens, sum(lens.values()) / len(lens) or 1.0)
        df, lens, avg = self._cache["bm25"]
        n, k1, b = len(self.files), 1.5, 0.75
        scores = {}
        for f, e in self.files.items():
            s = 0.0
            for t in set(q):
                tf = e["terms"].get(t, 0)
                if tf:
                    idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                    s += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * lens[f] / avg))
            if s > 0:
                scores[f] = s
        return sorted(scores.items(), key=lambda x: (-x[1], x[0]))[:k]

    # -- persistence
    def save(self, path) -> None:
        path = Path(path)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "files": self.files}))
        tmp.replace(path)

    @classmethod
    def load(cls, path) -> "Index":
        return cls(json.loads(Path(path).read_text())["files"])


def build(root, files: list[str]) -> Index:
    idx = Index()
    for f in files:
        try:
            idx._add(Path(root), f)
        except Exception:  # one file that cannot be parsed must not cost the whole index
            idx.files.pop(f, None)
    return idx
