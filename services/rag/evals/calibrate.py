"""How far the LLM judge agrees with the human labels (Handout 2, Bài 18).

Weighted kappa measures agreement after removing what chance alone would give, and punishes a
2-point disagreement more than a 1-point one:

    kappa_w = 1 - sum(w_ij * O_ij) / sum(w_ij * E_ij),   w_ij = (i - j)^2 / (K - 1)^2,   K = 3

O counts (human i, judge j); E is what two independent graders with the same score
distributions would give. sklearn's cohen_kappa_score(..., weights="quadratic") computes exactly this.

Target: kappa >= 0.6 for every criterion on the TEST split. Below that, read the dev split's
2-point disagreements, rewrite the rubric or add an example, bump JUDGE_PROMPT_VERSION, judge again.
Never change a human label to match the judge.

    uv run python -m evals.calibrate evals/labels/human.jsonl evals/results/judge.jsonl --split test
"""

from __future__ import annotations

import argparse
import random
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from sklearn.metrics import cohen_kappa_score, confusion_matrix

from evals.judge import CRITERIA, read_jsonl

SPLIT_SEED = 18
DEV_SIZE = 30


def assign_splits(qids: Sequence[str], seed: int = SPLIT_SEED, dev_size: int = DEV_SIZE) -> dict[str, str]:
    """qid -> "dev" or "test": a fixed random sample of dev_size labelled questions is dev, the rest test.

    Sorting first makes the split depend only on WHICH questions are labelled, not on the order
    they were labelled in. Tune the rubric on dev; report kappa only on test, which the rubric never saw.
    """
    ordered = sorted(set(qids))
    rng = random.Random(seed)  # noqa: S311  # a reproducible sample, not a secret
    dev = set(rng.sample(ordered, min(dev_size, len(ordered))))
    return {qid: "dev" if qid in dev else "test" for qid in ordered}


def calibrate(
    human_path: Path, judge_path: Path, split: Literal["dev", "test", "all"], judge_model: str | None = None
) -> dict[str, dict[str, Any]]:
    """Per criterion: weighted kappa, exact agreement, 3x3 confusion matrix and the 2-point disagreements.

    Human and judge rows are joined on qid (the judge rows of `judge_model` only, when given; the
    last verdict of a qid wins). Only the questions of `split` are scored.
    """
    human = {row["qid"]: row for row in read_jsonl(human_path)}
    judged = {
        row["qid"]: row for row in read_jsonl(judge_path) if judge_model is None or row["judge_model"] == judge_model
    }
    splits = assign_splits(list(human))
    qids = [qid for qid in sorted(human) if qid in judged and (split == "all" or splits[qid] == split)]
    report: dict[str, dict[str, Any]] = {}
    for criterion in CRITERIA:
        h = [int(human[qid][criterion]) for qid in qids]
        j = [int(judged[qid][criterion]) for qid in qids]
        same = sum(a == b for a, b in zip(h, j, strict=True))
        kappa = float(cohen_kappa_score(h, j, weights="quadratic", labels=[0, 1, 2])) if qids else float("nan")
        report[criterion] = {
            "n": len(qids),
            # Identical grades are perfect agreement; sklearn returns nan when they are also constant.
            "kappa": 1.0 if h == j and qids else kappa,
            "agreement": same / len(qids) if qids else float("nan"),
            "confusion": confusion_matrix(h, j, labels=[0, 1, 2]).tolist() if qids else [],
            "two_point": [qid for qid, a, b in zip(qids, h, j, strict=True) if abs(a - b) == 2],
        }
    return report


def main() -> None:
    """Print kappa, agreement and the confusion matrix per criterion for one split."""
    parser = argparse.ArgumentParser(description="Agreement between human labels and the LLM judge.")
    parser.add_argument("human", type=Path)
    parser.add_argument("judge", type=Path)
    parser.add_argument("--split", choices=["dev", "test", "all"], default="test")
    parser.add_argument("--judge-model", default=None)
    args = parser.parse_args()
    report = calibrate(args.human, args.judge, args.split, args.judge_model)
    print(f"split {args.split}\n\n| criterion | n | weighted kappa | exact agreement |\n|---|---|---|---|")
    for criterion, row in report.items():
        print(f"| {criterion} | {row['n']} | {row['kappa']:.3f} | {row['agreement']:.2f} |")
    for criterion, row in report.items():
        print(f"\n{criterion}: confusion (rows human 0-2, columns judge 0-2) {row['confusion']}")
        if row["two_point"]:
            print(f"  2-point disagreements to read: {', '.join(row['two_point'])}")


if __name__ == "__main__":
    main()
