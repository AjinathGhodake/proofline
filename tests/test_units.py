import json

import pytest

from proofline.evidence import Evidence, verify_chain
from proofline.protocol import ParseError, apply_edits, extract_json, fuzzy_replace, parse_edits, strip_think
from proofline.spec import Invalid, bullets_fallback, order_cheapest_first, validate_reqs
from proofline.toolchain import is_test_path, parse_results


# ------------------------------------------------------------------ JSON salvage

@pytest.mark.parametrize("text", [
    '{"a": 1}',
    'Sure! Here it is:\n```json\n{"a": 1}\n```\nHope that helps',
    '<think>let me think {"a": 2}</think>{"a": 1}',
    "{'a': 1}",
    '{"a": 1,}',
    'prefix {"a": 1} suffix {"b": 2}',
    '{"a": 1, "list": [1, 2',  # truncated by max_tokens
])
def test_extract_json_salvages(text):
    obj = extract_json(text)
    assert obj["a"] == 1


def test_extract_json_python_literals():
    assert extract_json("{'ok': True, 'x': None}") == {"ok": True, "x": None}


def test_extract_json_fails_cleanly():
    with pytest.raises(ParseError):
        extract_json("no json here at all")


def test_strip_think_unclosed():
    assert strip_think("<think>abc</think> done") == "done"
    assert strip_think("reasoning...</think>answer") == "answer"


# ------------------------------------------------------------------ edit blocks

def test_parse_search_replace_with_path_and_fence():
    text = """Here is the change:
```python
src/app.py
<<<<<<< SEARCH
def a():
    return 1
=======
def a():
    return 2
>>>>>>> REPLACE
```
"""
    edits = parse_edits(text)
    assert len(edits) == 1
    assert edits[0].path == "src/app.py" and edits[0].kind == "replace"
    assert "return 2" in edits[0].text


def test_parse_file_block_and_bold_path():
    text = "FILE: **pkg/new.py**\n```python\nx = 1\n```\n\n**pkg/old.py**\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE\n"
    edits = parse_edits(text)
    assert [(e.path, e.kind) for e in edits] == [("pkg/new.py", "write"), ("pkg/old.py", "replace")]
    assert edits[0].text == "x = 1\n"


def test_fuzzy_whitespace_and_indent():
    content = "class A:\n    def f(self):\n        return 1   \n"
    out = fuzzy_replace(content, "def f(self):\n    return 1", "def f(self):\n    return 2")
    assert out == "class A:\n    def f(self):\n        return 2\n"


def test_fuzzy_near_match():
    content = "def total(items):\n    s = 0\n    for i in items:\n        s += i\n    return s\n"
    out = fuzzy_replace(content, "def total(items):\n    s = 0\n    for i in items:\n        s += i\n    return  s", "def total(items):\n    return sum(items)")
    assert out is not None and "sum(items)" in out


def test_fuzzy_no_match():
    assert fuzzy_replace("a\nb\n", "zzz\nyyy", "q") is None


def test_apply_edits_rejects_escape_and_forbidden(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    edits = parse_edits("FILE: ../evil.py\n```\nboom\n```\nFILE: .github/workflows/ci.yml\n```\nx\n```\n"
                        "a.py\n<<<<<<< SEARCH\nx = 1\n=======\nx = 2\n>>>>>>> REPLACE\n")
    from proofline.gates import forbidden_reason
    applied, errs = apply_edits(tmp_path, edits, forbidden_reason)
    assert applied == ["a.py"]
    assert len(errs) == 2
    assert not (tmp_path.parent / "evil.py").exists()
    assert (tmp_path / "a.py").read_text() == "x = 2\n"


# ------------------------------------------------------------------ evidence

def test_chain_detects_tampering(tmp_path):
    ev = Evidence(tmp_path, quiet=True)
    for i in range(5):
        ev.emit("x", i=i)
    assert verify_chain(tmp_path / "events.jsonl")["ok"]
    lines = (tmp_path / "events.jsonl").read_text().splitlines()
    rec = json.loads(lines[2])
    rec["data"]["i"] = 99
    lines[2] = json.dumps(rec)
    (tmp_path / "events.jsonl").write_text("\n".join(lines) + "\n")
    res = verify_chain(tmp_path / "events.jsonl")
    assert not res["ok"] and "line 3" in res["error"]


def test_chain_continues_across_instances(tmp_path):
    Evidence(tmp_path, quiet=True).emit("a")
    Evidence(tmp_path, quiet=True).emit("b")
    assert verify_chain(tmp_path / "events.jsonl") == {"ok": True, "n": 2, "head": Evidence(tmp_path, quiet=True).head()}


# ------------------------------------------------------------------ toolchain parsing

def test_parse_pytest():
    out = "....F\nFAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed, 4 passed in 0.12s\n"
    r = parse_results(out, 1)
    assert (r["passed"], r["failed"], r["failing"]) == (4, 1, ["tests/test_a.py::test_x"])


def test_parse_jest():
    r = parse_results("Tests:       1 failed, 4 passed, 5 total\n", 1)
    assert (r["passed"], r["failed"]) == (4, 1)


def test_parse_maven():
    r = parse_results("[INFO] Tests run: 10, Failures: 1, Errors: 0, Skipped: 2\n", 1)
    assert (r["passed"], r["failed"], r["skipped"]) == (7, 1, 2)


def test_is_test_path():
    assert is_test_path("tests/test_a.py") and is_test_path("src/a.test.ts") and is_test_path("pkg/a_test.go")
    assert is_test_path("src/test/java/AppTest.java") and not is_test_path("src/app.py")


# ------------------------------------------------------------------ spec

def test_validate_reqs_normalizes():
    out = validate_reqs([{"text": "Do X", "acceptance": "WHEN a THEN b"}, {"id": "r7", "description": "Do Y"}])
    assert [r["id"] for r in out["requirements"]] == ["R1", "R7"]
    assert out["requirements"][1]["acceptance"]


def test_validate_reqs_rejects_empty():
    with pytest.raises(Invalid):
        validate_reqs({"requirements": []})


def test_bullets_fallback():
    out = bullets_fallback("Build:\n- add login\n- add logout\n")
    assert [r["text"] for r in out["requirements"]] == ["add login", "add logout"]


def test_order_respects_deps():
    ts = [{"title": "a", "files": ["x", "y"], "new_files": [], "deps": []},
          {"title": "b", "files": ["z"], "new_files": [], "deps": [1]}]
    assert [t["title"] for t in order_cheapest_first(ts)] == ["a", "b"]
