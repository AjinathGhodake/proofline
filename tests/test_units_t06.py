from pathlib import Path

from proofline.toolchain import detect

XDIST_PYPROJECT = ('[project]\nname = "calc"\nversion = "0.1"\n\n'
                   '[project.optional-dependencies]\ndev = ["pytest>=8", "pytest-xdist>=3"]\n')
PLAIN_PYPROJECT = ('[project]\nname = "calc"\nversion = "0.1"\n\n'
                   '[project.optional-dependencies]\ndev = ["pytest>=8"]\n')
CONFIGURED = "python -m pytest -q tests/unit"


def _repo(root: Path, pyproject: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(pyproject)
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    return root


def test_configured_test_command_is_used_verbatim_with_xdist(tmp_path):
    tc = detect(_repo(tmp_path / "xd", XDIST_PYPROJECT), {"test": CONFIGURED})
    assert tc["test"] == CONFIGURED


def test_configured_test_keeps_test_one_unchanged_with_xdist(tmp_path):
    xd = detect(_repo(tmp_path / "xd", XDIST_PYPROJECT), {"test": CONFIGURED})
    plain = detect(_repo(tmp_path / "plain", PLAIN_PYPROJECT), {"test": CONFIGURED})
    assert xd["test_one"] == plain["test_one"]
    assert "-n" not in xd["test_one"].split()
