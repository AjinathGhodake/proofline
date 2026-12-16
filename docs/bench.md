# Benchmark

One row per run, added by `scripts/bench.sh <config> <sha> <label>` (or `python -m proofline benchrow <config> --label <text>`).

| Run | Tasks passed | Prompt tokens | Completion tokens | Cache read | Cost (USD) | Unpriced calls | Wall time | Median time per passed task | Strong calls |
|---|---|---|---|---|---|---|---|---|---|
| Baseline 1 (15 Dec, pre-3e06c7b) | 1/12 | 5,143,759 | n/a | n/a | $21.34 | n/a | 6m 07s | n/a | n/a |
