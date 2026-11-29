from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from psycopg import Connection

from ..schemas import IngestDocument

if TYPE_CHECKING:
    # Only type hints here. Importing these modules at runtime can load
    # cyclically through app.ingest or app.knowledge.
    from ..ingest.chunking import Chunk
    from ..ingest.knowledge import KnowledgeDoc

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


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
    """Create the pgvector extension, the chunks table and its indexes if missing."""
    with conn.transaction():
        conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))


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
            vectors[index],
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
    conn: Connection, organization_id: str, case_room_id: str, query_vector: np.ndarray, k: int, strategy: str
) -> list[tuple[StoredChunk, float]]:
    """The k chunks of one case closest to query_vector, with their cosine similarity (Handout 1, Bài 4)."""
    sql = """SELECT id, case_room_id, organization_id, source_id, kind, title, doc_date,
            part, parts, section, text, reference, published, 
            1 - (embedding <=> %(q)s::vector) AS score 
        FROM chunks
        WHERE kind = 'document'
        AND organization_id = %(organization_id)s
        AND case_room_id = %(case_room_id)s
        AND strategy = %(strategy)s
        ORDER BY embedding <=> %(q)s::vector
        LIMIT %(k)s"""

    params = {
        "organization_id": organization_id,
        "case_room_id": case_room_id,
        "strategy": strategy,
        "q": query_vector,
        "k": k,
    }
    rows = conn.execute(sql, params).fetchall()

    res = []
    for row in rows:
        res.append((StoredChunk(*row[:13]), row[13]))
    return res

def get_source_hash(conn: Connection, source_id: str, organization_id: str | None, strategy: str) -> str | None:
    sql = """
            SELECT content_sha256 FROM chunks
            WHERE source_id = %(source_id)s
            AND kind IS DISTINCT FROM 'document'
            AND organization_id IS NOT DISTINCT FROM %(organization_id)s
            AND strategy = %(strategy)s
            LIMIT 1
            """
    params = {
        "source_id" : source_id,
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
        strategy: str) -> int:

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
            "embedding": vectors[index],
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

