"""Tests for multi-source retrieval: case documents + guidelines + literature (Handout 2, Bài 11).

apply_quota, in_scope and KnowledgeIndex need no database. The other tests are marked `db`
and run in their own empty schema, with FakeEmbedder (and FakeReranker for hybrid_rerank).
"""

import datetime as dt
import logging
from collections.abc import Iterator
from typing import Any

import numpy as np
import psycopg
import pytest
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg_pool import ConnectionPool

import app.resources as resources_module
from app.config import Settings
from app.retrieval.knowledge_index import KnowledgeIndex
from app.retrieval.service import apply_quota, in_scope, retrieve
from app.schemas import RetrieveRequest
from app.store.chunks import StoredChunk, dense_search, ensure_schema, knowledge_version, list_knowledge_chunks

from .fakes import FakeReranker, FakeResources, fake_embed
from .helpers import TOKEN

# --- Helpers ------------------------------------------------------------------------


def stored(
    chunk_id: int,
    kind: str = "document",
    organization_id: str | None = "org-a",
    case_room_id: str | None = "case-1",
    text: str = "HER2",
    title: str = "Title",
) -> StoredChunk:
    """A StoredChunk with defaults for the fields these tests do not look at."""
    return StoredChunk(
        id=chunk_id,
        case_room_id=case_room_id,
        organization_id=organization_id,
        source_id=f"src-{chunk_id}",
        kind=kind,
        title=title,
        doc_date=None,
        part=1,
        parts=1,
        section=None,
        text=text,
        reference=None,
        published=None,
    )


def request(kinds: list[str], query: str = "trastuzumab", limit: int = 10, org: str = "org-a") -> RetrieveRequest:
    """A RetrieveRequest for case-1 of an organization."""
    return RetrieveRequest.model_validate(
        {"organizationId": org, "caseRoomId": "case-1", "query": query, "limit": limit, "kinds": kinds}
    )


def settings(**overrides: Any) -> Settings:
    """Settings without the .env file, with overrides."""
    return Settings(_env_file=None, rag_service_token=TOKEN, **overrides)


def add(
    conn: psycopg.Connection,
    *,
    kind: str = "document",
    organization_id: str | None = "org-a",
    case_room_id: str | None = "case-1",
    source_id: str = "src",
    text: str = "HER2",
    title: str = "Title",
    part: int = 1,
    reference: str | None = None,
    published: dt.date | None = None,
    embedding: np.ndarray | None = None,
) -> None:
    """Insert one chunk. Its vector is fake_embed(text), so querying with the same text finds it first."""
    row = {
        "kind": kind,
        "organization_id": organization_id,
        "case_room_id": case_room_id,
        "source_id": source_id,
        "title": title,
        "language": "en",
        "strategy": "section",
        "part": part,
        "parts": part,
        "char_start": 0,
        "char_end": len(text),
        "text": text,
        "reference": reference,
        "published": published,
        "embedding": fake_embed([text])[0] if embedding is None else embedding,
    }
    query = sql.SQL("INSERT INTO chunks ({}) VALUES ({})").format(
        sql.SQL(", ").join(map(sql.Identifier, row)), sql.SQL(", ").join(sql.Placeholder() * len(row))
    )
    conn.execute(query, list(row.values()))


@pytest.fixture
def pool(db_url: str, db_schema: str) -> Iterator[ConnectionPool]:
    """A pool like the one in app/resources.py, pointed at the test schema."""
    with ConnectionPool(
        db_url,
        kwargs={"options": f"-c search_path={db_schema},public"},
        min_size=1,
        max_size=3,
        configure=register_vector,
        open=True,
    ) as p:
        with p.connection() as conn:
            ensure_schema(conn)
        yield p


def resources(pool: ConnectionPool, **overrides: Any) -> FakeResources:
    """FakeResources on the test pool with a FakeReranker and these settings."""
    return FakeResources(settings(**overrides), pool=pool, reranker=FakeReranker())


# --- apply_quota (no database) ----------------------------------------------------------


def ranked(kinds: str) -> list[tuple[StoredChunk, float]]:
    """A ranking from a string: "d" = case document, "g" = guideline, best first."""
    return [
        (stored(i, kind="document" if k == "d" else "guideline", case_room_id="case-1" if k == "d" else None), 1.0)
        for i, k in enumerate(kinds)
    ]


def kinds_of(result: list[tuple[StoredChunk, float]]) -> str:
    """The ranking as a string, "d" per document and "g" per guideline."""
    return "".join("d" if chunk.kind == "document" else "g" for chunk, _ in result)


def test_quota_caps_knowledge_at_its_share_of_the_limit() -> None:
    # 10 passages, share 0.5: at most 5 guidelines, even though they rank first.
    """Quota caps knowledge at its share of the limit."""
    assert kinds_of(apply_quota(ranked("g" * 8 + "d" * 8), 10, 0.5)) == "ggggg" + "ddddd"


def test_quota_keeps_the_ranking_order() -> None:
    # Positions 0-9 are "gdgdggggdd"; with limit 6 and 3 guidelines allowed: 0 g, 1 d, 2 g, 3 d, 4 g, 8 d.
    """Quota keeps the ranking order."""
    result = apply_quota(ranked("gdgdggggdd"), 6, 0.5)
    assert [chunk.id for chunk, _ in result] == [0, 1, 2, 3, 4, 8]


def test_quota_gives_free_places_to_knowledge_when_documents_run_out() -> None:
    # Only 2 case documents: the 8 other places go to the best skipped guidelines.
    """Quota gives free places to knowledge when documents run out."""
    result = apply_quota(ranked("g" * 12 + "dd"), 10, 0.5)
    assert len(result) == 10
    assert kinds_of(result).count("d") == 2


def test_quota_with_only_knowledge_requested_fills_the_whole_limit() -> None:
    """Quota with only knowledge requested fills the whole limit."""
    assert kinds_of(apply_quota(ranked("g" * 20), 10, 0.5)) == "g" * 10


def test_quota_share_zero_allows_knowledge_only_when_documents_run_out() -> None:
    """Quota share zero allows knowledge only when documents run out."""
    assert kinds_of(apply_quota(ranked("ggddd"), 3, 0.0)) == "ddd"
    assert kinds_of(apply_quota(ranked("ggd"), 3, 0.0)) == "ggd"


def test_quota_never_returns_more_than_the_limit() -> None:
    """Quota never returns more than the limit."""
    assert len(apply_quota(ranked("dg" * 30), 7, 0.5)) == 7
    assert apply_quota([], 10, 0.5) == []


# --- in_scope: the last guard (no database) -----------------------------------------------


@pytest.mark.parametrize(
    ("chunk", "kinds", "allowed"),
    [
        (stored(1), ["document"], True),
        (stored(1, case_room_id="case-2"), ["document"], False),  # another case
        (stored(1, organization_id="org-b"), ["document"], False),  # another organization
        (stored(1), ["guideline"], False),  # documents not asked for
        (stored(1, "guideline", None, None), ["guideline"], True),  # shared library
        (stored(1, "guideline", "org-a", None), ["guideline"], True),  # own library
        (stored(1, "guideline", "org-b", None), ["guideline"], False),  # another org's library
        (stored(1, "guideline", None, "case-1"), ["guideline"], False),  # knowledge with a case room
        (stored(1, "literature", None, None), ["guideline"], False),  # kind not asked for
    ],
)
def test_in_scope(chunk: StoredChunk, kinds: list[str], allowed: bool) -> None:
    """In scope."""
    assert in_scope(chunk, request(kinds)) is allowed


def test_in_scope_logs_what_it_drops(caplog: pytest.LogCaptureFixture) -> None:
    """In scope logs what it drops."""
    with caplog.at_level(logging.WARNING, logger="app.retrieval.service"):
        in_scope(stored(7, organization_id="org-b"), request(["document"]))
    assert "dropped chunk 7" in caplog.text


# --- KnowledgeIndex (no database) ---------------------------------------------------------


def test_knowledge_index_filters_by_organization_before_cutting_the_top_k() -> None:
    # org-b's 20 guidelines match better ("trastuzumab" twice); with k=1, org-a's one must still come back.
    """Knowledge index filters by organization before cutting the top k."""
    rows = [stored(i, "guideline", "org-b", None, "trastuzumab trastuzumab") for i in range(20)]
    rows.append(stored(100, "guideline", "org-a", None, "trastuzumab dosing"))
    hits = KnowledgeIndex.build(rows, "v1", "section").search("trastuzumab", "org-a", ["guideline"], k=1)
    assert [chunk_id for chunk_id, _ in hits] == [100]


def test_knowledge_index_returns_shared_and_own_library_only() -> None:
    """Knowledge index returns shared and own library only."""
    rows = [
        stored(1, "guideline", None, None, "trastuzumab"),
        stored(2, "guideline", "org-a", None, "trastuzumab"),
        stored(3, "guideline", "org-b", None, "trastuzumab"),
    ]
    hits = KnowledgeIndex.build(rows, "v1", "section").search("trastuzumab", "org-a", ["guideline"], k=10)
    assert {chunk_id for chunk_id, _ in hits} == {1, 2}


def test_knowledge_index_filters_by_kind() -> None:
    """Knowledge index filters by kind."""
    rows = [stored(1, "guideline", None, None, "trastuzumab"), stored(2, "literature", None, None, "trastuzumab")]
    index = KnowledgeIndex.build(rows, "v1", "section")
    assert [cid for cid, _ in index.search("trastuzumab", "org-a", ["literature"], 10)] == [2]


def test_knowledge_index_matches_words_found_only_in_the_title() -> None:
    """Knowledge index matches words found only in the title."""
    rows = [stored(1, "guideline", None, None, text="Hold the drug.", title="Trastuzumab cardiotoxicity")]
    assert KnowledgeIndex.build(rows, "v1", "section").search("cardiotoxicity", "org-a", ["guideline"], 5)


# --- Handout test 1: another organization's library never leaks ---------------------------


@pytest.mark.db
@pytest.mark.parametrize("mode", ["bm25", "dense", "hybrid", "hybrid_rerank"])
def test_an_organization_never_sees_another_organizations_guideline(pool: ConnectionPool, mode: str) -> None:
    """An organization never sees another organizations guideline."""
    with pool.connection() as conn:
        add(conn, kind="guideline", organization_id="org-a", case_room_id=None, source_id="a", text="trastuzumab A")
        add(conn, kind="guideline", organization_id="org-b", case_room_id=None, source_id="b", text="trastuzumab B")
    res = resources(pool, retrieval_mode=mode)

    # The query is B's exact text, so B's chunk would rank first in both BM25 and dense.
    passages = retrieve(request(["guideline"], query="trastuzumab B"), res).passages

    assert {p.source_id for p in passages} == {"a"}


@pytest.mark.db
def test_dense_search_never_returns_another_organizations_library(pool: ConnectionPool) -> None:
    """Dense search never returns another organizations library."""
    with pool.connection() as conn:
        add(conn, kind="guideline", organization_id="org-b", case_room_id=None, source_id="b", text="trastuzumab")
        add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id="shared", text="dosing")
        hits = dense_search(conn, "org-a", "case-1", fake_embed(["trastuzumab"])[0], 10, "section", ["guideline"])
    assert [chunk.source_id for chunk, _ in hits] == ["shared"]


# --- Handout test 2: kinds=["document"] returns no knowledge ------------------------------


@pytest.mark.db
@pytest.mark.parametrize("mode", ["bm25", "dense", "hybrid", "hybrid_rerank"])
def test_documents_only_means_no_knowledge_even_when_it_matches_better(pool: ConnectionPool, mode: str) -> None:
    """Documents only means no knowledge even when it matches better."""
    with pool.connection() as conn:
        add(conn, source_id="echo", text="LVEF 62 percent")
        add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id="g", text="trastuzumab LVEF")
    passages = retrieve(request(["document"], query="trastuzumab LVEF"), resources(pool, retrieval_mode=mode)).passages
    assert {p.kind for p in passages} <= {"document"}


@pytest.mark.db
def test_documents_only_does_not_build_the_knowledge_index(pool: ConnectionPool) -> None:
    """Documents only does not build the knowledge index."""
    res = resources(pool)
    retrieve(request(["document"]), res)
    assert res._knowledge_index is None


# --- Handout test 3: the knowledge quota --------------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize("mode", ["bm25", "hybrid", "hybrid_rerank"])
def test_knowledge_fills_at_most_half_of_the_passages(pool: ConnectionPool, mode: str) -> None:
    # 12 relevant case chunks, 50 relevant guideline chunks, limit 10: knowledge <= 5.
    """Knowledge fills at most half of the passages."""
    with pool.connection() as conn:
        for i in range(12):
            add(conn, source_id="report", part=i + 1, text=f"trastuzumab cardiotoxicity note {i}")
        for i in range(50):
            add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id=f"g{i}",
                text=f"trastuzumab cardiotoxicity guideline {i}")  # fmt: skip
    passages = retrieve(
        request(["document", "guideline"], query="trastuzumab cardiotoxicity", limit=10),
        resources(pool, retrieval_mode=mode),
    ).passages

    assert len(passages) == 10
    assert sum(p.kind == "guideline" for p in passages) <= 5


@pytest.mark.db
def test_knowledge_fills_the_rest_when_the_case_has_few_documents(pool: ConnectionPool) -> None:
    """Knowledge fills the rest when the case has few documents."""
    with pool.connection() as conn:
        add(conn, source_id="report", text="trastuzumab cardiotoxicity note")
        for i in range(20):
            add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id=f"g{i}",
                text=f"trastuzumab cardiotoxicity guideline {i}")  # fmt: skip
    passages = retrieve(
        request(["document", "guideline"], query="trastuzumab cardiotoxicity", limit=10), resources(pool)
    ).passages
    assert len(passages) == 10
    assert sum(p.kind == "document" for p in passages) == 1


# --- Passages: reference and date --------------------------------------------------------


@pytest.mark.db
def test_knowledge_passages_carry_their_reference_and_publication_date(pool: ConnectionPool) -> None:
    """Knowledge passages carry their reference and publication date."""
    with pool.connection() as conn:
        add(conn, kind="literature", organization_id=None, case_room_id=None, source_id="lit", text="trastuzumab",
            reference="Doe et al. 2024", published=dt.date(2024, 5, 1))  # fmt: skip
    (passage,) = retrieve(request(["literature"]), resources(pool)).passages
    assert (passage.kind, passage.reference, passage.date) == ("literature", "Doe et al. 2024", dt.date(2024, 5, 1))


# --- Handout test 4: the knowledge index notices a new guideline -------------------------


@pytest.mark.db
def test_a_new_guideline_is_found_once_the_check_interval_has_passed(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new guideline is found once the check interval has passed."""
    clock = [1000.0]
    monkeypatch.setattr(resources_module.time, "monotonic", lambda: clock[0])
    with pool.connection() as conn:
        add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id="old", text="trastuzumab")
    res = resources(pool, retrieval_mode="bm25", knowledge_check_seconds=30)
    old_version = res.knowledge_index().version

    with pool.connection() as conn:
        add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id="new", text="pertuzumab")

    clock[0] += 10  # within the interval: the held index is used, the database is not asked
    assert retrieve(request(["guideline"], query="pertuzumab"), res).passages == []

    clock[0] += 30  # past the interval: the version is read again, it changed, the index is rebuilt
    passages = retrieve(request(["guideline"], query="pertuzumab"), res).passages
    assert [p.source_id for p in passages] == ["new"]
    assert res.knowledge_index().version != old_version


@pytest.mark.db
def test_an_unchanged_library_keeps_the_same_index(pool: ConnectionPool) -> None:
    """An unchanged library keeps the same index."""
    with pool.connection() as conn:
        add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id="g", text="trastuzumab")
    res = resources(pool, knowledge_check_seconds=0)  # check the version on every call
    assert res.knowledge_index() is res.knowledge_index()


@pytest.mark.db
def test_knowledge_version_changes_whenever_the_library_changes(pool: ConnectionPool) -> None:
    """Knowledge version changes whenever the library changes."""
    with pool.connection() as conn:
        empty = knowledge_version(conn, "section")
        add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id="g", text="a")
        one = knowledge_version(conn, "section")
        add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id="h", text="b")
        two = knowledge_version(conn, "section")
        conn.execute("DELETE FROM chunks WHERE source_id = 'g'")
        replaced = knowledge_version(conn, "section")  # same count as `one`, but a different chunk
        add(conn, source_id="case-doc")  # a case document is not part of the library
        with_case_doc = knowledge_version(conn, "section")
    assert len({empty, one, two, replaced}) == 4
    assert with_case_doc == replaced


@pytest.mark.db
def test_list_knowledge_chunks_returns_every_library_and_no_case_document(pool: ConnectionPool) -> None:
    """List knowledge chunks returns every library and no case document."""
    with pool.connection() as conn:
        add(conn, kind="guideline", organization_id=None, case_room_id=None, source_id="shared")
        add(conn, kind="literature", organization_id="org-b", case_room_id=None, source_id="org-b-lit")
        add(conn, source_id="case-doc")
        rows = list_knowledge_chunks(conn, "section")
    assert {row.source_id for row in rows} == {"shared", "org-b-lit"}


# --- Handout test 5: the HNSW filter trap -------------------------------------------------


@pytest.mark.db
def test_a_selective_filter_still_returns_every_match_with_iterative_scan(pool: ConnectionPool) -> None:
    """2,000 chunks of other cases, 3 of this case, all 3 far from the question.

    With a selective filter Postgres normally uses a btree index and sorts, which is exact.
    The test drops the btree indexes and turns sequential scans off, so the HNSW index is the
    only way: it fetches its nearest ef_search (40) candidates, all from other cases, and only
    then applies WHERE. With iterative scan off that silently returns nothing; with
    relaxed_order the index keeps scanning until the 3 rows are found.
    """
    query = fake_embed(["an unrelated question"])[0]
    with pool.connection() as conn:
        conn.execute("DROP INDEX chunks_embedding_idx, chunks_scope_idx, chunks_kind_org_idx")
        conn.execute(
            "ALTER TABLE chunks DROP CONSTRAINT chunks_organization_id_case_room_id_source_id_strategy_part_key"
        )
        conn.execute("SELECT setseed(0.42)")
        conn.execute(
            """INSERT INTO chunks (kind, organization_id, case_room_id, source_id, title, language, strategy,
                   part, parts, char_start, char_end, text, embedding)
               SELECT 'document', 'org-a', 'other-' || (g % 500), 'doc-' || g, 'T', 'en', 'section', 1, 1, 0, 1, 'x',
                      (SELECT array_agg(random() - 0.5 + 0 * x + 0 * g) FROM generate_series(1, 1024) x)::vector
               FROM generate_series(1, 2000) g"""
        )
        rng = np.random.default_rng(0)
        for i in range(3):
            far = -query + rng.normal(0, 0.01, query.shape).astype(np.float32)  # opposite direction: farthest away
            add(conn, source_id=f"mine-{i}", text=f"case chunk {i}", embedding=far)
        conn.execute("CREATE INDEX chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops)")
        conn.execute("ANALYZE chunks")

    with pool.connection() as conn:
        conn.execute("SET enable_seqscan = off")
        trapped = dense_search(conn, "org-a", "case-1", query, 10, "section", ["document"], iterative_scan="off")
        found = dense_search(
            conn, "org-a", "case-1", query, 10, "section", ["document"], iterative_scan="relaxed_order"
        )
        conn.execute("RESET enable_seqscan")

    assert len(trapped) < 3  # the trap: fewer rows than exist, and no error
    assert sorted(chunk.source_id for chunk, _ in found) == ["mine-0", "mine-1", "mine-2"]


# --- The guard inside retrieve -------------------------------------------------------------


@pytest.mark.db
def test_retrieve_drops_a_chunk_from_another_case_that_a_search_let_through(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Retrieve drops a chunk from another case that a search let through."""
    with pool.connection() as conn:
        add(conn, source_id="mine", text="trastuzumab")
    leak = stored(999, case_room_id="case-2", text="trastuzumab")
    real_dense_search = dense_search

    def leaky(*args: Any, **kwargs: Any) -> list[tuple[StoredChunk, float]]:
        """dense_search with a chunk of another case added first, to test the guard."""
        return [(leak, 1.0), *real_dense_search(*args, **kwargs)]

    monkeypatch.setattr("app.retrieval.service.dense_search", leaky)
    with caplog.at_level(logging.WARNING, logger="app.retrieval.service"):
        passages = retrieve(request(["document"]), resources(pool, retrieval_mode="hybrid")).passages

    assert [p.source_id for p in passages] == ["mine"]
    assert "dropped chunk 999" in caplog.text
