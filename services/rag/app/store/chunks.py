from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from psycopg import Connection

from ..schemas import IngestDocument
from ..vectors import is_rejected

if TYPE_CHECKING:
    # Only type hints here. Importing these modules at runtime can load
    # cyclically through app.ingest or app.knowledge.
    from ..ingest.chunking import Chunk
    from ..ingest.knowledge import KnowledgeDoc

SCHEMA_PATH = Path(__file__).parent / "schema.sql"
# Applied in this order by ensure_schema: chunks first, then the tables added in Handout 3.
SCHEMA_FILES = (
    SCHEMA_PATH,
    Path(__file__).parent / "semantic_cache.sql",
    Path(__file__).parent / "jobs.sql",
    Path(__file__).parent / "index_meta.sql",
)
# Key of the transaction-level advisory lock that ensure_schema holds while it creates the tables.
# Any constant works, as long as nothing else in the database uses it.
SCHEMA_LOCK_KEY = 7_419_301

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DocumentRef:
    """Which document a store operation is about: organization, case room and document id together."""

    organization_id: str
    case_room_id: str
    document_id: str


@dataclass(frozen=True)
class StoredChunk:
    """One row of the chunks table, as retrieval reads it back (Handout 1, Bài 4).

    case_room_id and doc_date are None for shared knowledge (guidelines, literature).
    """

    id: int
    case_room_id: str | None
    organization_id: str | None
    source_id: str
    kind: str
    title: str
    doc_date: date | None
    part: int
    parts: int
    section: str | None
    text: str
    reference: str | None
    published: date | None


def ensure_schema(conn: Connection) -> None:
    """Create the pgvector extension and every table of SCHEMA_FILES if missing.

    The tables: chunks, semantic cache, jobs and index_meta.

    Safe when several processes start at once (the uvicorn workers of one server): each takes the
    same advisory lock first, so they run one after another. Without it, two `CREATE ... IF NOT
    EXISTS` on an empty database can both find the object missing, and the second fails with a
    UniqueViolation. The lock is released when the transaction ends.
    """
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK_KEY,))
        # Bytes, not str: psycopg types `query` as LiteralString (a guard against SQL built from
        # user input), and a str read from a file is not one. The files are ours, in the repo.
        for path in SCHEMA_FILES:
            conn.execute(path.read_bytes())


def stored_vector(row: np.ndarray) -> np.ndarray | None:
    """The value written to chunks.embedding: the row, or NULL (None) for a passage the model refused."""
    return None if is_rejected(row) else row


def replace_chunks(
    conn: Connection,
    ref: DocumentRef,
    document: IngestDocument,
    chunks: Sequence[Chunk],
    vectors: np.ndarray,
    strategy: str,
) -> int:
    """Replace every chunk of one document (for one strategy) in a single transaction.

    Returns the number of chunks inserted.
    """
    if ref.document_id != document.id:
        raise ValueError(f"Document id mismatch: ref has {ref.document_id!r}, document has {document.id!r}")
    expected_shape = (len(chunks), 1024)
    if vectors.shape != expected_shape:
        raise ValueError(f"Expected vectors shape {expected_shape}; got {vectors.shape}")

    rows = [
        (
            ref.organization_id,
            ref.case_room_id,
            ref.document_id,
            document.title,
            document.type,
            document.date,
            document.language,
            strategy,
            chunk.part,
            chunk.parts,
            chunk.section,
            chunk.start,
            chunk.end,
            chunk.text,
            stored_vector(vectors[index]),
        )
        for index, chunk in enumerate(chunks)
    ]

    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute(
            """
            DELETE FROM chunks
            WHERE kind = 'document'
              AND organization_id = %s
              AND case_room_id = %s
              AND source_id = %s
              AND strategy = %s
            """,
            (ref.organization_id, ref.case_room_id, ref.document_id, strategy),
        )

        if rows:
            cursor.executemany(
                """
                INSERT INTO chunks (
                    kind, organization_id, case_room_id, source_id,
                    title, doc_type, doc_date, language, strategy,
                    part, parts, section, char_start, char_end, text, embedding
                )
                VALUES (
                    'document', %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s
                )
                """,
                rows,
            )

    return len(rows)


def delete_chunks(conn: Connection, ref: DocumentRef) -> int:
    """Delete every chunk of one document, whatever the strategy. Returns the rows deleted."""
    with conn.transaction():
        cursor = conn.execute(
            """
            DELETE FROM chunks
            WHERE kind = 'document'
              AND organization_id = %s
              AND case_room_id = %s
              AND source_id = %s
            """,
            (ref.organization_id, ref.case_room_id, ref.document_id),
        )
    return cursor.rowcount


def list_case_chunks(conn: Connection, organization_id: str, case_room_id: str, strategy: str) -> list[StoredChunk]:
    """Every chunk of one case, ordered by source_id then part (Handout 1, Bài 4)."""
    # Column order must match the StoredChunk fields, because rows are unpacked positionally.
    sql = """SELECT id, case_room_id, organization_id, source_id, kind, title, doc_date,
               part, parts, section, text, reference, published
        FROM chunks
        WHERE kind = 'document'
        AND organization_id = %s
        AND case_room_id = %s
        AND strategy = %s
        ORDER BY source_id, part"""
    rows = conn.execute(sql, (organization_id, case_room_id, strategy)).fetchall()

    return [StoredChunk(*row) for row in rows]


def dense_search(
    conn: Connection,
    organization_id: str,
    case_room_id: str,
    query_vector: np.ndarray,
    k: int,
    strategy: str,
    kinds: Sequence[str] = ("document",),
    iterative_scan: str = "relaxed_order",
) -> list[tuple[StoredChunk, float]]:
    """The k chunks closest to query_vector, with their cosine similarity (Handout 1 Bài 4; Handout 2 Bài 11).

    `kinds` picks the sources, with two branches joined by OR:
    - "document": chunks of this organization's case room (only when "document" is in kinds);
    - "guideline" / "literature": knowledge chunks with no case room, from the shared library
      (organization_id NULL) or from this organization's own library.
    Another organization's private library is never returned.

    HNSW first finds its nearest candidates, then applies the WHERE filter, so a selective
    filter can silently return fewer than k rows. `iterative_scan` (pgvector >= 0.8) makes the
    index keep scanning until k rows pass; "off" disables it. relaxed_order may return rows
    slightly out of order, so the result is sorted again here.
    """
    knowledge_kinds = [kind for kind in kinds if kind != "document"]
    sql = """SELECT id, case_room_id, organization_id, source_id, kind, title, doc_date,
            part, parts, section, text, reference, published,
            1 - (embedding <=> %(q)s::vector) AS score
        FROM chunks
        WHERE strategy = %(strategy)s
          AND embedding IS NOT NULL
          AND (
                (%(want_documents)s AND kind = 'document'
                 AND organization_id = %(organization_id)s AND case_room_id = %(case_room_id)s)
             OR (kind = ANY(%(knowledge_kinds)s::text[]) AND case_room_id IS NULL
                 AND (organization_id IS NULL OR organization_id = %(organization_id)s))
          )
        ORDER BY embedding <=> %(q)s::vector
        LIMIT %(k)s"""

    params = {
        "organization_id": organization_id,
        "case_room_id": case_room_id,
        "strategy": strategy,
        "want_documents": "document" in kinds,
        "knowledge_kinds": knowledge_kinds,
        "q": query_vector,
        "k": k,
    }
    with conn.transaction():
        # set_config(..., true) is SET LOCAL with a bound parameter: it lasts until this transaction ends.
        conn.execute("SELECT set_config('hnsw.iterative_scan', %s, true)", (iterative_scan,))
        rows = conn.execute(sql, params).fetchall()

    results = [(StoredChunk(*row[:13]), float(row[13])) for row in rows]
    results.sort(key=lambda pair: pair[1], reverse=True)
    return results


def list_knowledge_chunks(conn: Connection, strategy: str) -> list[StoredChunk]:
    """Every guideline and literature chunk of every library, for one strategy, in id order.

    The in-memory BM25 index of the knowledge library is built from these; it filters by
    organization at search time, so one index serves every organization.
    """
    sql = """SELECT id, case_room_id, organization_id, source_id, kind, title, doc_date,
               part, parts, section, text, reference, published
        FROM chunks
        WHERE kind <> 'document' AND strategy = %(strategy)s
        ORDER BY id"""
    rows = conn.execute(sql, {"strategy": strategy}).fetchall()
    return [StoredChunk(*row) for row in rows]


def knowledge_version(conn: Connection, strategy: str) -> str:
    """A string that changes whenever the knowledge library of this strategy changes.

    Count, highest id and latest updated_at together: an insert raises the id and updated_at,
    a delete lowers the count, and replacing a source does both.
    """
    row = conn.execute(
        """SELECT count(*), coalesce(max(id), 0), coalesce(max(updated_at)::text, '')
        FROM chunks WHERE kind <> 'document' AND strategy = %(strategy)s""",
        {"strategy": strategy},
    ).fetchone()
    assert row is not None  # an aggregate without GROUP BY always returns one row
    return f"{row[0]}:{row[1]}:{row[2]}"


def get_source_hash(conn: Connection, source_id: str, organization_id: str | None, strategy: str) -> str | None:
    """The content hash stored for one knowledge source in one library and strategy, or None if it was never ingested.

    Only knowledge rows are read (kind is not 'document'), so a case document with the same id never
    counts. A NULL hash (rows from before Bài 10) is returned as None too, so the source is ingested again."""
    sql = """
            SELECT content_sha256 FROM chunks
            WHERE source_id = %(source_id)s
            AND kind IS DISTINCT FROM 'document'
            AND organization_id IS NOT DISTINCT FROM %(organization_id)s
            AND strategy = %(strategy)s
            LIMIT 1
            """
    params = {
        "source_id": source_id,
        "organization_id": organization_id,
        "strategy": strategy,
    }
    fetched = conn.execute(sql, params).fetchone()
    if fetched is None:
        return None

    source_hashed: str | None = fetched[0]
    return source_hashed


def replace_knowledge_chunks(
    conn: Connection,
    doc: KnowledgeDoc,
    organization_id: str | None,
    chunks: Sequence[Chunk],
    vectors: np.ndarray,
    content_sha256: str,
    strategy: str,
) -> int:
    """Replace every chunk of one knowledge source (one library, one strategy) in a single transaction.

    Deletes the old rows with kind <> 'document' (never a case document, and also rows of an older kind
    of the same id), then inserts one row per chunk with case_room_id NULL and the manifest metadata.
    Returns the number of chunks inserted."""
    expected_shape = (len(chunks), 1024)
    if vectors.shape != expected_shape:
        raise ValueError(f"Expected vectors shape {expected_shape}; got {vectors.shape}")

    # Values that are the same for every chunk of this source.
    shared: dict[str, object] = {
        "kind": doc.kind,
        "organization_id": organization_id,  # None = shared library
        "source_id": doc.id,
        "title": doc.title,
        "language": doc.language,
        "strategy": strategy,
        "reference": doc.reference,
        "published": doc.published,
        "content_sha256": content_sha256,
    }
    # One dict per chunk: the shared values plus this chunk's own.
    # case_room_id, doc_type and doc_date are left out of the INSERT, so they stay NULL;
    # created_at and updated_at get their DEFAULT now().
    rows = [
        shared
        | {
            "part": chunk.part,
            "parts": chunk.parts,
            "section": chunk.section,
            "char_start": chunk.start,
            "char_end": chunk.end,
            "text": chunk.text,
            "embedding": stored_vector(vectors[index]),
        }
        for index, chunk in enumerate(chunks)
    ]
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute(
            """
            DELETE FROM chunks
            WHERE kind <> 'document'
                AND organization_id IS NOT DISTINCT FROM %(organization_id)s
                AND source_id = %(source_id)s
                AND strategy = %(strategy)s
            """,
            {"organization_id": organization_id, "source_id": doc.id, "strategy": strategy},
        )
        if rows:
            cursor.executemany(
                """
                INSERT INTO chunks (
                    kind, organization_id, source_id, title, language, strategy,
                    reference, published, content_sha256,
                    part, parts, section, char_start, char_end, text, embedding
                )
                VALUES (
                    %(kind)s, %(organization_id)s, %(source_id)s, %(title)s, %(language)s, %(strategy)s,
                    %(reference)s, %(published)s, %(content_sha256)s,
                    %(part)s, %(parts)s, %(section)s, %(char_start)s, %(char_end)s, %(text)s, %(embedding)s
                )
                """,
                rows,
            )

    return len(rows)


def list_knowledge_source_ids(conn: Connection, organization_id: str | None) -> set[str]:
    """Every knowledge source id stored for one library (organization_id None = the shared one), all strategies."""
    sql_query = """SELECT DISTINCT source_id
                    FROM chunks
                    WHERE kind <> 'document'
                    AND organization_id IS NOT DISTINCT FROM %(organization_id)s;
                    """
    factors = conn.execute(sql_query, {"organization_id": organization_id}).fetchall()
    sources_ids_set: set[str] = {factor[0] for factor in factors}
    return sources_ids_set


def delete_knowledge_sources(conn: Connection, organization_id: str | None, source_ids: Sequence[str]) -> int:
    """Delete every chunk of these knowledge sources in one library, under every strategy.

    organization_id None is the shared library. Case documents are never touched, even
    with the same source_id. Returns the number of rows deleted.
    """
    if not source_ids:
        return 0
    with conn.transaction():
        cursor = conn.execute(
            """
            DELETE FROM chunks
            WHERE kind <> 'document'
              AND organization_id IS NOT DISTINCT FROM %(organization_id)s
              AND source_id = ANY(%(source_ids)s)
            """,
            {"organization_id": organization_id, "source_ids": list(source_ids)},
        )
    return cursor.rowcount


def list_source_chunks(
    conn: Connection, organization_id: str, case_room_id: str, source_id: str, strategy: str
) -> list[StoredChunk]:
    """Every chunk of one case document for one strategy, in part order (the input of build_source_graph)."""
    sql = """SELECT id, case_room_id, organization_id, source_id, kind, title, doc_date,
               part, parts, section, text, reference, published
        FROM chunks
        WHERE kind = 'document'
          AND organization_id = %(organization_id)s
          AND case_room_id = %(case_room_id)s
          AND source_id = %(source_id)s
          AND strategy = %(strategy)s
        ORDER BY part"""
    params = {
        "organization_id": organization_id,
        "case_room_id": case_room_id,
        "source_id": source_id,
        "strategy": strategy,
    }
    rows = conn.execute(sql, params).fetchall()
    return [StoredChunk(*row) for row in rows]


def get_chunks_by_ids(
    conn: Connection, ids: Sequence[int], organization_id: str, case_room_id: str
) -> list[StoredChunk]:
    """The stored text of the chunk ids the graph returned, for one case only, in the order of `ids`.

    The organization and case filter is repeated here although the Cypher query already applied
    it: defense in depth, a graph bug must not leak another case's text. An id that comes back
    with no row means the graph and Postgres disagree (a document deleted from one but not the
    other): it is dropped with a warning instead of failing the request.
    """
    if not ids:
        return []
    sql = """SELECT id, case_room_id, organization_id, source_id, kind, title, doc_date,
               part, parts, section, text, reference, published
        FROM chunks
        WHERE id = ANY(%(ids)s)
          AND kind = 'document'
          AND organization_id = %(organization_id)s
          AND case_room_id = %(case_room_id)s"""
    params = {"ids": list(ids), "organization_id": organization_id, "case_room_id": case_room_id}
    by_id = {row[0]: StoredChunk(*row) for row in conn.execute(sql, params).fetchall()}
    missing = [chunk_id for chunk_id in ids if chunk_id not in by_id]
    if missing:
        logger.warning(
            "graph returned chunk ids %s not found in Postgres for organization %s, case room %s",
            missing,
            organization_id,
            case_room_id,
        )
    return [by_id[chunk_id] for chunk_id in ids if chunk_id in by_id]
