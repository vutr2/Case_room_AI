-- Facts about the index itself, applied by ensure_schema(). One row per key.
--
-- embedding_model: the model that made every vector in chunks.embedding and semantic_cache.
-- Vectors of two models live in different spaces: comparing them gives meaningless neighbours
-- without any error. The service refuses to start when this differs from EMBEDDING_MODEL
-- (app/store/index_meta.py); scripts/reembed.py moves an index to another model.
CREATE TABLE IF NOT EXISTS index_meta (
    key         text PRIMARY KEY,
    value       text NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
