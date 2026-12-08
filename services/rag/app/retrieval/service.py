"""Entry point called by the API: multi-source hybrid retrieval (Handout 1 Bài 8, Handout 2 Bài 11)."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from ..nvidia_api import ModelAPIError
from ..schemas import Passage, PassageKind, RetrieveRequest, RetrieveResponse
from ..store.chunks import StoredChunk, dense_search, list_case_chunks
from ..text import normalize
from .bm25 import lexical_ranking
from .fusion import rrf

if TYPE_CHECKING:
    from ..graph.state import RetrievalState
    from ..resources import Resources

logger = logging.getLogger(__name__)

Ranking = list[tuple[StoredChunk, float]]


@dataclass
class Candidate:
    """One chunk on its way through retrieval: its current score and which searches found it.

    found_by names the lists ("bm25_case", "dense_case", "bm25_knowledge", "dense_knowledge",
    "graph"); the score is the RRF score after fusion, then the rerank score after rerank.
    """

    chunk_id: int
    row: StoredChunk
    score: float
    found_by: set[str] = field(default_factory=set)


def retrieve(request: RetrieveRequest, res: Resources) -> RetrieveResponse:
    """Find the passages that answer a question about one case, from the kinds the request asks for.

    retrieval_mode "graph_hybrid" runs the LangGraph pipeline (Bài 15): route, vector and graph
    branches, fuse, rerank, grade, at most max_rewrites rewrites, then check. Its trace is logged
    as one JSON line. The other modes keep the Bài 11 path, unchanged:
    hybrid_candidates -> rerank (hybrid_rerank only) -> finalize.
    """
    s = res.settings
    if s.retrieval_mode == "graph_hybrid":
        from ..graph.pipeline import pipeline_config

        start: RetrievalState = {"request": request, "query": request.query, "rewrites": 0, "trace": []}
        state = res.pipeline().invoke(start, pipeline_config(s.max_rewrites))
        logger.info("retrieval trace %s", json.dumps(state.get("trace", []), ensure_ascii=False, default=str))
        passages: list[Passage] = state.get("passages", [])
        return RetrieveResponse(passages=passages)

    candidates = hybrid_candidates(res, request, request.query)
    if s.retrieval_mode == "hybrid_rerank":
        candidates = rerank(res, request.query, candidates)
    return RetrieveResponse(passages=finalize(request, candidates, s.knowledge_max_share))


def hybrid_candidates(res: Resources, request: RetrieveRequest, query: str) -> list[Candidate]:
    """Steps 1-3 of Bài 11: up to four candidate lists, fused with RRF.

    1. Split request.kinds into the case part ("document") and the knowledge part (the rest).
    2. Build up to four lists of candidate_pool items each: BM25 over the case, dense over the
       case, BM25 over the knowledge library (KnowledgeIndex), dense over the library. The
       question is embedded once and both dense lists use that vector. retrieval_mode picks
       which of BM25 / dense run ("graph_hybrid" runs both, like "hybrid").
    3. Fuse with RRF: it only looks at ranks, so BM25 scores from two corpora of very different
       sizes combine without being compared. Each candidate remembers which lists found it.
    `query` is separate from request.query because the pipeline may rewrite the question.

    Degraded mode: when the embedding API fails (ModelAPIError, after its retries), the dense
    lists are skipped and BM25 alone answers, even in mode "dense". A slower or worse answer
    beats no answer; the warning names the error, never the question.
    """
    s = res.settings
    mode = s.retrieval_mode
    want_documents = "document" in request.kinds
    knowledge_kinds = [kind for kind in request.kinds if kind != "document"]
    use_bm25 = mode != "dense"
    use_dense = mode != "bm25"

    lexical: list[tuple[str, Ranking]] = []
    dense: list[tuple[str, Ranking]] = []
    vector = None
    if use_dense and (want_documents or knowledge_kinds):
        try:
            vector = res.embedder().embed_query(normalize(query))
        except ModelAPIError as error:
            logger.warning("dense search skipped, BM25 only: %s", error)
            use_bm25 = True
    with res.pool().connection() as conn:
        if want_documents and use_bm25:
            case_chunks = list_case_chunks(conn, request.organization_id, request.case_room_id, s.chunk_strategy)
            lexical.append(("bm25_case", lexical_ranking(case_chunks, query, s.candidate_pool)))
        if vector is not None:
            searches: list[tuple[str, list[str]]] = []
            if want_documents:
                searches.append(("dense_case", ["document"]))
            if knowledge_kinds:
                searches.append(("dense_knowledge", list(knowledge_kinds)))
            for label, kinds in searches:
                ranking = dense_search(
                    conn,
                    request.organization_id,
                    request.case_room_id,
                    vector,
                    s.candidate_pool,
                    s.chunk_strategy,
                    kinds,
                    s.hnsw_iterative_scan,
                )
                dense.append((label, ranking))
    if knowledge_kinds and use_bm25:
        index = res.knowledge_index()
        hits = index.search(query, request.organization_id, knowledge_kinds, s.candidate_pool)
        lexical.append(("bm25_knowledge", [(index.chunk(chunk_id), score) for chunk_id, score in hits]))

    lists = lexical + dense
    weights = [s.weight_bm25] * len(lexical) + [s.weight_dense] * len(dense)
    found_by: dict[int, set[str]] = {}
    for label, ranking in lists:
        for chunk, _ in ranking:
            found_by.setdefault(chunk.id, set()).add(label)
    ranked = fuse([ranking for _, ranking in lists], weights, s.rrf_k)
    return [Candidate(chunk.id, chunk, score, found_by[chunk.id]) for chunk, score in ranked]


def rerank(res: Resources, query: str, candidates: Sequence[Candidate]) -> list[Candidate]:
    """Step 4: score the first rerank_candidates with the reranking model and sort by that score.

    Only those candidates are kept, as in Bài 8: reranking costs one model call per passage
    batch. The score becomes the reranker's (0-1), which the pipeline's grade step reads.
    An empty list makes no call.

    Degraded mode: when the rerank API fails (ModelAPIError), the fused order is kept as it is,
    with its RRF scores. Those are far below any grade threshold, so the pipeline may rewrite
    the question once (bounded by max_rewrites) before answering with the fused order.
    """
    if not candidates:
        return []
    kept = list(candidates[: res.settings.rerank_candidates])
    try:
        scores = res.reranker().score(query, [candidate.row.text for candidate in kept])
    except ModelAPIError as error:
        logger.warning("rerank skipped, fused order kept: %s", error)
        return kept
    reranked = [
        Candidate(candidate.chunk_id, candidate.row, score, set(candidate.found_by))
        for candidate, score in zip(kept, scores, strict=True)
    ]
    return sorted(reranked, key=lambda candidate: candidate.score, reverse=True)


def finalize(request: RetrieveRequest, candidates: Sequence[Candidate], knowledge_max_share: float) -> list[Passage]:
    """Steps 5-7: guard, quota, Passage objects, in that order.

    The guard drops (and logs) any chunk outside this organization's case or its allowed
    libraries; the quota caps knowledge at knowledge_max_share of `limit`; to_passage builds
    the API objects. In the pipeline only the `check` node calls this, so every path out of
    retrieval goes through the guard.
    """
    allowed = [(c.row, c.score) for c in candidates if in_scope(c.row, request)]
    top = apply_quota(allowed, request.limit, knowledge_max_share)
    return [to_passage(chunk, score) for chunk, score in top]


def fuse(rankings: Sequence[Ranking], weights: Sequence[float], rrf_k: int) -> Ranking:
    """One ranked list from several, by reciprocal rank fusion of the chunk ids.

    A single list is returned as it is, with its own scores, so a request that only runs one
    search (e.g. retrieval_mode="bm25" over the case) gets the same result as before Bài 11.
    """
    if len(rankings) == 1:
        return list(rankings[0])
    by_id = {chunk.id: chunk for ranking in rankings for chunk, _ in ranking}
    fused = rrf([[chunk.id for chunk, _ in ranking] for ranking in rankings], k=rrf_k, weights=weights)
    return [(by_id[chunk_id], score) for chunk_id, score in fused]


def in_scope(chunk: StoredChunk, request: RetrieveRequest) -> bool:
    """The last guard: may this chunk be shown for this request? Logs and refuses if not.

    - a case document: same organization AND same case room, and documents were asked for;
    - a guideline or literature chunk: its kind was asked for, it belongs to no case room,
      and it is in the shared library or in this organization's own library.
    The searches already filter this way; the guard catches a bug in any of them before a
    passage from another organization or case reaches the client. It never raises: the
    client still gets the passages that are allowed.
    """
    if chunk.kind not in request.kinds:
        allowed = False
    elif chunk.kind == "document":
        allowed = chunk.organization_id == request.organization_id and chunk.case_room_id == request.case_room_id
    else:
        allowed = chunk.case_room_id is None and chunk.organization_id in (None, request.organization_id)
    if not allowed:
        logger.warning(
            "retrieval dropped chunk %s (%s, organization %s, case room %s) for a request of "
            "organization %s, case room %s",
            chunk.id,
            chunk.kind,
            chunk.organization_id,
            chunk.case_room_id,
            request.organization_id,
            request.case_room_id,
        )
    return allowed


def apply_quota(ranked: Ranking, limit: int, knowledge_max_share: float) -> Ranking:
    """The best `limit` passages, with at most int(limit * knowledge_max_share) from the knowledge library.

    Walk down the ranking: case documents are always taken; knowledge is taken until its quota
    is used, then skipped. If the case has too few documents to fill `limit`, the skipped
    knowledge passages fill the free places, best first. The result keeps the ranking order.
    """
    max_knowledge = int(limit * knowledge_max_share)
    chosen: list[int] = []
    skipped: list[int] = []
    knowledge = 0
    for position, (chunk, _) in enumerate(ranked):
        if len(chosen) == limit:
            break
        if chunk.kind != "document":
            if knowledge >= max_knowledge:
                skipped.append(position)
                continue
            knowledge += 1
        chosen.append(position)
    chosen += skipped[: limit - len(chosen)]
    return [ranked[position] for position in sorted(chosen)]


def to_passage(chunk: StoredChunk, score: float) -> Passage:
    """The API's view of a chunk. A case document is dated by its document date and has no
    reference; a guideline or article is dated by its publication date and carries its citation."""
    is_document = chunk.kind == "document"
    return Passage(
        # The chunks table CHECK allows only PassageKind values, and Passage validates it again at runtime.
        kind=cast(PassageKind, chunk.kind),
        source_id=chunk.source_id,
        title=chunk.title,
        text=chunk.text,
        score=score,
        date=chunk.doc_date if is_document else chunk.published,
        reference=None if is_document else chunk.reference,
        part=chunk.part,
        parts=chunk.parts,
    )
