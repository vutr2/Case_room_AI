# Retrieval eval, golden set v2.jsonl (2026-12-07)

## graph_hybrid

| type | hit@5 | recall@10 | mrr | ndcg@10 |
|---|---|---|---|---|
| exact | 1.000 | 1.000 | 0.950 | 0.963 |
| paraphrase | 1.000 | 1.000 | 1.000 | 1.000 |
| crosslingual | 1.000 | 1.000 | 1.000 | 0.984 |
| knowledge | 0.960 | 0.960 | 0.913 | 0.925 |
| relational | 1.000 | 1.000 | 1.000 | 0.966 |
| multihop | 1.000 | 0.950 | 0.883 | 0.844 |
| all answerable | 0.988 | 0.981 | 0.952 | 0.943 |

## Latency (ms per retrieve call)

| mode | p50 | p95 |
|---|---|---|
| graph_hybrid | 1280 | 4866 |
