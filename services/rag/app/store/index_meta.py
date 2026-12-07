"""Which embedding model made the stored vectors, and the guard that stops two models mixing."""

from __future__ import annotations

from psycopg import Connection

EMBEDDING_MODEL_KEY = "embedding_model"
# Every index built before index_meta existed was embedded with bge-m3 (the only model this
# service used until the NVIDIA switch), so an unrecorded non-empty index is recorded as that.
LEGACY_EMBEDDING_MODEL = "BAAI/bge-m3"


class IndexModelMismatch(RuntimeError):
    """The index was embedded with another model than the configured one."""

    def __init__(self, stored: str, configured: str) -> None:
        """Name both models and the two ways out."""
        super().__init__(
            f"the index was embedded with {stored!r} but EMBEDDING_MODEL is {configured!r}. "
            f"Re-embed it (uv run python -m scripts.reembed) or set EMBEDDING_MODEL={stored!r}."
        )
        self.stored = stored
        self.configured = configured


def stored_embedding_model(conn: Connection) -> str | None:
    """The recorded embedding model, or None when nothing is recorded yet."""
    row = conn.execute("SELECT value FROM index_meta WHERE key = %s", (EMBEDDING_MODEL_KEY,)).fetchone()
    return None if row is None else str(row[0])


def set_embedding_model(conn: Connection, model: str) -> None:
    """Record `model` as the one that made every stored vector (scripts/reembed.py, after re-embedding)."""
    conn.execute(
        """
        INSERT INTO index_meta (key, value) VALUES (%s, %s)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
        """,
        (EMBEDDING_MODEL_KEY, model),
    )


def check_embedding_model(conn: Connection, configured: str) -> None:
    """Raise IndexModelMismatch unless the index's vectors come from `configured`.

    First use of a database: an empty index records `configured`; a non-empty index with no
    record predates index_meta and is recorded as LEGACY_EMBEDDING_MODEL (then compared).
    Runs in one transaction, so two processes starting together record one value.
    """
    with conn.transaction():
        conn.execute("LOCK TABLE index_meta IN SHARE ROW EXCLUSIVE MODE")
        stored = stored_embedding_model(conn)
        if stored is None:
            has_vectors = conn.execute("SELECT EXISTS (SELECT 1 FROM chunks)").fetchone()
            stored = LEGACY_EMBEDDING_MODEL if has_vectors and has_vectors[0] else configured
            set_embedding_model(conn, stored)
    if stored != configured:
        raise IndexModelMismatch(stored, configured)
