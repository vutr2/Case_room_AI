"""The nodes of the LangGraph retrieval pipeline, one function each (Handout 2, Bài 15).

Every node has the shape `node(state, *, res) -> RetrievalState`: build_pipeline binds `res`
with functools.partial (dependency injection, like FastAPI's Depends). A node only routes and
records; the retrieval logic itself lives in retrieval/service.py and retrieval/graph.py. Each
returns ONLY the fields it changes plus one trace entry {"node", "ms", "n"}.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Literal

from ..retrieval.fusion import rrf
from ..retrieval.graph import graph_search
from ..retrieval.service import Candidate, finalize, hybrid_candidates, rerank
from ..store.chunks import get_chunks_by_ids
from .resolve import fold_accents, link_query
from .state import RetrievalState

if TYPE_CHECKING:
    from ..resources import Resources


def _trace(node: str, started: float, n: int, **extra: Any) -> list[dict[str, Any]]:
    """One trace entry: node name, elapsed milliseconds, output size, and any extra detail."""
    return [{"node": node, "ms": round((time.perf_counter() - started) * 1000, 1), "n": n, **extra}]


def route(state: RetrievalState, *, res: Resources) -> RetrievalState:
    """Decide the branches: the graph runs only when the question names a vocabulary entity.

    Rule-based, no LLM: cheap, fast and testable (Bài 17 measures what it misses). The graph also
    needs case documents in request.kinds (the graph holds no knowledge) and Neo4j configured.
    When the graph does not run, graph_hits is cleared, so a rewrite loop never fuses stale hits.
    """
    started = time.perf_counter()
    request = state["request"]
    keys = link_query(state["query"], res.vocab())
    use_graph = bool(keys) and "document" in request.kinds and res.graph_enabled()
    branches = ["vector", "graph"] if use_graph else ["vector"]
    update: RetrievalState = {
        "entity_keys": keys,
        "branches": branches,
        "trace": _trace("route", started, len(keys), keys=keys, branches=branches),
    }
    if not use_graph:
        update["graph_hits"] = []
    return update


def pick_branches(state: RetrievalState) -> list[str]:
    """Conditional edge after route: the branch names; several names run in parallel."""
    return state["branches"]


def vector(state: RetrievalState, *, res: Resources) -> RetrievalState:
    """The Bài 11 candidates (BM25 + dense, case + knowledge, fused with RRF) for the current query."""
    started = time.perf_counter()
    hits = hybrid_candidates(res, state["request"], state["query"])
    return {"vector_hits": hits, "trace": _trace("vector", started, len(hits))}


def graph(state: RetrievalState, *, res: Resources) -> RetrievalState:
    """Graph candidates: graph_search, then the chunks' own text from Postgres (case-filtered again).

    The graph score becomes the candidate score; the paths of the first hits go into the trace,
    to see why a chunk was found.
    """
    started = time.perf_counter()
    request = state["request"]
    hits = graph_search(res, request.organization_id, request.case_room_id, state["query"], res.settings.candidate_pool)
    with res.pool().connection() as conn:
        rows = get_chunks_by_ids(conn, [hit.chunk_id for hit in hits], request.organization_id, request.case_room_id)
    by_id = {row.id: row for row in rows}
    candidates = [
        Candidate(hit.chunk_id, by_id[hit.chunk_id], hit.score, {"graph"}) for hit in hits if hit.chunk_id in by_id
    ]
    paths = {hit.chunk_id: hit.paths for hit in hits[:3]}
    return {"graph_hits": candidates, "trace": _trace("graph", started, len(candidates), paths=paths)}


def fuse(state: RetrievalState, *, res: Resources) -> RetrievalState:
    """RRF of the vector branch and the graph branch (a branch that did not run counts as empty).

    The graph list has weight weight_graph, the vector list weight 1. A chunk found by both keeps
    the union of its found_by labels. The result is cut to rerank_candidates.
    """
    started = time.perf_counter()
    settings = res.settings
    vector_hits = state.get("vector_hits", [])
    graph_hits = state.get("graph_hits", [])
    if graph_hits:
        by_id: dict[int, Candidate] = {}
        for candidate in [*vector_hits, *graph_hits]:
            known = by_id.get(candidate.chunk_id)
            if known is None:
                by_id[candidate.chunk_id] = Candidate(candidate.chunk_id, candidate.row, 0.0, set(candidate.found_by))
            else:
                known.found_by |= candidate.found_by
        fused = rrf(
            [[c.chunk_id for c in vector_hits], [c.chunk_id for c in graph_hits]],
            k=settings.rrf_k,
            weights=[1.0, settings.weight_graph],
        )
        candidates = [
            Candidate(chunk_id, by_id[chunk_id].row, score, by_id[chunk_id].found_by) for chunk_id, score in fused
        ]
    else:
        candidates = list(vector_hits)
    candidates = candidates[: settings.rerank_candidates]
    return {"candidates": candidates, "trace": _trace("fuse", started, len(candidates))}


def rerank_node(state: RetrievalState, *, res: Resources) -> RetrievalState:
    """The rerank (NVIDIA reranking model) of the fused candidates, against the current (maybe rewritten) query."""
    started = time.perf_counter()
    candidates = rerank(res, state["query"], state.get("candidates", []))
    return {"candidates": candidates, "trace": _trace("rerank", started, len(candidates))}


def grade(state: RetrievalState, *, res: Resources) -> RetrievalState:
    """Record the best rerank score; the decision itself is after_grade, a conditional edge."""
    started = time.perf_counter()
    candidates = state.get("candidates", [])
    top = candidates[0].score if candidates else None
    return {"trace": _trace("grade", started, len(candidates), top_score=top)}


def after_grade(state: RetrievalState, threshold: float, max_rewrites: int) -> Literal["rewrite", "check"]:
    """ "rewrite" when the best score is under the threshold (or nothing was found) and rewrites remain.

    max_rewrites bounds the loop: a question whose answer is not in the record would otherwise be
    rewritten forever.
    """
    candidates = state.get("candidates", [])
    weak = not candidates or candidates[0].score < threshold
    if weak and state.get("rewrites", 0) < max_rewrites:
        return "rewrite"
    return "check"


def rewrite(state: RetrievalState, *, res: Resources) -> RetrievalState:
    """Expand the question from the dictionary, without an LLM, and count the rewrite.

    For each entity found by route, append its canonical name and synonyms ("HER2" brings
    "ERBB2", "neu"...). With no entity, append the question without accents, which helps when a
    record is typed without Vietnamese diacritics. Terms already in the question are not repeated.
    """
    started = time.perf_counter()
    query = state["query"]
    vocab = res.vocab()
    terms: list[str] = []
    for key in state.get("entity_keys", []):
        entry = vocab.entry(key)
        if entry is not None:
            terms += [entry.canonical, *entry.synonyms]
    if not state.get("entity_keys"):
        terms.append(fold_accents(query))
    seen = query.casefold()
    extra: list[str] = []
    for term in terms:
        if term.casefold() not in seen:
            extra.append(term)
            seen += " " + term.casefold()
    new_query = " ".join([query, *extra])
    return {
        "query": new_query,
        "rewrites": state.get("rewrites", 0) + 1,
        "trace": _trace("rewrite", started, len(extra), query=new_query),
    }


def check(state: RetrievalState, *, res: Resources) -> RetrievalState:
    """The last guard: finalize (scope guard, knowledge quota, Passage objects). Only node that writes passages."""
    started = time.perf_counter()
    passages = finalize(state["request"], state.get("candidates", []), res.settings.knowledge_max_share)
    return {"passages": passages, "trace": _trace("check", started, len(passages))}
