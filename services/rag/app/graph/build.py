"""Build the graph of one source document: chunks -> extract -> resolve -> write (Handout 2, Bài 14).

Extraction is slow and costs LLM calls, so it never runs inside the ingest request: the ingest
endpoint answers once Postgres is written, with a build_graph job queued in the same transaction
(Handout 3, Bài 23); a worker (scripts/worker.py) runs it, with retries. scripts/build_graph.py can
always rebuild every graph. Only case documents go into the graph for now, not knowledge.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..store.chunks import DocumentRef, list_source_chunks
from ..store.graph import ChunkGraphItem, MentionRow, RelationRow, replace_source_graph
from .extract import extract_chunks
from .resolve import resolve_many, surface_key

if TYPE_CHECKING:
    from ..resources import Resources

logger = logging.getLogger(__name__)


def build_source_graph(res: Resources, ref: DocumentRef) -> dict[str, int]:
    """Rebuild the graph of one case document; return {chunks, entities, relations, dropped}.

    1. Read the document's chunks from Postgres (configured strategy).
    2. extract_chunks (Bài 12): cached, validated entities and relations per chunk. A chunk whose
       extraction failed is written with no mentions, so it can be rebuilt later.
    3. resolve_many (Bài 13) for every mention of every chunk at once: one embedding call.
    4. Relations name entities by their surface name; each end is mapped to the key its entity
       resolved to (matched by surface key within the chunk). A relation with an end that has no
       resolved entity is dropped and counted.
    5. replace_source_graph writes everything in one transaction.
    """
    settings = res.settings
    with res.pool().connection() as conn:
        chunks = list_source_chunks(
            conn, ref.organization_id, ref.case_room_id, ref.document_id, settings.chunk_strategy
        )
    extractions = extract_chunks(res, chunks)

    # (chunk id, mention) for every mention of every extracted chunk, in chunk order.
    mentions = [
        (chunk.id, entity) for chunk in chunks if chunk.id in extractions for entity in extractions[chunk.id].entities
    ]
    resolved = resolve_many([entity for _, entity in mentions], res.vocab(), res.embedder(), settings.resolve_threshold)

    items: dict[int, ChunkGraphItem] = {
        chunk.id: ChunkGraphItem(chunk.id, chunk.source_id, ref.organization_id, ref.case_room_id, [], [])
        for chunk in chunks
    }
    keys_by_name: dict[int, dict[str, str]] = {chunk.id: {} for chunk in chunks}
    for (chunk_id, entity), node in zip(mentions, resolved, strict=True):
        row: MentionRow = {
            "key": node.key,
            "type": node.type,
            "canonical": node.canonical,
            "negated": entity.negated,
            "value": entity.value,
        }
        items[chunk_id].mentions.append(row)
        keys_by_name[chunk_id].setdefault(surface_key(entity.name), node.key)

    dropped = 0
    for chunk_id, extraction in extractions.items():
        for relation in extraction.relations:
            source_key = keys_by_name[chunk_id].get(surface_key(relation.source))
            target_key = keys_by_name[chunk_id].get(surface_key(relation.target))
            if source_key is None or target_key is None:
                dropped += 1
                continue
            rel: RelationRow = {"source_key": source_key, "target_key": target_key, "type": relation.type}
            items[chunk_id].relations.append(rel)

    replace_source_graph(res.graph_driver(), ref, list(items.values()))
    stats = {
        "chunks": len(chunks),
        "entities": len(mentions),
        "relations": sum(len(item.relations) for item in items.values()),
        "dropped": dropped,
    }
    logger.info("graph of %s/%s/%s: %s", ref.organization_id, ref.case_room_id, ref.document_id, stats)
    return stats
