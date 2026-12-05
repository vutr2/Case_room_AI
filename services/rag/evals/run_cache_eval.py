"""Choose (or refuse) a semantic-cache threshold (Handout 3, Bài 22).

    uv run python -m evals.run_cache_eval evals/cache/pairs.jsonl --out evals/results/cache.md

For each pair of questions on the same case, labelled same_answer true/false, it embeds both with
the service's embedder and computes their cosine similarity. For each threshold:
- wrong hit rate: share of `false` pairs whose similarity is >= the threshold (a wrong answer served);
- right hit rate: share of `true` pairs at or above it (the saving).

Rule: the cache may be turned on only at a threshold with ZERO wrong hits and a right hit rate of at
least 30%. Otherwise SEMANTIC_CACHE stays off, and cache.md says why. No model API is called.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TypedDict

import numpy as np

from app.config import Settings
from app.ingest.embeddings import Embedder
from app.resources import Resources

MIN_RIGHT_HIT_RATE = 0.30
DEFAULT_THRESHOLDS = tuple(round(0.80 + 0.01 * i, 2) for i in range(20))


class Pair(TypedDict):
    """Two questions on the same case and whether one answer serves both."""

    id: str
    a: str
    b: str
    same_answer: bool
    kind: str


def load_pairs(path: Path) -> list[Pair]:
    """Every non-blank line of the pairs file."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def similarities(pairs: Sequence[Pair], embedder: Embedder) -> np.ndarray:
    """Cosine similarity of each pair. The embedder's vectors are unit length, so a dot product."""
    a = embedder.embed_documents([pair["a"] for pair in pairs])
    b = embedder.embed_documents([pair["b"] for pair in pairs])
    a = a / np.linalg.norm(a, axis=1, keepdims=True)
    b = b / np.linalg.norm(b, axis=1, keepdims=True)
    sims: np.ndarray = np.einsum("ij,ij->i", a, b)
    return sims


def sweep_thresholds(pairs: Sequence[Pair], embedder: Embedder, thresholds: Sequence[float]) -> list[dict[str, float]]:
    """Wrong and right hit rates at each threshold, plus how many pairs of each label."""
    sims = similarities(pairs, embedder)
    same = np.array([pair["same_answer"] for pair in pairs])
    n_true, n_false = int(same.sum()), int((~same).sum())
    rows = []
    for threshold in thresholds:
        hits = sims >= threshold
        rows.append(
            {
                "threshold": float(threshold),
                "wrong_hit_rate": float((hits & ~same).sum() / n_false) if n_false else 0.0,
                "right_hit_rate": float((hits & same).sum() / n_true) if n_true else 0.0,
                "n_true": float(n_true),
                "n_false": float(n_false),
            }
        )
    return rows


def choose_threshold(rows: Sequence[dict[str, float]], min_right_hit_rate: float = MIN_RIGHT_HIT_RATE) -> float | None:
    """The LOWEST threshold with zero wrong hits and enough right hits, or None (keep the cache off).

    The lowest such threshold gives the most right hits; every higher one is at least as safe.
    """
    allowed = [row for row in rows if row["wrong_hit_rate"] == 0.0 and row["right_hit_rate"] >= min_right_hit_rate]
    return min((row["threshold"] for row in allowed), default=None)


def hardest_traps(pairs: Sequence[Pair], sims: np.ndarray, n: int = 5) -> list[tuple[Pair, float]]:
    """The `false` pairs with the highest similarity: the ones a cache would serve wrongly first."""
    traps = [(pair, float(sim)) for pair, sim in zip(pairs, sims, strict=True) if not pair["same_answer"]]
    return sorted(traps, key=lambda item: -item[1])[:n]


def report(pairs: Sequence[Pair], rows: Sequence[dict[str, float]], sims: np.ndarray, model: str) -> str:
    """cache.md: the sweep table, the decision by the rule, and the hardest traps."""
    chosen = choose_threshold(rows)
    lines = [
        "# Semantic cache: threshold and decision (Handout 3, Bài 22)",
        "",
        f"Embedder `{model}`, {len(pairs)} pairs on the same case ({int(rows[0]['n_false'])} traps with a "
        f"different answer, {int(rows[0]['n_true'])} with the same answer). Pairs: `evals/cache/pairs.jsonl`.",
        "",
        f"Rule (written before the run): on only at a threshold with 0 wrong hits AND right hits >= "
        f"{MIN_RIGHT_HIT_RATE:.0%}.",
        "",
        "| threshold | wrong hits (false pairs) | right hits (true pairs) |",
        "|---|---|---|",
        *[f"| {row['threshold']:.2f} | {row['wrong_hit_rate']:.1%} | {row['right_hit_rate']:.1%} |" for row in rows],
        "",
        "## Decision",
        "",
        (
            f"A threshold passes the rule: **{chosen:.2f}**. SEMANTIC_CACHE may be turned on with "
            f"SEMANTIC_CACHE_THRESHOLD={chosen:.2f}; measure the real hit rate on a week of demo use (hit_count)."
            if chosen is not None
            else "**No threshold passes the rule: SEMANTIC_CACHE stays off.** Every threshold that keeps the traps "
            "out also keeps out (almost) every true paraphrase: question embeddings measure topic, not answer."
        ),
        "",
        "## Hardest traps (highest similarity, different answer)",
        "",
        "| similarity | a | b | kind |",
        "|---|---|---|---|",
        *[f"| {sim:.3f} | {pair['a']} | {pair['b']} | {pair['kind']} |" for pair, sim in hardest_traps(pairs, sims)],
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    """Embed the pairs with the configured embedder, sweep, write the report."""
    parser = argparse.ArgumentParser(description="Sweep semantic-cache thresholds on labelled question pairs.")
    parser.add_argument("pairs", type=Path)
    parser.add_argument("--out", type=Path, default=Path("evals/results/cache.md"))
    args = parser.parse_args()
    pairs = load_pairs(args.pairs)
    settings = Settings()
    embedder = Resources(settings).embedder()
    rows = sweep_thresholds(pairs, embedder, DEFAULT_THRESHOLDS)
    sims = similarities(pairs, embedder)
    args.out.write_text(report(pairs, rows, sims, settings.embedding_model), encoding="utf-8")
    print(f"chosen threshold: {choose_threshold(rows)}; wrote {args.out}")


if __name__ == "__main__":
    main()
