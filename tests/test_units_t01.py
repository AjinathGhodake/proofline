from pathlib import Path

from proofline.config import load


def test_recovery_defaults(tmp_path):
    (tmp_path / "repo").mkdir()
    cfg_path = tmp_path / "factory.yaml"
    cfg_path.write_text(
        "run:\n  repo: repo\n"
        "models:\n  endpoints:\n    - name: local\n      base_url: http://localhost:1\n"
        "  roles:\n    plan: [local/m]\n    edit: [local/m]\n"
    )
    t = load(cfg_path)["tasks"]
    assert t["recovery"] == "auto"
    assert t["recovery_ask"] == ["drop_must", "reinterpret"]
    assert t["recovery_max_per_task"] == 3
