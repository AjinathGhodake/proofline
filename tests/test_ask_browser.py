"""The factory asks a person (status waiting_on_human), takes the answer from `proofline answer`, or decides on
purpose when no answer comes. The browser check clicks through a real page."""
import json
import threading
import time
from types import SimpleNamespace

import pytest
import yaml

from proofline import cli, floor
from proofline.evidence import Evidence
from proofline.orchestrator import ask_human, clarifications


def fake_ctx(tmp_path, wait_s):
    rd = tmp_path / "run"
    rd.mkdir()
    cfg = {"run": {"run_dir": str(rd), "repo": str(tmp_path), "remote": "origin"}, "ask": {"wait_s": wait_s},
           "report": {"floor": {}}}
    st = {"phase": "spec", "assumptions": ["Prices are in INR", "Only admins can delete"], "tasks": []}

    def save():
        (rd / "state.json").write_text(json.dumps(st))
    save()
    return SimpleNamespace(cfg=cfg, state=st, run_dir=rd, ev=Evidence(rd, quiet=True), save=save, beat=lambda n="": None,
                           lock=threading.RLock()), cfg


def test_question_answered(tmp_path):
    ctx, cfg = fake_ctx(tmp_path, wait_s=20)
    (tmp_path / "factory.yaml").write_text(yaml.safe_dump({
        "run": {"repo": str(tmp_path), "run_dir": str(ctx.run_dir)},
        "models": {"endpoints": [{"name": "x", "base_url": "http://127.0.0.1:1/v1"}], "roles": {"plan": ["x/m"]}}}))
    seen = {}

    def human():
        time.sleep(1.5)
        seen["status"] = floor.snapshot(cfg)["status"]  # while the factory waits
        try:
            cli.main(["answer", str(tmp_path / "factory.yaml"), "Prices", "are", "in", "USD"])
        except SystemExit as e:
            seen["rc"] = e.code
    th = threading.Thread(target=human)
    th.start()
    t0 = time.time()
    ask_human(ctx)
    th.join()
    assert seen["status"] == "waiting_on_human" and seen["rc"] == 0
    assert time.time() - t0 < 15
    assert ctx.state["answers"] == ["Prices are in USD"]
    assert ctx.state["assumptions"][0].startswith("Human answer")
    assert "USD" in clarifications(ctx)
    assert (ctx.run_dir / "QUESTIONS.md").exists()
    hb = floor.snapshot(cfg)
    assert hb["status"] == "working" and hb["human_interventions"] == 1


def test_no_answer_decides_on_purpose(tmp_path):
    ctx, cfg = fake_ctx(tmp_path, wait_s=1)
    ask_human(ctx)
    kinds = [json.loads(l)["kind"] for l in (ctx.run_dir / "events.jsonl").read_text().splitlines()]
    assert kinds == ["human.question", "human.no_answer"]
    assert floor.snapshot(cfg)["status"] == "working" and not ctx.state.get("answers")


def test_ask_off_by_default(tmp_path):
    ctx, cfg = fake_ctx(tmp_path, wait_s=0)
    ask_human(ctx)
    assert not (ctx.run_dir / "events.jsonl").read_text().strip()


def test_browser_check_clicks_through(tmp_path):
    pytest.importorskip("playwright")
    from proofline.browser import check
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text('<html><head><title>Home</title></head><body><h1>Orders</h1><a href="/b.html">B</a></body></html>')
    (site / "b.html").write_text('<html><head><title>B</title></head><body><p>x</p><script>throw new Error("boom")</script></body></html>')
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    cfg = {"browser": {"url": f"http://127.0.0.1:{port}/", "serve": f"python3 -m http.server {port} --bind 127.0.0.1"}}
    r = check(cfg, site, tmp_path / "out")
    assert [p["title"] for p in r["pages"]] == ["Home", "B"]
    assert not r["ok"] and r["problems"] == [f"http://127.0.0.1:{port}/b.html: pageerror: boom"]
    assert (tmp_path / "out" / "page-01.png").stat().st_size > 1000
    assert json.loads((tmp_path / "out" / "report.json").read_text())["pages"][0]["status"] == 200


def test_browser_check_reports_app_down(tmp_path):
    from proofline.browser import check
    r = check({"browser": {"url": "http://127.0.0.1:9/", "serve": "exit 3", "ready_timeout_s": 5}}, tmp_path, tmp_path / "o")
    assert not r["ok"] and ("did not answer" in " ".join(r["problems"]) or r["skipped"])


def test_late_answer_applies_to_later_tasks(tmp_path):
    from proofline.orchestrator import absorb_late_answer, answer_path
    ctx, cfg = fake_ctx(tmp_path, wait_s=1)
    ask_human(ctx)  # times out
    assert not ctx.state.get("answers")
    assert absorb_late_answer(ctx) is False
    answer_path(cfg).write_text("Use 422 when the list is full")
    assert absorb_late_answer(ctx) is True and ctx.state["answers"] == ["Use 422 when the list is full"]
    assert "422" in clarifications(ctx)
    assert absorb_late_answer(ctx) is False  # applied once
    kinds = [json.loads(l)["kind"] for l in (ctx.run_dir / "events.jsonl").read_text().splitlines()]
    assert kinds[-1] == "human.answer_applied"


# ------------------------------------------------------------------ priority alignment

def prio_ctx(tmp_path, wait_s, assumptions=()):
    ctx, cfg = fake_ctx(tmp_path, wait_s)
    (ctx.run_dir / "spec").mkdir()
    ctx.state["assumptions"] = list(assumptions)
    ctx.state["requirements"] = [
        {"id": "R1", "text": "Export loans", "priority": "must", "why": "core", "acceptance": []},
        {"id": "R2", "text": "Dark mode", "priority": "should", "why": "", "acceptance": []},
        {"id": "R3", "text": "Audit log", "priority": "should", "why": "", "acceptance": []}]
    return ctx


def answer_soon(ctx, text):
    """ask_human clears ANSWER.txt when it asks, so the reply arrives while it waits."""
    def put():
        time.sleep(0.5)
        (ctx.run_dir / "ANSWER.txt").write_text(text)
    threading.Thread(target=put, daemon=True).start()


def event_kinds(ctx):
    return [json.loads(l)["kind"] for l in (ctx.run_dir / "events.jsonl").read_text().splitlines()]


def test_apply_priority_answer():
    from proofline.spec import apply_priority_answer
    reqs = [{"id": f"R{i}", "priority": "should"} for i in (1, 2, 3)]
    changes, unknown = apply_priority_answer(reqs, "R2 could, r3: MUST, R99 must, also add dark mode")
    assert changes == [{"id": "R2", "from": "should", "to": "could"}, {"id": "R3", "from": "should", "to": "must"}]
    assert unknown == ["R99"]
    assert [r["priority"] for r in reqs] == ["should", "could", "must"]


def test_ok_confirms_without_changes(tmp_path):
    ctx = prio_ctx(tmp_path, wait_s=20)
    answer_soon(ctx, "ok")
    ask_human(ctx)
    assert ctx.state["priorities_confirmed"] is True
    assert [r["priority"] for r in ctx.state["requirements"]] == ["must", "should", "should"]
    aligned = [json.loads(l) for l in (ctx.run_dir / "events.jsonl").read_text().splitlines() if '"priority.aligned"' in l]
    assert aligned[0]["data"]["changes"] == [] and aligned[0]["data"]["confirmed"] is True


def test_priority_reply_rewrites_requirements(tmp_path):
    ctx = prio_ctx(tmp_path, wait_s=20, assumptions=["Prices are in INR"])
    answer_soon(ctx, "R2 could, R99 must")
    ask_human(ctx)
    assert ctx.state["requirements"][1]["priority"] == "could"
    assert "## R2 [COULD]" in (ctx.run_dir / "spec" / "requirements.v1.md").read_text()
    assert ctx.state["priorities_confirmed"] is True
    ev = [json.loads(l) for l in (ctx.run_dir / "events.jsonl").read_text().splitlines() if '"priority.aligned"' in l][0]
    assert ev["data"]["unknown"] == ["R99"] and ev["data"]["changes"][0]["id"] == "R2"


def test_ask_human_asks_when_only_priorities(tmp_path):
    ctx = prio_ctx(tmp_path, wait_s=1)
    ask_human(ctx)
    q = [json.loads(l) for l in (ctx.run_dir / "events.jsonl").read_text().splitlines()][0]
    assert q["kind"] == "human.question"
    text = (ctx.run_dir / "QUESTIONS.md").read_text()
    assert "R1 [must]" in text and "Reply ok, or e.g. R3 could, R5 must" in text
    assert "priority.unconfirmed" in event_kinds(ctx) and ctx.state["priorities_confirmed"] is False


def test_no_wait_keeps_model_priorities(tmp_path):
    ctx = prio_ctx(tmp_path, wait_s=0)
    ask_human(ctx)
    kinds = event_kinds(ctx)
    assert "human.question" not in kinds and "priority.unconfirmed" in kinds
    assert ctx.state["priorities_confirmed"] is False
    assert [r["priority"] for r in ctx.state["requirements"]] == ["must", "should", "should"]


def test_question_event_carries_requirement_text(tmp_path):
    ctx = prio_ctx(tmp_path, wait_s=1)
    ctx.state["requirements"][0]["text"] = "x" * 500
    ask_human(ctx)
    q = [json.loads(l) for l in (ctx.run_dir / "events.jsonl").read_text().splitlines()][0]["data"]["priorities"]
    assert q[0] == {"id": "R1", "priority": "must", "text": "x" * 200} and q[1]["text"] == "Dark mode"


def test_analysis_questions_get_their_own_heading(tmp_path):
    ctx = prio_ctx(tmp_path, wait_s=1, assumptions=["Prices are in INR", "Analysis question: Which DB?"])
    ask_human(ctx)
    text = (ctx.run_dir / "QUESTIONS.md").read_text()
    assumed, asked = text.split("Questions for you:")
    assert "Prices are in INR" in assumed and "Which DB?" not in assumed
    assert "1. Which DB?" in asked.split("Priorities I set:")[0]


@pytest.mark.parametrize("reply", ["yes", "Y", "looks good", "LGTM", "fine", "approved", "confirm", "Confirmed."])
def test_more_ok_words_confirm(reply):
    from proofline.spec import priority_clauses
    assert priority_clauses(reply) == ([], [], True)


def test_ok_word_must_be_the_whole_clause():
    from proofline.spec import priority_clauses
    assert priority_clauses("yes but use CSV")[2] is False
    assert priority_clauses("fine print matters")[2] is False


@pytest.mark.parametrize("reply", ["R3 -> could", "R3 to could", "r3->could"])
def test_priority_clause_arrow_and_to(reply):
    from proofline.spec import priority_clauses
    assert priority_clauses(reply)[0] == [("R3", "could")]
