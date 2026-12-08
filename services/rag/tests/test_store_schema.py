"""Tests for app.store.chunks.ensure_schema.

Each test runs in its own empty Postgres schema (see the `conn` fixture in conftest.py),
so the real `chunks` table is never touched.
"""

import threading
from typing import Any

import psycopg
import pytest
from psycopg import errors, sql

from app.store.chunks import SCHEMA_LOCK_KEY, ensure_schema

from .helpers import connect_to, first_value

pytestmark = pytest.mark.db

ONES = "[" + ",".join(["1"] * 1024) + "]"


def insert_row(conn: psycopg.Connection, **overrides: Any) -> None:
    """Insert one row with valid defaults; pass keyword arguments to change columns."""
    row = {
        "kind": "document",
        "organization_id": "org-1",
        "case_room_id": "case-1",
        "source_id": "doc-1",
        "title": "Pathology report",
        "language": "vi",
        "strategy": "section",
        "part": 1,
        "parts": 1,
        "char_start": 0,
        "char_end": 10,
        "text": "HER2 3+.",
        "embedding": ONES,
    } | overrides
    query = sql.SQL("INSERT INTO chunks ({}) VALUES ({})").format(
        sql.SQL(", ").join(map(sql.Identifier, row)),
        sql.SQL(", ").join(sql.Placeholder() * len(row)),
    )
    conn.execute(query, list(row.values()))


def tables(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
    ).fetchall()
    return [r[0] for r in rows]


# --- The table exists --------------------------------------------------------


def test_creates_the_chunks_table(conn: psycopg.Connection) -> None:
    assert "chunks" not in tables(conn)
    ensure_schema(conn)
    assert "chunks" in tables(conn)


def test_running_twice_does_not_fail(conn: psycopg.Connection) -> None:
    ensure_schema(conn)
    ensure_schema(conn)
    assert "chunks" in tables(conn)


def test_the_table_is_committed(conn: psycopg.Connection, db_url: str, db_schema: str) -> None:
    # A second, separate connection only sees the table if ensure_schema committed.
    ensure_schema(conn)
    with connect_to(db_url, db_schema) as other:
        assert "chunks" in tables(other)


def test_waits_for_another_process_creating_the_schema(conn: psycopg.Connection, db_url: str, db_schema: str) -> None:
    """Two uvicorn workers start at once: the second waits for the first's lock, then finds the tables."""
    with connect_to(db_url, db_schema) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (SCHEMA_LOCK_KEY,))
        worker = threading.Thread(target=ensure_schema, args=(conn,))
        worker.start()
        worker.join(timeout=0.5)
        assert worker.is_alive(), "ensure_schema must wait while another session holds the lock"

        other.execute("SELECT pg_advisory_unlock(%s)", (SCHEMA_LOCK_KEY,))
        worker.join(timeout=10)
        assert not worker.is_alive()
    assert "chunks" in tables(conn)


def test_running_again_keeps_existing_rows(conn: psycopg.Connection) -> None:
    ensure_schema(conn)
    insert_row(conn)
    conn.commit()

    ensure_schema(conn)

    assert first_value(conn.execute("SELECT count(*) FROM chunks").fetchone()) == 1


# --- The table has the right shape ----------------------------------------


def test_embedding_is_a_1024_dimension_vector(conn: psycopg.Connection) -> None:
    ensure_schema(conn)
    kind = first_value(
        conn.execute(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
        ).fetchone()
    )
    assert kind == "vector(1024)"


def test_creates_the_scope_and_embedding_indexes(conn: psycopg.Connection) -> None:
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema() AND tablename = 'chunks'"
    ).fetchall()
    indexes: dict[str, str] = dict(rows)
    assert "chunks_scope_idx" in indexes
    assert "hnsw" in indexes["chunks_embedding_idx"]
    assert "vector_cosine_ops" in indexes["chunks_embedding_idx"]


# --- The constraints protect the data ----------------------------------------


def test_the_same_chunk_cannot_be_stored_twice(conn: psycopg.Connection) -> None:
    ensure_schema(conn)
    insert_row(conn)
    with pytest.raises(errors.UniqueViolation):
        insert_row(conn)


def test_the_same_document_id_may_exist_in_two_case_rooms(conn: psycopg.Connection) -> None:
    ensure_schema(conn)
    insert_row(conn, case_room_id="case-1")
    insert_row(conn, case_room_id="case-2")
    assert first_value(conn.execute("SELECT count(*) FROM chunks").fetchone()) == 2


def test_a_guideline_without_organization_is_still_unique(conn: psycopg.Connection) -> None:
    # organization_id and case_room_id are NULL for guidelines.
    # Without NULLS NOT DISTINCT, Postgres would accept this duplicate.
    ensure_schema(conn)
    guideline = {"kind": "guideline", "organization_id": None, "case_room_id": None}
    insert_row(conn, **guideline)
    with pytest.raises(errors.UniqueViolation):
        insert_row(conn, **guideline)


def test_a_case_document_must_have_organization_and_case_room(conn: psycopg.Connection) -> None:
    ensure_schema(conn)
    with pytest.raises(errors.CheckViolation):
        insert_row(conn, kind="document", organization_id=None)


def test_kind_must_be_a_known_value(conn: psycopg.Connection) -> None:
    ensure_schema(conn)
    with pytest.raises(errors.CheckViolation):
        insert_row(conn, kind="email")
