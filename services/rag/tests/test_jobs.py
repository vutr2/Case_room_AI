"""Tests for the Postgres job queue and its worker (Handout 3, Bài 23). Each test has its own schema."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import psycopg
import pytest
from neo4j import Driver
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

from app.config import Settings
from app.ingest import service as ingest_service
from app.ingest.service import delete_document, ingest_document
from app.jobs.handlers import Handler
from app.jobs.queue import Job, JobKind, backoff, claim, complete, enqueue, reap_expired
from app.jobs.worker import run_one, run_worker
from app.schemas import IngestRequest
from app.store.chunks import ensure_schema

from .fakes import FakeResources
from .helpers import TOKEN, connect_to, first_value

pytestmark = pytest.mark.db

LEASE = timedelta(minutes=5)


@pytest.fixture
def pool(db_url: str, db_schema: str) -> Iterator[ConnectionPool]:
    """A pool on the test schema with every table created; 4 connections for the threaded test."""
    with ConnectionPool(
        db_url, kwargs={"options": f"-c search_path={db_schema},public"}, min_size=1, max_size=4,
        configure=register_vector, open=True,
    ) as p:  # fmt: skip
        with p.connection() as conn:
            ensure_schema(conn)
        yield p


def sql(pool: ConnectionPool, query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """Run one statement in its own committed transaction and return its rows (if any)."""
    with pool.connection() as conn:
        cursor = conn.execute(query.encode(), params)
        return cursor.fetchall() if cursor.description else []


def add(pool: ConnectionPool, kind: JobKind = "build_graph", key: str | None = None) -> int | None:
    """Enqueue one job in its own transaction."""
    with pool.connection() as conn:
        return enqueue(conn, kind, {"source_id": "doc-1"}, dedupe_key=key)


def settings(**overrides: Any) -> Settings:
    """Test settings: graph build on ingest, small chunks."""
    return Settings(_env_file=None, rag_service_token=TOKEN, chunk_target_chars=80, **overrides)


def ingest_request(doc_id: str = "doc-1") -> IngestRequest:
    """A small document of case-1 in org-1."""
    return IngestRequest.model_validate(
        {
            "organizationId": "org-1",
            "caseRoomId": "case-1",
            "document": {"id": doc_id, "title": "Pathology", "type": "PATHOLOGY_REPORT", "date": "2026-03-02",
                         "language": "en", "text": "DIAGNOSIS:\nInvasive carcinoma.\n\nHER2: positive (3+)."},
        }
    )  # fmt: skip


def graph_res(pool: ConnectionPool, **overrides: Any) -> FakeResources:
    """Resources with the graph 'enabled' (a placeholder driver, never called by these tests)."""
    options = {"graph_build_on_ingest": True} | overrides
    return FakeResources(settings(**options), pool=pool, graph_driver=cast(Driver, object()))


# --- claim -------------------------------------------------------------------------------------


def test_two_threads_claiming_ten_jobs_take_each_exactly_once(
    pool: ConnectionPool, db_url: str, db_schema: str
) -> None:
    """Handout test: SKIP LOCKED gives every job to one worker only."""
    for i in range(10):
        with pool.connection() as conn:
            enqueue(conn, "build_graph", {"n": i})
    taken: dict[str, list[int]] = {"w1": [], "w2": []}
    start = threading.Barrier(2)

    def worker(name: str) -> None:
        """Claim until the queue is empty, each claim committed on its own (autocommit)."""
        with connect_to(db_url, db_schema) as conn:
            conn.autocommit = True
            start.wait()
            while (job := claim(conn, name, ["build_graph"], LEASE)) is not None:
                taken[name].append(job.id)

    threads = [threading.Thread(target=worker, args=(name,)) for name in taken]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    all_taken = taken["w1"] + taken["w2"]
    assert sorted(all_taken) == sorted(set(all_taken)) and len(all_taken) == 10


def test_claim_only_takes_the_requested_kinds_and_runnable_jobs(pool: ConnectionPool) -> None:
    """A job of another kind, or with run_after in the future, is left alone."""
    add(pool, "purge_cache")
    with pool.connection() as conn:
        enqueue(conn, "build_graph", {}, delay=timedelta(hours=1))
        assert claim(conn, "w", ["build_graph"], LEASE) is None


def test_a_pending_job_waits_while_a_job_of_the_same_key_runs(pool: ConnectionPool) -> None:
    """The same source is never processed by two workers at once."""
    add(pool, key="graph:doc-1")
    with pool.connection() as conn:
        first = claim(conn, "w1", ["build_graph"], LEASE)
    assert first is not None
    assert add(pool, key="graph:doc-1") is not None  # a re-upload while the first build runs
    with pool.connection() as conn:
        assert claim(conn, "w2", ["build_graph"], LEASE) is None
        complete(conn, first.id)
    with pool.connection() as conn:
        assert claim(conn, "w2", ["build_graph"], LEASE) is not None


# --- enqueue ------------------------------------------------------------------------------------


def test_enqueue_twice_with_the_same_dedupe_key_keeps_one_row(pool: ConnectionPool) -> None:
    """Handout test: the second enqueue returns None and adds nothing."""
    assert add(pool, key="graph:doc-1") is not None
    assert add(pool, key="graph:doc-1") is None
    assert first_value(sql(pool, "SELECT count(*) FROM rag_jobs")[0]) == 1


# --- fail, backoff, dead --------------------------------------------------------------------------


def test_a_job_failing_three_times_with_max_attempts_three_is_dead(pool: ConnectionPool) -> None:
    """Handout test: attempts 3, status dead, and the retry delay grows between attempts."""
    calls = 0

    def broken(res: Any, payload: dict[str, Any]) -> None:
        """Always fails, with a message that must not reach the table."""
        nonlocal calls
        calls += 1
        raise RuntimeError("Patient Nguyen Van A: invalid output")

    res = FakeResources(settings(), pool=pool)
    handlers = cast(dict[JobKind, Handler], {"build_graph": broken})
    add(pool)
    delays = []
    for _ in range(3):
        job = run_one(
            res, "w", ["build_graph"], handlers, lease=LEASE, max_attempts=3, base_delay=timedelta(seconds=10)
        )
        assert job is not None
        status, delay = sql(pool, "SELECT status, extract(epoch FROM run_after - updated_at) FROM rag_jobs")[0]
        delays.append((status, float(delay)))
        sql(pool, "UPDATE rag_jobs SET run_after = now()")  # skip the wait
    assert calls == 3
    assert [status for status, _ in delays] == ["pending", "pending", "dead"]
    assert 20 <= delays[0][1] < delays[1][1]  # 10 s × 2^1 (+ jitter) < 10 s × 2^2
    attempts, last_error = sql(pool, "SELECT attempts, last_error FROM rag_jobs")[0]
    assert attempts == 3
    assert last_error == "RuntimeError"  # the class name only, never the message


def test_backoff_doubles_with_bounded_jitter() -> None:
    """base × 2^attempts, plus at most 20% of it."""
    for attempts in (1, 2, 3):
        delay = backoff(attempts, timedelta(seconds=10))
        assert timedelta(seconds=10 * 2**attempts) <= delay <= timedelta(seconds=12 * 2**attempts)


def test_a_successful_job_is_done(pool: ConnectionPool) -> None:
    """The handler gets the payload; the job ends done with no lease."""
    seen: list[dict[str, Any]] = []
    handlers = cast(dict[JobKind, Handler], {"build_graph": lambda res, payload: seen.append(payload)})
    add(pool)
    job = run_one(
        FakeResources(settings(), pool=pool),
        "w",
        ["build_graph"],
        handlers,
        lease=LEASE,
        max_attempts=3,
        base_delay=timedelta(0),
    )
    assert isinstance(job, Job) and seen == [{"source_id": "doc-1"}]
    assert sql(pool, "SELECT status, locked_by FROM rag_jobs") == [("done", None)]


# --- reap ---------------------------------------------------------------------------------------


def test_reap_puts_a_job_with_an_expired_lease_back_to_pending(pool: ConnectionPool) -> None:
    """Handout test: the worker died, locked_until passed, the job is runnable again."""
    add(pool)
    with pool.connection() as conn:
        assert claim(conn, "dead-worker", ["build_graph"], LEASE) is not None
    sql(pool, "UPDATE rag_jobs SET locked_until = now() - interval '1 second'")
    with pool.connection() as conn:
        assert reap_expired(conn) == 1
    assert sql(pool, "SELECT status, locked_by FROM rag_jobs") == [("pending", None)]


def test_reap_closes_an_expired_job_already_superseded_by_a_newer_one(pool: ConnectionPool) -> None:
    """Two pending jobs of one key are not allowed: the old one is closed, the new one does the work."""
    add(pool, key="graph:doc-1")
    with pool.connection() as conn:
        claim(conn, "dead-worker", ["build_graph"], LEASE)
    add(pool, key="graph:doc-1")
    sql(pool, "UPDATE rag_jobs SET locked_until = now() - interval '1 second' WHERE status = 'running'")
    with pool.connection() as conn:
        assert reap_expired(conn) == 1
    assert sorted(row[0] for row in sql(pool, "SELECT status FROM rag_jobs")) == ["done", "pending"]


# --- ingest writes chunks and job together -----------------------------------------------------------


def test_ingest_with_the_graph_on_queues_one_build_job_however_often_it_is_uploaded(pool: ConnectionPool) -> None:
    """Five uploads of the same document, no worker running: one pending build_graph job."""
    res = graph_res(pool)
    for _ in range(5):
        ingest_document(ingest_request(), res)
    assert sql(pool, "SELECT kind, status, payload->>'source_id' FROM rag_jobs") == [
        ("build_graph", "pending", "doc-1")
    ]


def test_a_failure_in_replace_chunks_creates_no_job(pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Handout test: no chunks, no job."""

    def broken(*args: Any, **kwargs: Any) -> int:
        """replace_chunks failing inside the transaction."""
        raise psycopg.errors.DiskFull("disk full")

    monkeypatch.setattr(ingest_service, "replace_chunks", broken)
    with pytest.raises(psycopg.errors.DiskFull):
        ingest_document(ingest_request(), graph_res(pool))
    assert sql(pool, "SELECT count(*) FROM rag_jobs") == [(0,)]


def test_a_failure_to_enqueue_rolls_the_chunks_back(pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other direction of the same transaction: no job, no chunks."""

    def broken(*args: Any, **kwargs: Any) -> int:
        """enqueue failing after the chunks were written."""
        raise psycopg.errors.DiskFull("disk full")

    monkeypatch.setattr(ingest_service, "enqueue", broken)
    with pytest.raises(psycopg.errors.DiskFull):
        ingest_document(ingest_request(), graph_res(pool))
    assert sql(pool, "SELECT count(*) FROM chunks") == [(0,)]


def test_ingest_without_the_graph_queues_nothing(pool: ConnectionPool) -> None:
    """GRAPH_BUILD_ON_INGEST off: chunks only."""
    ingest_document(ingest_request(), FakeResources(settings(), pool=pool))
    assert sql(pool, "SELECT count(*) FROM rag_jobs") == [(0,)]


def test_delete_queues_a_graph_delete_with_the_chunk_delete(pool: ConnectionPool) -> None:
    """The chunks go at once; the Neo4j delete becomes a retried job."""
    res = graph_res(pool, graph_build_on_ingest=False)
    ingest_document(ingest_request(), res)
    delete_document(organization_id="org-1", case_room_id="case-1", document_id="doc-1", res=res)
    assert sql(pool, "SELECT count(*) FROM chunks") == [(0,)]
    assert sql(pool, "SELECT kind, dedupe_key FROM rag_jobs") == [("delete_graph", "graph:org-1:case-1:doc-1")]


# --- worker loop ------------------------------------------------------------------------------------


def test_run_worker_runs_queued_jobs_and_stops_when_asked(pool: ConnectionPool) -> None:
    """The loop drains the queue, then the stop event ends it."""
    stop = threading.Event()
    done: list[str] = []

    def handler(res: Any, payload: dict[str, Any]) -> None:
        """Record the job and stop the worker once both ran."""
        done.append(payload["source_id"])
        if len(done) == 2:
            stop.set()

    add(pool)
    add(pool)
    thread = threading.Thread(
        target=run_worker,
        args=(FakeResources(settings(), pool=pool), "w", ["build_graph"], stop, 0.05, {"build_graph": handler}),
    )
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive() and done == ["doc-1", "doc-1"]
