"""Run the job worker of the retrieval service (Handout 3, Bài 23).

Run from services/rag, next to the API (uvicorn), as many as you want:
    uv run python -m scripts.worker
    uv run python -m scripts.worker --kinds build_graph delete_graph --id worker-2

Ctrl-C or SIGTERM stops it after the current job. On the first start it also schedules the hourly
semantic-cache purge (a no-op if one is already pending).
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import threading
from types import FrameType
from typing import cast, get_args

from app.config import Settings
from app.jobs.queue import JobKind, enqueue
from app.jobs.worker import run_worker
from app.resources import Resources

ALL_KINDS = cast(list[JobKind], list(get_args(JobKind)))


def parse_args() -> argparse.Namespace:
    """--kinds (default: all), --id (default: host-pid), --poll (seconds)."""
    parser = argparse.ArgumentParser(description="Run rag_jobs.")
    parser.add_argument("--kinds", nargs="+", choices=ALL_KINDS, default=ALL_KINDS)
    parser.add_argument("--id", default=f"{socket.gethostname()}-{os.getpid()}")
    parser.add_argument("--poll", type=float, default=1.0)
    return parser.parse_args()


def main() -> None:
    """Start the worker until a signal sets the stop event."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = parse_args()
    stop = threading.Event()

    def on_signal(signum: int, _frame: FrameType | None) -> None:
        """Ask the loop to stop after the current job."""
        logging.getLogger(__name__).info("signal %d: stopping after the current job", signum)
        stop.set()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    res = Resources(Settings())
    try:
        if "purge_cache" in args.kinds:
            with res.pool().connection() as conn, conn.transaction():
                enqueue(conn, "purge_cache", {}, dedupe_key="purge_cache")
        run_worker(res, args.id, args.kinds, stop, args.poll)
    finally:
        res.close()


if __name__ == "__main__":
    main()
