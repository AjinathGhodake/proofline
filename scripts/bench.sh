#!/usr/bin/env bash
# Benchmark one revision: fresh branch at <sha> in run.repo, fresh run dir, ./run.sh, then one row in docs/bench.md.
# Usage: scripts/bench.sh <config> <sha> <label>
set -u
[ $# -eq 3 ] || { echo "usage: $0 <config> <sha> <label>"; exit 2; }
CFG="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
SHA="$2"
LABEL="$3"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PY="$HERE/.venv/bin/python"
[ -x "$PY" ] || { echo "run 'uv sync' in $HERE first"; exit 1; }

REPO="$("$PY" -c 'import sys; from proofline import config; print(config.load(sys.argv[1])["run"]["repo"])' "$CFG")" || exit 1
[ -n "$REPO" ] || { echo "run.repo is empty in $CFG"; exit 1; }
if [ -n "$(git -C "$REPO" status --porcelain)" ]; then
  echo "refusing: $REPO has uncommitted changes"
  exit 1
fi
TS="$(date +%Y%m%d-%H%M%S)-$$"
git -C "$REPO" checkout -b "bench-$TS" "$SHA" || exit 1

# outside /tmp: a reboot must not wipe a run that may need resuming
RUNDIR="${PROOFLINE_BENCH_DIR:-$HOME/.proofline/bench-runs}/$TS/run"
mkdir -p "$RUNDIR"
# beside the original, so relative paths in it (repo, brief) still resolve
TMPCFG="$(dirname "$CFG")/.bench-$TS.yaml"
"$PY" - "$CFG" "$TMPCFG" "$RUNDIR" <<'PYEOF' || exit 1
import sys, yaml
src, dst, rundir = sys.argv[1:4]
cfg = yaml.safe_load(open(src))
cfg.setdefault("run", {})["run_dir"] = rundir
cfg["memory"] = {"enabled": False}  # a bench run must not read or write the repo memory of real runs
yaml.safe_dump(cfg, open(dst, "w"), sort_keys=False)
PYEOF

"$HERE/run.sh" "$TMPCFG"
"$PY" -m proofline benchrow "$TMPCFG" --label "$LABEL"
rm -f "$TMPCFG"
echo "run dir: $RUNDIR"
