"""Measure the entity resolver on a gold set and choose resolve_threshold (Handout 2, Bài 13).

For each threshold 0.70, 0.75, ..., 0.95 it counts:
    correct      resolved to the expected key (or correctly "new" when the gold says new)
    wrong_merge  resolved to an existing entity that is NOT the expected one
    missed       came out "new" although the gold expects a vocabulary entity
plus how many rows each method (exact, synonym, embedding, new) resolved.

In medicine a wrong merge is worse than a miss: a miss only makes the graph sparser, a wrong
merge creates false relations. Choose the lowest threshold with zero (or almost zero) wrong
merges and write why in evals/results/resolution.md.

    uv run python -m evals.run_resolution            # the production embedding model (EMBEDDING_MODEL)
"""

from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast, get_args

from app.config import Settings
from app.graph.ontology import Entity, EntityType
from app.graph.resolve import Vocab, resolve
from app.ingest.embeddings import Embedder
from app.resources import Resources

RAG_DIR = Path(__file__).resolve().parent.parent
GOLD_PATH = RAG_DIR / "data" / "vocab" / "resolution_gold.csv"
THRESHOLDS = (0.70, 0.75, 0.80, 0.85, 0.90, 0.95)


@dataclass
class GoldRow:
    """One gold mention: the surface name, its type, and the key it should resolve to (None = new)."""

    surface: str
    type: EntityType
    expected_key: str | None


def load_gold(path: Path) -> list[GoldRow]:
    """Read resolution_gold.csv (columns surface, type, expected_key); an empty key means "new"."""
    valid_types = set(get_args(EntityType))
    rows: list[GoldRow] = []
    with path.open(encoding="utf-8", newline="") as f:
        for line_num, row in enumerate(csv.DictReader(f), start=2):
            if row["type"] not in valid_types:
                raise ValueError(f"{path.name} line {line_num}: unknown type {row['type']!r}")
            expected = (row.get("expected_key") or "").strip() or None
            rows.append(GoldRow(row["surface"].strip(), cast(EntityType, row["type"]), expected))
    return rows


def score_threshold(rows: Sequence[GoldRow], vocab: Vocab, embedder: Embedder, threshold: float) -> dict[str, int]:
    """Resolve every gold row at this threshold; count correct, wrong_merge, missed and each method.

    The mention is built as an Entity with the gold surface and type (the evidence is not used
    by the resolver). Keys "method:<name>" count how many rows each step resolved.
    """
    counts: Counter[str] = Counter({"correct": 0, "wrong_merge": 0, "missed": 0})
    for row in rows:
        mention = Entity(name=row.surface, type=row.type, evidence=row.surface)
        resolved = resolve(mention, vocab, embedder, threshold)
        counts[f"method:{resolved.method}"] += 1
        if row.expected_key is None:
            counts["correct" if resolved.method == "new" else "wrong_merge"] += 1
        elif resolved.key == row.expected_key:
            counts["correct"] += 1
        elif resolved.method == "new":
            counts["missed"] += 1
        else:
            counts["wrong_merge"] += 1
    return dict(counts)


def wrong_merges(rows: Sequence[GoldRow], vocab: Vocab, embedder: Embedder, threshold: float) -> list[str]:
    """One readable line per wrong merge at this threshold, to read before choosing it."""
    lines: list[str] = []
    for row in rows:
        resolved = resolve(Entity(name=row.surface, type=row.type, evidence=row.surface), vocab, embedder, threshold)
        if resolved.method != "new" and resolved.key != row.expected_key:
            expected = row.expected_key or "new"
            lines.append(
                f"{row.surface!r} ({row.type}) -> {resolved.key} by {resolved.method} "
                f"{resolved.score:.3f}, expected {expected}"
            )
    return lines


def main() -> None:
    """Print one table row per threshold, then the wrong merges at the configured threshold."""
    settings = Settings()
    res = Resources(settings)
    embedder = res.embedder()
    vocab = Vocab.load(RAG_DIR / settings.vocab_path, embedder)
    rows = load_gold(GOLD_PATH)
    print(f"{len(rows)} gold rows, {len(vocab.entries)} vocabulary entries, embedder {settings.embedding_model}\n")
    print("| threshold | correct | wrong_merge | missed | exact | synonym | embedding | new |")
    print("|---|---|---|---|---|---|---|---|")
    for threshold in THRESHOLDS:
        c = score_threshold(rows, vocab, embedder, threshold)
        print(
            f"| {threshold:.2f} | {c['correct']} | {c['wrong_merge']} | {c['missed']} | "
            f"{c.get('method:exact', 0)} | {c.get('method:synonym', 0)} | "
            f"{c.get('method:embedding', 0)} | {c.get('method:new', 0)} |"
        )
    print(f"\nWrong merges at resolve_threshold = {settings.resolve_threshold}:")
    for line in wrong_merges(rows, vocab, embedder, settings.resolve_threshold) or ["  none"]:
        print(f"  {line}")


if __name__ == "__main__":
    main()
