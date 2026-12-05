-- Durable job queue of the retrieval service (Handout 3, Bài 23). Applied by ensure_schema().
--
-- Replaces FastAPI BackgroundTasks: a job survives a restart, is retried with backoff, and is
-- claimed by one worker at a time (FOR UPDATE SKIP LOCKED). Payloads hold ids only, never text.
CREATE TABLE IF NOT EXISTS rag_jobs (
    id            bigserial PRIMARY KEY,
    kind          text NOT NULL CHECK (kind IN ('build_graph', 'delete_graph', 'ingest_knowledge', 'purge_cache')),
    payload       jsonb NOT NULL DEFAULT '{}'::jsonb,
    dedupe_key    text,
    status        text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'done', 'dead')),
    attempts      integer NOT NULL DEFAULT 0,
    run_after     timestamptz NOT NULL DEFAULT now(),
    locked_by     text,
    locked_until  timestamptz,
    last_error    text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

-- What claim() scans: pending jobs in run_after order.
CREATE INDEX IF NOT EXISTS rag_jobs_pending_idx ON rag_jobs (run_after) WHERE status = 'pending';

-- At most one PENDING job per dedupe key: uploading a document 5 times gives one build_graph job.
-- A job of the same key that is already RUNNING does not block a new pending one (it may have read
-- the old chunks); claim() waits for the running one to finish before starting the next.
CREATE UNIQUE INDEX IF NOT EXISTS rag_jobs_dedupe_pending_idx ON rag_jobs (dedupe_key) WHERE status = 'pending';

CREATE INDEX IF NOT EXISTS rag_jobs_running_key_idx ON rag_jobs (dedupe_key) WHERE status = 'running';
