"""Tests for the Neo4j graph: store, graph_search and build_source_graph (Handout 2, Bài 14).

Tests marked `neo4j` need Neo4j (NEO4J_URI, NEO4J_PASSWORD) and skip without it. Neo4j Community
has one database, so each test writes under its own organization id and its own entity-key
prefix, and deletes everything it wrote afterwards: the real graph is never touched.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from neo4j import Driver, GraphDatabase
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

from app.config import Settings
from app.graph.build import build_source_graph
from app.graph.fake_extractor import FakeExtractor
from app.graph.resolve import Vocab
from app.ingest.service import delete_document
from app.retrieval.graph import graph_search
from app.store.chunks import DocumentRef, ensure_schema, get_chunks_by_ids
from app.store.graph import (
    ChunkGraphItem,
    MentionRow,
    RelationRow,
    ensure_graph_schema,
    prune_orphan_entities,
    replace_source_graph,
)

from .fakes import FakeEmbedder, FakeResources, fake_embed
from .helpers import TOKEN

# --- Fixtures ---------------------------------------------------------------------------


@dataclass
class Scope:
    """What one test owns in Neo4j: an organization id and a prefix for its entity keys."""

    org: str
    prefix: str

    def key(self, name: str) -> str:
        """An entity key that belongs to this test only, e.g. "t1a2b3c-biomarker:her2"."""
        return f"{self.prefix}-{name}"


@pytest.fixture
def driver() -> Iterator[Driver]:
    """A Neo4j driver from the environment, with the graph schema ensured; skip if Neo4j is unavailable."""
    uri, password = os.environ.get("NEO4J_URI"), os.environ.get("NEO4J_PASSWORD")
    if not uri or not password:
        pytest.skip("NEO4J_URI / NEO4J_PASSWORD are not set")
    neo4j_driver = GraphDatabase.driver(uri, auth=(os.environ.get("NEO4J_USER", "neo4j"), password))
    try:
        neo4j_driver.verify_connectivity()
    except Exception as error:
        neo4j_driver.close()
        pytest.skip(f"Neo4j is not reachable: {error}")
    ensure_graph_schema(neo4j_driver)
    yield neo4j_driver
    neo4j_driver.close()


@pytest.fixture
def scope(driver: Driver) -> Iterator[Scope]:
    """A fresh organization id and key prefix; everything written under them is deleted afterwards."""
    tag = uuid.uuid4().hex[:8]
    owned = Scope(org=f"test-org-{tag}", prefix=f"t{tag}")
    yield owned
    driver.execute_query("MATCH ()-[r:REL {organization_id: $org}]->() DELETE r", {"org": owned.org})
    driver.execute_query("MATCH (c:Chunk {organization_id: $org}) DETACH DELETE c", {"org": owned.org})
    driver.execute_query("MATCH (e:Entity) WHERE e.key STARTS WITH $p DETACH DELETE e", {"p": owned.prefix})


def mention(key: str, kind: str, canonical: str, negated: bool = False) -> MentionRow:
    """A MentionRow with no value."""
    return {"key": key, "type": kind, "canonical": canonical, "negated": negated, "value": None}


def item(
    chunk_id: int,
    scope: Scope,
    case: str = "case-a",
    source: str = "doc-1",
    mentions: list[MentionRow] | None = None,
    relations: list[RelationRow] | None = None,
) -> ChunkGraphItem:
    """One chunk's graph data in the test's organization."""
    return ChunkGraphItem(chunk_id, source, scope.org, case, mentions or [], relations or [])


def count(driver: Driver, query: str, **params: Any) -> int:
    """Run a Cypher query that returns one number named n."""
    records, _, _ = driver.execute_query(query, params)
    n: int = records[0]["n"]
    return n


def prefixed_vocab(tmp_path: Path, scope: Scope) -> Vocab:
    """A vocabulary whose keys carry the test's prefix, so link_query returns keys only this test uses."""
    path = tmp_path / "entities.csv"
    path.write_text(
        "key,type,canonical,synonyms,code\n"
        f"{scope.key('biomarker:her2')},BIOMARKER,HER2,HER-2|ERBB2,\n"
        f"{scope.key('medication:trastuzumab')},MEDICATION,trastuzumab,Herceptin,\n"
        f"{scope.key('condition:breast_cancer')},CONDITION,breast cancer,ung thư vú,\n",
        encoding="utf-8",
    )
    return Vocab.load(path, FakeEmbedder())


def resources(scope: Scope, driver: Driver, tmp_path: Path, pool: ConnectionPool | None = None) -> FakeResources:
    """FakeResources wired to the real Neo4j driver and the test's prefixed vocabulary."""
    settings = Settings(_env_file=None, rag_service_token=TOKEN, extraction_model="fake:model")
    return FakeResources(
        settings, pool=pool, graph_driver=driver, vocab=prefixed_vocab(tmp_path, scope), extractor=FakeExtractor()
    )


# --- Store ---------------------------------------------------------------------------


@pytest.mark.neo4j
def test_ensure_graph_schema_can_run_twice(driver: Driver) -> None:
    """The constraints and indexes use IF NOT EXISTS: calling it at every start is safe."""
    ensure_graph_schema(driver)
    ensure_graph_schema(driver)


@pytest.mark.neo4j
def test_writing_the_same_source_twice_changes_nothing(driver: Driver, scope: Scope) -> None:
    """Handout test 2: replace_source_graph twice with the same data -> same node and edge counts."""
    her2, cancer = scope.key("biomarker:her2"), scope.key("condition:breast_cancer")
    items = [
        item(
            1,
            scope,
            mentions=[mention(her2, "BIOMARKER", "HER2"), mention(cancer, "CONDITION", "breast cancer")],
            relations=[{"source_key": her2, "target_key": cancer, "type": "MARKER_OF"}],
        )
    ]
    ref = DocumentRef(scope.org, "case-a", "doc-1")

    def snapshot() -> tuple[int, int, int]:
        """(chunks, mentions, relations) of the test's organization."""
        return (
            count(driver, "MATCH (c:Chunk {organization_id: $org}) RETURN count(c) AS n", org=scope.org),
            count(
                driver, "MATCH (:Chunk {organization_id: $org})-[m:MENTIONS]->() RETURN count(m) AS n", org=scope.org
            ),
            count(driver, "MATCH ()-[r:REL {organization_id: $org}]->() RETURN count(r) AS n", org=scope.org),
        )

    replace_source_graph(driver, ref, items)
    first = snapshot()
    replace_source_graph(driver, ref, items)
    assert snapshot() == first == (1, 2, 1)
    assert count(driver, "MATCH (e:Entity) WHERE e.key STARTS WITH $p RETURN count(e) AS n", p=scope.prefix) == 2


@pytest.mark.neo4j
def test_replacing_one_source_leaves_the_same_id_in_another_case_alone(driver: Driver, scope: Scope) -> None:
    """Two cases may hold a document with the same id: rewriting one must not delete the other."""
    her2 = scope.key("biomarker:her2")
    replace_source_graph(
        driver,
        DocumentRef(scope.org, "case-a", "doc-1"),
        [item(1, scope, "case-a", mentions=[mention(her2, "BIOMARKER", "HER2")])],
    )
    replace_source_graph(
        driver,
        DocumentRef(scope.org, "case-b", "doc-1"),
        [item(2, scope, "case-b", mentions=[mention(her2, "BIOMARKER", "HER2")])],
    )
    replace_source_graph(driver, DocumentRef(scope.org, "case-a", "doc-1"), [])
    assert count(driver, "MATCH (c:Chunk {organization_id: $org}) RETURN count(c) AS n", org=scope.org) == 1


@pytest.mark.neo4j
def test_prune_deletes_only_entities_nothing_points_to(driver: Driver, scope: Scope) -> None:
    """An entity left without mentions or edges is deleted; one still mentioned stays."""
    her2, lonely = scope.key("biomarker:her2"), scope.key("biomarker:lonely")
    replace_source_graph(
        driver,
        DocumentRef(scope.org, "case-a", "doc-1"),
        [item(1, scope, mentions=[mention(her2, "BIOMARKER", "HER2")])],
    )
    driver.execute_query("MERGE (e:Entity {key: $k}) SET e.type = 'BIOMARKER', e.canonical = 'lonely'", {"k": lonely})

    assert prune_orphan_entities(driver) >= 1
    keys = {
        r["k"]
        for r in driver.execute_query(
            "MATCH (e:Entity) WHERE e.key STARTS WITH $p RETURN e.key AS k", {"p": scope.prefix}
        )[0]
    }
    assert keys == {her2}


# --- graph_search ---------------------------------------------------------------------


@pytest.mark.neo4j
def test_a_case_never_gets_another_cases_chunks_through_a_shared_entity(
    driver: Driver, scope: Scope, tmp_path: Path
) -> None:
    """Handout test 1: cases A and B both mention HER2 (one shared node); A's search never returns B's chunk."""
    her2 = scope.key("biomarker:her2")
    replace_source_graph(
        driver,
        DocumentRef(scope.org, "case-a", "doc-a"),
        [item(11, scope, "case-a", "doc-a", [mention(her2, "BIOMARKER", "HER2")])],
    )
    replace_source_graph(
        driver,
        DocumentRef(scope.org, "case-b", "doc-b"),
        [item(22, scope, "case-b", "doc-b", [mention(her2, "BIOMARKER", "HER2")])],
    )
    res = resources(scope, driver, tmp_path)

    hits = graph_search(res, scope.org, "case-a", "HER2 status?", limit=10)

    assert [hit.chunk_id for hit in hits] == [11]
    assert count(driver, "MATCH (e:Entity {key: $k}) RETURN count(e) AS n", k=her2) == 1


@pytest.mark.neo4j
def test_a_chunk_stating_an_edge_between_two_question_entities_ranks_first(
    driver: Driver, scope: Scope, tmp_path: Path
) -> None:
    """Handout test 6: the chunk that states trastuzumab -TREATS-> breast cancer beats a chunk naming one of them."""
    drug, cancer = scope.key("medication:trastuzumab"), scope.key("condition:breast_cancer")
    items = [
        item(1, scope, mentions=[mention(cancer, "CONDITION", "breast cancer")]),
        item(
            2,
            scope,
            mentions=[mention(drug, "MEDICATION", "trastuzumab"), mention(cancer, "CONDITION", "breast cancer")],
            relations=[{"source_key": drug, "target_key": cancer, "type": "TREATS"}],
        ),
    ]
    replace_source_graph(driver, DocumentRef(scope.org, "case-a", "doc-1"), items)

    hits = graph_search(resources(scope, driver, tmp_path), scope.org, "case-a", "trastuzumab cho ung thư vú?", 10)

    assert [hit.chunk_id for hit in hits] == [2, 1]
    assert hits[0].score > hits[1].score
    assert any("—TREATS→" in path for path in hits[0].paths)


@pytest.mark.neo4j
def test_a_negated_mention_is_kept_and_marked(driver: Driver, scope: Scope, tmp_path: Path) -> None:
    """ "không HER2" is still evidence: the chunk comes back, its path says the mention is negated."""
    her2 = scope.key("biomarker:her2")
    replace_source_graph(
        driver,
        DocumentRef(scope.org, "case-a", "doc-1"),
        [item(5, scope, mentions=[mention(her2, "BIOMARKER", "HER2", negated=True)])],
    )
    (hit,) = graph_search(resources(scope, driver, tmp_path), scope.org, "case-a", "HER2?", 10)
    assert "negated" in hit.paths[0]


class CountingDriver:
    """Stands in for a Neo4j driver and only counts queries: graph_search must not reach it."""

    def __init__(self) -> None:
        """Start with no query run."""
        self.queries = 0

    def execute_query(self, *args: Any, **kwargs: Any) -> Any:
        """Count the call and fail: the test expects none."""
        self.queries += 1
        raise AssertionError("graph_search queried Neo4j for a question without entities")


def test_a_question_without_entities_never_queries_neo4j(tmp_path: Path) -> None:
    """Handout test 4: no vocabulary entity in the question -> [] and not one Neo4j query."""
    fake = CountingDriver()
    vocab = prefixed_vocab(tmp_path, Scope("org", "t0"))
    settings = Settings(_env_file=None, rag_service_token=TOKEN)
    res = FakeResources(settings, graph_driver=fake, vocab=vocab)  # type: ignore[arg-type]  # a duck-typed driver

    assert graph_search(res, "org", "case-a", "bệnh nhân khỏe không?", 10) == []
    assert fake.queries == 0


# --- Postgres side: get_chunks_by_ids and delete_document --------------------------------------


@pytest.fixture
def pool(db_url: str, db_schema: str) -> Iterator[ConnectionPool]:
    """A pool like the one in app/resources.py, pointed at the test schema."""
    with ConnectionPool(
        db_url, kwargs={"options": f"-c search_path={db_schema},public"}, min_size=1, max_size=2,
        configure=register_vector, open=True,
    ) as p:  # fmt: skip
        with p.connection() as conn:
            ensure_schema(conn)
        yield p


def add_chunk(conn: psycopg.Connection, org: str, case: str, source: str, text: str, part: int = 1) -> int:
    """Insert one case-document chunk and return its id."""
    row = conn.execute(
        """INSERT INTO chunks (kind, organization_id, case_room_id, source_id, title, language, strategy,
               part, parts, char_start, char_end, text, embedding)
           VALUES ('document', %s, %s, %s, 'Report', 'en', 'section', %s, %s, 0, %s, %s, %s) RETURNING id""",
        (org, case, source, part, part, len(text), text, fake_embed([text])[0]),
    ).fetchone()
    assert row is not None
    chunk_id: int = row[0]
    return chunk_id


@pytest.mark.db
def test_chunk_ids_missing_from_postgres_are_dropped_with_a_warning(
    pool: ConnectionPool, caplog: pytest.LogCaptureFixture
) -> None:
    """Handout test 5: the graph returns an id Postgres no longer has -> dropped, logged, the rest kept."""
    with pool.connection() as conn:
        kept = add_chunk(conn, "org", "case-a", "doc-1", "HER2 3+")
        with caplog.at_level(logging.WARNING, logger="app.store.chunks"):
            rows = get_chunks_by_ids(conn, [kept, 999_999], "org", "case-a")
    assert [row.id for row in rows] == [kept]
    assert "999999" in caplog.text


@pytest.mark.db
def test_get_chunks_by_ids_repeats_the_case_filter(pool: ConnectionPool) -> None:
    """Defense in depth: an id of another case is not returned even if the graph gave it."""
    with pool.connection() as conn:
        other = add_chunk(conn, "org", "case-b", "doc-1", "HER2 3+")
        mine = add_chunk(conn, "org", "case-a", "doc-1", "HER2 2+")
        assert [row.id for row in get_chunks_by_ids(conn, [other, mine], "org", "case-a")] == [mine]


@pytest.mark.db
@pytest.mark.neo4j
def test_delete_document_removes_its_chunks_and_edges_from_the_graph(
    pool: ConnectionPool, driver: Driver, scope: Scope, tmp_path: Path
) -> None:
    """Handout test 3: after delete_document no Chunk or REL with that source_id is left."""
    with pool.connection() as conn:
        add_chunk(conn, scope.org, "case-a", "doc-1", "HER2 dương tính, trastuzumab cho ung thư vú.")
    res = resources(scope, driver, tmp_path, pool)
    ref = DocumentRef(scope.org, "case-a", "doc-1")
    build_source_graph(res, ref)
    assert count(driver, "MATCH (c:Chunk {organization_id: $org}) RETURN count(c) AS n", org=scope.org) == 1

    delete_document(organization_id=scope.org, case_room_id="case-a", document_id="doc-1", res=res)

    assert (
        count(driver, "MATCH (c:Chunk {organization_id: $org, source_id: 'doc-1'}) RETURN count(c) AS n", org=scope.org)
        == 0
    )
    assert (
        count(
            driver,
            "MATCH ()-[r:REL {organization_id: $org, source_id: 'doc-1'}]->() RETURN count(r) AS n",
            org=scope.org,
        )
        == 0
    )


@pytest.mark.db
@pytest.mark.neo4j
def test_build_source_graph_extracts_resolves_and_writes(
    pool: ConnectionPool, driver: Driver, scope: Scope, tmp_path: Path
) -> None:
    """End to end with FakeExtractor: mentions resolve to the vocabulary keys and are written per chunk."""
    with pool.connection() as conn:
        add_chunk(conn, scope.org, "case-a", "doc-1", "HER2 dương tính (3+).", part=1)
        add_chunk(conn, scope.org, "case-a", "doc-1", "Bệnh nhân không dùng trastuzumab.", part=2)
    res = resources(scope, driver, tmp_path, pool)

    stats = build_source_graph(res, DocumentRef(scope.org, "case-a", "doc-1"))

    assert stats["chunks"] == 2 and stats["entities"] == 2
    records, _, _ = driver.execute_query(
        "MATCH (c:Chunk {organization_id: $org})-[m:MENTIONS]->(e:Entity) "
        "RETURN e.key AS key, m.negated AS negated ORDER BY key",
        {"org": scope.org},
    )
    assert [(r["key"], r["negated"]) for r in records] == [
        (scope.key("biomarker:her2"), False),
        (scope.key("medication:trastuzumab"), True),
    ]
