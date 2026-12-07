"""HTTP routes. Thin: validate, call the pipeline, return the contract model."""

import logging
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from .cache.semantic import CacheHit, CacheLookup, CacheStore
from .cache.semantic import lookup as cache_lookup
from .cache.semantic import store as cache_store
from .ingest import delete_document, ingest_document
from .nvidia_api import ModelAPIError
from .resources import Resources
from .retrieval import retrieve
from .schemas import IngestRequest, IngestResponse, RetrieveRequest, RetrieveResponse
from .security import require_service_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", dependencies=[Depends(require_service_token)])


def get_resources(request: Request) -> Resources:
    """FastAPI dependency: the one Resources object created in create_app (app.state.resources)."""
    resources: Resources = request.app.state.resources
    return resources


@router.post("/ingest", status_code=status.HTTP_202_ACCEPTED)
def ingest(request: IngestRequest, res: Annotated[Resources, Depends(get_resources)]) -> IngestResponse:
    """Index one case document (called after the web app has processed an upload).

    The answer is sent once Postgres is written. With GRAPH_BUILD_ON_INGEST on and Neo4j
    configured, a build_graph job is queued with the chunks (Bài 23) and a worker builds the graph:
    extraction calls an LLM and would make the upload wait for minutes.
    """
    return ingest_document(request, res)


@router.delete(
    "/organizations/{organization_id}/cases/{case_room_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete(
    organization_id: str, case_room_id: str, document_id: str, res: Annotated[Resources, Depends(get_resources)]
) -> Response:
    """Remove a deleted document from every index."""
    delete_document(organization_id=organization_id, case_room_id=case_room_id, document_id=document_id, res=res)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/retrieve")
def retrieve_passages(request: RetrieveRequest, res: Annotated[Resources, Depends(get_resources)]) -> RetrieveResponse:
    """Return the passages most relevant to a question, from one case and shared knowledge."""
    return retrieve(request, res)


@router.post("/semantic-cache/lookup")
def semantic_cache_lookup(request: CacheLookup, res: Annotated[Resources, Depends(get_resources)]) -> CacheHit:
    """An earlier answer for a question close in meaning, in exactly the same scope, or a miss (Bài 22).

    The question is embedded here and never stored or logged. When the embedding API fails the
    answer is a miss: the web app then generates a fresh answer, which is always safe.
    """
    try:
        vector = res.embedder().embed_query(request.question)
    except ModelAPIError as error:
        logger.warning("semantic cache lookup skipped (miss): %s", error)
        return CacheHit(hit=False)
    with res.pool().connection() as conn:
        return cache_lookup(conn, request, vector, res.settings.semantic_cache_threshold)


@router.post("/semantic-cache/store", status_code=status.HTTP_204_NO_CONTENT)
def semantic_cache_store(request: CacheStore, res: Annotated[Resources, Depends(get_resources)]) -> Response:
    """Keep an answer the web app judged safe to reuse (valid citations, not low confidence), with a TTL.

    When the embedding API fails nothing is stored (still 204): a cache that misses is harmless.
    """
    try:
        vector = res.embedder().embed_query(request.question)
    except ModelAPIError as error:
        logger.warning("semantic cache store skipped: %s", error)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    ttl = timedelta(hours=res.settings.semantic_cache_ttl_hours)
    with res.pool().connection() as conn:
        cache_store(conn, request, vector, request.answer, ttl)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
