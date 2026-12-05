"""The entity graph in Neo4j: schema, write and delete per source document (Handout 2, Bài 14).

Graph model:
    (:Entity {key, type, canonical})            shared by the whole system: HER2 is HER2 in every case
    (:Chunk {id, source_id, organization_id, case_room_id})          belongs to one case
    (:Chunk)-[:MENTIONS {negated, value}]->(:Entity)                 one case, through its Chunk
    (:Entity)-[:REL {type, chunk_id, source_id, organization_id, case_room_id}]->(:Entity)
                                                                     one case, written on the edge

Two decisions:
- Entities are shared, edges belong to a case. An Entity node holds nothing about a patient;
  everything case-specific is on a Chunk or a REL edge. So every query must filter
  organization_id and case_room_id on the Chunk or the edge, never only walk Entity nodes.
- One edge label REL, the relation type in its `type` property. Cypher cannot take a
  relationship type as a parameter, so a single label means Cypher is never built from strings.
  The cost is that Neo4j cannot filter by label, hence the property indexes.

A source document is identified by organization, case room AND source id: two cases may hold a
document with the same id, and deleting by source_id alone would delete the other case's graph.
Every value goes through parameters ($rows, $org...), never string formatting.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import TypedDict

from neo4j import Driver, ManagedTransaction

from .chunks import DocumentRef

# Created with IF NOT EXISTS, so ensure_graph_schema can run at every start.
SCHEMA_STATEMENTS = (
    "CREATE CONSTRAINT entity_key IF NOT EXISTS FOR (e:Entity) REQUIRE e.key IS UNIQUE",
    "CREATE CONSTRAINT chunk_id IF NOT EXISTS FOR (c:Chunk) REQUIRE c.id IS UNIQUE",
    "CREATE INDEX chunk_case_room IF NOT EXISTS FOR (c:Chunk) ON (c.case_room_id)",
    "CREATE INDEX chunk_source IF NOT EXISTS FOR (c:Chunk) ON (c.source_id)",
    "CREATE INDEX rel_case_room IF NOT EXISTS FOR ()-[r:REL]-() ON (r.case_room_id)",
    "CREATE INDEX rel_source IF NOT EXISTS FOR ()-[r:REL]-() ON (r.source_id)",
)

DELETE_RELATIONS = """
MATCH ()-[r:REL {organization_id: $org, case_room_id: $case, source_id: $source}]->()
DELETE r
"""

DELETE_CHUNKS = """
MATCH (c:Chunk {organization_id: $org, case_room_id: $case, source_id: $source})
DETACH DELETE c
"""

WRITE_CHUNKS = """
UNWIND $rows AS row
MERGE (c:Chunk {id: row.chunk_id})
SET c.source_id = row.source_id, c.organization_id = row.organization_id, c.case_room_id = row.case_room_id
"""

WRITE_MENTIONS = """
UNWIND $rows AS row
MATCH (c:Chunk {id: row.chunk_id})
UNWIND row.mentions AS m
MERGE (e:Entity {key: m.key})
ON CREATE SET e.type = m.type, e.canonical = m.canonical
CREATE (c)-[:MENTIONS {negated: m.negated, value: m.value}]->(e)
"""

WRITE_RELATIONS = """
UNWIND $rows AS row
UNWIND row.relations AS r
MATCH (s:Entity {key: r.source_key}), (t:Entity {key: r.target_key})
CREATE (s)-[:REL {type: r.type, chunk_id: row.chunk_id, source_id: row.source_id,
                  organization_id: row.organization_id, case_room_id: row.case_room_id}]->(t)
"""

PRUNE_ORPHANS = """
MATCH (e:Entity)
WHERE NOT (e)--()
DELETE e
RETURN count(*) AS deleted
"""


class MentionRow(TypedDict):
    """One mention of a resolved entity in a chunk."""

    key: str
    type: str
    canonical: str
    negated: bool
    value: str | None


class RelationRow(TypedDict):
    """One relation stated in a chunk, between two resolved entity keys."""

    source_key: str
    target_key: str
    type: str


@dataclass
class ChunkGraphItem:
    """Everything the graph stores for one chunk. asdict() turns it into the map UNWIND reads."""

    chunk_id: int
    source_id: str
    organization_id: str
    case_room_id: str
    mentions: list[MentionRow]
    relations: list[RelationRow]


def ensure_graph_schema(driver: Driver) -> None:
    """Create the uniqueness constraints and the indexes if they are missing; safe to call at every start.

    Entity.key and Chunk.id are unique (MERGE relies on them); Chunk.case_room_id, Chunk.source_id
    and the REL properties case_room_id and source_id are indexed for the case filters and deletes.
    """
    for statement in SCHEMA_STATEMENTS:
        driver.execute_query(statement)


def _params(ref: DocumentRef) -> dict[str, str]:
    """The Cypher parameters that identify one source document."""
    return {"org": ref.organization_id, "case": ref.case_room_id, "source": ref.document_id}


def _delete_source(tx: ManagedTransaction, ref: DocumentRef) -> None:
    """Inside a transaction: delete the REL edges, then the Chunk nodes (and their MENTIONS) of one source."""
    tx.run(DELETE_RELATIONS, _params(ref))
    tx.run(DELETE_CHUNKS, _params(ref))


def replace_source_graph(driver: Driver, ref: DocumentRef, items: Sequence[ChunkGraphItem]) -> None:
    """Replace the graph of one source document in ONE transaction: delete it, then write it again.

    session.execute_write runs the whole function in one transaction (and retries it on a
    transient error), so a reader never sees half the old graph and half the new one.
    driver.execute_query would commit each statement on its own, which is why it is not used.
    Writing the same items twice leaves the same nodes and edges: the delete clears them first,
    and Entities are MERGEd by key.
    """
    rows = [asdict(item) for item in items]

    def write(tx: ManagedTransaction) -> None:
        """Delete then write, all inside the transaction execute_write opened."""
        _delete_source(tx, ref)
        if rows:
            tx.run(WRITE_CHUNKS, {"rows": rows})
            tx.run(WRITE_MENTIONS, {"rows": rows})
            tx.run(WRITE_RELATIONS, {"rows": rows})

    with driver.session() as session:
        session.execute_write(write)


def delete_source_graph(driver: Driver, ref: DocumentRef) -> None:
    """Delete every Chunk and REL edge of one source document. Deleting twice is not an error.

    Entities stay: other cases may mention them. prune_orphan_entities removes the ones left alone.
    """
    with driver.session() as session:
        session.execute_write(_delete_source, ref)


def prune_orphan_entities(driver: Driver) -> int:
    """Delete Entity nodes no Chunk mentions and no edge touches; return how many were deleted.

    Run it from a script (scripts/build_graph.py --prune), not on every request: it scans
    every Entity.
    """
    records, _, _ = driver.execute_query(PRUNE_ORPHANS)
    deleted: int = records[0]["deleted"]
    return deleted
