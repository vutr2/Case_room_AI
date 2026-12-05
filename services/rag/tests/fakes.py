"""Test doubles that stand in for the real models, so tests run fast and offline."""

import hashlib
from collections.abc import Sequence

import numpy as np
from neo4j import Driver
from psycopg_pool import ConnectionPool

from app.config import Settings
from app.graph.fake_extractor import FakeExtractor
from app.graph.resolve import Vocab
from app.resources import Resources
from app.text import tokenize

DIM = 1024


def fake_embed(texts: Sequence[str], dim: int = DIM) -> np.ndarray:
    """One unit-length vector per text, shape (len(texts), dim).

    Deterministic: the same text always gives the same vector, in every run.
    The seed comes from sha256, not hash(): Python salts hash() per process.
    """
    vectors = np.empty((len(texts), dim), dtype=np.float32)
    for i, text in enumerate(texts):
        seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
        v = np.random.default_rng(seed).standard_normal(dim)
        vectors[i] = v / np.linalg.norm(v)
    return vectors


class FakeEmbedder:
    """An Embedder (app.ingest.embeddings) that uses fake_embed and records every call."""

    dim = DIM

    def __init__(self) -> None:
        """Start with no recorded call."""
        self.calls: list[list[str]] = []

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        """Record the call and return fake_embed's unit vectors."""
        self.calls.append(list(texts))
        return fake_embed(texts)

    def embed_query(self, text: str) -> np.ndarray:
        """One vector: the first row of embed_documents([text])."""
        vector: np.ndarray = self.embed_documents([text])[0]
        return vector


class FakeReranker:
    """A Reranker (app.retrieval.rerank) that scores by word overlap, and records every call.

    The score is the Jaccard index of the two token sets: |shared words| / |all words|.
    It lies in [0, 1] like the real reranker's, and is 1 only when both use the same words.
    """

    def __init__(self) -> None:
        """Start with no recorded call."""
        self.calls: list[tuple[str, list[str]]] = []

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        """Record the call and return the Jaccard overlap of query and text words, in [0, 1]."""
        self.calls.append((query, list(texts)))
        query_words = set(tokenize(query))
        scores = []
        for text in texts:
            words = set(tokenize(text))
            union = query_words | words
            scores.append(len(query_words & words) / len(union) if union else 0.0)
        return scores


class FakeResources(Resources):
    """Stands in for app.resources.Resources: real settings and pool, fake embedder.

    Pass `pool=None` for tests that must not touch the database: calling pool() then fails.
    Pass a `reranker` for retrieval tests; without one, calling reranker() fails, because
    ingestion must never load it. knowledge_index() is the real one, built from the pool.
    """

    def __init__(
        self,
        settings: Settings,
        pool: ConnectionPool | None = None,
        embedder: FakeEmbedder | None = None,
        reranker: FakeReranker | None = None,
        extractor: FakeExtractor | None = None,
        graph_driver: Driver | None = None,
        vocab: Vocab | None = None,
    ) -> None:
        """Real settings and pool, fakes for the models; each optional fake replaces one getter."""
        super().__init__(settings)  # stores settings (read through the `settings` property) and the locks
        self._pool = pool
        self._fake_embedder = embedder or FakeEmbedder()
        self._fake_reranker = reranker
        self._fake_extractor = extractor
        self._fake_graph_driver = graph_driver
        self._fake_vocab = vocab

    def pool(self) -> ConnectionPool:
        """The pool the test passed; asking for it without one is a test bug."""
        if self._pool is None:
            raise AssertionError("this test must not use the database")
        return self._pool

    def embedder(self) -> FakeEmbedder:
        """The fake embedder (a FakeEmbedder unless the test passed another)."""
        return self._fake_embedder

    def reranker(self) -> FakeReranker:
        """The reranker the test passed; ingestion code must never ask for one."""
        if self._fake_reranker is None:
            raise AssertionError("ingestion must not load the reranker")
        return self._fake_reranker

    def extractor(self) -> FakeExtractor:
        """The extractor the test passed; extraction tests must pass one."""
        if self._fake_extractor is None:
            raise AssertionError("pass an extractor= to FakeResources for extraction tests")
        return self._fake_extractor

    def graph_enabled(self) -> bool:
        """The graph is on only when a test passes a driver, whatever NEO4J_URI the environment holds."""
        return self._fake_graph_driver is not None

    def graph_driver(self) -> Driver:
        """The driver the test passed; asking for it without one is a test bug."""
        if self._fake_graph_driver is None:
            raise AssertionError("pass a graph_driver= to FakeResources for graph tests")
        return self._fake_graph_driver

    def vocab(self) -> Vocab:
        """The vocabulary the test passed, else the real data/vocab/entities.csv embedded with the fake."""
        if self._fake_vocab is not None:
            return self._fake_vocab
        return super().vocab()

    def close(self) -> None:
        """Nothing to close: the test owns the pool it passed."""
        pass
