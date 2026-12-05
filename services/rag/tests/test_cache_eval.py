"""Tests for the semantic-cache threshold sweep (Handout 3, Bài 22). Fake embedder, no model."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from evals.run_cache_eval import Pair, choose_threshold, sweep_thresholds


class TableEmbedder:
    """Returns a fixed vector per text, so each pair's similarity is chosen by the test."""

    dim = 2

    def __init__(self, vectors: dict[str, np.ndarray]) -> None:
        """`vectors` maps each text to its (unit) vector."""
        self.vectors = vectors

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        """The table vectors of `texts`, stacked."""
        return np.stack([self.vectors[text] for text in texts])

    def embed_query(self, text: str) -> np.ndarray:
        """The table vector of one text."""
        return self.vectors[text]


def unit(angle_deg: float) -> np.ndarray:
    """A unit vector in the plane at `angle_deg` from the x axis (cosine with x = cos(angle))."""
    rad = np.deg2rad(angle_deg)
    return np.array([np.cos(rad), np.sin(rad)], dtype=np.float32)


def pair(pid: str, b_angle: float, same: bool) -> tuple[Pair, dict[str, np.ndarray]]:
    """A pair whose `a` is the x axis and whose `b` is at `b_angle` degrees."""
    a, b = f"{pid}-a", f"{pid}-b"
    return {"id": pid, "a": a, "b": b, "same_answer": same, "kind": "t"}, {a: unit(0), b: unit(b_angle)}


def setup(spec: list[tuple[float, bool]]) -> tuple[list[Pair], TableEmbedder]:
    """Pairs and an embedder from (angle, same_answer) specs."""
    pairs, vectors = [], {}
    for i, (angle, same) in enumerate(spec):
        p, v = pair(f"p{i}", angle, same)
        pairs.append(p)
        vectors.update(v)
    return pairs, TableEmbedder(vectors)


def test_rates_count_false_pairs_as_wrong_hits_and_true_pairs_as_right_hits() -> None:
    """cos(10°)=0.985, cos(20°)=0.94, cos(30°)=0.87: at 0.90 one true pair and one trap hit."""
    pairs, embedder = setup([(10, True), (30, True), (20, False), (60, False)])
    (row,) = sweep_thresholds(pairs, embedder, [0.90])
    assert row["right_hit_rate"] == 0.5
    assert row["wrong_hit_rate"] == 0.5


def test_the_lowest_threshold_with_zero_wrong_hits_and_enough_right_hits_is_chosen() -> None:
    """The trap is at 0.94: 0.95 is the first safe threshold, and it keeps 2 of 3 true pairs."""
    pairs, embedder = setup([(5, True), (10, True), (40, True), (20, False)])
    rows = sweep_thresholds(pairs, embedder, [0.90, 0.95, 0.99])
    assert choose_threshold(rows) == 0.95


def test_no_threshold_when_the_traps_are_closer_than_the_paraphrases() -> None:
    """A trap more similar than every true pair: any threshold that excludes it excludes them too."""
    pairs, embedder = setup([(25, True), (30, True), (5, False)])
    rows = sweep_thresholds(pairs, embedder, [round(0.80 + 0.01 * i, 2) for i in range(20)])
    assert choose_threshold(rows) is None
