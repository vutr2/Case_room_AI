"""Tests for the semantic cache (Handout 3, Bài 22). Each test runs in its own empty schema."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import psycopg
import pytest

from app.cache.semantic import CacheLookup, lookup, purge_expired, store
from app.store.chunks import ensure_schema

from .fakes import fake_embed
from .helpers import first_value

pytestmark = pytest.mark.db

ANSWER = {"answer": "HER2 dương tính (3+) [1].", "confidence": "high"}


def scope(**overrides: str) -> CacheLookup:
    """A lookup for case c1 of org1 at record version v1; override any scope field."""
    fields = {
        "organization_id": "org1",
        "case_room_id": "c1",
        "record_version": "v1",
        "prompt_version": "p1",
        "model": "nemotron",
        "question": "HER2 status?",
        **overrides,
    }
    return CacheLookup.model_validate(fields)


@pytest.fixture
def cache_conn(conn: psycopg.Connection) -> psycopg.Connection:
    """The test connection with every table created, autocommit for simple statements."""
    ensure_schema(conn)
    conn.autocommit = True
    return conn


def vec(text: str) -> np.ndarray:
    """The fake embedding of one text."""
    vector: np.ndarray = fake_embed([text])[0]
    return vector


def test_the_same_question_hits_with_similarity_one(cache_conn: psycopg.Connection) -> None:
    """Stored then looked up with the same vector and scope: a hit, the answer back, hit_count 1."""
    store(cache_conn, scope(), vec("HER2 status?"), ANSWER, timedelta(hours=24))
    hit = lookup(cache_conn, scope(), vec("HER2 status?"), threshold=0.95)
    assert hit.hit and hit.answer == ANSWER
    assert hit.similarity == pytest.approx(1.0, abs=1e-5)
    assert first_value(cache_conn.execute("SELECT hit_count FROM semantic_cache").fetchone()) == 1


def test_another_record_version_never_hits_even_for_the_identical_question(cache_conn: psycopg.Connection) -> None:
    """Handout test: the record changed (v2), so the v1 answer is invisible."""
    store(cache_conn, scope(), vec("HER2 status?"), ANSWER, timedelta(hours=24))
    miss = lookup(cache_conn, scope(record_version="v2"), vec("HER2 status?"), threshold=0.0)
    assert not miss.hit and miss.similarity is None


@pytest.mark.parametrize(
    "field,value",
    [("organization_id", "org2"), ("case_room_id", "c2"), ("prompt_version", "p2"), ("model", "other")],
)
def test_every_scope_column_isolates(cache_conn: psycopg.Connection, field: str, value: str) -> None:
    """Organization, case, prompt version and model are matched exactly, like the record version."""
    store(cache_conn, scope(), vec("HER2 status?"), ANSWER, timedelta(hours=24))
    assert not lookup(cache_conn, scope(**{field: value}), vec("HER2 status?"), threshold=0.0).hit


def test_below_the_threshold_is_a_miss_that_reports_the_similarity(cache_conn: psycopg.Connection) -> None:
    """A different question in scope is compared, but under the threshold it does not hit."""
    store(cache_conn, scope(), vec("HER2 status?"), ANSWER, timedelta(hours=24))
    miss = lookup(cache_conn, scope(), vec("ER status?"), threshold=0.9)
    assert not miss.hit and miss.similarity is not None and miss.similarity < 0.9
    assert first_value(cache_conn.execute("SELECT hit_count FROM semantic_cache").fetchone()) == 0


def test_an_expired_row_never_hits_and_purge_deletes_only_expired_rows(cache_conn: psycopg.Connection) -> None:
    """Handout test: expired rows are invisible to lookup, and purge_expired removes exactly them."""
    store(cache_conn, scope(), vec("HER2 status?"), ANSWER, timedelta(hours=24))
    store(cache_conn, scope(case_room_id="c2"), vec("HER2 status?"), ANSWER, timedelta(hours=24))
    cache_conn.execute("UPDATE semantic_cache SET expires_at = now() - interval '1 second' WHERE case_room_id = 'c1'")
    assert not lookup(cache_conn, scope(), vec("HER2 status?"), threshold=0.0).hit
    assert purge_expired(cache_conn) == 1
    assert [row[0] for row in cache_conn.execute("SELECT case_room_id FROM semantic_cache").fetchall()] == ["c2"]


def test_the_question_text_is_not_stored(cache_conn: psycopg.Connection) -> None:
    """Only the vector is kept: no column holds the question."""
    store(cache_conn, scope(question="Bệnh nhân Nguyễn Văn A có HER2?"), vec("x"), ANSWER, timedelta(hours=1))
    row = cache_conn.execute("SELECT row_to_json(s)::text FROM semantic_cache s").fetchone()
    assert "Nguyễn" not in first_value(row)
