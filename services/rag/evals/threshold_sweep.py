"""Choose grade_threshold from the negative questions of the golden set (Handout 2, Bài 17).

A negative question (the answer is in neither the record nor the knowledge library) should be
REJECTED: its best rerank score under the threshold. Every other question should be ACCEPTED.
For each threshold the sweep prints both rates; the one with the highest balanced accuracy (the
mean of the two) is recommended.

Why not optimize one rate alone: a threshold of 1.0 rejects every negative question (100%) and
also every answerable one; a threshold of 0 accepts every answerable question and every negative
one. Balanced accuracy weighs the two kinds of mistake equally, whatever the 20/80 split.

    uv run python -m evals.threshold_sweep evals/results/<date>.json --mode graph_hybrid
    uv run python -m evals.threshold_sweep evals/results/<date>.json --mode hybrid_rerank --step 0.005

--step: the grid. 0.05 suited bge-reranker (scores spread over 0-1); the NVIDIA reranker's sigmoid
scores sit between about 0.03 and 0.2, so it needs 0.005. Prefer --mode hybrid_rerank to choose the
threshold: graph_hybrid's top scores already went through the rewrite the threshold triggers.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from evals.metrics import reject_accuracy
from evals.run_eval import QueryResult

THRESHOLDS = tuple(round(0.05 * i, 2) for i in range(1, 20))


def grid(step: float) -> tuple[float, ...]:
    """Thresholds step, 2 × step, ... below 1 (rounded to avoid float noise)."""
    count = int(round(1 / step))
    return tuple(round(step * i, 6) for i in range(1, count))


def load_results(path: Path, mode: str) -> list[QueryResult]:
    """The per-question results of one mode from a run_eval JSON file."""
    report = json.loads(path.read_text(encoding="utf-8"))
    return [QueryResult(**row) for row in report["queries"] if row["mode"] == mode]


def sweep(results_by_query: Sequence[QueryResult], thresholds: Sequence[float]) -> list[dict[str, float]]:
    """For each threshold: rejection rate on negatives, acceptance rate on the rest, their mean."""
    scores = [r.top_score for r in results_by_query]
    negative = [r.type == "negative" for r in results_by_query]
    rows: list[dict[str, float]] = []
    for threshold in thresholds:
        reject, accept = reject_accuracy(scores, negative, threshold)
        rows.append({"threshold": threshold, "reject": reject, "accept": accept, "balanced": (reject + accept) / 2})
    return rows


def best(rows: Sequence[dict[str, float]]) -> dict[str, float]:
    """The row with the highest balanced accuracy; on a tie, the lowest threshold (fewer false rejections)."""
    return max(rows, key=lambda row: (row["balanced"], -row["threshold"]))


def main() -> None:
    """Print the sweep table for one mode and the recommended grade_threshold."""
    parser = argparse.ArgumentParser(description="Sweep grade_threshold over the negative questions.")
    parser.add_argument("results", type=Path, help="a JSON file written by evals.run_eval")
    parser.add_argument("--mode", default="graph_hybrid", help="a mode whose scores come from the reranker")
    parser.add_argument("--step", type=float, default=0.05, help="grid step (0.005 for the NVIDIA reranker)")
    parser.add_argument("--top", type=int, default=0, help="print only the N best thresholds (0: all)")
    args = parser.parse_args()
    results = load_results(args.results, args.mode)
    if not results:
        raise SystemExit(f"no results for mode {args.mode} in {args.results}")
    rows = sweep(results, grid(args.step))
    print(
        f"{args.mode}: {sum(r.type == 'negative' for r in results)} negative, "
        f"{sum(r.type != 'negative' for r in results)} answerable questions\n"
    )
    print("| threshold | reject (negatives) | accept (answerable) | balanced |")
    print("|---|---|---|---|")
    shown = sorted(rows, key=lambda row: (-row["balanced"], row["threshold"]))[: args.top] if args.top else rows
    for row in shown:
        print(f"| {row['threshold']:.3f} | {row['reject']:.2f} | {row['accept']:.2f} | {row['balanced']:.3f} |")
    chosen = best(rows)
    print(f"\nRecommended grade_threshold = {chosen['threshold']:.3f} (balanced accuracy {chosen['balanced']:.3f})")


if __name__ == "__main__":
    main()
