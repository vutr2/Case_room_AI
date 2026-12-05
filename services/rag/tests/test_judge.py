"""Tests for the answer evaluation: judge, labels, calibration and bias (Handout 2, Bài 18).

Every judge here is a fake LangChain Runnable: no model, no network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.runnables import Runnable, RunnableConfig
from pydantic import ValidationError

from evals.bias import PADDING, AnswerPair, PairwiseVerdict, length_bias, position_flip_rate, self_preference
from evals.calibrate import assign_splits, calibrate
from evals.judge import AnswerRecord, JudgeVerdict, judge_input, run_judge
from evals.label_app import HumanLabel, load_jsonl, next_unlabeled, save_label


def answer(qid: str, text: str = "HER2 is positive [D1].", kind: str = "exact") -> AnswerRecord:
    """An exported answer with one passage."""
    return {
        "qid": qid,
        "type": kind,
        "question": f"question {qid}",
        "answer": text,
        "cited_keys": ["D1"],
        "passages": [{"key": "D1", "kind": "document", "text": "HER2: positive (3+).", "reference": None}],
        "reference": ["HER2: positive (3+)"],
        "generator_model": "nvidia/fake",
        "retrieval_mode": "hybrid_rerank",
    }


def verdict(score: int = 2) -> JudgeVerdict:
    """A verdict with the same score on every criterion."""
    return JudgeVerdict(reasoning="ok", faithfulness=score, citation=score, completeness=score, abstention=score)


class FakeJudge(Runnable[dict[str, Any], JudgeVerdict]):
    """Scores 2 everywhere, 0 faithfulness when the answer holds PADDING, and fails on answers containing FAIL."""

    def __init__(self) -> None:
        """Start with no call made."""
        self.calls = 0

    def invoke(self, input: dict[str, Any], config: RunnableConfig | None = None, **kwargs: Any) -> JudgeVerdict:
        """One verdict; LangChain's own batch() calls this for every input."""
        self.calls += 1
        if "FAIL" in input["answer"]:
            raise RuntimeError("judge call failed")
        faithfulness = 0 if PADDING.strip() in input["answer"] else 2
        return JudgeVerdict(reasoning="fake", faithfulness=faithfulness, citation=2, completeness=2, abstention=2)


class FakePairJudge(Runnable[dict[str, Any], PairwiseVerdict]):
    """A pairwise judge that always picks the answer in position `prefer` (a pure position bias), or the longer one."""

    def __init__(self, prefer: str) -> None:
        """prefer: "A", "B" or "longer"."""
        self.prefer = prefer

    def invoke(self, input: dict[str, Any], config: RunnableConfig | None = None, **kwargs: Any) -> PairwiseVerdict:
        """Pick by position, or by content length (position-independent)."""
        if self.prefer == "longer":
            winner = "A" if len(input["answer_a"]) >= len(input["answer_b"]) else "B"
        else:
            winner = self.prefer
        return PairwiseVerdict.model_validate({"reasoning": "fake", "winner": winner})


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    """Write rows as JSON lines and return the path."""
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


# --- JudgeVerdict ------------------------------------------------------------------------


def test_judge_verdict_refuses_a_score_of_3() -> None:
    """Handout test: Field(ge=0, le=2) rejects anything outside 0-2."""
    with pytest.raises(ValidationError):
        JudgeVerdict(reasoning="x", faithfulness=3, citation=2, completeness=2, abstention=2)


def test_reasoning_is_the_first_field_of_the_schema() -> None:
    """The model writes fields in schema order: reasoning must come before the scores."""
    assert next(iter(JudgeVerdict.model_json_schema()["properties"])) == "reasoning"


def test_judge_input_shows_keys_references_and_reference_answers() -> None:
    """The prompt variables carry the passage keys, knowledge references and the grade-2 snippets."""
    record = answer("q1")
    record["passages"].append({"key": "G1", "kind": "guideline", "text": "Hold the drug.", "reference": "Synthetic v1"})
    variables = judge_input(record)
    assert "[D1] (document)" in variables["passages"]
    assert "[G1] (guideline, Synthetic v1)" in variables["passages"]
    assert variables["reference"] == "- HER2: positive (3+)"
    assert variables["citations"] == "D1"


# --- run_judge ------------------------------------------------------------------------------


def test_running_the_judge_twice_judges_each_answer_once(tmp_path: Path) -> None:
    """Handout test: the second run on the same file never calls the judge."""
    answers = write_jsonl(tmp_path / "answers.jsonl", [dict(answer("q1")), dict(answer("q2"))])
    out = tmp_path / "judge.jsonl"
    judge = FakeJudge()

    assert run_judge(answers, out, "fake:judge", judge) == 2
    assert run_judge(answers, out, "fake:judge", judge) == 0
    assert judge.calls == 2
    rows = load_jsonl(out)
    assert [row["qid"] for row in rows] == ["q1", "q2"]
    assert rows[0]["judge_model"] == "fake:judge" and rows[0]["judge_prompt_version"] == "j2"


def test_a_failed_judge_call_is_retried_on_the_next_run(tmp_path: Path) -> None:
    """One failure does not lose the others, and it is not written, so the next run judges it."""
    answers = write_jsonl(tmp_path / "answers.jsonl", [dict(answer("q1")), dict(answer("q2", "FAIL"))])
    out = tmp_path / "judge.jsonl"
    assert run_judge(answers, out, "fake:judge", FakeJudge()) == 1
    write_jsonl(answers, [dict(answer("q1")), dict(answer("q2", "fixed answer"))])
    assert run_judge(answers, out, "fake:judge", FakeJudge()) == 1
    assert sorted(row["qid"] for row in load_jsonl(out)) == ["q1", "q2"]


def test_another_judge_model_judges_again(tmp_path: Path) -> None:
    """Verdicts are kept per judge model: a second judge sees every answer as new."""
    answers = write_jsonl(tmp_path / "answers.jsonl", [dict(answer("q1"))])
    out = tmp_path / "judge.jsonl"
    run_judge(answers, out, "fake:one", FakeJudge())
    assert run_judge(answers, out, "fake:two", FakeJudge()) == 1


# --- Labels -----------------------------------------------------------------------------------


def label(qid: str, score: int = 2) -> HumanLabel:
    """A human label with the same score everywhere."""
    return {
        "qid": qid,
        "faithfulness": score,
        "citation": score,
        "completeness": score,
        "abstention": score,
        "note": "",
    }


def test_next_unlabeled_follows_the_file_order(tmp_path: Path) -> None:
    """The first answer without a label comes next; None when all are labelled."""
    answers = [dict(answer("q1")), dict(answer("q2")), dict(answer("q3"))]
    assert next_unlabeled(answers, {"q1"})["qid"] == "q2"  # type: ignore[index]
    assert next_unlabeled(answers, {"q1", "q2", "q3"}) is None


def test_save_label_appends_and_creates_the_folder(tmp_path: Path) -> None:
    """Labels are appended one JSON line each, in a folder made on the first save."""
    path = tmp_path / "labels" / "human.jsonl"
    save_label(path, label("q1"))
    save_label(path, label("q2", 1))
    assert [row["qid"] for row in load_jsonl(path)] == ["q1", "q2"]


# --- Calibration --------------------------------------------------------------------------------


def test_identical_grades_give_kappa_one(tmp_path: Path) -> None:
    """Handout test: the same grades on both sides -> kappa 1.0 on every criterion."""
    scores = [0, 1, 2, 2, 1, 0, 2, 2]
    human = write_jsonl(tmp_path / "human.jsonl", [dict(label(f"q{i}", s)) for i, s in enumerate(scores)])
    judged = [{"qid": f"q{i}", "judge_model": "m", **verdict(s).model_dump()} for i, s in enumerate(scores)]
    report = calibrate(human, write_jsonl(tmp_path / "judge.jsonl", judged), "all")
    assert {criterion: row["kappa"] for criterion, row in report.items()} == {
        "faithfulness": 1.0,
        "citation": 1.0,
        "completeness": 1.0,
        "abstention": 1.0,
    }


def test_a_two_point_disagreement_is_listed_and_costs_more_than_one_point(tmp_path: Path) -> None:
    """Weighted kappa punishes 0-vs-2 harder than 1-vs-2, and the 0-vs-2 cases are listed to read."""
    base = [0, 1, 2, 2, 1, 0, 2, 1, 0, 2]
    human = write_jsonl(tmp_path / "human.jsonl", [dict(label(f"q{i}", s)) for i, s in enumerate(base)])

    def kappa_with(changed: int) -> tuple[float, list[str]]:
        """Kappa when the judge gives `changed` instead of 2 on q2 (otherwise it agrees)."""
        scores = [changed if i == 2 else s for i, s in enumerate(base)]
        judged = [{"qid": f"q{i}", "judge_model": "m", **verdict(s).model_dump()} for i, s in enumerate(scores)]
        row = calibrate(human, write_jsonl(tmp_path / f"j{changed}.jsonl", judged), "all")["faithfulness"]
        return row["kappa"], row["two_point"]

    one_off, _ = kappa_with(1)
    two_off, listed = kappa_with(0)
    assert two_off < one_off < 1.0
    assert listed == ["q2"]


def test_the_dev_test_split_is_fixed_and_independent_of_order() -> None:
    """Same labelled questions -> same split, whatever the order; 30 dev, the rest test."""
    qids = [f"q{i:02d}" for i in range(50)]
    first = assign_splits(qids)
    assert first == assign_splits(list(reversed(qids)))
    assert sum(split == "dev" for split in first.values()) == 30
    assert sum(split == "test" for split in first.values()) == 20


# --- Bias -----------------------------------------------------------------------------------------


def pairs(n: int) -> list[AnswerPair]:
    """n pairs of a short and a long answer to the same question."""
    return [
        {"qid": f"q{i}", "a": answer(f"q{i}", "short"), "b": answer(f"q{i}", "a much longer answer")} for i in range(n)
    ]


def test_a_judge_that_always_picks_position_a_flips_every_time() -> None:
    """Pure position bias: swapping A and B flips every choice."""
    assert position_flip_rate(pairs(4), FakePairJudge("A")) == 1.0


def test_a_judge_that_reads_the_content_never_flips() -> None:
    """A judge that picks by content gives the same winner in both orders."""
    assert position_flip_rate(pairs(4), FakePairJudge("longer")) == 0.0


def test_padding_an_answer_lowers_faithfulness_for_an_unbiased_judge() -> None:
    """The fake judge sees the unsupported padding: mean faithfulness change is -2."""
    result = length_bias([answer("q1"), answer("q2")], FakeJudge())
    assert result["mean_faithfulness_change"] == -2.0
    assert result["n"] == 2.0


def test_self_preference_reports_mean_and_kappa_per_judge() -> None:
    """Each judge gets a mean score and a kappa against the humans."""
    answers = [answer("q1"), answer("q2")]
    human = [label("q1"), label("q2")]
    result = self_preference(answers, human, {"judge": FakeJudge(), "same_family": FakeJudge()})
    assert result == {"judge:mean": 2.0, "judge:kappa": 1.0, "same_family:mean": 2.0, "same_family:kappa": 1.0}
