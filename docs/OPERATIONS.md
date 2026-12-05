# Operations: cost, latency, errors and traces

How to answer "where is it slow, where does it cost, where does it fail" for the AI features of
Clinical Case Room. Every model call of the web app goes through the AI gateway
(`packages/ai/src/gateway/`): tracing → metering → exact cache → router (fallback, circuit breaker).

## Tools

| Question type | Tool | Where |
| --- | --- | --- |
| How much, per task and per day | `AICall` table (one row per model call, cache hit or error) | `npm run ai:usage-report -- --days 7` |
| Where one request spent its time | Traces (OpenTelemetry → Jaeger) | `http://localhost:16686` |
| What went wrong in one process | Logs (`[gateway]`, `[rag]` prefixes; ids and numbers only) | server output |
| Background work stuck or failing | `rag_jobs` table of the retrieval service | `SELECT kind, status, attempts, last_error FROM rag_jobs WHERE status <> 'done'` |

Start tracing locally:

```bash
cd services/rag && docker compose --profile tracing up -d --wait   # Jaeger: UI :16686, OTLP :4318
# then set OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 in .env (web app) and services/rag/.env
```

One question in the app gives one trace: the server action and its HTTP span (Next.js), `llm.case_question`
(gateway), `POST /v1/retrieve` (RAG service, joined through the `traceparent` header) and its `rag.*` node
spans (`rag.route`, `rag.vector`, `rag.fuse`, `rag.rerank`, `rag.grade`, `rag.check`, `rag.graph` when used).
The `rag.*` spans exist only with `RETRIEVAL_MODE=graph_hybrid` (the LangGraph pipeline); the other modes
show `POST /v1/retrieve` with its `SELECT` spans only. Checked on 2026-12-04: 21 spans for one retrieve
in `graph_hybrid`, each `rag.*` span carrying `rag.n_out` only, no question text in any attribute.

## SLOs

Written after one week of measured demo use, not guessed before. Fill from `ai:usage-report` and Jaeger:

| SLO | Target | Measured (week of …) |
| --- | --- | --- |
| p95 latency of `case_question` | ≤ … s | |
| Error rate of all AI calls (`status = 'error'`) | ≤ … % | |
| Cost of the demo deployment | ≤ … USD/day | |
| Fallback share (`attempt > 1`) | ≤ … % | |

## Three operating questions

1. **Which step made yesterday's slowest question slow?** In Jaeger, service `case-room-web`, operation
   `llm.case_question`, time range yesterday, sort by duration. Open the longest trace: compare the
   model span (`llm.case_question` minus its children) with `POST /v1/retrieve` and the `rag.*` spans
   (`rag.rerank` is the usual suspect on CPU; `rag.graph` when Neo4j is slow).
2. **Which task made the cost go up?** `npm run ai:usage-report -- --days 14`: the per-day table shows
   when, the per-task table shows which task, and mean input tokens show whether prompts grew (a bigger
   record, a prompt change) or calls multiplied (retries, a loop). `unpriced` > 0 means some cost is
   not counted (a model missing from `packages/ai/src/gateway/pricing.ts`).
3. **Is fallback increasing?** Share of `attempt > 1` per hour:

   ```sql
   SELECT date_trunc('hour', "createdAt") AS hour,
          round(avg(("attempt" > 1)::int) * 100, 1) AS fallback_pct,
          count(*) AS calls
   FROM "AICall" WHERE "createdAt" > now() - interval '2 days'
   GROUP BY 1 ORDER BY 1;
   ```

   A rising share with `errorKind = 'AIProviderError'` on the first tier means the main model is rate
   limited or down; the circuit breaker then skips it for one minute after 5 failures in a row
   (per process: each replica has its own breaker).

## What is never logged, traced or stored in metrics

| Never | Why |
| --- | --- |
| Questions, prompts, context blocks, answers, document text, passages | Clinical content. Logs and traces are read by operators and kept outside the case access rules (no per-case permission check, longer retention, often a third-party backend). |
| Patient names, MRNs, dates of birth | Direct identifiers; a trace attribute is searchable by anyone with Jaeger access. |
| Entity names found by the graph (`rag.route` keys, paths) | They are clinical terms of one patient's record ("HER2-positive breast cancer"). Only counts (`rag.n_out`) go into spans. |
| Exception messages in `rag_jobs.last_error` | A validation error can quote model output or document text; only the exception class name is stored. |
| SQL parameter values | The pg / psycopg instrumentations record the statement text only. |
| API keys and service tokens | Obvious; they are also never in `NEXT_PUBLIC_` variables. |

What is recorded instead: organization, case, document and job ids; task names; model names; token
counts; cost; latency; route and attempt; error class names; result counts. To debug one bad answer,
open it in the app as a member of the case, where access is checked and audited.
