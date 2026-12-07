import math
from collections.abc import Sequence
from typing import Protocol

import httpx

from ..nvidia_api import ModelAPIError, post_json


class Reranker(Protocol):
    """What any reranker must provide: the NVIDIA model, or FakeReranker in tests."""

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        """One relevance score in [0, 1] per text, in the order of `texts` (higher = more relevant)."""
        ...


def sigmoid(logit: float) -> float:
    """Map a logit to (0, 1) without overflow for large negative values."""
    if logit >= 0:
        return 1.0 / (1.0 + math.exp(-logit))
    z = math.exp(logit)
    return z / (1.0 + z)


class NvidiaReranker:
    """Scores (question, passage) pairs with an NVIDIA reranking model (default nvidia/nemotron-3.5-rerank-8b).

    The API returns a logit per passage, sorted by relevance; scores are put back in the input
    order and squashed with a sigmoid, so they stay in [0, 1] like the grade threshold expects.
    """

    def __init__(
        self,
        model: str,
        client: httpx.Client,
        url_template: str,
        *,
        batch_size: int = 64,
        max_retries: int = 3,
    ) -> None:
        """`url_template` may contain {model} (the hosted API puts the model id in the path)."""
        self._model = model
        self._client = client
        self._url = url_template.format(model=model)
        self._batch_size = batch_size
        self._max_retries = max_retries

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        """See Reranker.score. An empty list returns [] without a call."""
        scores: list[float] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            body = {
                "model": self._model,
                "query": {"text": query},
                "passages": [{"text": text} for text in batch],
                "truncate": "END",
            }
            answer = post_json(self._client, self._url, body, operation="rerank", max_retries=self._max_retries)
            scores += self._in_order(answer, len(batch))
        return scores

    @staticmethod
    def _in_order(answer: object, expected: int) -> list[float]:
        """The sigmoid of each passage's logit, by input index. ModelAPIError if a passage is missing."""
        try:
            by_index = {int(row["index"]): float(row["logit"]) for row in answer["rankings"]}  # type: ignore[index]
        except (KeyError, TypeError, ValueError) as error:
            raise ModelAPIError("rerank (malformed answer)", None, 1) from error
        if sorted(by_index) != list(range(expected)):
            raise ModelAPIError(f"rerank (got {len(by_index)} scores, expected {expected})", None, 1)
        return [sigmoid(by_index[i]) for i in range(expected)]
