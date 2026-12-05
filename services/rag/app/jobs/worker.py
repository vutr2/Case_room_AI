"""The job worker loop (Handout 3, Bài 23).

    uv run python -m scripts.worker                  # every kind
    uv run python -m scripts.worker --kinds build_graph delete_graph

Several workers may run at once, on one machine or several: claim() never gives one job to two.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING

from .handlers import HANDLERS, Handler
from .queue import Job, JobKind, claim, complete, fail, reap_expired

if TYPE_CHECKING:
    from ..resources import Resources

logger = logging.getLogger(__name__)


def run_one(
    res: Resources,
    worker_id: str,
    kinds: Sequence[JobKind],
    handlers: Mapping[JobKind, Handler],
    *,
    lease: timedelta,
    max_attempts: int,
    base_delay: timedelta,
) -> Job | None:
    """One round: reap expired leases, claim a job, run it, record the outcome. Returns the job, or None.

    Reap and claim commit in their own transaction before the handler starts, so the claim is visible
    to other workers while the job runs; the handler uses its own connections; complete or fail is a
    third transaction. The stored error is the exception class name only: an exception message can
    quote clinical text (a validation error, an LLM output).
    """
    with res.pool().connection() as conn, conn.transaction():
        reaped = reap_expired(conn)
        job = claim(conn, worker_id, kinds, lease)
    if reaped:
        logger.warning("reaped %d job(s) whose worker stopped", reaped)
    if job is None:
        return None

    started = time.perf_counter()
    try:
        handlers[job.kind](res, job.payload)
    except Exception as error:
        logger.exception("job %d (%s) failed on attempt %d", job.id, job.kind, job.attempts + 1)
        with res.pool().connection() as conn, conn.transaction():
            fail(conn, job, type(error).__name__, max_attempts, base_delay)
        return job
    with res.pool().connection() as conn, conn.transaction():
        complete(conn, job.id)
    logger.info("job %d (%s) done in %.1f s", job.id, job.kind, time.perf_counter() - started)
    return job


def run_worker(
    res: Resources,
    worker_id: str,
    kinds: Sequence[JobKind],
    stop: threading.Event,
    poll_interval_s: float = 1.0,
    handlers: Mapping[JobKind, Handler] = HANDLERS,
) -> None:
    """Run jobs until `stop` is set; sleep poll_interval_s when there is nothing to do.

    Lease, attempts and backoff come from the settings. `stop.wait` is used to sleep, so setting
    `stop` (Ctrl-C, SIGTERM in scripts/worker.py) ends the loop at once, after the current job.
    """
    settings = res.settings
    lease = timedelta(seconds=settings.job_lease_seconds)
    base_delay = timedelta(seconds=settings.job_base_delay_seconds)
    logger.info("worker %s started for %s", worker_id, ", ".join(kinds))
    while not stop.is_set():
        try:
            job = run_one(
                res,
                worker_id,
                kinds,
                handlers,
                lease=lease,
                max_attempts=settings.job_max_attempts,
                base_delay=base_delay,
            )
        except Exception:
            # The database is unreachable, for example: wait and try again rather than die.
            logger.exception("worker round failed")
            job = None
        if job is None:
            stop.wait(poll_interval_s)
    logger.info("worker %s stopped", worker_id)
