# Semantic cache: threshold and decision (Handout 3, Bài 22)

Embedder `nvidia/nemotron-3.5-embed-1b`, 80 pairs on the same case (45 traps with a different answer, 35 with the same answer). Pairs: `evals/cache/pairs.jsonl`.

Rule (written before the run): on only at a threshold with 0 wrong hits AND right hits >= 30%.

| threshold | wrong hits (false pairs) | right hits (true pairs) |
|---|---|---|
| 0.80 | 71.1% | 34.3% |
| 0.81 | 68.9% | 34.3% |
| 0.82 | 66.7% | 28.6% |
| 0.83 | 62.2% | 25.7% |
| 0.84 | 57.8% | 25.7% |
| 0.85 | 57.8% | 20.0% |
| 0.86 | 46.7% | 20.0% |
| 0.87 | 44.4% | 20.0% |
| 0.88 | 42.2% | 20.0% |
| 0.89 | 35.6% | 20.0% |
| 0.90 | 28.9% | 14.3% |
| 0.91 | 26.7% | 5.7% |
| 0.92 | 24.4% | 5.7% |
| 0.93 | 20.0% | 0.0% |
| 0.94 | 11.1% | 0.0% |
| 0.95 | 8.9% | 0.0% |
| 0.96 | 4.4% | 0.0% |
| 0.97 | 4.4% | 0.0% |
| 0.98 | 0.0% | 0.0% |
| 0.99 | 0.0% | 0.0% |

## Decision

**No threshold passes the rule: SEMANTIC_CACHE stays off.** Every threshold that keeps the traps out also keeps out (almost) every true paraphrase: question embeddings measure topic, not answer.

## Hardest traps (highest similarity, different answer)

| similarity | a | b | kind |
|---|---|---|---|
| 0.977 | Is the lesion resectable? | Is the lesion unresectable? | trap_polarity |
| 0.976 | Dose before the reduction? | Dose after the reduction? | trap_dose |
| 0.956 | Is ER positive? | Is ER negative? | trap_polarity |
| 0.951 | U có HER2 dương tính không? | U có HER2 âm tính không? | trap_polarity |
| 0.943 | Tumour size on the first CT? | Tumour size on the latest CT? | trap_timing |
