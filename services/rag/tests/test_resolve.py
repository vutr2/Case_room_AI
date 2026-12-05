"""Tests for entity resolution (Handout 2, Bài 13).

The embedding step uses VectorEmbedder below, which gives hand-picked vectors to chosen names,
so a test decides exactly which names are "close". No model, no database.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from app.graph.ontology import Entity, EntityType
from app.graph.resolve import Vocab, link_query, resolve, resolve_many, surface_key

from .fakes import fake_embed

VOCAB_CSV = """key,type,canonical,synonyms,code
biomarker:her2,BIOMARKER,HER2,HER-2|ERBB2|c-erbB-2|neu,
biomarker:er,BIOMARKER,ER,estrogen receptor|thụ thể estrogen,
condition:breast_cancer,CONDITION,breast cancer,ung thư vú,
condition:type_2_diabetes,CONDITION,type 2 diabetes,đái tháo đường type 2|tiểu đường type 2,
medication:trastuzumab,MEDICATION,trastuzumab,Herceptin,
procedure:echocardiogram,PROCEDURE,echocardiogram,siêu âm tim,
"""


class VectorEmbedder:
    """An Embedder whose vectors a test chooses: a name in `vectors` gets that unit vector,
    any other text gets fake_embed's. It counts embed_documents and embed_query calls."""

    dim = 1024

    def __init__(self, vectors: dict[str, np.ndarray] | None = None) -> None:
        """Remember the chosen vectors, normalized to unit length, and start counting calls."""
        self.vectors = {name: v / np.linalg.norm(v) for name, v in (vectors or {}).items()}
        self.document_calls = 0
        self.query_calls = 0

    def _one(self, text: str) -> np.ndarray:
        """The chosen vector for this text, or fake_embed's deterministic one."""
        vector: np.ndarray = self.vectors[text] if text in self.vectors else fake_embed([text])[0]
        return vector.astype(np.float32)

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        """One row per text; counts as one call however many texts there are."""
        self.document_calls += 1
        return np.stack([self._one(t) for t in texts]) if texts else np.zeros((0, self.dim), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        """One vector for one text; counted separately from embed_documents."""
        self.query_calls += 1
        return self._one(text)


def axis(i: int, wobble: float = 0.0) -> np.ndarray:
    """A unit vector along axis i, tilted by `wobble` towards axis i + 1 (cosine with axis(i) ~ 1 - wobble²/2)."""
    v = np.zeros(1024, dtype=np.float32)
    v[i] = 1.0
    v[i + 1] = wobble
    return v


@pytest.fixture
def vocab_path(tmp_path: Path) -> Path:
    """The small vocabulary above, written to a temporary entities.csv."""
    path = tmp_path / "entities.csv"
    path.write_text(VOCAB_CSV, encoding="utf-8")
    return path


def mention(name: str, kind: EntityType) -> Entity:
    """An entity mention as Bài 12 would produce it (evidence is not used by the resolver)."""
    return Entity(name=name, type=kind, evidence=name)


# --- surface_key ----------------------------------------------------------------------


def test_spelling_variants_share_a_surface_key() -> None:
    """Handout test 1: punctuation, spaces and case do not matter."""
    assert surface_key("HER-2") == surface_key("her 2") == "her2"


def test_vietnamese_accents_are_folded_and_d_bar_becomes_d() -> None:
    """Handout test 1: "Đái tháo đường" loses its accents and "đ" becomes "d" (NFD does not split đ)."""
    key = surface_key("Đái tháo đường")
    assert key == "daithaoduong"
    assert key.isascii()


def test_nfd_and_nfc_spellings_give_the_same_key() -> None:
    """The same word typed in two Unicode forms is one surface."""
    import unicodedata

    assert surface_key(unicodedata.normalize("NFD", "ung thư vú")) == surface_key("ung thư vú")


# --- Vocab.load -----------------------------------------------------------------------


def test_load_reads_every_row(vocab_path: Path) -> None:
    """Six rows give six entries; the canonical name and each synonym are surfaces of the entry."""
    vocab = Vocab.load(vocab_path, VectorEmbedder())
    assert len(vocab.entries) == 6
    her2 = vocab.lookup("BIOMARKER", "erbb2")
    assert her2 is not None and her2.key == "biomarker:her2"
    assert {"her2", "erbb2", "cerbb2", "neu"} <= her2.surfaces


def test_load_embeds_the_canonical_names_in_one_call(vocab_path: Path) -> None:
    """The vocabulary is embedded once, all names together."""
    embedder = VectorEmbedder()
    Vocab.load(vocab_path, embedder)
    assert (embedder.document_calls, embedder.query_calls) == (1, 0)


def test_two_entries_with_the_same_surface_and_type_are_refused(tmp_path: Path) -> None:
    """Handout test 4: an ambiguous vocabulary stops at load time, naming the row."""
    path = tmp_path / "entities.csv"
    path.write_text(
        "key,type,canonical,synonyms,code\n"
        "biomarker:her2,BIOMARKER,HER2,neu,\n"
        "biomarker:neu_other,BIOMARKER,NEU marker,neu,\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="line 3"):
        Vocab.load(path, VectorEmbedder())


def test_the_same_surface_may_name_entities_of_different_types(tmp_path: Path) -> None:
    """The ambiguity check is per type: "PR" may be a biomarker and, elsewhere, a procedure."""
    path = tmp_path / "entities.csv"
    path.write_text(
        "key,type,canonical,synonyms,code\nbiomarker:pr,BIOMARKER,PR,,\nprocedure:pr,PROCEDURE,PR,,\n",
        encoding="utf-8",
    )
    assert len(Vocab.load(path, VectorEmbedder()).entries) == 2


def test_an_unknown_type_is_refused(tmp_path: Path) -> None:
    """A type outside the ontology is a typo in the CSV."""
    path = tmp_path / "entities.csv"
    path.write_text("key,type,canonical,synonyms,code\ngene:x,GENE,X,,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown type"):
        Vocab.load(path, VectorEmbedder())


# --- resolve -----------------------------------------------------------------------


def test_the_canonical_name_resolves_by_exact_match(vocab_path: Path) -> None:
    """ "her 2" has the surface key of the canonical name HER2."""
    embedder = VectorEmbedder()
    resolved = resolve(mention("her 2", "BIOMARKER"), Vocab.load(vocab_path, embedder), embedder, 0.85)
    assert (resolved.key, resolved.method, resolved.score) == ("biomarker:her2", "exact", 1.0)
    assert embedder.query_calls == 0


def test_a_synonym_resolves_to_its_entry(vocab_path: Path) -> None:
    """Handout test 2: "ERBB2" (BIOMARKER) -> biomarker:her2 by synonym."""
    embedder = VectorEmbedder()
    resolved = resolve(mention("ERBB2", "BIOMARKER"), Vocab.load(vocab_path, embedder), embedder, 0.85)
    assert (resolved.key, resolved.method, resolved.canonical) == ("biomarker:her2", "synonym", "HER2")


def test_a_vietnamese_synonym_resolves_to_the_english_entry(vocab_path: Path) -> None:
    """ "Đái tháo đường type 2" is a synonym of "type 2 diabetes": one node for both languages."""
    embedder = VectorEmbedder()
    resolved = resolve(mention("Đái tháo đường type 2", "CONDITION"), Vocab.load(vocab_path, embedder), embedder, 0.85)
    assert resolved.key == "condition:type_2_diabetes"


def test_the_same_surface_with_another_type_does_not_match(vocab_path: Path) -> None:
    """Handout test 3: "ER" as a PROCEDURE must not become the ER biomarker."""
    embedder = VectorEmbedder()
    resolved = resolve(mention("ER", "PROCEDURE"), Vocab.load(vocab_path, embedder), embedder, 0.85)
    assert resolved.method == "new"
    assert resolved.key == "procedure:er"


def test_a_close_embedding_of_the_same_type_resolves_by_embedding(vocab_path: Path) -> None:
    """A name with no exact match, embedded right next to "trastuzumab", resolves to it."""
    embedder = VectorEmbedder({"trastuzumab": axis(0), "trastuzumab-anns": axis(0, wobble=0.1)})
    resolved = resolve(mention("trastuzumab-anns", "MEDICATION"), Vocab.load(vocab_path, embedder), embedder, 0.85)
    assert (resolved.key, resolved.method) == ("medication:trastuzumab", "embedding")
    assert 0.85 <= resolved.score < 1.0


def test_an_embedding_below_the_threshold_is_new(vocab_path: Path) -> None:
    """Too far from every entry of its type: a new node keyed by its own surface."""
    embedder = VectorEmbedder({"trastuzumab": axis(0), "pertuzumab": axis(0, wobble=1.0)})  # cosine ~0.71
    resolved = resolve(mention("Pertuzumab", "MEDICATION"), Vocab.load(vocab_path, embedder), embedder, 0.85)
    assert (resolved.key, resolved.method, resolved.canonical) == ("medication:pertuzumab", "new", "Pertuzumab")


def test_a_close_embedding_of_another_type_is_ignored(vocab_path: Path) -> None:
    """Embeddings are only compared within the type: close to a CONDITION does not help a LAB_TEST."""
    embedder = VectorEmbedder({"breast cancer": axis(0), "breast panel": axis(0, wobble=0.05)})
    resolved = resolve(mention("breast panel", "LAB_TEST"), Vocab.load(vocab_path, embedder), embedder, 0.5)
    assert resolved.method == "new"


# --- resolve_many --------------------------------------------------------------------


def test_resolve_many_embeds_all_unknown_names_in_one_call(vocab_path: Path) -> None:
    """Handout test 6: 10 names that need the embedding step -> the embedder is called once."""
    embedder = VectorEmbedder()
    vocab = Vocab.load(vocab_path, embedder)
    names = [mention(f"unknown drug {i}", "MEDICATION") for i in range(10)]
    calls_before = embedder.document_calls

    results = resolve_many(names, vocab, embedder, 0.85)

    assert len(results) == 10
    assert embedder.document_calls - calls_before == 1
    assert embedder.query_calls == 0


def test_resolve_many_keeps_the_order_and_agrees_with_resolve(vocab_path: Path) -> None:
    """Exact, synonym and new mentions mixed: same answers as one resolve() each, in input order."""
    embedder = VectorEmbedder()
    vocab = Vocab.load(vocab_path, embedder)
    names = [
        mention("Herceptin", "MEDICATION"),
        mention("brand new drug", "MEDICATION"),
        mention("HER2", "BIOMARKER"),
    ]
    many = resolve_many(names, vocab, embedder, 0.85)
    assert [r.key for r in many] == [resolve(n, vocab, embedder, 0.85).key for n in names]
    assert [r.method for r in many] == ["synonym", "new", "exact"]


def test_resolve_many_without_unknown_names_never_embeds(vocab_path: Path) -> None:
    """All exact or synonym matches: no model call at all."""
    embedder = VectorEmbedder()
    vocab = Vocab.load(vocab_path, embedder)
    calls_before = embedder.document_calls
    resolve_many([mention("HER2", "BIOMARKER"), mention("neu", "BIOMARKER")], vocab, embedder, 0.85)
    assert embedder.document_calls == calls_before


# --- link_query ----------------------------------------------------------------------


def test_link_query_finds_the_entities_and_prefers_the_longer_name(vocab_path: Path) -> None:
    """Handout test 5: "ung thư vú" and HER2 are found; "vú" alone gives no separate key."""
    vocab = Vocab.load(vocab_path, VectorEmbedder())
    keys = link_query("bệnh nhân ung thư vú HER2 dương tính dùng thuốc gì", vocab)
    assert keys == ["condition:breast_cancer", "biomarker:her2"]


def test_link_query_matches_names_longer_than_four_tokens(vocab_path: Path) -> None:
    """ "đái tháo đường type 2" is 5 tokens: the n-gram length comes from the vocabulary, not a fixed 4."""
    vocab = Vocab.load(vocab_path, VectorEmbedder())
    assert link_query("Đái tháo đường type 2 có cần siêu âm tim không?", vocab) == [
        "condition:type_2_diabetes",
        "procedure:echocardiogram",
    ]


def test_link_query_ignores_spelling_and_returns_each_key_once(vocab_path: Path) -> None:
    """ "HER-2" and "her2" in one question are one entity."""
    vocab = Vocab.load(vocab_path, VectorEmbedder())
    assert link_query("HER-2 or her2, and Herceptin?", vocab) == ["biomarker:her2", "medication:trastuzumab"]


def test_link_query_without_entities_returns_nothing(vocab_path: Path) -> None:
    """A question naming nothing from the vocabulary links to no entity."""
    vocab = Vocab.load(vocab_path, VectorEmbedder())
    assert link_query("bệnh nhân khỏe không?", vocab) == []


def test_the_real_vocabulary_loads(tmp_path: Path) -> None:
    """data/vocab/entities.csv has no ambiguous surface and only ontology types."""
    real = Path(__file__).resolve().parent.parent / "data" / "vocab" / "entities.csv"
    vocab = Vocab.load(real, VectorEmbedder())
    assert len(vocab.entries) >= 50
