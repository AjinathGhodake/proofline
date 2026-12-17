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


def test_out_regex_needs_word_boundary_and_stays_inside(tmp_path):
    for body, want in (('timeout: "30", out: "./gen"', "gen"), ('layout: "x"', "drizzle"),
                       ('out: "/abs/mig"', "drizzle"), ('out: "../../x"', "drizzle")):
        r = tmp_path / want.replace("/", "_") / str(abs(hash(body)))
        _w(r / "package.json", json.dumps({"devDependencies": {"drizzle-kit": "1"}}))
        _w(r / "drizzle.config.ts", f"export default {{ {body} }}")
        assert detect(r, {})["migrations"][0]["out"] == want


def test_npm_workspace_and_js_config_use_plain_commands(tmp_path):
    _w(tmp_path / "package.json", json.dumps({"workspaces": ["apps/*"]}))
    kit = {"devDependencies": {"drizzle-kit": "1"}}
    _w(tmp_path / "apps/a/package.json", json.dumps({**kit, "scripts": {"gen": "drizzle-kit generate"}}))
    _w(tmp_path / "apps/a/drizzle.config.js", "module.exports = { out: './m' }")
    _w(tmp_path / "apps/b/package.json", json.dumps(kit))
    _w(tmp_path / "apps/b/drizzle.config.ts", "export default {}")
    m = detect(tmp_path, {})["migrations"]
    assert [(x["dir"], x["config"], x["cmd"]) for x in m] == [
        ("apps/a", "apps/a/drizzle.config.js", "npm --prefix apps/a run gen"),
        ("apps/b", "apps/b/drizzle.config.ts", "npm --prefix apps/b exec -- drizzle-kit generate")]
    root = tmp_path / "r"
    _w(root / "package.json", json.dumps(kit))
    _w(root / "drizzle.config.ts", "export default {}")
    _pnpm = tmp_path / "p"
    _pnpm_repo(_pnpm)
    _w(_pnpm / "apps/api/package.json", json.dumps(kit))
    cmds = [x["cmd"] for r in (tmp_path, root, _pnpm) for x in detect(r, {})["migrations"]]
    assert "pnpm --filter ./apps/api exec drizzle-kit generate" in cmds
    assert not any(c in cmd for cmd in cmds for c in ";&|<>$")
