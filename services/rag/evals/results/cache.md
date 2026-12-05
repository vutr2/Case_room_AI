# Semantic cache: threshold and decision (Handout 3, Bài 22)

Embedder `BAAI/bge-m3`, 80 pairs on the same case (45 traps with a different answer, 35 with the same answer). Pairs: `evals/cache/pairs.jsonl`.

Rule (written before the run): on only at a threshold with 0 wrong hits AND right hits >= 30%.

| threshold | wrong hits (false pairs) | right hits (true pairs) |
|---|---|---|
| 0.80 | 62.2% | 60.0% |
| 0.81 | 57.8% | 54.3% |
| 0.82 | 53.3% | 54.3% |
| 0.83 | 46.7% | 40.0% |
| 0.84 | 46.7% | 34.3% |
| 0.85 | 42.2% | 34.3% |
| 0.86 | 33.3% | 31.4% |
| 0.87 | 26.7% | 25.7% |
| 0.88 | 24.4% | 22.9% |
| 0.89 | 15.6% | 20.0% |
| 0.90 | 8.9% | 11.4% |
| 0.91 | 8.9% | 8.6% |
| 0.92 | 8.9% | 8.6% |
| 0.93 | 4.4% | 8.6% |
| 0.94 | 4.4% | 8.6% |
| 0.95 | 2.2% | 5.7% |
| 0.96 | 0.0% | 5.7% |
| 0.97 | 0.0% | 2.9% |
| 0.98 | 0.0% | 0.0% |
| 0.99 | 0.0% | 0.0% |

## Decision

**No threshold passes the rule: SEMANTIC_CACHE stays off.** Every threshold that keeps the traps out also keeps out (almost) every true paraphrase: question embeddings measure topic, not answer.

## Hardest traps (highest similarity, different answer)

| similarity | a | b | kind |
|---|---|---|---|
| 0.954 | Is the tumour HER2 positive? | Is the tumour HER2 negative? | trap_polarity |
| 0.947 | U có HER2 dương tính không? | U có HER2 âm tính không? | trap_polarity |
| 0.923 | Is ER positive? | Is ER negative? | trap_polarity |
| 0.921 | Tumour size on the first CT? | Tumour size on the latest CT? | trap_timing |
| 0.894 | Family history of breast cancer? | Family history of ovarian cancer? | trap_marker |
