import logging
from collections.abc import Sequence
from typing import Literal, Protocol

import httpx
import numpy as np

from ..nvidia_api import ContentRejected, ModelAPIError, post_json
from ..vectors import is_rejected  # noqa: F401 - re-exported for callers of the embedder

DIMENSION = 1024  # Must match the vector(1024) column in app/store/schema.sql.

logger = logging.getLogger(__name__)


class Embedder(Protocol):
    """What any embedder must provide: the NVIDIA model, or FakeEmbedder in tests.

    A Protocol, so classes do not inherit from it; having these members is enough.
    """

    dim: int

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        """Return a float32 matrix of shape (len(texts), dim): one row per input text.

        Every row is L2-normalized (length 1), so cosine similarity equals the dot product.
        Normalizing is the embedder's job; every implementation, fakes included, must do it.
        Exception: a passage the model refuses (content safety screening) gets an all-NaN row
        (is_rejected); it is stored without a vector, so only BM25 finds it.
        """
        ...

    def embed_query(self, text: str) -> np.ndarray:
        """Return one unit vector of shape (dim,) for a search question."""
        ...


class NvidiaEmbedder:
    """Embeds texts with an NVIDIA retrieval embedding model (default nvidia/nemotron-3.5-embed-1b).

    The model is asymmetric: stored passages are sent with input_type "passage", search questions
    with "query". It is a Matryoshka model, so it returns DIMENSION numbers when asked (`dimensions`)
    and the stored vector(1024) column fits it. Long texts are cut at the end by the server
    (truncate "END") rather than refused.
    """

    def __init__(
        self,
        model: str,
        client: httpx.Client,
        url: str,
        *,
        batch_size: int = 64,
        max_retries: int = 3,
    ) -> None:
        """Keep the settings; no network call happens before the first embed."""
        self.dim: int = DIMENSION
        self._model = model
        self._client = client
        self._url = url
        self._batch_size = batch_size
        self._max_retries = max_retries

    def _embed(self, texts: Sequence[str], input_type: Literal["passage", "query"]) -> np.ndarray:
        """Embed `texts` in batches of batch_size; rows come back in the input order, L2-normalized.

        When the API refuses a batch in its content safety screening, the batch is embedded again
        one text at a time, so one refused passage does not fail its neighbours. A refused passage
        gets an all-NaN row; a refused query raises ContentRejected (retrieval then uses BM25).
        """
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        rows: list[np.ndarray] = []
        refused = 0
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            try:
                rows.append(self._call(batch, input_type))
            except ContentRejected:
                if input_type == "query":
                    raise
                for text in batch:
                    try:
                        rows.append(self._call([text], input_type))
                    except ContentRejected:
                        rows.append(np.full((1, self.dim), np.nan, dtype=np.float32))
                        refused += 1
        if refused:
            logger.warning(
                "embed: %d of %d passage(s) refused by content safety screening, stored without a vector",
                refused,
                len(texts),
            )
        matrix = np.vstack(rows).astype(np.float32, copy=False)
        # The API already returns unit vectors; normalizing again is cheap and makes the contract hold
        # for any server (a self-hosted NIM, a future model) without trusting it.
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        normalized: np.ndarray = matrix / np.where(norms == 0, 1.0, norms)
        return normalized

    def _call(self, batch: list[str], input_type: Literal["passage", "query"]) -> np.ndarray:
        """One API call for one batch; the (len(batch), dim) matrix in input order."""
        body = {
            "model": self._model,
            "input": batch,
            "input_type": input_type,
            "encoding_format": "float",
            "dimensions": self.dim,
            "truncate": "END",
        }
        answer = post_json(self._client, self._url, body, operation="embed", max_retries=self._max_retries)
        return self._matrix(answer, len(batch))

    def _matrix(self, answer: object, expected: int) -> np.ndarray:
        """The (expected, dim) matrix of one answer, ordered by each row's `index`.

        Raises ModelAPIError (status None) when the answer has the wrong shape: a row missing,
        or vectors of another size, which would not fit the vector(1024) column.
        """
        try:
            data = sorted(answer["data"], key=lambda row: row["index"])  # type: ignore[index]
            matrix = np.asarray([row["embedding"] for row in data], dtype=np.float32)
        except (KeyError, TypeError, ValueError) as error:
            raise ModelAPIError("embed (malformed answer)", None, 1) from error
        if matrix.shape != (expected, self.dim):
            raise ModelAPIError(f"embed (got shape {matrix.shape}, expected {(expected, self.dim)})", None, 1)
        return matrix

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        """Embed stored passages (input_type "passage"); see Embedder.embed_documents."""
        return self._embed(texts, "passage")

    def embed_query(self, text: str) -> np.ndarray:
        """Embed one search question (input_type "query"); see Embedder.embed_query."""
        vector: np.ndarray = self._embed([text], "query")[0]
        return vector
