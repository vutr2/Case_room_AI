# Retrieval eval, golden set v2.jsonl (2026-12-03)

## bm25

| type | hit@5 | recall@10 | mrr | ndcg@10 |
|---|---|---|---|---|
| exact | 0.900 | 1.000 | 0.814 | 0.866 |
| paraphrase | 0.900 | 1.000 | 0.718 | 0.785 |
| crosslingual | 0.600 | 0.600 | 0.400 | 0.465 |
| knowledge | 0.880 | 0.880 | 0.420 | 0.539 |
| relational | 1.000 | 1.000 | 0.858 | 0.849 |
| multihop | 1.000 | 0.950 | 0.783 | 0.768 |
| all answerable | 0.912 | 0.931 | 0.660 | 0.712 |

## dense

| type | hit@5 | recall@10 | mrr | ndcg@10 |
|---|---|---|---|---|
| exact | 1.000 | 1.000 | 0.875 | 0.898 |
| paraphrase | 1.000 | 1.000 | 0.950 | 0.963 |
| crosslingual | 1.000 | 1.000 | 1.000 | 1.000 |
| knowledge | 0.840 | 0.880 | 0.394 | 0.517 |
| relational | 1.000 | 1.000 | 0.917 | 0.898 |
| multihop | 1.000 | 0.950 | 0.742 | 0.748 |
| all answerable | 0.950 | 0.956 | 0.736 | 0.775 |

## hybrid

| type | hit@5 | recall@10 | mrr | ndcg@10 |
|---|---|---|---|---|
| exact | 1.000 | 1.000 | 0.833 | 0.868 |
| paraphrase | 1.000 | 1.000 | 0.883 | 0.913 |
| crosslingual | 1.000 | 1.000 | 0.900 | 0.939 |
| knowledge | 0.880 | 0.880 | 0.448 | 0.559 |
| relational | 1.000 | 1.000 | 0.875 | 0.864 |
| multihop | 1.000 | 0.950 | 0.767 | 0.758 |
| all answerable | 0.963 | 0.956 | 0.725 | 0.767 |

## hybrid_rerank

| type | hit@5 | recall@10 | mrr | ndcg@10 |
|---|---|---|---|---|
| exact | 1.000 | 1.000 | 0.933 | 0.950 |
| paraphrase | 1.000 | 1.000 | 0.933 | 0.950 |
| crosslingual | 1.000 | 1.000 | 1.000 | 1.000 |
| knowledge | 0.840 | 0.880 | 0.826 | 0.839 |
| relational | 1.000 | 1.000 | 0.975 | 0.920 |
| multihop | 1.000 | 1.000 | 0.850 | 0.833 |
| all answerable | 0.950 | 0.963 | 0.904 | 0.896 |

## graph_hybrid

| type | hit@5 | recall@10 | mrr | ndcg@10 |
|---|---|---|---|---|
| exact | 1.000 | 1.000 | 0.933 | 0.950 |
| paraphrase | 1.000 | 1.000 | 0.933 | 0.950 |
| crosslingual | 1.000 | 1.000 | 1.000 | 1.000 |
| knowledge | 0.880 | 0.920 | 0.866 | 0.879 |
| relational | 1.000 | 1.000 | 0.975 | 0.920 |
| multihop | 1.000 | 1.000 | 0.850 | 0.833 |
| all answerable | 0.963 | 0.975 | 0.916 | 0.909 |

## Latency (ms per retrieve call)

| mode | p50 | p95 |
|---|---|---|
| bm25 | 1 | 5 |
| dense | 26 | 35 |
| hybrid | 26 | 33 |
| hybrid_rerank | 561 | 1414 |
| graph_hybrid | 1166 | 2342 |

## grade_threshold

`uv run python -m evals.threshold_sweep evals/results/week3.json --mode graph_hybrid` (scores from the
cross-encoder, 0-1):

| threshold | reject (20 negatives) | accept (80 answerable) | balanced |
|---|---|---|---|
| 0.30 (handout start) | 0.75 | 0.89 | 0.819 |
| 0.40 | 0.90 | 0.85 | 0.875 |
| **0.45** | **0.95** | **0.90** | **0.925** |
| 0.50 | 1.00 | 0.81 | 0.906 |

Chosen: **0.45**, the highest balanced accuracy (hybrid_rerank gives the same answer, 0.919). Balanced
accuracy weighs a wrongly rejected answerable question and a wrongly accepted negative one equally; tuning
either rate alone ends at a threshold of 0 (accept everything) or 1 (reject everything). With 20 negative
questions, one question is 5 points of the rejection rate, so the difference between 0.45 and 0.50 is two
questions; read it as "between 0.4 and 0.5", not as a precise optimum.

graph_hybrid rerun with 0.45 (`week3-graph-0.45.md`): all answerable MRR 0.915, nDCG@10 0.904 (0.916 / 0.909
with 0.30), latency p50 1 090 ms, p95 2 513 ms; 19 of 20 negative questions now score under the threshold.

## Comments

1. **Where the graph helps:** knowledge questions. graph_hybrid lifts knowledge MRR from 0.826 to 0.866 and
   hit@5 from 0.84 to 0.88 over hybrid_rerank. The gain comes mostly from the pipeline around the graph (the
   rewrite step expands entity names with their synonyms before a second rerank) more than from graph edges:
   knowledge is not in the graph. Exact, paraphrase, crosslingual, relational and multihop are identical to
   hybrid_rerank: the reranker already puts the right case chunk first, and the demo graph is small (43 REL
   edges for 105 chunks), so it rarely adds a chunk the vector branch missed.
2. **Where it hurts:** nowhere in quality on this set; the cost is latency, p50 561 -> 1 090-1 166 ms and p95
   1.4 -> 2.3-2.5 s (Neo4j queries, the vocabulary lookup, and a second retrieve + rerank when the grade step
   rewrites).
3. **Is it worth it:** not yet for the production mode. Doubling latency for +0.04 MRR on one question type is
   a poor trade today; hybrid_rerank stays the default (`retrieval_mode`, and the CI gate's mode). The graph
   should earn its place on a larger record set with more stated relations, and the relational questions
   should be rewritten to need an edge between two entities that no single chunk names together.

Dense alone is already strong on paraphrase and crosslingual (1.000 MRR crosslingual, Vietnamese question on
English documents and the reverse), BM25 alone is weak there (0.400). The reranker is the biggest single gain:
all answerable MRR 0.725 (hybrid) -> 0.904 (hybrid_rerank), mostly on knowledge (0.448 -> 0.826).

## The gate catches a regression

Baseline: `evals/baselines/retrieval.json` (hybrid_rerank, this run). A deliberately broken configuration
(`RRF_K=1`, `WEIGHT_DENSE=0.1`) run with `evals.run_eval --modes hybrid_rerank`, then `evals.gate`:

```
Quality gate FAILED for hybrid_rerank: 1 of 28 cells dropped by more than 0.02
| knowledge | recall@10 | 0.880 | 0.840 | -0.040 |
exit code 1
```

Only one cell moved: the cross-encoder repairs most of the damage done to the RRF order, which is why the
gate compares every (type, metric) cell and not the overall mean.
