from pathlib import Path

from proofline import toolchain
from proofline.toolchain import detect

XDIST_PYPROJECT = ('[project]\nname = "calc"\nversion = "0.1"\n\n'
                   '[project.optional-dependencies]\ndev = ["pytest>=8", "pytest-xdist>=3"]\n')
PLAIN_PYPROJECT = ('[project]\nname = "calc"\nversion = "0.1"\n\n'
                   '[project.optional-dependencies]\ndev = ["pytest>=8"]\n')


def _pytest_repo(root, pyproject: str) -> Path:
    root = Path(root)
    (root / "pyproject.toml").write_text(pyproject)
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    return root


def test_xdist_declared_adds_parallel_workers_to_full_suite_only(tmp_path):
    tc = detect(_pytest_repo(tmp_path, XDIST_PYPROJECT), {})
    assert tc["framework"] == "pytest"
    assert tc["test"].endswith(" -n auto")
    assert "-n" not in tc["test_one"].split()


def test_xdist_not_declared_keeps_commands_unchanged(tmp_path):
    tc = detect(_pytest_repo(tmp_path, PLAIN_PYPROJECT), {})
    assert tc["framework"] == "pytest"
    assert not tc["test"].endswith(" -n auto")
    assert "-n" not in tc["test"].split()
    assert "-n" not in tc["test_one"].split()


def test_xdist_detection_error_keeps_plain_command(tmp_path, monkeypatch):
    root = _pytest_repo(tmp_path, XDIST_PYPROJECT)

    def boom(_root):
        raise RuntimeError("unreadable")

    monkeypatch.setattr(toolchain, "has_xdist", boom)
    tc = detect(root, {})
    assert not tc["test"].endswith(" -n auto")
    assert tc["test"].endswith("-p no:cacheprovider")
