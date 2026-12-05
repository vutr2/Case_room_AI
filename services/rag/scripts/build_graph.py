"""Build the entity graph in Neo4j for one case or for every case (Handout 2, Bài 14).

Run from services/rag (the LLM extraction is cached, so a second run is fast and free):
    uv run python -m scripts.build_graph                    # every case document
    uv run python -m scripts.build_graph --case <case-id>   # one case room
    uv run python -m scripts.build_graph --prune            # also delete entities nothing points to

This is also how to repair the graph after a background build was lost (server restart) or
failed: rebuilding a document replaces its graph, it never duplicates it.
"""

from __future__ import annotations

import argparse
import time

from app.config import Settings
from app.graph.build import build_source_graph
from app.resources import Resources
from app.store.chunks import DocumentRef
from app.store.graph import prune_orphan_entities


def parse_args() -> argparse.Namespace:
    """Command-line options: --case to limit to one case room, --prune to delete orphan entities."""
    parser = argparse.ArgumentParser(description="Build the Neo4j entity graph of case documents.")
    parser.add_argument("--case", default=None, help="only this case room id (default: every case)")
    parser.add_argument("--prune", action="store_true", help="delete Entity nodes no chunk or edge uses")
    return parser.parse_args()


def list_documents(res: Resources, case_room_id: str | None) -> list[DocumentRef]:
    """Every case document indexed with the configured strategy, optionally for one case room."""
    sql = """SELECT DISTINCT organization_id, case_room_id, source_id
        FROM chunks
        WHERE kind = 'document'
          AND strategy = %(strategy)s
          AND (%(case_room_id)s::text IS NULL OR case_room_id = %(case_room_id)s)
        ORDER BY organization_id, case_room_id, source_id"""
    params = {"strategy": res.settings.chunk_strategy, "case_room_id": case_room_id}
    with res.pool().connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [DocumentRef(organization_id, case_id, source_id) for organization_id, case_id, source_id in rows]


def main() -> None:
    """Build every listed document's graph, print one line per document, then a summary."""
    args = parse_args()
    res = Resources(Settings())
    try:
        started = time.perf_counter()
        documents = list_documents(res, args.case)
        print(f"{len(documents)} documents to build, model {res.settings.extraction_model}")
        totals = {"chunks": 0, "entities": 0, "relations": 0, "dropped": 0}
        for ref in documents:
            stats = build_source_graph(res, ref)
            for name, value in stats.items():
                totals[name] += value
            print(
                f"  case {ref.case_room_id[:8]}  {ref.document_id[:12]:12}  {stats['chunks']:3d} chunks  "
                f"{stats['entities']:3d} entities  {stats['relations']:2d} relations  {stats['dropped']} dropped"
            )
        if args.prune:
            print(f"Pruned {prune_orphan_entities(res.graph_driver())} orphan entities")
        elapsed = time.perf_counter() - started
        print(
            f"Done: {len(documents)} documents, {totals['chunks']} chunks, {totals['entities']} entities, "
            f"{totals['relations']} relations, {totals['dropped']} relations dropped in {elapsed:.1f} s"
        )
    finally:
        res.close()


if __name__ == "__main__":
    main()
