-- Applied by ensure_schema() on every startup, inside one transaction.
-- Every statement must be safe to run again on an existing database.

CREATE EXTENSION IF NOT EXISTS vector;

-- Fresh databases get the full table here. Existing ones skip this statement
-- and are upgraded by the ALTER statements below.
CREATE TABLE IF NOT EXISTS chunks (
    id              bigserial PRIMARY KEY,
    kind            text NOT NULL CHECK (kind IN ('document', 'guideline', 'literature')),
    organization_id text,
    case_room_id    text,
    source_id       text NOT NULL,
    title           text NOT NULL,
    doc_type        text,
    doc_date        date,
    language        text NOT NULL,
    strategy        text NOT NULL,
    part            int NOT NULL,
    parts           int NOT NULL,
    section         text,
    char_start      int NOT NULL,
    char_end        int NOT NULL,
    text            text NOT NULL,
    embedding       vector(1024),  -- NULL: the model refused the passage (content safety); BM25 only
    reference       text,         -- citation string, knowledge only
    published       date,         -- publication date, knowledge only
    content_sha256  text,         -- hash of the whole normalized source text
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE NULLS NOT DISTINCT (organization_id, case_room_id, source_id, strategy, part)
);

-- Upgrade tables created before Bài 10.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS reference      text;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS published      date;
-- Nullable: document chunks ingested before Bài 10 have no hash.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS content_sha256 text;
-- NVIDIA's hosted API refuses some passages in its content safety screening: they are kept without
-- a vector (dense search skips them, BM25 still finds them). Upgrade older tables.
ALTER TABLE chunks ALTER COLUMN embedding DROP NOT NULL;
-- Used by knowledge_version() in Bài 11.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS updated_at     timestamptz NOT NULL DEFAULT now();

-- Scope rule, two cases:
--   document              -> organization_id and case_room_id both set
--   guideline/literature  -> case_room_id NULL; organization_id NULL (shared) or set (org library)
-- chunks_check is the unnamed CHECK from Bài 4 (name assigned by Postgres).
-- ADD CONSTRAINT has no IF NOT EXISTS, so drop the new name first to stay re-runnable.
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS chunks_check;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS chunks_scope_check;
ALTER TABLE chunks ADD CONSTRAINT chunks_scope_check CHECK (
       (kind = 'document' AND organization_id IS NOT NULL AND case_room_id IS NOT NULL)
    OR (kind IN ('guideline', 'literature') AND case_room_id IS NULL)
);

CREATE INDEX IF NOT EXISTS chunks_scope_idx     ON chunks (organization_id, case_room_id, kind, strategy);
-- Bài 11 filters knowledge by kind first, then organization_id IS NULL OR = request org.
CREATE INDEX IF NOT EXISTS chunks_kind_org_idx  ON chunks (kind, organization_id);
CREATE INDEX IF NOT EXISTS chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);

-- Bài 12: cache of VALIDATED LLM extractions, so re-running costs no LLM calls.
-- The key holds the model and the prompt version: changing either must not reuse old results.
CREATE TABLE IF NOT EXISTS extraction_cache (
    chunk_sha256   text        NOT NULL,
    model          text        NOT NULL,
    prompt_version text        NOT NULL,
    payload        jsonb       NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (chunk_sha256, model, prompt_version)
);
