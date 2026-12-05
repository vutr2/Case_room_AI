"""CI quality gate: fail when a run is worse than the committed baseline (Handout 2, Bài 17).

For the production mode, every (question type, metric) cell of the baseline is compared with the
current run; a drop larger than `tolerance` (absolute) in ANY cell fails the job. Comparing per
type matters: the overall mean can stand still while crosslingual collapses, because
crosslingual has only 5 questions.

Noise: retrieval without an LLM gives the same numbers on every run. With 25 questions in a
type, one question changing is 4 points; with 5 questions it is 20 points, so a 0.02 tolerance
on a 5-question type really means "no question may get worse". Read small types with care.

    uv run python -m evals.gate evals/results/<date>.json
    uv run python -m evals.gate evals/results/<date>.json --update-baseline   # on purpose, explained in the PR
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

BASELINE = Path(__file__).resolve().parent / "baselines" / "retrieval.json"
DEFAULT_MODE = "hybrid_rerank"


def read_summary(path: Path, mode: str) -> dict[str, dict[str, float]]:
    """{type: {metric: value}} of one mode, from a run_eval JSON or a baseline file."""
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    summary = data.get("summary", data)
    if mode not in summary:
        raise SystemExit(f"{path}: no results for mode {mode}")
    table: dict[str, dict[str, float]] = summary[mode]
    return table


def gate(current_path: Path, baseline_path: Path, mode: str, tolerance: float = 0.02) -> int:
    """0 if no (type, metric) cell dropped by more than `tolerance`, else 1 after printing the drops.

    A cell present in the baseline but missing from the current run counts as a drop to 0: a
    question type must not disappear silently. New cells in the current run are ignored.
    """
    current = read_summary(current_path, mode)
    baseline = read_summary(baseline_path, mode)
    drops: list[str] = []
    compared = 0
    for kind, metrics in baseline.items():
        for metric, before in metrics.items():
            after = current.get(kind, {}).get(metric, 0.0)
            compared += 1
            if before - after > tolerance:
                drops.append(f"| {kind} | {metric} | {before:.3f} | {after:.3f} | {after - before:+.3f} |")
    if drops:
        print(f"Quality gate FAILED for {mode}: {len(drops)} of {compared} cells dropped by more than {tolerance}")
        print("| type | metric | baseline | current | change |\n|---|---|---|---|---|")
        print("\n".join(drops))
        return 1
    print(f"Quality gate passed for {mode}: {compared} cells within {tolerance} of the baseline")
    return 0


def update_baseline(current_path: Path, baseline_path: Path, mode: str) -> None:
    """Overwrite the baseline's entry for this mode with the current run (keeps other modes)."""
    baseline: dict[str, Any] = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.exists() else {}
    baseline[mode] = read_summary(current_path, mode)
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(
        json.dumps(baseline, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"Baseline for {mode} updated in {baseline_path}")


def main() -> None:
    """Compare a run with the baseline and exit with gate()'s code, or update the baseline."""
    parser = argparse.ArgumentParser(description="Fail when retrieval quality dropped below the baseline.")
    parser.add_argument("current", type=Path, help="a JSON file written by evals.run_eval")
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--mode", default=DEFAULT_MODE, help="the production retrieval mode")
    parser.add_argument("--tolerance", type=float, default=0.02)
    parser.add_argument("--update-baseline", action="store_true", help="overwrite the baseline (on purpose only)")
    args = parser.parse_args()
    if args.update_baseline:
        update_baseline(args.current, args.baseline, args.mode)
        return
    sys.exit(gate(args.current, args.baseline, args.mode, args.tolerance))


if __name__ == "__main__":
    main()
