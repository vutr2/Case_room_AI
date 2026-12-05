"""Retrieval metrics for the golden set (Handout 1, Bài 9; nDCG and rejection: Handout 2, Bài 17).

Every metric takes `relevance`: relevance[i] tells whether the passage at rank i + 1
is relevant. Building that list (is_relevant on each returned passage) is separate from
scoring it, so the metrics are plain functions of booleans that are easy to check by hand.
"""

import math
from collections.abc import Sequence
from typing import TypedDict

from app.text import normalize


def _fold(text: str) -> str:
    """Text as compared: Unicode NFC (so Vietnamese diacritics match), then casefold."""
    return normalize(text).casefold()


def is_relevant(passage_text: str, snippets: Sequence[str]) -> bool:
    """True if the passage contains at least one of the snippets.

    Compared after NFC and casefold, so "HER2 3+" matches "her2 3+" and a snippet typed
    with decomposed accents still matches. No snippets (a negative question) means
    nothing is relevant.
    """
    text = _fold(passage_text)
    return any(_fold(snippet) in text for snippet in snippets)


def hit_at_k(relevance: Sequence[bool], k: int) -> float:
    """1.0 if at least one of the first k passages is relevant, else 0.0."""
    return 1.0 if any(relevance[:k]) else 0.0


def recall_at_k(relevance: Sequence[bool], total_relevant: int, k: int) -> float:
    """Share of all relevant chunks of the case found in the first k passages.

    total_relevant counts the case's chunks that contain a snippet (from
    list_case_chunks). When it is 0 there is nothing to find, and the result is 0.0.
    """
    if total_relevant <= 0:
        return 0.0
    return sum(relevance[:k]) / total_relevant


def reciprocal_rank(relevance: Sequence[bool]) -> float:
    """1 / rank of the first relevant passage (ranks start at 1), or 0.0 if none is.

    Averaged over the questions, this is the MRR (mean reciprocal rank).
    """
    for rank, relevant in enumerate(relevance, start=1):
        if relevant:
            return 1.0 / rank
    return 0.0


class RelevantSnippet(TypedDict):
    """One expected snippet of a golden question: grade 2 holds the answer, grade 1 is only related."""

    snippet: str
    grade: int


def ndcg_at_k(passages: Sequence[str], relevant: Sequence[RelevantSnippet], k: int) -> float | None:
    """Normalized discounted cumulative gain of the first k passages; None for a negative question.

        DCG@k  = sum over positions i = 1..k of (2^g_i - 1) / log2(i + 1)
        nDCG@k = DCG@k / IDCG@k

    g_i is the grade of the best still-unused snippet that passage i contains (0 if none); each
    snippet counts once, even if two passages contain it. IDCG is the DCG of the ideal order:
    every grade sorted from high to low, cut at k. Unlike hit@k and MRR it rewards putting the
    passage with the answer (grade 2) above one that is only related (grade 1).
    """
    if not relevant:
        return None
    used: set[int] = set()
    dcg = 0.0
    for position, passage in enumerate(passages[:k], start=1):
        text = _fold(passage)
        best: int | None = None
        for index, item in enumerate(relevant):
            contained = index not in used and _fold(item["snippet"]) in text
            if contained and (best is None or item["grade"] > relevant[best]["grade"]):
                best = index
        if best is not None:
            used.add(best)
            dcg += (2 ** relevant[best]["grade"] - 1) / math.log2(position + 1)
    ideal = sorted((item["grade"] for item in relevant), reverse=True)[:k]
    idcg = sum((2**grade - 1) / math.log2(position + 1) for position, grade in enumerate(ideal, start=1))
    return dcg / idcg if idcg > 0 else 0.0


def snippet_recall(passages: Sequence[str], relevant: Sequence[RelevantSnippet], k: int) -> float | None:
    """Share of the expected snippets found in the first k passages; None for a negative question.

    The multi-source version of recall: knowledge and case chunks have no common denominator, so
    recall counts the snippets of the question rather than the chunks of the case.
    """
    if not relevant:
        return None
    found = sum(any(_fold(item["snippet"]) in _fold(p) for p in passages[:k]) for item in relevant)
    return found / len(relevant)


def reject_accuracy(
    top_scores: Sequence[float | None], is_negative: Sequence[bool], threshold: float
) -> tuple[float, float]:
    """(share of negative questions correctly rejected, share of the others correctly accepted).

    A question is rejected when its best rerank score is under `threshold`; None (no candidate
    at all) counts as under it. A group with no question gives 0.0.
    """
    rejected = accepted = negatives = others = 0
    for score, negative in zip(top_scores, is_negative, strict=True):
        below = score is None or score < threshold
        if negative:
            negatives += 1
            rejected += below
        else:
            others += 1
            accepted += not below
    return (rejected / negatives if negatives else 0.0, accepted / others if others else 0.0)
