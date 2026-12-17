"""Toolchain detection of the target repo's migration generator (Drizzle)."""
import json

from proofline.toolchain import detect


def _w(p, text=""):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _pnpm_repo(tmp_path):
    _w(tmp_path / "package.json", json.dumps({"name": "root"}))
    _w(tmp_path / "pnpm-lock.yaml")
    _w(tmp_path / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n")
    _w(tmp_path / "apps/api/package.json", json.dumps(
        {"scripts": {"db:generate": "drizzle-kit generate"}, "devDependencies": {"drizzle-kit": "^0.31"}}))
    _w(tmp_path / "apps/api/drizzle.config.ts", 'export default { out: "./drizzle" }')


def test_pnpm_workspace_drizzle_uses_package_script(tmp_path):
    _pnpm_repo(tmp_path)
    assert detect(tmp_path, {"mode": "host"})["migrations"] == [{
        "dir": "apps/api", "config": "apps/api/drizzle.config.ts", "out": "apps/api/drizzle",
        "journal": "apps/api/drizzle/meta/_journal.json", "cmd": "pnpm --filter ./apps/api run db:generate"}]


def test_root_drizzle_without_script_uses_npx(tmp_path):
    _w(tmp_path / "package.json", json.dumps({"devDependencies": {"drizzle-kit": "^0.31"}}))
    _w(tmp_path / "drizzle.config.ts", "export default { out: './db/migrations' }")
    m = detect(tmp_path, {"mode": "host"})["migrations"]
    assert len(m) == 1 and m[0]["cmd"] == "npx drizzle-kit generate" and m[0]["out"] == "db/migrations"
    assert m[0]["dir"] == "" and m[0]["journal"] == "db/migrations/meta/_journal.json"


def test_no_drizzle_no_migrations(tmp_path):
    _w(tmp_path / "package.json", json.dumps({"scripts": {"test": "vitest"}}))
    assert detect(tmp_path, {"mode": "host"})["migrations"] == []
    py = tmp_path / "py"
    _w(py / "requirements.txt", "pytest\n")
    assert detect(py, {"mode": "host"})["migrations"] == []
    assert detect(tmp_path / "nothing", {"mode": "host"})["migrations"] == []


def test_migrate_gen_override_and_off(tmp_path):
    _pnpm_repo(tmp_path)
    assert detect(tmp_path, {"migrate_gen": "make gen"})["migrations"][0]["cmd"] == "make gen"
    assert detect(tmp_path, {"migrate_gen": ""})["migrations"] == []
    bare = tmp_path / "bare"
    _w(bare / "package.json", "{}")
    (bare / "drizzle").mkdir()
    m = detect(bare, {"migrate_gen": "make gen"})["migrations"]
    assert [(x["dir"], x["out"], x["cmd"]) for x in m] == [("", "drizzle", "make gen")]
    assert detect(bare, {})["migrations"] == []
