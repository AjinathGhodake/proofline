# Event-day notes (private)

## Event day (Sat 12 Dec)

**9:30 AM, before the kickoff**
- [ ] Plugged in. Personal-account apps quit. Wi-Fi works: if the captive portal fails, use DHCP DNS, or the hotspot.
- [ ] `cd ~/workspace/Proofline && git pull && uv sync --extra dev && .venv/bin/python -m pytest -q` (expect all green).
- [ ] `echo $DOCKER_CONTEXT`. `run.sh` forces `desktop-linux` for docker mode. Never use `anvil` here.

**10:00 AM kickoff: ask these and write down the answers**
1. May factory code be prepared beforehand? Is AI-assisted coding allowed during the build window?
2. Shared models: endpoint URL, API format, key, model names, context length, rate limits. Same at 2:30 PM?
3. How does the change request arrive: file, issue, push to upstream, or message? May the factory poll for it?
4. Where does it run (own laptop?), what counts as "hands-off", and are automatic restarts OK?
5. Reporting protocol: format, destination, code standards, how judges verify, and how to submit.

**10:30 AM to 2:00 PM**
- [ ] Fill `models` in `factory.yaml`, then run `proofline doctor` and `proofline probe`. Put the model with `json=true` and the best edit mode first.
- [ ] Qwen3 on vLLM: `extra_body: {chat_template_kwargs: {enable_thinking: false}}`. On Ollama: `extra_body: {reasoning_effort: none}`.
- [ ] Wire the CR source (`cr.git_ref` with `git_remotes`, `gh_repo`, `urls`, or the inbox).
- [ ] Adapt `proofline/report.py` / `RUN_REPORT.md` to the official reporting protocol if needed.
- [ ] Tune `proofline/prompts/*.md` on the real model (transcripts are in `<run_dir>/transcripts/`).
- [ ] Dry run on a public repo with a fake CR in the inbox. **Freeze at 2:00 PM.**

**2:30 PM**
- [ ] Fork, clone, paste the problem statement into `BRIEF.md`, set `run.repo` and `hard_stop: "16:30"`.
- [ ] Start the screen recording (with a clock visible), then run `./run.sh factory.yaml --fresh`. **Hands off.**
- [ ] Watch with `.venv/bin/python -m proofline status factory.yaml` from another terminal (read-only).

**4:30 PM:** open `factory-logs/RUN_REPORT.html` and run `sh factory-logs/verify.sh`.

## Finals (4 minutes)

| Time | What to show |
|---|---|
| 0:00 | Result in one sentence, then open the report. |
| 0:25 | Verdict bar, tests before and after, chain head, interventions = 0. |
| 1:15 | Timeline, one self-correction, the CR panel. |
| 2:15 | `git log --oneline` and `./verify.sh` live. |
| 2:55 | `factory.yaml`: swap the model in one line; guardrails. |
| 3:35 | Gaps, then "give us a client repo and a week". |


## Model chain (set 2026-12-12, 12:40 PM)

`factory.yaml`: `event/qwen3-coder-next` (organizers, key in `~/.proofline-event-token`, 0600) first, then
`local/mlx-community/Qwen3-Coder-30B-A3B-Instruct-3bit` on the Mac as backup.

Measured: event probe 2.0 s, JSON + both edit formats OK, no thinking; an edit-sized call (6k in, 1.2k out) took
109 s (~11 tok/s end to end) at 12:37 PM. Local probe 6.7 s, JSON + both edit formats OK.

**Local backup server** (loopback only, ~13 GB of memory). Stopped by default since 12:50 PM; `factory.yaml` has a
`start_cmd`, so Proofline starts it by itself the first time a call falls back to it. By hand:

```sh
cd ~/.proofline && nohup mlx_lm.server --model mlx-community/Qwen3-Coder-30B-A3B-Instruct-3bit \
  --host 127.0.0.1 --port 8091 --log-level WARNING > mlx-server.log 2>&1 &
# stop it: pkill -f "mlx_lm.server.*8091"
```
