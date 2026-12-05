"""Tests for the LangGraph retrieval pipeline (Handout 2, Bài 15).

FakeEmbedder, FakeReranker, a small vocabulary and a fake graph_search (patched into the nodes
module) stand in for the models and Neo4j, so no model or graph database is needed. Tests that
run the whole pipeline are marked `db`: the vector branch reads the fixed corpus of
tests/retrieval_data.py from Postgres.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

import app.graph.nodes as nodes_module
from app.config import Settings
from app.graph.nodes import after_grade, rewrite
from app.graph.pipeline import build_pipeline, pipeline_config
from app.graph.resolve import Vocab
from app.graph.state import RetrievalState
from app.retrieval.graph import GraphHit
from app.retrieval.service import Candidate, retrieve
from app.schemas import RetrieveRequest
from app.store.chunks import StoredChunk, ensure_schema

from .fakes import FakeEmbedder, FakeReranker, FakeResources, fake_embed
from .helpers import TOKEN
from .retrieval_data import CASE, MODES, ORG, load_snapshot, requests, seed

VOCAB_CSV = """key,type,canonical,synonyms,code
biomarker:her2,BIOMARKER,HER2,HER-2|ERBB2|neu,
medication:trastuzumab,MEDICATION,trastuzumab,Herceptin,
lab_test:lvef,LAB_TEST,LVEF,phân suất tống máu,
"""


class LowReranker(FakeReranker):
    """A reranker that finds nothing relevant: every score is 0.05, under any sensible threshold."""

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        """Record the call, return 0.05 for every text."""
        super().score(query, texts)
        return [0.05] * len(texts)


class EnabledGraph:
    """A placeholder driver: it only makes graph_enabled() true; graph_search is patched in these tests."""


@pytest.fixture
def vocab(tmp_path: Path) -> Vocab:
    """The three-entry vocabulary above."""
    path = tmp_path / "entities.csv"
    path.write_text(VOCAB_CSV, encoding="utf-8")
    return Vocab.load(path, FakeEmbedder())


@pytest.fixture
def pool(db_url: str, db_schema: str) -> Iterator[ConnectionPool]:
    """A pool on the test schema, filled with the fixed corpus of retrieval_data.py."""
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
            seed(conn)
        yield p


def resources(
    pool: ConnectionPool | None,
    vocab: Vocab,
    mode: str = "graph_hybrid",
    graph: bool = True,
    reranker: FakeReranker | None = None,
    **overrides: Any,
) -> FakeResources:
    """FakeResources for the pipeline; graph=True turns the graph branch on (with graph_search patched)."""
    settings = Settings(_env_file=None, rag_service_token=TOKEN, retrieval_mode=mode, **overrides)
    return FakeResources(
        settings,
        pool=pool,
        reranker=reranker or FakeReranker(),
        vocab=vocab,
        graph_driver=EnabledGraph() if graph else None,  # type: ignore[arg-type]  # placeholder driver
    )


def request(query: str, kinds: list[str] | None = None, limit: int = 5) -> RetrieveRequest:
    """A question about the fixed case."""
    return RetrieveRequest.model_validate(
        {"organizationId": ORG, "caseRoomId": CASE, "query": query, "limit": limit, "kinds": kinds or ["document"]}
    )


def run(res: FakeResources, question: RetrieveRequest) -> RetrievalState:
    """Invoke a freshly built pipeline with the state retrieve() starts from."""
    state: RetrievalState = {"request": question, "query": question.query, "rewrites": 0, "trace": []}
    result: RetrievalState = build_pipeline(res).invoke(state, pipeline_config(res.settings.max_rewrites))  # type: ignore[assignment]  # invoke returns a plain dict
    return result


def visited(state: RetrievalState) -> list[str]:
    """The node names in trace order."""
    return [entry["node"] for entry in state.get("trace", [])]


@pytest.fixture
def fake_graph(monkeypatch: pytest.MonkeyPatch) -> list[GraphHit]:
    """Replace graph_search in the nodes module; tests put the hits it should return in the list."""
    hits: list[GraphHit] = []

    def fake_search(res: Any, organization_id: str, case_room_id: str, query: str, limit: int) -> list[GraphHit]:
        """Return the hits the test chose, whatever the question."""
        return list(hits)

    monkeypatch.setattr(nodes_module, "graph_search", fake_search)
    return hits


def chunk_ids(pool: ConnectionPool, where: str) -> list[int]:
    """Ids of the fixed corpus chunks matching a SQL condition, in id order."""
    with pool.connection() as conn:
        return [row[0] for row in conn.execute(f"SELECT id FROM chunks WHERE {where} ORDER BY id").fetchall()]  # noqa: S608


# --- Routing -----------------------------------------------------------------------------


@pytest.mark.db
def test_a_question_without_entities_skips_the_graph(
    pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]
) -> None:
    """Handout test 1: no vocabulary entity -> no `graph` node in the trace."""
    state = run(resources(pool, vocab), request("kế hoạch điều trị của bệnh nhân"))
    assert "graph" not in visited(state)
    assert visited(state)[:2] == ["route", "vector"]


@pytest.mark.db
def test_a_question_with_an_entity_runs_both_branches(
    pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]
) -> None:
    """Handout test 2: an entity in the question -> both `vector` and `graph` run."""
    state = run(resources(pool, vocab), request("LVEF có giảm không?"))
    assert {"vector", "graph"} <= set(visited(state))


@pytest.mark.db
def test_fuse_runs_once_when_both_branches_run(pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]) -> None:
    """Handout test 3: with two plain edges into fuse, fuse still runs exactly once per pass."""
    state = run(resources(pool, vocab, grade_threshold=0.0), request("LVEF có giảm không?"))
    assert visited(state).count("fuse") == 1


@pytest.mark.db
def test_without_neo4j_the_graph_branch_never_runs(
    pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]
) -> None:
    """An entity in the question, but Neo4j not configured: vector only, no failure."""
    state = run(resources(pool, vocab, graph=False), request("LVEF có giảm không?"))
    assert "graph" not in visited(state)
    assert state["passages"]


@pytest.mark.db
def test_knowledge_only_questions_skip_the_graph(
    pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]
) -> None:
    """The graph holds case documents only: a guideline-only question never runs it."""
    state = run(resources(pool, vocab), request("trastuzumab LVEF", kinds=["guideline"]))
    assert "graph" not in visited(state)


# --- Rewrite loop -----------------------------------------------------------------------


@pytest.mark.db
def test_low_scores_rewrite_once_then_finish(pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]) -> None:
    """Handout test 4: every rerank score is low -> exactly one rewrite, then the pipeline ends at check."""
    state = run(resources(pool, vocab, reranker=LowReranker()), request("HER2 có dương tính không?"))
    path = visited(state)
    assert path.count("rewrite") == 1
    assert path[-1] == "check"
    assert state["rewrites"] == 1


@pytest.mark.db
def test_no_rewrite_allowed_means_straight_to_check(
    pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]
) -> None:
    """max_rewrites=0: a weak result is returned as it is."""
    state = run(resources(pool, vocab, reranker=LowReranker(), max_rewrites=0), request("HER2?"))
    assert "rewrite" not in visited(state)


def test_after_grade_decides_from_the_top_score() -> None:
    """Strong top score -> check; weak or no candidates -> rewrite while rewrites remain."""
    row = StoredChunk(1, CASE, ORG, "src", "document", "T", None, 1, 1, None, "text", None, None)
    strong: RetrievalState = {"candidates": [Candidate(1, row, 0.9, set())], "rewrites": 0}
    weak: RetrievalState = {"candidates": [Candidate(1, row, 0.1, set())], "rewrites": 0}
    empty: RetrievalState = {"candidates": [], "rewrites": 0}
    used: RetrievalState = {"candidates": [], "rewrites": 1}
    assert after_grade(strong, 0.3, 1) == "check"
    assert after_grade(weak, 0.3, 1) == "rewrite"
    assert after_grade(empty, 0.3, 1) == "rewrite"
    assert after_grade(used, 0.3, 1) == "check"


def test_rewrite_adds_the_canonical_name_and_synonyms(vocab: Vocab) -> None:
    """HER2 in the question brings ERBB2 and neu; words already present are not repeated."""
    res = resources(None, vocab)
    state: RetrievalState = {"query": "HER-2 status", "entity_keys": ["biomarker:her2"], "rewrites": 0}
    update = rewrite(state, res=res)
    assert update["query"] == "HER-2 status HER2 ERBB2 neu"
    assert update["rewrites"] == 1


def test_rewrite_without_entities_adds_the_question_without_accents(vocab: Vocab) -> None:
    """No entity: the accent-free question is appended, for records typed without diacritics."""
    update = rewrite({"query": "đường huyết", "entity_keys": [], "rewrites": 0}, res=resources(None, vocab))
    assert update["query"] == "đường huyết duong huyet"


# --- Guard and passages --------------------------------------------------------------------


@pytest.mark.db
def test_a_graph_chunk_of_another_case_never_reaches_the_passages(
    pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]
) -> None:
    """Handout test 5: the graph returns a chunk of another case -> it is not in the result."""
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO chunks (kind, organization_id, case_room_id, source_id, title, language, strategy,
                   part, parts, char_start, char_end, text, embedding)
               VALUES ('document', %s, 'other-case', 'leak', 'Leak', 'vi', 'section', 1, 1, 0, 4, 'LVEF 30%%', %s)
               RETURNING id""",
            (ORG, fake_embed(["LVEF 30%"])[0]),
        ).fetchone()
    assert row is not None
    fake_graph.append(GraphHit(row[0], 5.0, ["mentions lab_test:lvef"]))

    state = run(resources(pool, vocab, grade_threshold=0.0), request("LVEF bao nhiêu?"))

    assert "graph" in visited(state)
    assert all(p.source_id != "leak" for p in state["passages"])


@pytest.mark.db
def test_the_check_node_drops_another_cases_chunk_even_if_postgres_returned_it(
    pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last guard on its own: get_chunks_by_ids is made to forget its case filter (a simulated bug),
    so another case's chunk reaches the candidates; check must still drop it."""
    with pool.connection() as conn:
        leaked = conn.execute(
            """INSERT INTO chunks (kind, organization_id, case_room_id, source_id, title, language, strategy,
                   part, parts, char_start, char_end, text, embedding)
               VALUES ('document', %s, 'other-case', 'leak', 'Leak', 'vi', 'section', 1, 1, 0, 4, 'LVEF 30%%', %s)
               RETURNING id, case_room_id, organization_id, source_id, kind, title, doc_date,
                         part, parts, section, text, reference, published""",
            (ORG, fake_embed(["LVEF 30%"])[0]),
        ).fetchone()
    assert leaked is not None
    leaked_row = StoredChunk(*leaked)
    fake_graph.append(GraphHit(leaked_row.id, 50.0, []))

    def unfiltered(conn: Any, ids: Sequence[int], organization_id: str, case_room_id: str) -> list[StoredChunk]:
        """A buggy lookup that ignores the case: returns the leaked chunk."""
        return [leaked_row] if leaked_row.id in ids else []

    monkeypatch.setattr(nodes_module, "get_chunks_by_ids", unfiltered)
    state = run(resources(pool, vocab, grade_threshold=0.0), request("LVEF bao nhiêu?"))

    assert any(c.chunk_id == leaked_row.id for c in state["candidates"])  # it got this far...
    assert all(p.source_id != "leak" for p in state["passages"])  # ...and check stopped it


def test_a_looping_bug_stops_after_one_pass_too_many() -> None:
    """The recursion limit follows max_rewrites, far below LangGraph's default of about 10 000 steps."""
    assert pipeline_config(1)["recursion_limit"] == 14
    assert pipeline_config(0)["recursion_limit"] < pipeline_config(3)["recursion_limit"] < 100


@pytest.mark.db
def test_a_graph_chunk_of_the_case_is_fused_in(pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]) -> None:
    """A chunk found by the graph and by the vector branch keeps both labels after fuse."""
    echo = chunk_ids(pool, f"case_room_id = '{CASE}' AND source_id = 'echo'")
    fake_graph.extend(GraphHit(chunk_id, 2.0, []) for chunk_id in echo)
    res = resources(pool, vocab, grade_threshold=0.0)

    state = run(res, request("LVEF có giảm không?"))

    labels = {c.chunk_id: c.found_by for c in state["candidates"]}
    assert any("graph" in labels.get(chunk_id, set()) for chunk_id in echo)


@pytest.mark.db
def test_only_check_writes_the_passages(pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit]) -> None:
    """The last node is always check, and the passages match the limit and the case."""
    state = run(resources(pool, vocab), request("LVEF có giảm không?", limit=3))
    assert visited(state)[-1] == "check"
    assert 0 < len(state["passages"]) <= 3


@pytest.mark.db
def test_retrieve_in_graph_hybrid_mode_logs_the_trace(
    pool: ConnectionPool, vocab: Vocab, fake_graph: list[GraphHit], caplog: pytest.LogCaptureFixture
) -> None:
    """retrieve() runs the pipeline for graph_hybrid and logs the trace as one JSON line."""
    with caplog.at_level(logging.INFO, logger="app.retrieval.service"):
        response = retrieve(request("LVEF có giảm không?"), resources(pool, vocab))
    assert response.passages
    assert '"node": "route"' in caplog.text and '"node": "check"' in caplog.text


# --- Refactor safety ------------------------------------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize("mode", MODES)
def test_the_old_modes_return_exactly_what_they_did_before_the_split(
    pool: ConnectionPool, vocab: Vocab, mode: str
) -> None:
    """Handout test 6: hybrid_candidates / rerank / finalize give the snapshot taken before the split.

    The passages and their order must match exactly. Scores are compared to 1e-6: pgvector distances
    differ by about 1e-8 between CPUs (the snapshot was taken on Apple Silicon, CI runs on x86).
    """
    res = resources(pool, vocab, mode=mode, graph=False)
    got = [[[p.source_id, p.part, p.kind, p.score] for p in retrieve(r, res).passages] for r in requests()]
    want = load_snapshot()[mode]
    assert [[row[:3] for row in passages] for passages in got] == [[row[:3] for row in passages] for passages in want]
    assert [[row[3] for row in passages] for passages in got] == [
        pytest.approx([row[3] for row in passages], abs=1e-6) for passages in want
    ]


def test_the_pipeline_draws_as_mermaid(vocab: Vocab) -> None:
    """The compiled graph has every node and the rewrite loop (the README diagram is generated from it)."""
    mermaid = build_pipeline(resources(None, vocab)).get_graph().draw_mermaid()
    for node in ("route", "vector", "graph", "fuse", "rerank", "grade", "rewrite", "check"):
        assert node in mermaid
