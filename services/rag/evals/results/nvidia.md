# Retrieval models: bge-m3 / bge-reranker-v2-m3 → NVIDIA Nemotron 3.5 Embed / Rerank (2026-12-07)

The local models (sentence-transformers on torch) were replaced by NVIDIA's retrieval models through
the hosted API: `nvidia/nemotron-3.5-embed-1b` (1024 dimensions, `input_type` passage/query) and
`nvidia/nemotron-3.5-rerank-8b` (sigmoid of its logit). Why: no model in the image or in memory (the
image drops torch; the service no longer needs ~5 GB of RAM or a GPU), one vendor for the whole AI
stack, and the same code can point at a self-hosted NIM by changing two URLs.

Same golden set (`evals/golden/v2.jsonl`, 100 questions), same index content (re-embedded with
`scripts/reembed.py`, 383 chunks), same Neo4j graph. BGE numbers: `week3.json` (2026-12-03).
NVIDIA numbers: `nvidia-2026-12-07.json` (every mode) and `nvidia-2026-12-07-graph.json`
(graph_hybrid again, with the new `grade_threshold`).

## Quality (all answerable questions)

| mode | metric | bge | NVIDIA | change |
|---|---|---|---|---|
| dense | nDCG@10 | 0.775 | 0.769 | -0.006 |
| hybrid | nDCG@10 | 0.767 | 0.776 | +0.009 |
| **hybrid_rerank** (production) | hit@5 | 0.950 | 0.975 | +0.025 |
| | recall@10 | 0.963 | 0.969 | +0.006 |
| | MRR | 0.904 | 0.942 | +0.038 |
| | nDCG@10 | 0.896 | 0.932 | +0.036 |
| graph_hybrid | hit@5 | 0.963 | 0.988 | +0.025 |
| | nDCG@10 | 0.909 | 0.943 | +0.034 |

hybrid_rerank per question: 13 questions better (nDCG@10), 3 worse. By type, nDCG@10 rises on
knowledge (0.839 → 0.885), relational (0.920 → 0.966), paraphrase (0.950 → 1.000) and multihop
(0.833 → 0.856); crosslingual drops slightly (1.000 → 0.984, 5 questions).

**The CI gate fails on one cell:** multihop recall@10 1.000 → 0.950. One question,
`mh-hcc-portal-hypertension` (Vietnamese, signs of portal hypertension), now finds 1 of its 2
passages in the top 10. With 10 multihop questions, one lost passage is 5 points. The baseline
(`evals/baselines/retrieval.json`) still holds the bge numbers: updating it is a deliberate decision
for the maintainer (`uv run python -m evals.gate evals/results/nvidia-2026-12-07.json --update-baseline`),
to be explained in the pull request.

## grade_threshold (when the pipeline rewrites the question)

The NVIDIA reranker's sigmoid scores sit between about 0.03 and 0.2 (bge spread over 0-1), so 0.45
rewrote every question. Chosen again with `threshold_sweep --mode hybrid_rerank --step 0.005`
(hybrid_rerank, because graph_hybrid's scores already went through the rewrite the old threshold
triggered):

| reranker | threshold | reject (negatives) | accept (answerable) | balanced |
|---|---|---|---|---|
| bge-reranker-v2-m3 | 0.45 | 1.00 | 0.85 | 0.925 |
| nemotron-3.5-rerank-8b | **0.075** | 0.90 | 0.88 | 0.887 |

The NVIDIA reranker ranks better (nDCG above) but separates "no answer in the record" slightly less
well: at its best threshold 2 of the 20 negative questions are accepted.

## Latency (ms per retrieve call, from this Mac to the hosted API)

| mode | bge p50 / p95 (Mac GPU) | NVIDIA p50 / p95 |
|---|---|---|
| dense | 26 / 35 | 273 / 422 |
| hybrid_rerank | 561 / 1414 | 871 / 3786 |
| graph_hybrid | 1166 / 2342 | 1280 / 4866 |

Each call now crosses the network. The p95 of hybrid_rerank (3.8 s) is close to the web app's
default `RAG_SERVICE_TIMEOUT_MS` of 4000, and graph_hybrid's is above it: a timed-out question falls
back to local BM25. For a deployment, measure from the server (closer to NVIDIA's API than this Mac)
and set `RAG_SERVICE_TIMEOUT_MS` from that p95.

## Thresholds that depend on the embedding model

| setting | eval | bge | NVIDIA | decision |
|---|---|---|---|---|
| `SEMANTIC_CACHE_THRESHOLD` | `run_cache_eval` (`cache-nvidia.md`) | no threshold passes | no threshold passes (0 wrong hits from 0.98, 0 right hits from 0.93) | cache stays **off**, unchanged |
| `RESOLVE_THRESHOLD` | `run_resolution` | 0.80: 74/85 correct, 0 wrong merges | 0.75-0.95: 69/85 correct, 0 wrong merges (0.70: 1 wrong merge) | keep 0.80 |

With NVIDIA the embedding step of entity resolution adds no match at 0.75 and above (bge added 5 at
0.80): the graph is a little sparser, never wrong. The Neo4j graph measured above was built with bge
resolution; a graph rebuilt from scratch uses the NVIDIA one.

## Content safety screening (found while re-embedding)

NVIDIA's hosted API refused one of the 383 passages with HTTP 422 "input rejected by content safety
screening": a CC BY literature passage on EGFR-mutant brain metastases. Medical text can trip a
general-purpose safety filter. The service now:

- embeds a refused batch again one text at a time, so one refusal does not fail its neighbours;
- stores a refused passage without a vector (`embedding` NULL): BM25 still finds it, dense search skips it;
- treats a refused question like any embedding failure: retrieval falls back to BM25, the cache misses.

A self-hosted NIM has no such screening in front of it; with the hosted API, count
`chunks WHERE embedding IS NULL` after each ingest of new knowledge.
