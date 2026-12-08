# RAG service

Retrieval for Clinical Case Room. It indexes case documents and shared medical knowledge (guidelines, literature) and returns the passages that answer a question.

The web app (TypeScript) stays in charge of users, permissions, prompts and citations. This service only ingests and retrieves.

**Status: skeleton.** The API contract, authentication, configuration, Docker and CI are in place. Ingestion, retrieval, the graph pipeline and evals are still to be built. Until then the endpoints answer `501`, and the web app keeps using its in-process BM25 (`packages/ai/src/retrieval/local`).

## Layout

```
services/rag/
  app/
    main.py            app factory, /health, 501 for the parts not built yet
    api.py             routes under /v1 (service token required)
    schemas.py         the contract with the web app (camelCase JSON)
    security.py        service token check
    config.py          settings from the environment
    ingest/            chunking, entities, embeddings, pgvector, Neo4j        (to build)
    retrieval/         BM25 + dense + reciprocal rank fusion + rerank        (to build)
    graph/             LangGraph pipeline: router → … → source check         (to build)
  contract/examples/   request and response examples, tested by both sides
  docker-compose.yml   the databases: pgvector and Neo4j
  db/init/             runs once when the pgvector container is created (enables the extension)
  evals/               golden set, metrics, judge, CI gate                    (to build)
  tests/               API and contract tests
```

Each folder still to build has an `__init__.py` that describes its job, and `ingest/service.py` and `retrieval/service.py` hold the entry points the API calls.

## Run it

The databases run in Docker. The service runs on your machine and reloads on every change. The retrieval models run on NVIDIA's API, so nothing is downloaded and no GPU is needed: set `NVIDIA_API_KEY` in `.env`.

```bash
cd services/rag
docker compose up -d --wait               # pgvector on localhost:5433, Neo4j on localhost:7474 (browser) / 7687 (bolt)
uv sync                                   # Python 3.12 and the dependencies, in .venv
cp .env.example .env                      # then set RAG_SERVICE_TOKEN (openssl rand -hex 32)
uv run uvicorn app.main:create_app --factory --reload --port 8000
uv run pytest                             # tests/ only; evals run with `uv run pytest evals`
uv run ruff check . && uv run ruff format .
```

To add a dependency, run `uv add <package>` (or `uv add --dev <package>`), then commit `pyproject.toml` and `uv.lock` together.

| Database | Address | Credentials (development only) |
|---|---|---|
| PostgreSQL 16 + pgvector | `localhost:5433`, database `case_room_rag` | `postgres` / `postgres` |
| Neo4j 5 Community + APOC | `bolt://localhost:7687`, browser http://localhost:7474 | `neo4j` / `case-room-dev` (`NEO4J_PASSWORD` changes it) |

- Both containers have memory caps (512 MB and 1.5 GB), so they fit in a Docker Desktop VM of about 3 GB. A container that stops with exit code 137 ran out of memory.
- `docker compose down` (in `services/rag`) stops them and keeps the data. Add `-v` to erase the index and the graph and start again from empty.
- The index has its own database, separate from the web app's. `npm run db:reset` and the demo seed never touch it. A reseed creates new document ids, so reindex after one.
- The `Dockerfile` builds the service image for deployment: `docker build -t case-room-rag services/rag`.

## API

| Method and path | Purpose | Answer |
|---|---|---|
| `GET /health` | Liveness, no token | `{"status": "ok"}` |
| `POST /v1/ingest` | Index one case document (sending it again replaces it) | `202` `IngestResponse` |
| `DELETE /v1/organizations/{organizationId}/cases/{caseRoomId}/documents/{documentId}` | Remove a document from every index | `204` |
| `POST /v1/retrieve` | Passages for a question, from one case and the shared knowledge | `200` `RetrieveResponse` |

Every `/v1` call needs `Authorization: Bearer $RAG_SERVICE_TOKEN`. The examples in `contract/examples/` show each body.

### Retrieval models (NVIDIA)

| Job | Model (setting) | Endpoint (setting) |
|---|---|---|
| Embedding | `nvidia/nemotron-3.5-embed-1b`, 1024 dimensions (`EMBEDDING_MODEL`) | `NVIDIA_EMBEDDINGS_URL` |
| Rerank | `nvidia/nemotron-3.5-rerank-8b`, sigmoid of its logit (`RERANKER_MODEL`) | `NVIDIA_RERANK_URL` (`{model}` is replaced) |

- Both use `NVIDIA_API_KEY` (build.nvidia.com, trial terms). For a self-hosted NIM, point the two URLs at it
  (`http://<host>:8000/v1/embeddings`, `http://<host>:8000/v1/ranking`); the key is then optional.
- Calls are retried on 429, 5xx and timeouts (`NVIDIA_MAX_RETRIES`, exponential backoff, `Retry-After` honoured).
  Errors and logs carry the status code only, never text.
- **Degraded modes:** when embedding fails, retrieval answers with BM25 alone; when rerank fails, the fused order
  is kept; the semantic cache misses and stores nothing. Ingest answers 503 with `Retry-After`; the web app keeps
  the upload and `npm run rag:backfill` re-sends it.
- **One embedding model per index:** `index_meta` records the model of the stored vectors and the service refuses to
  start when `EMBEDDING_MODEL` differs. `uv run python -m scripts.reembed [--dry-run]` re-embeds every chunk from
  its stored text, then swaps the vectors, empties the semantic cache and records the model in one transaction.
- The thresholds that depend on the models were chosen again for NVIDIA on 2026-12-07 (`evals/results/nvidia.md`):
  `GRADE_THRESHOLD` 0.075 (was 0.45 for bge-reranker), `RESOLVE_THRESHOLD` 0.80 kept, semantic cache still off.
  The same file compares quality and latency with bge-m3 / bge-reranker-v2-m3.
- Tests never call the API (an autouse fixture refuses it) except those marked `nvidia`:
  `RAG_RUN_NVIDIA_TESTS=1 uv run pytest -m nvidia`.

**Changing the contract:** edit `app/schemas.py`, `packages/ai/src/retrieval/remote/contract.ts` and the examples together. The Python tests (`tests/test_contract.py`) and the TypeScript tests (`rag-client.test.ts`) both validate the examples, so a change made on one side only fails one of them.

## Retrieval system (Handout 2)

### Sources: case documents and the knowledge library

- `data/knowledge/`: guidelines (synthetic summaries) and open-access literature (CC BY), listed in `manifest.jsonl`.
  `uv run python -m scripts.ingest_knowledge [--org <id>] [--dry-run]` loads them; unchanged documents are skipped
  (content hash), documents removed from the manifest are deleted.
- `retrieve()` searches up to four lists (BM25 and dense, over the case and over the library), fuses them with RRF,
  reranks, then applies the guard and the knowledge quota (`knowledge_max_share`, 0.5 of `limit` unless the case
  has too few documents).

**Trade-off: BM25 over the knowledge library.** The case index is rebuilt for every question (a case has a few
dozen chunks). The library is larger and shared, so `KnowledgeIndex` is built once, kept in `Resources`, and
rebuilt only when `knowledge_version()` changes (checked at most every `knowledge_check_seconds`). Past a few
hundred thousand chunks it costs too much memory and start-up time; the next step is Postgres full-text search
(`tsvector` + GIN index + `ts_rank_cd`). Postgres tokenizes differently from `app.text.tokenize`, so the tokens
made by Python would be stored in their own column to keep `+/-` and accent-folded matching identical.

**The HNSW filter trap.** HNSW fetches its nearest `ef_search` candidates before applying `WHERE`; with a
selective filter it can silently return fewer than k rows. `dense_search` turns on pgvector's iterative scan
(`hnsw_iterative_scan`, pgvector 0.8+). Postgres uses a btree index (exact) for small cases, so the trap shows
only when HNSW is chosen: `tests/test_multisource.py` forces it and shows 0 of 3 rows without iterative scan.

### Entity graph (Neo4j)

`scripts/build_graph.py [--case <id>] [--prune]`: chunks -> LLM extraction (cached, validated, `app/graph/extract.py`)
-> resolution to vocabulary keys (`data/vocab/entities.csv`, threshold 0.80 from `evals/results/resolution.md`)
-> Neo4j. Entity nodes are shared; chunks and `REL` edges carry the organization and case, and every Cypher
template (`app/retrieval/cypher_templates.py`) filters on them. With `GRAPH_BUILD_ON_INGEST=true` the ingest
endpoint builds the document's graph in the background after answering.

Extraction model: `EXTRACTION_MODEL="openai:<model id>"` with `EXTRACTION_BASE_URL=https://integrate.api.nvidia.com/v1`
and `NVIDIA_API_KEY`. `langchain-nvidia-ai-endpoints` sends structured output as `nvext.guided_json`, which the
NVIDIA API no longer accepts, so the OpenAI-compatible endpoint is used.

### Pipeline (`retrieval_mode = "graph_hybrid"`)

Generated from the compiled graph (`build_pipeline(res).get_graph().draw_mermaid()`), so it matches the code:

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	route(route)
	vector(vector)
	graph(graph)
	fuse(fuse)
	rerank(rerank)
	grade(grade)
	rewrite(rewrite)
	check(check)
	__end__([<p>__end__</p>]):::last
	__start__ --> route;
	fuse --> rerank;
	grade -.-> check;
	grade -.-> rewrite;
	graph --> fuse;
	rerank --> grade;
	rewrite --> route;
	route -.-> graph;
	route -.-> vector;
	vector --> fuse;
	check --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

The router is rule-based (an entity of the vocabulary in the question, case documents asked for, Neo4j
configured). `grade_threshold` (0.45) comes from `evals/threshold_sweep.py`; at most `max_rewrites` (1) rewrite,
and the recursion limit follows it. Every path ends at `check`, the only node that writes passages.

### Evaluation and the CI gate

- `uv run python -m evals.run_eval [--modes ...]`: golden set v2 (`evals/golden/v2.jsonl`, 100 questions in 7
  types) under each mode; writes `evals/results/<date>.json` and `.md`. Results of 2026-12-03 (bge): `evals/results/week3.md`;
  of 2026-12-07 (NVIDIA): `evals/results/nvidia.md`.
- `uv run python -m evals.threshold_sweep <results.json> --mode graph_hybrid`: chooses `grade_threshold`.
- `uv run python -m evals.gate <results.json>`: compares the production mode (hybrid_rerank) with
  `evals/baselines/retrieval.json`, per question type and metric, and exits 1 on a drop above 0.02.
  `--update-baseline` only on purpose, explained in the PR.
- CI (`.github/workflows/rag.yml`): tests on every PR; the eval and the gate nightly and on demand, from the
  committed fixtures (`evals/fixtures/`, `python -m evals.fixtures export|load`): no web-app database and no LLM.
  The eval job embeds and reranks through NVIDIA's API, so it needs the `NVIDIA_API_KEY` repository secret.

**Noise.** Retrieval without an LLM gives the same numbers on every run, but the types are small: with 25
questions one question is 4 points, with 5 questions (crosslingual) it is 20 points. A 0.02 tolerance on a
5-question type means "no question may get worse". Do not read too much into one number on a small type.

### Answer evaluation (LLM-as-judge)

1. `npm run rag:export-answers` (repo root): the app's own provider answers the golden questions; the passages
   the model really saw are saved with each answer (`evals/results/answers.jsonl`).
2. `uv run python -m evals.judge evals/results/answers.jsonl evals/results/judge.jsonl`: rubric 0-2 on
   faithfulness, citation, completeness, abstention. `JUDGE_MODEL` must be another family than the generator.
3. `uv run streamlit run evals/label_app.py -- evals/results/answers.jsonl`: label at least 50 answers by hand
   (the judge's scores are never shown).
4. `uv run python -m evals.calibrate evals/labels/human.jsonl evals/results/judge.jsonl --split test`: weighted
   kappa per criterion; trust the judge only at >= 0.6 on the test split.
5. `uv run python -m evals.bias ...`: position flip rate, length bias, self-preference.

## Rules to keep while building

- **Synthetic data only**, in the index, the golden set and the logs. Never real patients.
- **Filter in the database.** The web app checks that the user may open the case before it calls this service. The service only trusts the token, and it must not trust the caller beyond that. Every query for `document` passages filters on `organizationId` and `caseRoomId` inside the database query itself. Then a bug in the web app cannot leak another case.
- **Return text exactly as stored.** The web app checks quotes word for word against the source (`SourceRegistry`). Normalize Vietnamese text to NFC when ingesting; the web app's `normalizeForMatch` does the same.
- **Log ids, not text.** Do not log document text or questions.
- **Internal network only in production.** Only the web app calls the service. The development compose file publishes port 8000 for local work.

## Wiring into the web app

Done in Handout 2, Bài 16:

1. **Client:** `getRagClient()` (`packages/ai/src/retrieval/remote/get-rag-client.ts`) reads `RAG_SERVICE_URL`,
   `RAG_SERVICE_TOKEN` and `RAG_SERVICE_TIMEOUT_MS` (default 4000) on the server; without them the feature is off.
2. **Ingest:** `processDocument` calls `syncDocumentToRag` (`apps/web/src/server/services/rag-sync.ts`) after
   every commit; a failure is logged, never thrown. `npm run rag:backfill` sends every document again. The app
   cannot delete documents yet; when it can, call `rag.deleteDocument` after the commit the same way.
3. **Retrieve:** `LLMCaseAIProvider.fetchPassages` asks for guidelines and literature (and, for a case too large
   for the prompt, its own document passages) before the prompt is built; any error falls back to local BM25.
4. **Citations:** guideline and literature passages get `G#` and `L#` keys (`SourceRegistry.registerPassage`),
   a `<reference_knowledge>` block in the prompt, and amber source chips with their reference.
5. **Boundary test:** `packages/ai/src/retrieval/remote/rag-client.integration.test.ts` (runs with
   `RAG_SERVICE_URL` set): another organization with the same case room id never receives a passage.

Nothing is loaded at start-up: the retrieval models are API calls (embedding about 0.5 s, rerank about 1 s), well
inside the app's 4 s timeout. When the service is slow or down, the question still falls back to local BM25.
