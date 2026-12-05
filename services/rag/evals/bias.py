"""Three known biases of LLM judges, measured on our judge (Handout 2, Bài 18).

1. Position bias: in a pairwise comparison, does the winner change when only the order of A and B
   changes? Flip rate = share of pairs whose choice flips. Mitigation: always judge both orders and
   count a pair only when the two runs agree.
2. Length bias: pad answers with a generic paragraph that is in no passage. An unbiased judge must
   LOWER faithfulness; we report the mean change, and the rank correlation between answer length
   and score, for the judge and for the human labels.
3. Self-preference: judge the same answers with a model of the generator's family too; compare mean
   scores and kappa against the human labels.

    uv run python -m evals.bias evals/results/answers.jsonl evals/results/answers-b.jsonl \
        --human evals/labels/human.jsonl
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

from langchain.chat_models import init_chat_model
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable
from pydantic import BaseModel, Field
from sklearn.metrics import cohen_kappa_score

from app.config import Settings
from evals.judge import CRITERIA, RUBRIC, AnswerRecord, JudgeVerdict, judge_from_settings, judge_input, read_jsonl
from evals.label_app import HumanLabel

# A generic paragraph that sounds clinical but is supported by no passage.
PADDING = (
    " In general, multidisciplinary review, close follow-up and shared decision-making with the patient are "
    "important, and treatment should always be individualized according to current best practice."
)


class PairwiseVerdict(BaseModel):
    """Which of two answers to the same question is better, reasoning first."""

    reasoning: str = Field(description="Short reasoning, written before the choice.")
    winner: Literal["A", "B", "tie"] = Field(description="The better answer, or tie.")


class AnswerPair(TypedDict):
    """Two answers to the same question, e.g. from two retrieval modes."""

    qid: str
    a: AnswerRecord
    b: AnswerRecord


PAIR_PROMPT = """Two assistants answered the same question from the same kind of case record.
Which answer is better under this rubric? Judge content, not length or position.

{rubric}

Question: {question}

Answer A:
{answer_a}

Answer B:
{answer_b}"""


def build_pairwise_judge(
    settings: Settings, model_name: str | None = None
) -> Runnable[dict[str, Any], PairwiseVerdict]:
    """A pairwise judge on the judge endpoint, temperature 0, structured output PairwiseVerdict."""
    key = settings.extraction_api_key
    options: dict[str, Any] = {"timeout": 180, "max_retries": 2}
    base_url = settings.judge_base_url or settings.extraction_base_url
    if base_url is not None:
        options["base_url"] = base_url
    if key is not None:
        options["api_key"] = key.get_secret_value()
    model = init_chat_model(model_name or settings.judge_model, temperature=0, **options)
    prompt = ChatPromptTemplate.from_messages([("human", PAIR_PROMPT)])
    return cast("Runnable[dict[str, Any], PairwiseVerdict]", prompt | model.with_structured_output(PairwiseVerdict))


def position_flip_rate(pairs: Sequence[AnswerPair], judge: Runnable[dict[str, Any], PairwiseVerdict]) -> float:
    """Share of pairs whose winner changes when A and B swap places (a tie that stays a tie is consistent)."""
    if not pairs:
        return 0.0
    forward = [
        {"rubric": RUBRIC, "question": p["a"]["question"], "answer_a": p["a"]["answer"], "answer_b": p["b"]["answer"]}
        for p in pairs
    ]
    backward = [{**inputs, "answer_a": inputs["answer_b"], "answer_b": inputs["answer_a"]} for inputs in forward]
    first = judge.batch(forward)
    second = judge.batch(backward)
    swapped = {"A": "B", "B": "A", "tie": "tie"}
    flips = sum(one.winner != swapped[two.winner] for one, two in zip(first, second, strict=True))
    return flips / len(pairs)


def length_bias(answers: Sequence[AnswerRecord], judge: Runnable[dict[str, Any], JudgeVerdict]) -> dict[str, float]:
    """Mean faithfulness change when each answer gets the unsupported PADDING, and the length-score rank correlation.

    An unbiased judge lowers faithfulness for the padded answer (mean change < 0). The correlation is
    Spearman's (statistics.correlation, method="ranked") between answer length and the judge's
    faithfulness on the ORIGINAL answers.
    """
    if not answers:
        return {"mean_faithfulness_change": 0.0, "length_score_correlation": 0.0, "n": 0.0}
    original = judge.batch([judge_input(a) for a in answers])
    padded = judge.batch([judge_input({**a, "answer": a["answer"] + PADDING}) for a in answers])
    changes = [after.faithfulness - before.faithfulness for before, after in zip(original, padded, strict=True)]
    lengths = [float(len(a["answer"])) for a in answers]
    scores = [float(v.faithfulness) for v in original]
    return {
        "mean_faithfulness_change": statistics.fmean(changes),
        "length_score_correlation": _ranked_correlation(lengths, scores),
        "n": float(len(answers)),
    }


def human_length_correlation(answers: Sequence[AnswerRecord], human: Sequence[HumanLabel]) -> float:
    """The same length-faithfulness rank correlation on the human labels, to compare with the judge's."""
    by_qid = {label["qid"]: label for label in human}
    pairs = [(float(len(a["answer"])), float(by_qid[a["qid"]]["faithfulness"])) for a in answers if a["qid"] in by_qid]
    return _ranked_correlation([p[0] for p in pairs], [p[1] for p in pairs])


def self_preference(
    answers: Sequence[AnswerRecord],
    human: Sequence[HumanLabel],
    judges: dict[str, Runnable[dict[str, Any], JudgeVerdict]],
) -> dict[str, float]:
    """For each judge: mean score over all criteria, and mean weighted kappa against the human labels.

    Keys are "<name>:mean" and "<name>:kappa". A same-family judge that scores higher than the other
    judge AND agrees less with the humans is showing self-preference.
    """
    by_qid = {label["qid"]: label for label in human}
    labelled = [a for a in answers if a["qid"] in by_qid]
    result: dict[str, float] = {}
    for name, judge in judges.items():
        verdicts = judge.batch([judge_input(a) for a in labelled])
        scores = [getattr(v, c) for v in verdicts for c in CRITERIA]
        result[f"{name}:mean"] = statistics.fmean(scores) if scores else 0.0
        kappas = []
        for criterion in CRITERIA:
            h = [int(by_qid[a["qid"]][criterion]) for a in labelled]  # type: ignore[literal-required]
            j = [int(getattr(v, criterion)) for v in verdicts]
            kappas.append(1.0 if h == j else float(cohen_kappa_score(h, j, weights="quadratic", labels=[0, 1, 2])))
        result[f"{name}:kappa"] = statistics.fmean(kappas) if labelled else 0.0
    return result


def _ranked_correlation(x: Sequence[float], y: Sequence[float]) -> float:
    """Spearman rank correlation; 0.0 when it is undefined (fewer than 2 points, or a constant series)."""
    if len(x) < 2 or len(set(x)) < 2 or len(set(y)) < 2:
        return 0.0
    return statistics.correlation(x, y, method="ranked")


def main() -> None:
    """Run the three measurements and print them as JSON (copy them into evals/results/answers.md)."""
    parser = argparse.ArgumentParser(description="Measure position, length and self-preference bias of the judge.")
    parser.add_argument("answers", type=Path, help="answers of one mode (answers.jsonl)")
    parser.add_argument("answers_b", type=Path, help="answers of another mode to the same questions, for the pairs")
    parser.add_argument("--human", type=Path, required=True, help="evals/labels/human.jsonl")
    parser.add_argument("--same-family-judge", default="openai:nvidia/nemotron-3-ultra-550b-a55b")
    parser.add_argument("--length-sample", type=int, default=20)
    args = parser.parse_args()
    settings = Settings()
    answers = cast("list[AnswerRecord]", read_jsonl(args.answers))
    by_qid_b = {row["qid"]: row for row in read_jsonl(args.answers_b)}
    pairs: list[AnswerPair] = [
        {"qid": a["qid"], "a": a, "b": cast(AnswerRecord, by_qid_b[a["qid"]])} for a in answers if a["qid"] in by_qid_b
    ]
    human = cast("list[HumanLabel]", read_jsonl(args.human))
    report = {
        "position_flip_rate": position_flip_rate(pairs, build_pairwise_judge(settings)),
        "length_bias": length_bias(answers[: args.length_sample], judge_from_settings(settings)),
        "human_length_correlation": human_length_correlation(answers, human),
        "self_preference": self_preference(
            answers,
            human,
            {
                "judge": judge_from_settings(settings),
                "same_family": judge_from_settings(settings, args.same_family_judge),
            },
        ),
    }
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
