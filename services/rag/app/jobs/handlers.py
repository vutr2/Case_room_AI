"""What each job kind does (Handout 3, Bài 23).

Every handler is idempotent: running it twice gives the same result, because a job can run again
after a worker died mid-way (lease expired). Payloads hold ids only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..cache.semantic import purge_expired
from ..graph.build import build_source_graph
from ..ingest.knowledge import ingest_knowledge_doc, load_manifest, prune_removed
from ..store.chunks import DocumentRef
from ..store.graph import delete_source_graph
from .queue import JobKind, enqueue

if TYPE_CHECKING:
    from ..resources import Resources

logger = logging.getLogger(__name__)

Handler = Callable[["Resources", dict[str, Any]], None]

# purge_cache schedules its own next run this long after it finishes.
PURGE_EVERY = timedelta(hours=1)


def document_ref(payload: dict[str, Any]) -> DocumentRef:
    """The document a graph job is about, from its payload (organization_id, case_room_id, source_id)."""
    return DocumentRef(str(payload["organization_id"]), str(payload["case_room_id"]), str(payload["source_id"]))


def handle_build_graph(res: Resources, payload: dict[str, Any]) -> None:
    """Rebuild the graph of one document from its current chunks (replace_source_graph: idempotent).

    If the document was deleted in the meantime it has no chunks, and the rebuild writes an empty
    graph for it, which is what a delete wants anyway.
    """
    counts = build_source_graph(res, document_ref(payload))
    logger.info("graph built", extra={"source_id": payload["source_id"], **counts})


def handle_delete_graph(res: Resources, payload: dict[str, Any]) -> None:
    """Delete the graph of one document (deleting what is already gone is not an error)."""
    delete_source_graph(res.graph_driver(), document_ref(payload))


def handle_ingest_knowledge(res: Resources, payload: dict[str, Any]) -> None:
    """Ingest a knowledge manifest (unchanged documents are skipped by content hash) and prune removed ones.

    Payload: manifest (path, relative to services/rag or absolute) and organization_id (None: shared).
    """
    manifest = Path(str(payload["manifest"]))
    organization_id = payload.get("organization_id")
    docs = load_manifest(manifest)
    base_dir = manifest.resolve().parent
    written = sum(ingest_knowledge_doc(res, doc, base_dir, organization_id) for doc in docs)
    deleted = prune_removed(res, {doc.id for doc in docs}, organization_id)
    logger.info("knowledge ingested", extra={"documents": len(docs), "chunks": written, "deleted": deleted})


def handle_purge_cache(res: Resources, payload: dict[str, Any]) -> None:
    """Delete expired semantic-cache rows, then schedule the next purge PURGE_EVERY from now."""
    with res.pool().connection() as conn, conn.transaction():
        deleted = purge_expired(conn)
        enqueue(conn, "purge_cache", {}, dedupe_key="purge_cache", delay=PURGE_EVERY)
    logger.info("semantic cache purged", extra={"deleted": deleted})


HANDLERS: Mapping[JobKind, Handler] = {
    "build_graph": handle_build_graph,
    "delete_graph": handle_delete_graph,
    "ingest_knowledge": handle_ingest_knowledge,
    "purge_cache": handle_purge_cache,
}
