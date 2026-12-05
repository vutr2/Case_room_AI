# Retrieval eval, golden set v2.jsonl (2026-12-03)

## graph_hybrid

| type | hit@5 | recall@10 | mrr | ndcg@10 |
|---|---|---|---|---|
| exact | 1.000 | 1.000 | 0.933 | 0.950 |
| paraphrase | 1.000 | 1.000 | 0.933 | 0.950 |
| crosslingual | 1.000 | 1.000 | 1.000 | 1.000 |
| knowledge | 0.880 | 0.880 | 0.860 | 0.865 |
| relational | 1.000 | 1.000 | 0.975 | 0.920 |
| multihop | 1.000 | 1.000 | 0.850 | 0.833 |
| all answerable | 0.963 | 0.963 | 0.915 | 0.904 |

## Latency (ms per retrieve call)

| mode | p50 | p95 |
|---|---|---|
| graph_hybrid | 1090 | 2513 |
