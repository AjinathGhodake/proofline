import pytest

from proofline.config import DEFAULTS


@pytest.fixture(autouse=True)
def _isolated_repo_memory(tmp_path_factory, monkeypatch):
    """Any config built from DEFAULTS has repo memory on; keep it out of the real ~/.proofline/memory."""
    monkeypatch.setitem(DEFAULTS["memory"], "dir", str(tmp_path_factory.mktemp("repo-memory")))
