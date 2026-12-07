"""Move the index to the configured embedding model: re-embed every stored chunk (no re-chunking).

Run from services/rag, with the NEW model in EMBEDDING_MODEL (the default, NVIDIA's):
    uv run python -m scripts.reembed --dry-run    # how many chunks and model calls, nothing written
    uv run python -m scripts.reembed

Vectors of two models must never mix, so the service refuses to start while index_meta names
another model than EMBEDDING_MODEL (app/store/index_meta.py). This script is the way out:
1. embeds every chunk again, from the text and title already stored (the same "title\\ntext"
   input as ingestion), WITHOUT writing anything: a failed call leaves the index untouched;
2. then, in ONE transaction: writes every vector, empties the semantic cache (its question
   vectors come from the old model) and records the new model in index_meta.
Prints counts only, never chunk text. Synthetic demo data only.
"""

from __future__ import annotations

import argparse
import time

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

from app.config import Settings
from app.resources import Resources
from app.store.chunks import ensure_schema, stored_vector
from app.store.index_meta import LEGACY_EMBEDDING_MODEL, set_embedding_model, stored_embedding_model
from app.text import normalize


def parse_args() -> argparse.Namespace:
    """--dry-run counts the work; --force re-embeds even when index_meta already names the model."""
    parser = argparse.ArgumentParser(description="Re-embed every chunk with EMBEDDING_MODEL.")
    parser.add_argument("--dry-run", action="store_true", help="count chunks and calls, write nothing")
    parser.add_argument("--force", action="store_true", help="re-embed even if the index already uses the model")
    return parser.parse_args()


def embedding_text(title: str, text: str) -> str:
    """The same input ingestion embeds: the normalized title, a newline, the chunk text."""
    return f"{normalize(title)}\n{text}"


def main() -> None:
    """Re-embed, then swap the vectors, the cache and the recorded model in one transaction."""
    args = parse_args()
    settings = Settings()
    if settings.rag_database_url is None:
        raise SystemExit("Miss RAG_DATABASE_URL in ENV")
    target = settings.embedding_model
    with psycopg.connect(settings.rag_database_url.get_secret_value()) as conn:
        ensure_schema(conn)
        register_vector(conn)
        rows = conn.execute("SELECT id, title, text FROM chunks ORDER BY id").fetchall()
        stored = stored_embedding_model(conn) or (LEGACY_EMBEDDING_MODEL if rows else None)
        calls = -(-len(rows) // settings.nvidia_embed_batch)
        print(f"{len(rows)} chunks, index model {stored!r} -> {target!r}, {calls} embedding call(s)")
        if stored == target and not args.force:
            print("Nothing to do: the index already uses this model (--force to re-embed anyway).")
            return
        if args.dry_run:
            return

        started = time.perf_counter()
        res = Resources(settings)
        try:
            vectors = res.embedder().embed_documents([embedding_text(title, text) for _, title, text in rows])
        finally:
            res.close()
        print(f"embedded {len(rows)} chunks in {time.perf_counter() - started:.1f} s")

        with conn.transaction():
            with conn.cursor() as cur:
                cur.executemany(
                    "UPDATE chunks SET embedding = %s, updated_at = now() WHERE id = %s",
                    [
                        (stored_vector(np.asarray(vector, dtype=np.float32)), row[0])
                        for row, vector in zip(rows, vectors, strict=True)
                    ],
                )
            cleared = conn.execute("DELETE FROM semantic_cache").rowcount
            set_embedding_model(conn, target)
        print(f"wrote {len(rows)} vectors, cleared {cleared} semantic cache entries, index model is now {target!r}")


if __name__ == "__main__":
    main()
