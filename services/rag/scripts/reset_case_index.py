"""Erase every CASE document from the index and the graph, before a demo reseed (deploy/seed-demo.sh).

    uv run python -m scripts.reset_case_index --yes

A reseed of the web app gives every document a new id, so the old case chunks would stay in the
index forever under ids nothing refers to. This removes, for case documents only:
- their chunks (kind = 'document') and the semantic cache (answers about those records);
- their pending graph jobs;
- their Chunk nodes and REL edges in Neo4j, then the entities nothing points to any more.
The knowledge library (guidelines, literature) and the extraction cache are kept.
Synthetic demo deployments only: there is no undo. Prints counts only.
"""

from __future__ import annotations

import argparse

from app.config import Settings
from app.resources import Resources
from app.store.graph import prune_orphan_entities

DELETE_CASE_CHUNKS = "MATCH (c:Chunk) WHERE c.case_room_id IS NOT NULL DETACH DELETE c"
DELETE_CASE_EDGES = "MATCH ()-[r:REL]->() WHERE r.case_room_id IS NOT NULL DELETE r"


def main() -> None:
    """Refuse without --yes; otherwise erase the case part of Postgres, then of Neo4j (if configured)."""
    parser = argparse.ArgumentParser(description="Erase every case document from the index and the graph.")
    parser.add_argument("--yes", action="store_true", help="confirm: this cannot be undone")
    args = parser.parse_args()
    if not args.yes:
        raise SystemExit("Refusing without --yes: this erases every case document from the index and the graph.")

    res = Resources(Settings())
    try:
        with res.pool().connection() as conn, conn.transaction():
            chunks = conn.execute("DELETE FROM chunks WHERE kind = 'document'").rowcount
            cache = conn.execute("DELETE FROM semantic_cache").rowcount
            jobs = conn.execute(
                "DELETE FROM rag_jobs WHERE kind IN ('build_graph', 'delete_graph') AND status <> 'running'"
            ).rowcount
        print(f"Postgres: deleted {chunks} case chunks, {cache} cached answers, {jobs} graph jobs")
        if res.graph_enabled():
            driver = res.graph_driver()
            driver.execute_query(DELETE_CASE_EDGES)
            driver.execute_query(DELETE_CASE_CHUNKS)
            print(f"Neo4j: case chunks and edges deleted, {prune_orphan_entities(driver)} orphan entities pruned")
    finally:
        res.close()


if __name__ == "__main__":
    main()
