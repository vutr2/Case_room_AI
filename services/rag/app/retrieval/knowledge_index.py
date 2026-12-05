"""BM25 over the knowledge library, built once and kept in memory (Handout 2, Bài 11).

A case has a few dozen chunks, so its BM25 index is rebuilt for every question (Bài 6).
The knowledge library is larger and the same for every request, so it is indexed once,
held by Resources, and rebuilt only when the library changes (its `version` differs).

Trade-off, for later: past a few hundred thousand chunks, an in-memory index costs too much
RAM and start-up time. The next step is Postgres full-text search (tsvector + GIN index +
ts_rank_cd); because Postgres tokenizes differently from app.text.tokenize, the tokens made
by Python would be stored in their own column, so "+/-" and accent-folded tokens keep working.
"""

from __future__ import annotations

import heapq
from collections.abc import Sequence
from dataclasses import dataclass

from ..store.chunks import StoredChunk
from ..text import tokenize
from .bm25 import BM25


@dataclass(frozen=True)
class KnowledgeEntry:
    """What search needs to filter one document of the index, at the same position as in BM25."""

    chunk_id: int
    organization_id: str | None
    kind: str


class KnowledgeIndex:
    """BM25 over every knowledge chunk of one chunk strategy, from every library."""

    def __init__(
        self, bm25: BM25, entries: Sequence[KnowledgeEntry], chunks: Sequence[StoredChunk], version: str, strategy: str
    ) -> None:
        """Keep the BM25 index, its entries in the same order, the chunks by id, and the version and strategy."""
        self._bm25 = bm25
        self._entries = list(entries)
        self._chunks = {chunk.id: chunk for chunk in chunks}
        self.version = version
        self.strategy = strategy

    @classmethod
    def build(cls, rows: Sequence[StoredChunk], version: str, strategy: str) -> KnowledgeIndex:
        """Tokenize each chunk as title + newline + text (the same string that was embedded),
        so a word found only in the title still matches."""
        corpus = [tokenize(f"{row.title}\n{row.text}") for row in rows]
        entries = [KnowledgeEntry(row.id, row.organization_id, row.kind) for row in rows]
        return cls(BM25(corpus), entries, rows, version, strategy)

    def __len__(self) -> int:
        """Number of knowledge chunks in the index."""
        return len(self._entries)

    def chunk(self, chunk_id: int) -> StoredChunk:
        """The stored chunk behind a search result."""
        return self._chunks[chunk_id]

    def search(self, query: str, organization_id: str, kinds: Sequence[str], k: int) -> list[tuple[int, float]]:
        """The k best (chunk_id, score) for this organization, highest score first.

        Only entries whose kind is in `kinds` and whose library is the shared one or this
        organization's are scored, and they are filtered BEFORE the top k is cut: cutting first
        would let other organizations' chunks take the k places and silently return fewer.
        Chunks sharing no word with the query (score 0) are left out.
        """
        wanted = set(kinds)
        tokens = tokenize(query)
        scored = []
        for position, entry in enumerate(self._entries):
            if entry.kind not in wanted:
                continue
            if entry.organization_id is not None and entry.organization_id != organization_id:
                continue
            score = self._bm25.score(tokens, position)
            if score > 0:
                scored.append((entry.chunk_id, score))
        # Ties keep the smaller chunk id first, so the order is the same on every run.
        return heapq.nlargest(k, scored, key=lambda pair: (pair[1], -pair[0]))
