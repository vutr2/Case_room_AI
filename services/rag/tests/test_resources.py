"""Resources: lazy, thread-safe creation of the pool and the models (Handout 1, Bài 0).

Most tests replace psycopg.connect, ConnectionPool, ensure_schema, the model guard and the embedder
class with fakes, so they need neither Postgres nor a real model. The tests marked `db` open a real
pool.
"""

import threading
import time
import uuid
from collections.abc import Callable
from typing import Any, Literal

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

import app.ingest.embeddings as embeddings_module
import app.resources as resources_module
from app.config import Settings
from app.resources import Resources

from .helpers import TOKEN

THREADS = 8


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {"rag_service_token": TOKEN, "rag_database_url": "postgresql://fake/fake"}
    values.update(overrides)
    return Settings(_env_file=None, **values)


class SlowFakePool:
    """Stands in for psycopg_pool.ConnectionPool and counts how many were created.

    The constructor sleeps, so other threads have time to reach `if self._pool is None`
    while the first one is still building: without a lock, they all build one too.
    """

    created: list["SlowFakePool"] = []
    guard = threading.Lock()  # Only protects `created` inside the fake itself.

    def __init__(self, conninfo: str, **kwargs: Any) -> None:
        time.sleep(0.05)
        self.conninfo = conninfo
        self.kwargs = kwargs
        self.closed = False
        with SlowFakePool.guard:
            SlowFakePool.created.append(self)

    def connection(self) -> "_Borrowed":
        return _Borrowed(self)

    def close(self) -> None:
        self.closed = True


class _Borrowed:
    """What SlowFakePool.connection() returns: a context manager that hands out the pool itself."""

    def __init__(self, pool: SlowFakePool) -> None:
        self.pool = pool

    def __enter__(self) -> SlowFakePool:
        return self.pool

    def __exit__(self, *exc: object) -> Literal[False]:
        return False


class FakeConnection:
    """Stands in for the plain psycopg connection that pool() opens for ensure_schema."""

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        return False


@pytest.fixture
def fake_pool(monkeypatch: pytest.MonkeyPatch) -> list[SlowFakePool]:
    """Replace connect, ConnectionPool and ensure_schema inside app.resources; returns the created pools."""
    SlowFakePool.created = []
    monkeypatch.setattr(resources_module.psycopg, "connect", lambda conninfo: FakeConnection())
    monkeypatch.setattr(resources_module, "ConnectionPool", SlowFakePool)
    monkeypatch.setattr(resources_module, "ensure_schema", lambda conn: None)
    monkeypatch.setattr(resources_module, "check_embedding_model", lambda conn, model: None)
    return SlowFakePool.created


def call_from_threads(fn: Callable[[], object], count: int = THREADS) -> list[object]:
    """Call fn() from `count` threads released at the same instant; return every result."""
    barrier = threading.Barrier(count)
    results: list[object] = [None] * count
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        barrier.wait()
        try:
            results[index] = fn()
        except BaseException as error:  # noqa: BLE001 - re-raised in the main thread below.
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    if errors:
        raise errors[0]
    return results


# --- pool() -----------------------------------------------------------------


def test_pool_is_not_created_until_first_use(fake_pool: list[SlowFakePool]) -> None:
    Resources(make_settings())

    assert fake_pool == []


def test_pool_is_created_once_and_reused(fake_pool: list[SlowFakePool]) -> None:
    resources = Resources(make_settings())

    first = resources.pool()
    second = resources.pool()

    assert first is second
    assert len(fake_pool) == 1


def test_pool_uses_the_database_url_and_registers_vector(fake_pool: list[SlowFakePool]) -> None:
    Resources(make_settings(rag_database_url="postgresql://u:p@db:5433/rag")).pool()

    (pool,) = fake_pool
    assert pool.conninfo == "postgresql://u:p@db:5433/rag"
    assert pool.kwargs["configure"] is resources_module.register_vector


def test_threads_calling_pool_together_create_exactly_one_pool(fake_pool: list[SlowFakePool]) -> None:
    resources = Resources(make_settings())

    results = call_from_threads(resources.pool)

    assert len(fake_pool) == 1, f"{len(fake_pool)} pools were created; the lock is missing or misplaced"
    assert all(result is fake_pool[0] for result in results)


def test_pool_runs_ensure_schema_once_even_with_many_threads(
    fake_pool: list[SlowFakePool], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(resources_module, "ensure_schema", calls.append)
    resources = Resources(make_settings())

    call_from_threads(resources.pool)
    resources.pool()

    # Once, on the plain connection opened before the pool (see the db test of a new database).
    assert len(calls) == 1
    assert isinstance(calls[0], FakeConnection)


def test_pool_without_database_url_raises(fake_pool: list[SlowFakePool]) -> None:
    resources = Resources(make_settings(rag_database_url=None))

    with pytest.raises(RuntimeError, match="RAG_DATABASE_URL"):
        resources.pool()
    assert fake_pool == []


def test_pool_is_not_kept_when_ensure_schema_fails(
    fake_pool: list[SlowFakePool], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_schema(conn: psycopg.Connection) -> None:
        raise psycopg.OperationalError("database is down")

    monkeypatch.setattr(resources_module, "ensure_schema", broken_schema)
    resources = Resources(make_settings())

    with pytest.raises(psycopg.OperationalError):
        resources.pool()
    assert fake_pool == []  # the schema comes first: no pool was even opened

    # Nothing half-made is cached: the next call tries again from scratch.
    monkeypatch.setattr(resources_module, "ensure_schema", lambda conn: None)
    monkeypatch.setattr(resources_module, "check_embedding_model", lambda conn, model: None)
    pool: object = resources.pool()  # a SlowFakePool at runtime, typed as ConnectionPool
    assert pool is fake_pool[0]


def test_a_failed_pool_does_not_leave_the_lock_held(fake_pool: list[SlowFakePool]) -> None:
    resources = Resources(make_settings(rag_database_url=None))

    with pytest.raises(RuntimeError):
        resources.pool()

    # `with self._lock:` releases the lock even when the block raises.
    assert resources._lock.acquire(timeout=1)
    resources._lock.release()


def test_close_closes_the_pool_and_allows_a_new_one(fake_pool: list[SlowFakePool]) -> None:
    resources = Resources(make_settings())
    first = resources.pool()

    resources.close()

    assert first.closed
    assert resources.pool() is not first
    assert len(fake_pool) == 2


def test_close_without_a_pool_does_nothing(fake_pool: list[SlowFakePool]) -> None:
    Resources(make_settings()).close()

    assert fake_pool == []


# --- embedder() -------------------------------------------------------------


class SlowFakeEmbedder:
    """Stands in for NvidiaEmbedder: building takes time, so threads overlap like real requests."""

    created: list["SlowFakeEmbedder"] = []
    guard = threading.Lock()

    def __init__(self, model: str, client: object, url: str, **options: object) -> None:
        time.sleep(0.05)
        self.model, self.client, self.url, self.options = model, client, url, options
        with SlowFakeEmbedder.guard:
            SlowFakeEmbedder.created.append(self)


@pytest.fixture
def fake_embedder_class(monkeypatch: pytest.MonkeyPatch) -> list[SlowFakeEmbedder]:
    SlowFakeEmbedder.created = []
    monkeypatch.setattr(embeddings_module, "NvidiaEmbedder", SlowFakeEmbedder)
    return SlowFakeEmbedder.created


def test_embedder_is_created_once_with_the_configured_model(fake_embedder_class: list[SlowFakeEmbedder]) -> None:
    resources = Resources(
        make_settings(embedding_model="some/model", nvidia_api_key="k" * 20, nvidia_embed_batch=8, nvidia_max_retries=1)
    )

    first = resources.embedder()

    assert resources.embedder() is first
    assert isinstance(first, SlowFakeEmbedder)
    assert (first.model, first.url) == ("some/model", "https://integrate.api.nvidia.com/v1/embeddings")
    assert first.options == {"batch_size": 8, "max_retries": 1}
    assert len(fake_embedder_class) == 1
    resources.close()


def test_threads_calling_embedder_together_build_it_once(fake_embedder_class: list[SlowFakeEmbedder]) -> None:
    resources = Resources(make_settings(nvidia_api_key="k" * 20))

    results = call_from_threads(resources.embedder)

    assert len(fake_embedder_class) == 1, (
        f"the embedder was built {len(fake_embedder_class)} times; the lock is missing or misplaced"
    )
    assert all(result is fake_embedder_class[0] for result in results)
    resources.close()


def test_the_embedder_and_reranker_share_one_http_client_with_the_key() -> None:
    resources = Resources(make_settings(nvidia_api_key="secret-key-for-tests"))
    try:
        embedder, reranker = resources.embedder(), resources.reranker()
        assert embedder._client is reranker._client  # type: ignore[attr-defined]
        assert embedder._client.headers["Authorization"] == "Bearer secret-key-for-tests"  # type: ignore[attr-defined]
    finally:
        resources.close()


def test_the_hosted_api_without_a_key_is_refused_with_a_clear_message() -> None:
    with pytest.raises(RuntimeError, match="NVIDIA_API_KEY"):
        Resources(make_settings()).embedder()


def test_a_self_hosted_nim_may_run_without_a_key() -> None:
    resources = Resources(make_settings(nvidia_embeddings_url="http://nim:8000/v1/embeddings"))
    try:
        assert "Authorization" not in resources.embedder()._client.headers  # type: ignore[attr-defined]
    finally:
        resources.close()


def test_close_drops_the_http_client_and_the_model_clients() -> None:
    resources = Resources(make_settings(nvidia_api_key="k" * 20))
    first = resources.embedder()

    resources.close()

    assert resources.embedder() is not first
    resources.close()


# --- With a real database ---------------------------------------------------


@pytest.mark.db
def test_real_pool_creates_the_chunks_table(db_url: str, db_schema: str) -> None:
    # search_path sends the CREATE TABLE into the empty test schema, not public.
    url = make_conninfo(db_url, options=f"-c search_path={db_schema},public")
    resources = Resources(make_settings(rag_database_url=url))
    try:
        with resources.pool().connection() as conn:
            found = conn.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = %s AND table_name = 'chunks'",
                (db_schema,),
            ).fetchone()
    finally:
        resources.close()

    assert found is not None


@pytest.mark.db
def test_real_pool_starts_on_a_new_database_without_pgvector(db_url: str) -> None:
    """The nightly eval's case: a fresh database where no one created the extension yet.

    register_vector, the pool's configure, fails while the `vector` type does not exist, so
    the schema must be created on a plain connection before the pool opens. Before that fix,
    every connection failed and pool() raised PoolTimeout after 30 s.
    """
    name = f"rag_fresh_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(db_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = make_conninfo(db_url, dbname=name)
    resources = Resources(make_settings(rag_database_url=url))
    try:
        with resources.pool().connection() as conn:
            extension = conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()
            table = conn.execute("SELECT to_regclass('public.chunks')").fetchone()
    finally:
        resources.close()
        with psycopg.connect(db_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))

    assert extension is not None
    assert table is not None and table[0] == "chunks"


# --- with_settings -------------------------------------------------------------------


def test_with_settings_shares_the_pool_and_loaded_models(
    fake_pool: list[SlowFakePool], fake_embedder_class: list[SlowFakeEmbedder]
) -> None:
    base = Resources(make_settings(nvidia_api_key="k" * 20))
    pool, embedder = base.pool(), base.embedder()

    copy = base.with_settings(make_settings(retrieval_mode="bm25", rrf_k=10, nvidia_api_key="k" * 20))

    assert copy.settings.retrieval_mode == "bm25"
    assert copy.settings.rrf_k == 10
    assert copy.pool() is pool
    assert copy.embedder() is embedder
    assert len(fake_pool) == 1
    assert len(fake_embedder_class) == 1


def test_with_settings_leaves_the_original_settings_alone(fake_pool: list[SlowFakePool]) -> None:
    base = Resources(make_settings(retrieval_mode="hybrid"))

    base.with_settings(make_settings(retrieval_mode="dense"))

    assert base.settings.retrieval_mode == "hybrid"


@pytest.mark.parametrize(
    "change",
    [
        {"rag_database_url": "postgresql://other/db"},
        {"embedding_model": "other/model"},
        {"reranker_model": "other/reranker"},
        {"nvidia_embeddings_url": "http://nim:8000/v1/embeddings"},
        {"nvidia_rerank_url": "http://nim:8000/v1/ranking"},
    ],
)
def test_with_settings_refuses_a_different_database_or_model(
    fake_pool: list[SlowFakePool], change: dict[str, str]
) -> None:
    base = Resources(make_settings())

    with pytest.raises(ValueError, match="with_settings cannot change"):
        base.with_settings(make_settings(**change))
