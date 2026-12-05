from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

from .config import Settings
from .store.chunks import ensure_schema, knowledge_version, list_knowledge_chunks

if TYPE_CHECKING:
    from langchain_core.runnables import Runnable
    from langgraph.graph.state import CompiledStateGraph
    from neo4j import Driver

    from .graph.extract import ExtractInput
    from .graph.ontology import Extraction
    from .graph.resolve import Vocab
    from .graph.state import RetrievalState
    from .ingest.embeddings import Embedder
    from .retrieval.knowledge_index import KnowledgeIndex
    from .retrieval.rerank import Reranker


# services/rag: relative paths in settings (vocab_path) are read from here, whatever the cwd.
RAG_DIR = Path(__file__).resolve().parent.parent


class Resources:
    """The expensive, shared things the service needs: the database pool and the models.

    One instance lives for the whole server (app.state.resources) and is shared by every
    request. Each resource is created lazily, the first time someone asks for it, so
    starting the server or running a test does not load a 2 GB model nobody uses.

    FastAPI runs requests on several threads at once, so each getter uses
    double-checked locking: two threads asking at the same moment still get one pool
    and one model, never two.
    """

    def __init__(self, settings: Settings) -> None:
        """Store the settings only; nothing is connected or loaded yet.

        `_lock` is one lock shared by pool(), embedder() and reranker(). Only one
        thread at a time may be creating a resource.
        """
        self._settings = settings
        self._pool: ConnectionPool | None = None
        self._embedder: Embedder | None = None
        self._reranker: Reranker | None = None
        self._lock = threading.Lock()
        # The knowledge BM25 index has its own lock: rebuilding it must not block a model load.
        self._extractor: Runnable[ExtractInput, Extraction] | None = None
        self._graph_driver: Driver | None = None
        self._vocab: Vocab | None = None
        self._pipeline: CompiledStateGraph[RetrievalState, None, RetrievalState, RetrievalState] | None = None
        self._knowledge_index: KnowledgeIndex | None = None
        self._knowledge_checked_at = 0.0
        self._knowledge_lock = threading.Lock()

    @property
    def settings(self) -> Settings:
        """The settings this service was started with (read-only)."""
        return self._settings

    def pool(self) -> ConnectionPool:
        """Return the Postgres connection pool, creating it on the first call.

        On the first call it:
        1. reads RAG_DATABASE_URL (RuntimeError if it is missing);
        2. opens a pool of 1-5 connections, each set up by register_vector so numpy
           arrays can be sent to and read from `vector` columns;
        3. borrows one connection and runs ensure_schema, so the chunks table exists
           even for scripts that never run the FastAPI lifespan;
        4. only then saves the pool in self._pool.

        Step 4 comes last on purpose: if ensure_schema fails, no broken pool is kept,
        and the next call tries again from scratch.

        Double-checked locking:
        - the first `is None` check (no lock) makes later calls fast;
        - the second check (inside the lock) stops a thread that waited at the lock
          from building a second pool after the first thread already built one.

        Borrow a connection with `with resources.pool().connection() as conn:`.
        Never close the pool yourself; close() does that when the server stops.
        """
        if self._pool is None:
            with self._lock:
                if self._pool is None:
                    url = self._settings.rag_database_url
                    if url is None:
                        raise RuntimeError("Miss RAG_DATABASE_URL in ENV")
                    conninfo = url.get_secret_value()
                    pool_tmp = ConnectionPool(conninfo, min_size=1, max_size=5, configure=register_vector)

                    with pool_tmp.connection() as conn:
                        ensure_schema(conn)

                    self._pool = pool_tmp

        return self._pool

    def embedder(self) -> Embedder:
        """Return the embedding model (bge-m3), loading it on the first call.

        Loading takes seconds and about 2.3 GB of memory, so it happens once and the
        same object is reused by every request. The lock makes sure two requests
        arriving together do not load the model twice.

        The import is inside the method because importing sentence_transformers
        (and torch) is slow; code that never embeds never pays for it.
        """
        if self._embedder is None:
            with self._lock:
                if self._embedder is None:
                    from .ingest.embeddings import SentenceTransformerEmbedder

                    self._embedder = SentenceTransformerEmbedder(
                        self.settings.embedding_model, self.settings.model_device
                    )
        return self._embedder

    def reranker(self) -> Reranker:
        """Return the cross-encoder reranker (bge-reranker-v2-m3), loading it on the first call.

        Same pattern as embedder(): lazy, created once, guarded by the lock.
        Only retrieval uses it (Handout 1, Bài 8); ingestion never loads it.
        """
        if self._reranker is None:
            with self._lock:
                if self._reranker is None:
                    from .retrieval.rerank import CrossEncoderReranker

                    self._reranker = CrossEncoderReranker(self.settings.reranker_model, self.settings.model_device)

        return self._reranker

    def extractor(self) -> Runnable[ExtractInput, Extraction]:
        """Return the entity extractor (Bài 12), built on the first call from settings.extraction_model.

        Same pattern as embedder(): lazy, created once, guarded by the lock. The import is inside
        the method so code that never extracts never loads LangChain's provider packages.
        Tests override this method (FakeResources) to return a FakeExtractor.
        """
        if self._extractor is None:
            with self._lock:
                if self._extractor is None:
                    from .graph.extract import build_extractor

                    settings = self._settings
                    key = settings.extraction_api_key
                    # A "local:" student (Bài 28) runs on its own server, not on the provider's endpoint.
                    local = settings.extraction_model.startswith("local:")
                    self._extractor = build_extractor(
                        settings.extraction_model,
                        base_url=settings.local_llm_url if local else settings.extraction_base_url,
                        api_key=None if key is None else key.get_secret_value(),
                        timeout=settings.extraction_timeout_seconds,
                        max_retries=settings.extraction_max_retries,
                    )
        return self._extractor

    def graph_enabled(self) -> bool:
        """True when Neo4j is configured, so callers can skip graph work instead of failing."""
        return self._settings.neo4j_uri is not None and self._settings.neo4j_password is not None

    def graph_driver(self) -> Driver:
        """Return the Neo4j driver (Bài 14), created on the first call; RuntimeError without NEO4J_URI.

        The import is inside the method, like sentence_transformers in embedder(): code and tests
        that never touch the graph never load the driver. The graph schema (constraints, indexes)
        is ensured before the driver is kept, as pool() does with ensure_schema.
        """
        if self._graph_driver is None:
            with self._lock:
                if self._graph_driver is None:
                    from neo4j import GraphDatabase

                    from .store.graph import ensure_graph_schema

                    settings = self._settings
                    if settings.neo4j_uri is None or settings.neo4j_password is None:
                        raise RuntimeError("Missing NEO4J_URI or NEO4J_PASSWORD in ENV")
                    driver = GraphDatabase.driver(
                        settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password.get_secret_value())
                    )
                    ensure_graph_schema(driver)
                    self._graph_driver = driver
        return self._graph_driver

    def vocab(self) -> Vocab:
        """Return the entity vocabulary (Bài 13), loaded on the first call and embedded with embedder().

        The embedder is fetched BEFORE taking the lock: embedder() takes the same lock, and a
        threading.Lock cannot be taken twice by one thread.
        """
        if self._vocab is None:
            embedder = self.embedder()
            with self._lock:
                if self._vocab is None:
                    from .graph.resolve import Vocab

                    path = Path(self._settings.vocab_path)
                    if not path.is_absolute():
                        path = RAG_DIR / path
                    self._vocab = Vocab.load(path, embedder)
        return self._vocab

    def pipeline(self) -> CompiledStateGraph[RetrievalState, None, RetrievalState, RetrievalState]:
        """Return the compiled LangGraph retrieval pipeline (Bài 15), built once.

        A compiled graph keeps no state between invoke() calls, so one instance serves every
        request. It is built for this Resources object: its nodes call this object's pool,
        models and graph driver.
        """
        if self._pipeline is None:
            with self._lock:
                if self._pipeline is None:
                    from .graph.pipeline import build_pipeline

                    self._pipeline = build_pipeline(self)
        return self._pipeline

    def knowledge_index(self) -> KnowledgeIndex:
        """Return the in-memory BM25 index of the knowledge library, rebuilt when the library changes.

        - Within knowledge_check_seconds of the last check, the held index is returned without
          asking the database, so most requests cost nothing.
        - Otherwise knowledge_version() is read. Same version: keep the index.
        - Different version (or another chunk strategy, or no index yet): take the lock, check
          again (another thread may have rebuilt it while this one waited), then rebuild from
          list_knowledge_chunks() and swap it in. Requests already searching the old index
          finish with it: the swap replaces the reference, it never changes an index in place.
        """
        strategy = self._settings.chunk_strategy
        held = self._knowledge_index
        fresh = time.monotonic() - self._knowledge_checked_at < self._settings.knowledge_check_seconds
        if held is not None and held.strategy == strategy and fresh:
            return held

        with self.pool().connection() as conn:
            version = knowledge_version(conn, strategy)
        if held is not None and held.strategy == strategy and held.version == version:
            self._knowledge_checked_at = time.monotonic()
            return held

        with self._knowledge_lock:
            held = self._knowledge_index
            if held is None or held.strategy != strategy or held.version != version:
                from .retrieval.knowledge_index import KnowledgeIndex

                with self.pool().connection() as conn, conn.transaction():
                    # One REPEATABLE READ snapshot for both reads, so the rows match the version
                    # (under the default READ COMMITTED each statement sees a newer snapshot).
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    version = knowledge_version(conn, strategy)
                    rows = list_knowledge_chunks(conn, strategy)
                held = KnowledgeIndex.build(rows, version, strategy)
                self._knowledge_index = held
            self._knowledge_checked_at = time.monotonic()
            return held

    def with_settings(self, settings: Settings) -> Resources:
        """A copy that uses `settings` but shares this object's pool and loaded models.

        For the evals, which run the same questions under several retrieval modes:
        each mode needs its own settings, but loading bge-m3 and the reranker once is
        enough. Load what you need on this object first (pool(), embedder(),
        reranker()); a model the copy loads later is not shared back.

        Only settings that pick a retrieval behaviour may differ. A different database
        or model would silently use the shared ones, so it is refused.
        Close only the original: the copy shares its pool.
        """
        for name in ("rag_database_url", "embedding_model", "reranker_model", "model_device"):
            if getattr(settings, name) != getattr(self._settings, name):
                raise ValueError(f"with_settings cannot change {name}: the copy shares the loaded one")
        copy = Resources(settings)
        copy._pool, copy._embedder, copy._reranker = self._pool, self._embedder, self._reranker
        copy._extractor, copy._graph_driver, copy._vocab = self._extractor, self._graph_driver, self._vocab
        copy._lock = self._lock
        return copy

    def close(self) -> None:
        """Close the database pool and the Neo4j driver, if they were opened. Called when the server stops.

        Setting them back to None means a later pool() or graph_driver() call opens a fresh one.
        The models need no closing; they are freed with the process.
        """
        if self._pool is not None:
            self._pool.close()
        self._pool = None
        if self._graph_driver is not None:
            self._graph_driver.close()
        self._graph_driver = None
