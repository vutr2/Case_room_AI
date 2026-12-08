"""Settings read from the environment (or services/rag/.env)."""

from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Every setting of the RAG service, read from environment variables or services/rag/.env.

    Field names map to upper-case variables: rag_database_url <- RAG_DATABASE_URL.
    SecretStr fields hide their value in logs and reprs; read them with .get_secret_value().
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Shared secret the web app sends as "Authorization: Bearer <token>".
    # Required: the service refuses to start without it (generate with `openssl rand -hex 32`).
    rag_service_token: SecretStr = Field(min_length=32)

    # PostgreSQL with pgvector for chunks and embeddings. A separate database from
    # the web app's, so `npm run db:reset` and the demo reseed never touch the index.
    rag_database_url: SecretStr | None = None

    # Neo4j for the entity graph.
    neo4j_uri: str | None = None
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr | None = None

    # Retrieval models: NVIDIA's API (build.nvidia.com), or a self-hosted NIM through the URLs below.
    # The embedding model is recorded in the index (index_meta): vectors of two models never mix,
    # changing it needs scripts/reembed.py.
    embedding_model: str = "nvidia/nemotron-3.5-embed-1b"
    embedding_dim: int = 1024
    reranker_model: str = "nvidia/nemotron-3.5-rerank-8b"
    # Same variable as the web app's NVIDIA_API_KEY. Optional for a self-hosted NIM without auth.
    nvidia_api_key: SecretStr | None = None
    nvidia_embeddings_url: str = "https://integrate.api.nvidia.com/v1/embeddings"
    # {model} is replaced by reranker_model. Self-hosted NIM: http://<host>:8000/v1/ranking
    nvidia_rerank_url: str = "https://ai.api.nvidia.com/v1/retrieval/{model}/reranking"
    nvidia_timeout_seconds: float = Field(default=30.0, gt=0)
    # Retries of a 429 / 5xx / timeout, with exponential backoff (app/nvidia_api.py).
    nvidia_max_retries: int = Field(default=3, ge=0)
    nvidia_embed_batch: int = Field(default=64, ge=1, le=128)
    chunk_strategy: Literal["section", "fixed"] = "section"
    chunk_target_chars: int = 1000
    retrieval_mode: Literal["bm25", "dense", "hybrid", "hybrid_rerank", "graph_hybrid"] = "hybrid_rerank"
    candidate_pool: int = 50
    rerank_candidates: int = 20
    rrf_k: int = 60
    weight_bm25: float = 1.0
    weight_dense: float = 1.0

    # Multi-source retrieval (Handout 2, Bài 11).
    # Guidelines and literature may fill at most this share of `limit`, unless there are
    # not enough case documents to fill the rest.
    knowledge_max_share: float = Field(default=0.5, ge=0.0, le=1.0)
    # pgvector >= 0.8: keep scanning the HNSW index until the WHERE filter has k rows.
    # "off" reproduces the trap where a selective filter silently returns fewer than k rows.
    hnsw_iterative_scan: Literal["off", "relaxed_order", "strict_order"] = "relaxed_order"
    # How often (seconds) the in-memory BM25 index of the knowledge library checks whether
    # the library changed in the database.
    knowledge_check_seconds: float = Field(default=30.0, ge=0.0)

    # Entity extraction (Handout 2, Bài 12).
    # "provider:model" for langchain's init_chat_model; the provider package must be installed
    # (e.g. `uv add langchain-ollama` for "ollama:qwen2.5:7b"). It is part of the cache key,
    # so it must never contain a secret.
    # NVIDIA's API: use its OpenAI-compatible endpoint, "openai:<model id>" with the base URL below
    # (langchain-nvidia-ai-endpoints sends structured output as nvext.guided_json, which the API no
    # longer accepts).
    extraction_model: str = "ollama:qwen2.5:7b"
    # Base URL of an OpenAI-compatible API, e.g. https://integrate.api.nvidia.com/v1; None = provider default.
    extraction_base_url: str | None = None
    # API key for that endpoint; falls back to NVIDIA_API_KEY. None = the provider's own variable.
    extraction_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("extraction_api_key", "nvidia_api_key")
    )
    # How many LLM calls extractor.batch runs at the same time.
    extraction_concurrency: int = Field(default=4, ge=1)
    # Seconds before one LLM call is abandoned, and how many times it is retried. Without a timeout
    # a stuck HTTP call waits forever and blocks the whole batch.
    extraction_timeout_seconds: float = Field(default=120.0, gt=0)
    extraction_max_retries: int = Field(default=2, ge=0)
    # Student extractor (Handout 4, Bài 28): EXTRACTION_MODEL="local:<model>" calls this
    # OpenAI-compatible server (mlx_lm.server) instead of a provider.
    local_llm_url: str = "http://127.0.0.1:8080/v1"

    # Entity resolution (Handout 2, Bài 13). The threshold comes from evals/run_resolution.py:
    # the lowest one with no wrong merge (see evals/results/resolution.md).
    vocab_path: str = "data/vocab/entities.csv"

    # Graph (Handout 2, Bài 14). Building the graph calls the extraction LLM, so it only runs after
    # ingest when this is on (GRAPH_BUILD_ON_INGEST=true); scripts/build_graph.py can always rebuild it.
    graph_build_on_ingest: bool = False

    # LangGraph pipeline (Handout 2, Bài 15), retrieval_mode = "graph_hybrid".
    # RRF weight of the graph branch against the fused vector branch (weight 1).
    weight_graph: float = Field(default=1.0, ge=0.0)
    # Top rerank score (0-1, sigmoid of the reranker's logit) under which the question is rewritten
    # once; chosen with the negative questions of the golden set by evals/threshold_sweep.py.
    # 0.075 for nvidia/nemotron-3.5-rerank-8b (2026-12-07, --mode hybrid_rerank --step 0.005,
    # balanced accuracy 0.887; evals/results/nvidia.md). Its scores sit between about 0.03 and 0.2;
    # bge-reranker-v2-m3 needed 0.45 (week3.md).
    grade_threshold: float = Field(default=0.075, ge=0.0, le=1.0)
    max_rewrites: int = Field(default=1, ge=0)
    # Cosine similarity for matching an entity to the vocabulary (Bài 13, evals/run_resolution.py).
    # Depends on the embedding model: checked again for nemotron-3.5-embed-1b on 2026-12-07 (0.75-0.95
    # give the same 69/85, no wrong merge; evals/results/nvidia.md).
    resolve_threshold: float = Field(default=0.80, ge=0.0, le=1.0)

    # Answer evaluation (Handout 2, Bài 18). The judge must come from another model family than the
    # app's generator (NVIDIA Nemotron by default), because models rate their own family's text higher.
    # It uses the extraction endpoint and key unless judge_base_url is set.
    judge_model: str = "openai:minimaxai/minimax-m3.1-flash"
    judge_base_url: str | None = None

    # Semantic cache of case answers (Handout 3, Bài 22). Cosine similarity at or above which an
    # earlier answer of the same record version is reused; chosen by evals/run_cache_eval.py (cache.md).
    # Depends on the embedding model: re-run after a model change. With NVIDIA (2026-12-07,
    # cache-nvidia.md) no threshold passes either, so SEMANTIC_CACHE stays off.
    # The web app only calls the cache when SEMANTIC_CACHE=on on its side.
    semantic_cache_threshold: float = Field(default=0.99, ge=0.0, le=1.0)
    semantic_cache_ttl_hours: float = Field(default=24.0, gt=0.0)

    # Job queue (Handout 3, Bài 23). A claimed job is leased for job_lease_seconds: if its worker dies,
    # the job goes back to pending after that. Keep it above the longest graph build. A failed job is
    # retried after job_base_delay_seconds × 2^attempts (+ jitter), up to job_max_attempts, then "dead".
    job_lease_seconds: int = Field(default=900, gt=0)
    job_base_delay_seconds: float = Field(default=30.0, ge=0.0)
    job_max_attempts: int = Field(default=5, ge=1)

    # Tracing (Handout 3, Bài 24): OTLP/HTTP endpoint of the collector, e.g. http://localhost:4318
    # (Jaeger in docker-compose). Unset: no tracing, nothing is loaded.
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "case-room-rag"
    app_database_url: SecretStr | None = None
