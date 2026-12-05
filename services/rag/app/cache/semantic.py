"""Semantic cache of case answers (Handout 3, Bài 22).

A question close in meaning to one already answered, on the SAME version of the same case record,
with the same prompt version and model, gets the earlier answer back. Only `case_question` uses it,
and only once evals/run_cache_eval.py has shown a threshold with zero wrong hits on the hard pairs.

The scope is matched exactly (five columns plus expiry); similarity only decides inside it. The
question text is never stored, only its vector, and every row expires.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

import numpy as np
from psycopg import Connection
from pydantic import Field

from ..schemas import Request, Response

logger = logging.getLogger(__name__)


class CacheLookup(Request):
    """Body of POST /v1/semantic-cache/lookup: the exact scope, plus the question to embed."""

    organization_id: str = Field(min_length=1)
    case_room_id: str = Field(min_length=1)
    record_version: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    model: str = Field(min_length=1)
    question: str = Field(min_length=1, max_length=2000)


class CacheStore(CacheLookup):
    """Body of POST /v1/semantic-cache/store: the lookup scope plus the answer to keep."""

    answer: dict[str, Any]


class CacheHit(Response):
    """Reply of a lookup: the answer when the best match in scope reaches the threshold."""

    hit: bool
    similarity: float | None = None
    answer: dict[str, Any] | None = None


def scope_params(req: CacheLookup) -> dict[str, str]:
    """The five scope columns of a request, as query parameters."""
    return {
        "organization_id": req.organization_id,
        "case_room_id": req.case_room_id,
        "record_version": req.record_version,
        "prompt_version": req.prompt_version,
        "model": req.model,
    }


def lookup(conn: Connection, req: CacheLookup, vector: np.ndarray, threshold: float) -> CacheHit:
    """The best live answer in the exact scope, if its cosine similarity with `vector` is >= threshold.

    `<=>` is pgvector's cosine distance, so similarity = 1 - distance. A hit increments hit_count.
    A row of another record version, prompt version, model, case or organization is never even
    compared, however close its question is.
    """
    row = conn.execute(
        """
        SELECT id, 1 - (question_vector <=> %(vector)s) AS similarity, answer
        FROM semantic_cache
        WHERE organization_id = %(organization_id)s AND case_room_id = %(case_room_id)s
          AND record_version = %(record_version)s AND prompt_version = %(prompt_version)s
          AND model = %(model)s AND expires_at > now()
        ORDER BY question_vector <=> %(vector)s
        LIMIT 1
        """,
        {**scope_params(req), "vector": vector},
    ).fetchone()
    if row is None:
        return CacheHit(hit=False)
    row_id, similarity, answer = row
    if float(similarity) < threshold:
        return CacheHit(hit=False, similarity=float(similarity))
    conn.execute("UPDATE semantic_cache SET hit_count = hit_count + 1 WHERE id = %s", (row_id,))
    return CacheHit(hit=True, similarity=float(similarity), answer=answer)


def store(conn: Connection, req: CacheLookup, vector: np.ndarray, answer: dict[str, Any], ttl: timedelta) -> None:
    """Keep one answer for the scope of `req`, expiring `ttl` from now (database clock)."""
    conn.execute(
        """
        INSERT INTO semantic_cache
            (organization_id, case_room_id, record_version, prompt_version, model,
             question_vector, answer, expires_at)
        VALUES (%(organization_id)s, %(case_room_id)s, %(record_version)s, %(prompt_version)s, %(model)s,
                %(vector)s, %(answer)s::jsonb, now() + %(ttl)s)
        """,
        {**scope_params(req), "vector": vector, "answer": json.dumps(answer), "ttl": ttl},
    )


def purge_expired(conn: Connection) -> int:
    """Delete every expired row; returns how many. Called by the purge_cache job (Bài 23)."""
    deleted = conn.execute("DELETE FROM semantic_cache WHERE expires_at <= now()").rowcount
    logger.info("semantic cache purge", extra={"deleted": deleted})
    return deleted
