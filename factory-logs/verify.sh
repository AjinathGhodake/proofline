#!/bin/sh
# Proofline verify: recompute the event hash chain and re-run the test suite. No model, no network.
cd "$(dirname "$0")/.." || exit 1
python3 - <<'PY'
import hashlib, json, sys
prev = "0" * 64; n = 0
for i, line in enumerate(open("factory-logs/events.jsonl", encoding="utf-8"), 1):
    if not line.strip():
        continue
    try:
        rec = json.loads(line); h = rec.pop("hash")
    except (ValueError, KeyError):
        continue
    body = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if rec["prev"] != prev or hashlib.sha256((prev + body).encode()).hexdigest() != h:
        print(f"CHAIN BROKEN at line {i}"); sys.exit(1)
    prev = h; n += 1
m = json.load(open("factory-logs/manifest.json"))
for f, digest in m["files"].items():
    if hashlib.sha256(open(f, "rb").read()).hexdigest() != digest:
        print(f"MANIFEST MISMATCH: {f}"); sys.exit(1)
print(f"chain OK: {n} events, head {prev}")
print(f"manifest OK: {len(m['files'])} files; expected head {m['chain_head']}")
sys.exit(0 if prev == m["chain_head"] else 1)
PY
[ $? -eq 0 ] || exit 1
TEST_CMD="${TEST_CMD:-.venv/bin/python -m pytest -q -p no:cacheprovider}"
if [ "${SKIP_TESTS:-0}" = "1" ] || [ -z "$TEST_CMD" ]; then echo "tests: skipped"; exit 0; fi
echo "re-running tests: $TEST_CMD"
sh -c "$TEST_CMD"
