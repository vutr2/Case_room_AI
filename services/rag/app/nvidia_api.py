"""HTTP calls to NVIDIA's retrieval models: the hosted API (build.nvidia.com) or a self-hosted NIM.

The embedder and the reranker share one httpx.Client (connection reuse) and this retry policy:
429 and 5xx answers, timeouts and dropped connections are retried with exponential backoff
(Retry-After is honoured when the server sends it); any other 4xx is a bug in the request and
fails at once. Nothing sent or received is ever logged or put in an error message: requests carry
clinical text, so errors name the status code and the attempt count only.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Hosted endpoints. A self-hosted NIM serves the same bodies at http://<host>:8000/v1/embeddings
# and http://<host>:8000/v1/ranking: point NVIDIA_EMBEDDINGS_URL / NVIDIA_RERANK_URL there.
DEFAULT_EMBEDDINGS_URL = "https://integrate.api.nvidia.com/v1/embeddings"
# {model} is replaced by the model id, e.g. nvidia/nemotron-3.5-rerank-8b.
DEFAULT_RERANK_URL = "https://ai.api.nvidia.com/v1/retrieval/{model}/reranking"

RETRY_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
MAX_BACKOFF_SECONDS = 20.0


class ModelAPIError(RuntimeError):
    """A retrieval model call failed for good. Callers degrade (dense or rerank skipped) or answer 503.

    `status` is the last HTTP status, or None when no answer came back (timeout, connection error).
    """

    def __init__(self, operation: str, status: int | None, attempts: int) -> None:
        """Keep only the operation name, the status and the attempt count: never the texts."""
        reason = f"HTTP {status}" if status is not None else "no response"
        super().__init__(f"{operation} failed: {reason} after {attempts} attempt(s)")
        self.operation = operation
        self.status = status
        self.attempts = attempts


class ContentRejected(ModelAPIError):
    """The hosted API refused one input in its content safety screening (HTTP 422).

    It happens to legitimate medical text (seen on 2026-12-07: a CC BY literature passage on
    EGFR-mutant brain metastases). Never retried: the same text is refused again.
    """


def _is_content_rejection(response: httpx.Response) -> bool:
    """True for the API's 422 "rejected by content safety screening" answer (its own fixed message)."""
    if response.status_code != 422:
        return False
    try:
        error = response.json().get("error", {})
        message = error.get("message", "") if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError):
        return False
    return "content safety" in message.lower()


def make_client(api_key: str | None, timeout_seconds: float) -> httpx.Client:
    """One client for every call: bearer auth when a key is given (a self-hosted NIM may need none)."""
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return httpx.Client(headers=headers, timeout=timeout_seconds)


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds from a Retry-After header given in seconds; None when absent or a date."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def backoff_seconds(attempt: int, retry_after: float | None) -> float:
    """Wait before retry number `attempt` (1-based): Retry-After if given, else 0.5 × 2^(attempt-1) with jitter."""
    if retry_after is not None:
        return min(retry_after, MAX_BACKOFF_SECONDS)
    base: float = 0.5 * 2 ** (attempt - 1)
    return min(base * (1 + random.random() / 2), MAX_BACKOFF_SECONDS)  # noqa: S311 - jitter, not security


def post_json(
    client: httpx.Client,
    url: str,
    body: dict[str, Any],
    *,
    operation: str,
    max_retries: int,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """POST `body` and return the decoded JSON, retrying transient failures up to `max_retries` times.

    Raises ModelAPIError when the call fails for good. `sleep` is injectable so tests do not wait.
    """
    attempts = max_retries + 1
    status: int | None = None
    for attempt in range(1, attempts + 1):
        retry_after: float | None = None
        try:
            response = client.post(url, json=body)
        except (httpx.TimeoutException, httpx.TransportError):
            status = None
        else:
            status = response.status_code
            if response.is_success:
                try:
                    return response.json()
                except ValueError as error:
                    raise ModelAPIError(operation, status, attempt) from error
            if _is_content_rejection(response):
                raise ContentRejected(operation, status, attempt)
            if status not in RETRY_STATUSES:
                raise ModelAPIError(operation, status, attempt)
            retry_after = _retry_after(response)
        if attempt < attempts:
            delay = backoff_seconds(attempt, retry_after)
            logger.warning(
                "%s: %s, retry %d/%d in %.1f s", operation, status or "no response", attempt, max_retries, delay
            )
            sleep(delay)
    raise ModelAPIError(operation, status, attempts)
