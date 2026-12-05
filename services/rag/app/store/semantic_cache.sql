-- Semantic cache of case answers (Handout 3, Bài 22). Applied by ensure_schema() after schema.sql.
--
-- One row = one answer the web app chose to keep, for one exact scope: organization, case, record
-- version, prompt version and model. The question text is NOT stored, only its vector; the vector is
-- still sensitive, so every row expires (24 h by default) and purge_expired() deletes it.
--
-- No HNSW index: a (case, record version) has a few dozen rows at most, so an exact scan inside the
-- scope is fast and always right.
CREATE TABLE IF NOT EXISTS semantic_cache (
    id               bigserial PRIMARY KEY,
    organization_id  text NOT NULL,
    case_room_id     text NOT NULL,
    record_version   text NOT NULL,
    prompt_version   text NOT NULL,
    model            text NOT NULL,
    question_vector  vector(1024) NOT NULL,
    answer           jsonb NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    expires_at       timestamptz NOT NULL,
    hit_count        integer NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS semantic_cache_scope_idx
    ON semantic_cache (organization_id, case_room_id, record_version, prompt_version, model);

CREATE INDEX IF NOT EXISTS semantic_cache_expires_idx ON semantic_cache (expires_at);
