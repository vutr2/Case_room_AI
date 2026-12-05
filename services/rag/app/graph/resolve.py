"""Entity resolution: many surface names, one graph node (Handout 2, Bài 13).

"HER2", "HER-2", "ERBB2" and "c-erbB-2" must all become the node `biomarker:her2`. Without this
step the graph has four disconnected nodes, and a query following relations misses three
quarters of the edges.

The resolver tries the cheap, exact ways first and says which one matched (`method`), so the
evaluation in evals/run_resolution.py can measure each step:
    exact      the surface key equals the canonical name's key
    synonym    the surface key equals one of the entry's synonyms
    embedding  the closest canonical name of the same type, above a threshold
    new        nothing matched: a new entity keyed by its own surface key

The type must always match: "ER" the BIOMARKER (estrogen receptor) must never resolve to a
PROCEDURE just because their embeddings are close.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast, get_args

import numpy as np

from ..ingest.embeddings import Embedder
from ..text import tokenize
from .ontology import Entity, EntityType

ResolveMethod = Literal["exact", "synonym", "embedding", "new"]

_NOT_ALNUM = re.compile(r"[\W_]+")


def fold_accents(text: str) -> str:
    """The text with Vietnamese (and other) accents removed and "đ" turned into "d"; spacing is kept.

    NFD splits a letter from its accents (category Mn), which are then dropped. "đ"/"Đ" is a
    letter of its own that NFD does not decompose, so it is replaced by hand.
    """
    text = unicodedata.normalize("NFC", text).replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def surface_key(name: str) -> str:
    """The comparison key of a name: NFC, casefold, accents folded, only letters and digits kept.

    "HER-2" and "her 2" both give "her2"; "Đái tháo đường" gives "daithaoduong".

    The name must not carry a value: "HER2 3+" would become "her23", another entity. Bài 12
    already splits the value out of `name`, so the resolver only ever receives the name.
    """
    return _NOT_ALNUM.sub("", fold_accents(name).casefold())


@dataclass
class VocabEntry:
    """One row of entities.csv: an entity of the vocabulary and every surface key that names it."""

    key: str
    type: EntityType
    canonical: str
    surfaces: set[str]
    code: str | None
    # The synonyms as written in the CSV, for query rewriting (Bài 15); surfaces are only keys.
    synonyms: list[str] = field(default_factory=list)


@dataclass
class Resolved:
    """The node an entity mention resolves to, and how it was found (score 1.0 for exact matches)."""

    key: str
    type: EntityType
    canonical: str
    method: ResolveMethod
    score: float


class Vocab:
    """The controlled vocabulary: exact lookup by (type, surface key), nearest neighbour by embedding."""

    def __init__(
        self,
        entries: Sequence[VocabEntry],
        by_surface: dict[tuple[EntityType, str], tuple[VocabEntry, ResolveMethod]],
        matrices: dict[EntityType, tuple[list[VocabEntry], np.ndarray]],
        synonym_names: Sequence[str] = (),
    ) -> None:
        """Keep the entries, the exact-match dictionary, one embedding matrix per type and the synonyms."""
        self._synonym_names = list(synonym_names)
        self.entries = list(entries)
        self._by_surface = by_surface
        self._matrices = matrices
        # The longest name in tokens: link_query tries n-grams up to this length. The handout's 4
        # misses "đái tháo đường type 2" (5 tokens) and "ung thư biểu mô thể ống xâm nhập" (7).
        self.max_name_tokens = max((len(tokenize(name, keep_stopwords=True)) for name in self._names()), default=1)

    def _names(self) -> list[str]:
        """Every canonical name of the vocabulary (synonyms are measured through their surfaces)."""
        return [entry.canonical for entry in self.entries] + [name for name in self._synonym_names]

    @classmethod
    def load(cls, path: Path, embedder: Embedder) -> Vocab:
        """Read entities.csv, build the exact-match dictionary, embed every canonical name once.

        Columns: key, type, canonical, synonyms (separated by "|"), code (optional).
        - The dictionary maps (type, surface key) to the entry and to how it matches: "exact"
          for the canonical name, "synonym" for the others.
        - Two entries of the same type sharing a surface key make the vocabulary ambiguous, so
          loading stops with a ValueError naming both keys and the row.
        - Canonical names are embedded in one embed_documents call, then split into one matrix
          per type, so nearest() only compares an entity with entries of its own type.
        """
        valid_types = set(get_args(EntityType))
        entries: list[VocabEntry] = []
        synonym_names: list[str] = []
        by_surface: dict[tuple[EntityType, str], tuple[VocabEntry, ResolveMethod]] = {}
        with path.open(encoding="utf-8", newline="") as f:
            for line_num, row in enumerate(csv.DictReader(f), start=2):
                if row["type"] not in valid_types:
                    raise ValueError(f"{path.name} line {line_num}: unknown type {row['type']!r}")
                kind = cast(EntityType, row["type"])
                synonyms = [s.strip() for s in (row.get("synonyms") or "").split("|") if s.strip()]
                entry = VocabEntry(
                    key=row["key"].strip(),
                    type=kind,
                    canonical=row["canonical"].strip(),
                    surfaces=set(),
                    code=(row.get("code") or "").strip() or None,
                    synonyms=synonyms,
                )
                names: list[tuple[str, ResolveMethod]] = [(entry.canonical, "exact")]
                names += [(synonym, "synonym") for synonym in synonyms]
                synonym_names += synonyms
                for name, method in names:
                    surface = surface_key(name)
                    if not surface:
                        continue
                    previous = by_surface.get((kind, surface))
                    if previous is not None and previous[0].key != entry.key:
                        raise ValueError(
                            f"{path.name} line {line_num}: {name!r} ({kind}) is already a name of "
                            f"{previous[0].key}; {entry.key} cannot use it too"
                        )
                    by_surface.setdefault((kind, surface), (entry, method))
                    entry.surfaces.add(surface)
                entries.append(entry)

        vectors = embedder.embed_documents([entry.canonical for entry in entries])
        matrices: dict[EntityType, tuple[list[VocabEntry], np.ndarray]] = {}
        for kind in get_args(EntityType):
            positions = [i for i, entry in enumerate(entries) if entry.type == kind]
            if positions:
                matrices[kind] = ([entries[i] for i in positions], vectors[positions])
        return cls(entries, by_surface, matrices, synonym_names)

    def lookup(self, type: EntityType, surface: str) -> VocabEntry | None:
        """The entry whose canonical name or synonym has this surface key, within one type."""
        found = self._by_surface.get((type, surface))
        return None if found is None else found[0]

    def match_method(self, type: EntityType, surface: str) -> ResolveMethod | None:
        """ "exact" if the surface key is the canonical name's, "synonym" for a synonym, else None."""
        found = self._by_surface.get((type, surface))
        return None if found is None else found[1]

    def nearest(self, type: EntityType, vector: np.ndarray) -> tuple[VocabEntry, float] | None:
        """The entry of this type closest to `vector`, with its cosine similarity.

        The embedder returns unit vectors, so cosine similarity is the dot product: one
        matrix-vector product scores every entry of the type at once. None if the type is empty.
        """
        if type not in self._matrices:
            return None
        type_entries, matrix = self._matrices[type]
        scores = matrix @ vector
        best = int(np.argmax(scores))
        return type_entries[best], float(scores[best])

    def entry(self, key: str) -> VocabEntry | None:
        """The entry with this key, or None (a "new" key is not in the vocabulary)."""
        for entry in self.entries:
            if entry.key == key:
                return entry
        return None

    def surface_index(self) -> dict[str, list[str]]:
        """Every surface key of every type, mapped to the entity keys it names (for link_query)."""
        index: dict[str, list[str]] = {}
        for (_, surface), (entry, _) in self._by_surface.items():
            keys = index.setdefault(surface, [])
            if entry.key not in keys:
                keys.append(entry.key)
        return index


def _new(entity: Entity) -> Resolved:
    """A mention the vocabulary does not know becomes its own node, keyed "<type>:<surface key>"."""
    return Resolved(
        key=f"{entity.type.lower()}:{surface_key(entity.name)}",
        type=entity.type,
        canonical=entity.name,
        method="new",
        score=0.0,
    )


def _without_embedding(entity: Entity, vocab: Vocab) -> Resolved | None:
    """Steps 1 and 2 of resolve: an exact or synonym match of the same type, else None."""
    surface = surface_key(entity.name)
    entry = vocab.lookup(entity.type, surface)
    method = vocab.match_method(entity.type, surface)
    if entry is None or method is None:
        return None
    return Resolved(key=entry.key, type=entry.type, canonical=entry.canonical, method=method, score=1.0)


def _from_nearest(entity: Entity, vocab: Vocab, vector: np.ndarray, threshold: float) -> Resolved:
    """Steps 3 and 4 of resolve: the nearest entry of the same type if it scores >= threshold, else new."""
    nearest = vocab.nearest(entity.type, vector)
    if nearest is not None and nearest[1] >= threshold:
        entry, score = nearest
        return Resolved(key=entry.key, type=entry.type, canonical=entry.canonical, method="embedding", score=score)
    return _new(entity)


def resolve(entity: Entity, vocab: Vocab, embedder: Embedder, threshold: float) -> Resolved:
    """Resolve one mention, from the cheapest test to the most expensive, stopping at the first match.

    1. the surface key equals the canonical name of an entry of the same type -> "exact";
    2. it equals a synonym of the same type -> "synonym";
    3. the name is embedded and compared with the canonical names of the same type; at or
       above `threshold` -> "embedding", with the similarity as score;
    4. otherwise -> "new", key f"{type.lower()}:{surface_key(name)}", canonical = the name.
    Exact and synonym matches never call the embedder.
    """
    found = _without_embedding(entity, vocab)
    if found is not None:
        return found
    return _from_nearest(entity, vocab, embedder.embed_query(entity.name), threshold)


def resolve_many(entities: Sequence[Entity], vocab: Vocab, embedder: Embedder, threshold: float) -> list[Resolved]:
    """resolve() for many mentions, with ONE embed_documents call for every name that needs step 3.

    Steps 1-2 run first for all mentions; the names left over are embedded together, which is
    much faster than one model call per name. The result keeps the input order.
    """
    results: list[Resolved | None] = [_without_embedding(entity, vocab) for entity in entities]
    pending = [i for i, found in enumerate(results) if found is None]
    if pending:
        vectors = embedder.embed_documents([entities[i].name for i in pending])
        for row, i in enumerate(pending):
            results[i] = _from_nearest(entities[i], vocab, vectors[row], threshold)
    return [found for found in results if found is not None]


def link_query(query: str, vocab: Vocab) -> list[str]:
    """The vocabulary entities a question mentions, found without an LLM (used by Bài 14-15).

    1. tokenize the question keeping stopwords (a name may contain one);
    2. look up every run of 1..vocab.max_name_tokens consecutive tokens, joined, by its surface
       key, in an index of every surface of every type;
    3. longer runs win where they overlap: "ung thư vú" is taken before "vú" alone could be;
    4. return the entity keys in the order they appear in the question, without duplicates.
    """
    tokens = tokenize(query, keep_stopwords=True)
    index = vocab.surface_index()
    used = [False] * len(tokens)
    found: list[tuple[int, str]] = []
    for size in range(min(vocab.max_name_tokens, len(tokens)), 0, -1):
        for start in range(len(tokens) - size + 1):
            if any(used[start : start + size]):
                continue
            keys = index.get(surface_key("".join(tokens[start : start + size])))
            if not keys:
                continue
            for i in range(start, start + size):
                used[i] = True
            found.extend((start, key) for key in keys)

    ordered: list[str] = []
    for _, key in sorted(found, key=lambda pair: pair[0]):
        if key not in ordered:
            ordered.append(key)
    return ordered
