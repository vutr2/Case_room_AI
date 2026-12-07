"""NVIDIA retrieval models: the HTTP policy, the embedder, the reranker, degraded modes, the index guard.

- Fast tests: httpx.MockTransport stands in for the API; nothing leaves the machine.
- `db` tests: the index_meta guard and the BM25 fallback on pgvector (RAG_DATABASE_URL).
- `nvidia` tests: one real call each (RAG_RUN_NVIDIA_TESTS=1 and NVIDIA_API_KEY), synthetic text only.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import httpx
import numpy as np
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool

from app.config import Settings
from app.ingest.chunking import chunk_text
from app.ingest.embeddings import DIMENSION, NvidiaEmbedder, is_rejected
from app.ingest.service import embedding_input
from app.main import create_app
from app.nvidia_api import DEFAULT_RERANK_URL, ContentRejected, ModelAPIError, backoff_seconds, post_json
from app.resources import Resources
from app.retrieval.rerank import NvidiaReranker, sigmoid
from app.retrieval.service import retrieve
from app.schemas import IngestDocument
from app.store.chunks import dense_search, ensure_schema, stored_vector
from app.store.index_meta import (
    LEGACY_EMBEDDING_MODEL,
    IndexModelMismatch,
    check_embedding_model,
    set_embedding_model,
    stored_embedding_model,
)
from scripts.reembed import embedding_text

from .fakes import FakeEmbedder, FakeReranker, FakeResources
from .helpers import TOKEN
from .test_multisource import add, pool, request  # noqa: F401 - `pool` is a fixture used below

SECRET = "SYNTHETIC-PATIENT-NOTE-7731"  # must never appear in an error or a log line

Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler) -> httpx.Client:
    """An httpx client whose every request goes to `handler`."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def no_sleep() -> tuple[list[float], Callable[[float], None]]:
    """A recorder of requested waits, and the sleep function that records instead of waiting."""
    waits: list[float] = []
    return waits, waits.append


def unit(dim: int, hot: int) -> list[float]:
    """A dim-sized unit vector with a 1 at position `hot`."""
    vector = [0.0] * dim
    vector[hot % dim] = 1.0
    return vector


# --- post_json: retries and privacy ------------------------------------------------------------


def test_a_429_is_retried_after_the_servers_retry_after_then_succeeds() -> None:
    answers = iter([httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200, json={"ok": True})])
    waits, sleep = no_sleep()

    result = post_json(client(lambda r: next(answers)), "http://x", {}, operation="embed", max_retries=3, sleep=sleep)

    assert result == {"ok": True}
    assert waits == [2.0]


def test_5xx_and_timeouts_are_retried_then_fail_with_the_last_status() -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(503)

    waits, sleep = no_sleep()
    with pytest.raises(ModelAPIError) as caught:
        post_json(client(handler), "http://x", {}, operation="rerank", max_retries=2, sleep=sleep)

    assert len(calls) == 3
    assert len(waits) == 2
    assert (caught.value.status, caught.value.attempts) == (503, 3)


def test_a_4xx_other_than_429_is_not_retried() -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(422, json={"detail": "bad"})

    with pytest.raises(ModelAPIError, match="HTTP 422 after 1 attempt"):
        post_json(client(handler), "http://x", {}, operation="embed", max_retries=3, sleep=lambda _: None)
    assert len(calls) == 1


def test_errors_and_logs_never_contain_the_text_sent_or_received(caplog: pytest.LogCaptureFixture) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"failed on {SECRET}")

    with caplog.at_level(logging.WARNING), pytest.raises(ModelAPIError) as caught:
        post_json(
            client(handler), "http://x", {"input": [SECRET]}, operation="embed", max_retries=2, sleep=lambda _: None
        )

    assert SECRET not in str(caught.value)
    assert SECRET not in caplog.text
    assert "embed" in caplog.text


def test_backoff_grows_and_is_capped() -> None:
    assert 0.5 <= backoff_seconds(1, None) <= 0.75
    assert 2.0 <= backoff_seconds(3, None) <= 3.0
    assert backoff_seconds(20, None) == 20.0
    assert backoff_seconds(1, 600.0) == 20.0


# --- NvidiaEmbedder -----------------------------------------------------------------------------


class EmbedServer:
    """Answers /embeddings like the API, rows in REVERSE order (the index field says where they go)."""

    def __init__(self, dim: int = DIMENSION) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.dim = dim

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        rows = [
            {"index": i, "embedding": [2.0 * x for x in unit(self.dim, len(t))]} for i, t in enumerate(body["input"])
        ]
        return httpx.Response(200, json={"data": list(reversed(rows))})


def test_passages_and_queries_use_their_input_type_and_the_store_dimension() -> None:
    server = EmbedServer()
    embedder = NvidiaEmbedder("nvidia/nemotron-3.5-embed-1b", client(server), "http://nim/v1/embeddings")

    embedder.embed_documents(["a passage"])
    embedder.embed_query("a question")

    first, second = server.bodies
    assert first["input_type"] == "passage" and second["input_type"] == "query"
    assert first["model"] == "nvidia/nemotron-3.5-embed-1b"
    assert first["dimensions"] == DIMENSION == embedder.dim
    assert first["truncate"] == "END"


def test_batches_keep_the_input_order_and_rows_are_unit_float32() -> None:
    server = EmbedServer()
    embedder = NvidiaEmbedder("m", client(server), "http://nim", batch_size=2)
    texts = ["a", "bb", "ccc", "dddd", "eeeee"]

    vectors = embedder.embed_documents(texts)

    assert [len(body["input"]) for body in server.bodies] == [2, 2, 1]
    assert vectors.shape == (5, DIMENSION) and vectors.dtype == np.float32
    assert [int(np.argmax(row)) for row in vectors] == [len(t) for t in texts]
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)


def test_no_texts_means_no_call() -> None:
    server = EmbedServer()
    assert NvidiaEmbedder("m", client(server), "http://nim").embed_documents([]).shape == (0, DIMENSION)
    assert server.bodies == []


def test_vectors_of_another_size_are_refused() -> None:
    embedder = NvidiaEmbedder("m", client(EmbedServer(dim=2048)), "http://nim")
    with pytest.raises(ModelAPIError, match="shape"):
        embedder.embed_query("q")


def test_a_missing_row_is_refused() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": unit(DIMENSION, 0)}]})

    with pytest.raises(ModelAPIError):
        NvidiaEmbedder("m", client(handler), "http://nim").embed_documents(["a", "b"])


# --- Content safety screening (the hosted API refuses some medical text) ------------------------

REFUSAL = {"error": {"message": "input rejected by content safety screening"}}


def screening_server(refused_word: str, calls: list[list[str]]) -> Handler:
    """An /embeddings server that refuses (422) any batch containing `refused_word`."""

    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        calls.append(texts)
        if any(refused_word in text for text in texts):
            return httpx.Response(422, json=REFUSAL)
        return httpx.Response(
            200, json={"data": [{"index": i, "embedding": unit(DIMENSION, i)} for i in range(len(texts))]}
        )

    return handler


def test_a_content_refusal_is_not_retried() -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(422, json=REFUSAL)

    with pytest.raises(ContentRejected):
        post_json(client(handler), "http://x", {}, operation="embed", max_retries=3, sleep=lambda _: None)
    assert len(calls) == 1


def test_one_refused_passage_does_not_fail_its_batch(caplog: pytest.LogCaptureFixture) -> None:
    calls: list[list[str]] = []
    embedder = NvidiaEmbedder("m", client(screening_server("REFUSE", calls)), "http://nim", batch_size=8)

    with caplog.at_level(logging.WARNING):
        vectors = embedder.embed_documents(["ok one", "REFUSE this", "ok two"])

    assert [len(batch) for batch in calls] == [3, 1, 1, 1]  # the batch, then one text at a time
    assert [is_rejected(row) for row in vectors] == [False, True, False]
    assert np.allclose(np.linalg.norm(vectors[[0, 2]], axis=1), 1.0)
    assert "1 of 3 passage(s) refused" in caplog.text
    assert "REFUSE" not in caplog.text


def test_a_refused_query_raises_so_retrieval_falls_back_to_bm25() -> None:
    embedder = NvidiaEmbedder("m", client(screening_server("REFUSE", [])), "http://nim")
    with pytest.raises(ContentRejected):
        embedder.embed_query("REFUSE this question")


@pytest.mark.db
def test_a_refused_passage_is_stored_without_a_vector_and_found_by_bm25_only(
    pool: ConnectionPool,  # noqa: F811 - the imported fixture
) -> None:
    refused = np.full(DIMENSION, np.nan, dtype=np.float32)
    with pool.connection() as conn:
        add(conn, kind="literature", organization_id=None, case_room_id=None, source_id="lit", text="osimertinib CNS")
        conn.execute("UPDATE chunks SET embedding = NULL WHERE source_id = 'lit'")
        assert stored_vector(refused) is None
        hits = dense_search(conn, "org-a", "case-1", unit_vector(0), 10, "section", ["literature"])
    res = FakeResources(settings(retrieval_mode="hybrid"), pool=pool, reranker=FakeReranker())

    passages = retrieve(request(["literature"], query="osimertinib CNS"), res).passages

    assert hits == []
    assert [p.source_id for p in passages] == ["lit"]


def unit_vector(hot: int) -> np.ndarray:
    """A float32 unit vector of DIMENSION numbers."""
    return np.asarray(unit(DIMENSION, hot), dtype=np.float32)


# --- NvidiaReranker -----------------------------------------------------------------------------


def test_scores_come_back_in_input_order_as_probabilities() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        # Sorted by relevance, like the API: passage 1 first.
        return httpx.Response(200, json={"rankings": [{"index": 1, "logit": 3.0}, {"index": 0, "logit": -1.0}]})

    reranker = NvidiaReranker("nvidia/nemotron-3.5-rerank-8b", client(handler), DEFAULT_RERANK_URL)
    scores = reranker.score("question", ["unrelated", "answer"])

    assert scores == pytest.approx([sigmoid(-1.0), sigmoid(3.0)])
    assert str(seen[0].url) == "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-8b/reranking"
    body = json.loads(seen[0].content)
    assert body["query"] == {"text": "question"}
    assert body["passages"] == [{"text": "unrelated"}, {"text": "answer"}]


def test_rerank_batches_and_empty_input() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        passages = json.loads(request.content)["passages"]
        sizes.append(len(passages))
        return httpx.Response(200, json={"rankings": [{"index": i, "logit": 0.0} for i in range(len(passages))]})

    reranker = NvidiaReranker("m", client(handler), "http://nim/v1/ranking", batch_size=2)
    assert reranker.score("q", []) == []
    assert reranker.score("q", ["a", "b", "c"]) == pytest.approx([0.5, 0.5, 0.5])
    assert sizes == [2, 1]


def test_a_missing_rerank_score_is_refused() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"rankings": [{"index": 0, "logit": 1.0}]})

    with pytest.raises(ModelAPIError, match="expected 2"):
        NvidiaReranker("m", client(handler), "http://nim").score("q", ["a", "b"])


def test_sigmoid_is_stable_at_the_extremes() -> None:
    assert sigmoid(-1000.0) == 0.0
    assert sigmoid(1000.0) == 1.0
    assert sigmoid(0.0) == 0.5


# --- Degraded modes (no database) ---------------------------------------------------------------


class DownEmbedder(FakeEmbedder):
    """The embedding API after its retries: every call fails."""

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        raise ModelAPIError("embed", 503, 4)

    def embed_query(self, text: str) -> np.ndarray:
        raise ModelAPIError("embed", 503, 4)


class DownReranker(FakeReranker):
    """The rerank API after its retries: every call fails."""

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        raise ModelAPIError("rerank", None, 4)


def settings(**overrides: Any) -> Settings:
    """Settings without the .env file."""
    return Settings(_env_file=None, rag_service_token=TOKEN, **overrides)


AUTH = {"Authorization": f"Bearer {TOKEN}"}
SCOPE = {
    "organizationId": "org-a",
    "caseRoomId": "case-1",
    "recordVersion": "v1",
    "promptVersion": "p1",
    "model": "m",
    "question": SECRET,
}


def test_a_cache_lookup_without_the_embedding_api_is_a_miss(caplog: pytest.LogCaptureFixture) -> None:
    api = TestClient(create_app(settings(), resources=FakeResources(settings(), embedder=DownEmbedder())))

    with caplog.at_level(logging.WARNING):
        response = api.post("/v1/semantic-cache/lookup", json=SCOPE, headers=AUTH)

    assert response.status_code == 200
    assert response.json()["hit"] is False
    assert SECRET not in caplog.text


def test_a_cache_store_without_the_embedding_api_stores_nothing_and_answers_204() -> None:
    api = TestClient(create_app(settings(), resources=FakeResources(settings(), embedder=DownEmbedder())))

    response = api.post("/v1/semantic-cache/store", json=SCOPE | {"answer": {"text": "x"}}, headers=AUTH)

    assert response.status_code == 204


def test_ingest_without_the_embedding_api_answers_503_with_retry_after() -> None:
    api = TestClient(create_app(settings(), resources=FakeResources(settings(), embedder=DownEmbedder())))
    body = {
        "organizationId": "org-a",
        "caseRoomId": "case-1",
        "document": {
            "id": "d",
            "title": "Echo",
            "type": "ECHO",
            "date": "2026-01-01",
            "language": "en",
            "text": SECRET,
        },
    }

    response = api.post("/v1/ingest", json=body, headers=AUTH)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "30"
    assert SECRET not in response.text


# --- Degraded retrieval (database) --------------------------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize("mode", ["dense", "hybrid", "hybrid_rerank"])
def test_retrieval_falls_back_to_bm25_when_the_embedding_api_is_down(
    pool: ConnectionPool,  # noqa: F811 - the imported fixture
    mode: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pool.connection() as conn:
        add(conn, source_id="echo", text="LVEF 62 percent on echocardiography")
        add(conn, source_id="other", text="unrelated colonoscopy note", part=2)
    res = FakeResources(settings(retrieval_mode=mode), pool=pool, embedder=DownEmbedder(), reranker=FakeReranker())

    with caplog.at_level(logging.WARNING):
        passages = retrieve(request(["document"], query="LVEF echocardiography"), res).passages

    assert passages and passages[0].source_id == "echo"
    assert "dense search skipped" in caplog.text
    assert "LVEF" not in caplog.text


@pytest.mark.db
def test_retrieval_keeps_the_fused_order_when_the_rerank_api_is_down(
    pool: ConnectionPool,  # noqa: F811 - the imported fixture
) -> None:
    with pool.connection() as conn:
        add(conn, source_id="echo", text="LVEF 62 percent")
    res = FakeResources(settings(retrieval_mode="hybrid_rerank"), pool=pool, reranker=DownReranker())

    passages = retrieve(request(["document"], query="LVEF 62 percent"), res).passages

    assert [p.source_id for p in passages] == ["echo"]
    assert passages[0].score < 0.1  # an RRF score, not a rerank probability


# --- index_meta: vectors of two models never mix -------------------------------------------------


@pytest.fixture
def meta_conn(conn: psycopg.Connection) -> psycopg.Connection:
    """The test schema with every table of the service (chunks, index_meta, ...)."""
    ensure_schema(conn)
    return conn


@pytest.mark.db
def test_an_empty_index_records_the_configured_model(meta_conn: psycopg.Connection) -> None:
    check_embedding_model(meta_conn, "nvidia/new")
    assert stored_embedding_model(meta_conn) == "nvidia/new"
    check_embedding_model(meta_conn, "nvidia/new")  # the same model again is fine


@pytest.mark.db
def test_an_unrecorded_index_with_vectors_is_legacy_bge(
    meta_conn: psycopg.Connection,
) -> None:
    add(meta_conn, text="old vector")

    with pytest.raises(IndexModelMismatch, match="scripts.reembed"):
        check_embedding_model(meta_conn, "nvidia/new")
    assert stored_embedding_model(meta_conn) == LEGACY_EMBEDDING_MODEL


@pytest.mark.db
def test_a_recorded_model_is_compared_and_can_be_moved(meta_conn: psycopg.Connection) -> None:
    set_embedding_model(meta_conn, "nvidia/a")
    with pytest.raises(IndexModelMismatch):
        check_embedding_model(meta_conn, "nvidia/b")
    set_embedding_model(meta_conn, "nvidia/b")
    check_embedding_model(meta_conn, "nvidia/b")


@pytest.mark.db
def test_the_service_pool_refuses_to_open_on_a_mismatch(db_url: str, db_schema: str) -> None:
    url = make_conninfo(db_url, options=f"-c search_path={db_schema},public")
    first = Resources(settings(rag_database_url=url, embedding_model="nvidia/a"))
    first.pool()
    first.close()

    second = Resources(settings(rag_database_url=url, embedding_model="nvidia/b"))
    with pytest.raises(IndexModelMismatch):
        second.pool()
    assert second._pool is None


# --- scripts/reembed.py embeds what ingestion embeds ---------------------------------------------


def test_reembed_builds_the_same_input_as_ingestion() -> None:
    document = IngestDocument(
        id="d", title="  Echo\r\nreport ", type="ECHO", date=dt.date(2026, 1, 1), language="en", text="LVEF 62%."
    )
    chunk = chunk_text(document.text, "section", 1000)[0]
    # The stored title is the raw document title (store/chunks.py); reembed normalizes it again.
    assert embedding_text(document.title, chunk.text) == embedding_input(document, chunk)


# --- Real API (opt-in) ----------------------------------------------------------------------------


@pytest.fixture
def real() -> Iterator[Resources]:
    """Resources on the real API, configured from the environment's NVIDIA_API_KEY."""
    res = Resources(settings(nvidia_api_key=os.environ["NVIDIA_API_KEY"]))
    yield res
    res.close()


@pytest.mark.nvidia
def test_real_embeddings_put_a_question_closest_to_its_answer(real: Resources) -> None:
    embedder = real.embedder()
    passages = embedder.embed_documents(
        ["Echocardiography: LVEF 62%, no wall motion abnormality.", "Colonoscopy normal."]
    )
    question = embedder.embed_query("What is the ejection fraction?")
    assert passages.shape == (2, DIMENSION)
    assert math.isclose(float(np.linalg.norm(question)), 1.0, rel_tol=1e-4)
    assert float(passages[0] @ question) > float(passages[1] @ question)


@pytest.mark.nvidia
def test_real_rerank_scores_the_answer_higher(real: Resources) -> None:
    relevant, unrelated = real.reranker().score(
        "What is the ejection fraction?", ["Echocardiography: LVEF 62%.", "The colonoscopy was normal."]
    )
    assert 0.0 <= unrelated < relevant <= 1.0
