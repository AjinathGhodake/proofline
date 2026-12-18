from pathlib import Path

from proofline.toolchain import detect, has_xdist


def _write(root, rel, text=""):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_has_xdist_in_pyproject_extras(tmp_path):
    _write(tmp_path, "pyproject.toml",
           '[project]\nname = "x"\n\n[project.optional-dependencies]\ndev = ["pytest-xdist>=3"]\n')
    assert has_xdist(str(tmp_path))


def test_has_xdist_in_requirements_case_insensitive(tmp_path):
    _write(tmp_path, "requirements-dev.txt", "PyTest-XDist==3.5\n")
    assert has_xdist(str(tmp_path))


def test_detect_appends_n_auto_only_to_test(tmp_path):
    _write(tmp_path, "requirements.txt", "pytest-xdist\n")
    tc = detect(tmp_path, {})
    assert tc["test"].endswith(" -n auto")
    assert "-n auto" not in tc["test_one"]


def test_detect_unchanged_without_xdist(tmp_path):
    _write(tmp_path, "pyproject.toml", '[project]\nname = "x"\n')
    assert not has_xdist(str(tmp_path))
    tc = detect(tmp_path, {})
    assert not tc["test"].endswith(" -n auto")
    assert "-n auto" not in tc["test"]
