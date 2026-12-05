"""Job queue in Postgres (Handout 3, Bài 23): enqueue, claim, complete, fail, reap.

No Redis or RabbitMQ: the rag_jobs table is the queue. Workers claim with FOR UPDATE SKIP LOCKED, so
several can run at once without taking the same job, the technique apps/web uses in ai-quota.ts.

Every function runs its statements on the connection it is given and does not commit: the caller
decides the transaction. enqueue inside the caller's transaction is what makes "chunks written" and
"graph job created" succeed or fail together (transactional outbox).
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal, cast

from psycopg import Connection
from psycopg.types.json import Jsonb

from ..store.chunks import DocumentRef

JobKind = Literal["build_graph", "delete_graph", "ingest_knowledge", "purge_cache"]

# Share of the backoff delay added at random, so jobs that failed together do not retry together.
JITTER = 0.2


@dataclass(frozen=True)
class Job:
    """A claimed job: what to run, with what (ids only), and how many attempts already failed."""

    id: int
    kind: JobKind
    payload: dict[str, Any]
    attempts: int


def enqueue(
    conn: Connection,
    kind: JobKind,
    payload: dict[str, Any],
    dedupe_key: str | None = None,
    delay: timedelta = timedelta(0),
) -> int | None:
    """Add a job runnable after `delay`; return its id, or None when a pending job has the same dedupe_key.

    Example key: f"build_graph:{organization_id}:{case_room_id}:{source_id}". The conflict target
    repeats the partial index predicate, so only PENDING jobs deduplicate.
    """
    row = conn.execute(
        """
        INSERT INTO rag_jobs (kind, payload, dedupe_key, run_after)
        VALUES (%s, %s, %s, now() + %s)
        ON CONFLICT (dedupe_key) WHERE status = 'pending' DO NOTHING
        RETURNING id
        """,
        (kind, Jsonb(payload), dedupe_key, delay),
    ).fetchone()
    return None if row is None else int(row[0])


def claim(conn: Connection, worker_id: str, kinds: Sequence[JobKind], lease: timedelta) -> Job | None:
    """Take the oldest runnable job of `kinds` for `worker_id`, leased for `lease`; None when there is none.

    One UPDATE around a sub-select with FOR UPDATE SKIP LOCKED: a row another worker is claiming is
    skipped, not waited for. A pending job whose dedupe key has a job still running is left for
    later, so the same source is never processed twice at once.
    """
    row = conn.execute(
        """
        UPDATE rag_jobs
        SET status = 'running', locked_by = %(worker)s, locked_until = now() + %(lease)s, updated_at = now()
        WHERE id = (
            SELECT j.id FROM rag_jobs j
            WHERE j.status = 'pending' AND j.run_after <= now() AND j.kind = ANY(%(kinds)s)
              AND (j.dedupe_key IS NULL OR NOT EXISTS (
                  SELECT 1 FROM rag_jobs r WHERE r.status = 'running' AND r.dedupe_key = j.dedupe_key))
            ORDER BY j.id
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )
        RETURNING id, kind, payload, attempts
        """,
        {"worker": worker_id, "lease": lease, "kinds": list(kinds)},
    ).fetchone()
    if row is None:
        return None
    return Job(id=int(row[0]), kind=cast(JobKind, row[1]), payload=dict(row[2]), attempts=int(row[3]))


def complete(conn: Connection, job_id: int) -> None:
    """Mark a job done and release its lease."""
    conn.execute(
        "UPDATE rag_jobs SET status = 'done', locked_by = NULL, locked_until = NULL, updated_at = now() WHERE id = %s",
        (job_id,),
    )


def backoff(attempts: int, base_delay: timedelta, rng: random.Random | None = None) -> timedelta:
    """Delay before attempt `attempts` + 1: base_delay × 2^attempts, plus up to JITTER of it at random."""
    delay: timedelta = base_delay * (2**attempts)
    jitter: float = (rng or random).random() * JITTER
    return delay + delay * jitter


def fail(conn: Connection, job: Job, error: str, max_attempts: int, base_delay: timedelta) -> None:
    """Record a failed attempt: retry later with exponential backoff, or mark the job dead.

    `error` must hold no clinical content (the worker passes the exception class name); it is cut
    to 200 characters anyway. A dead job stays in the table for a person to read.
    """
    attempts = job.attempts + 1
    dead = attempts >= max_attempts
    conn.execute(
        """
        UPDATE rag_jobs
        SET attempts = %(attempts)s, last_error = %(error)s, locked_by = NULL, locked_until = NULL,
            status = %(status)s, run_after = now() + %(delay)s, updated_at = now()
        WHERE id = %(id)s
        """,
        {
            "attempts": attempts,
            "error": error[:200],
            "status": "dead" if dead else "pending",
            "delay": timedelta(0) if dead else backoff(attempts, base_delay),
            "id": job.id,
        },
    )


def reap_expired(conn: Connection) -> int:
    """Put back to pending the running jobs whose lease ran out (their worker died); return how many.

    A job whose key already has a newer pending job is closed as done instead: the newer one will
    do the work, and two pending jobs of one key are not allowed.
    """
    superseded = conn.execute(
        """
        UPDATE rag_jobs r SET status = 'done', locked_by = NULL, locked_until = NULL,
            last_error = 'lease expired; superseded by a newer job', updated_at = now()
        WHERE r.status = 'running' AND r.locked_until < now() AND r.dedupe_key IS NOT NULL
          AND EXISTS (SELECT 1 FROM rag_jobs p WHERE p.status = 'pending' AND p.dedupe_key = r.dedupe_key)
        """
    ).rowcount
    reaped = conn.execute(
        """
        UPDATE rag_jobs SET status = 'pending', locked_by = NULL, locked_until = NULL,
            last_error = 'lease expired', updated_at = now()
        WHERE status = 'running' AND locked_until < now()
        """
    ).rowcount
    return superseded + reaped


def graph_job_key(ref: DocumentRef) -> str:
    """Dedupe key of the graph jobs of one document: build and delete of one source never run together."""
    return f"graph:{ref.organization_id}:{ref.case_room_id}:{ref.document_id}"


def graph_payload(ref: DocumentRef) -> dict[str, str]:
    """The payload of a graph job: ids only."""
    return {"organization_id": ref.organization_id, "case_room_id": ref.case_room_id, "source_id": ref.document_id}
