"""Tests for the student vs teacher metrics (Handout 4, Bài 29): hand-computed examples, no model."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.graph.ontology import Entity, Extraction
from distill.eval_extraction import (
    PRF,
    GoldChunk,
    Scores,
    decide,
    entity_key,
    entity_prf,
    evidence_valid_rate,
    json_valid_rate,
    latency_summary,
    load_gold,
    markdown,
    negation_accuracy,
    run_calls,
    score,
)


def ent(
    name: str, type_: str = "CONDITION", *, value: str | None = None, negated: bool = False, evidence: str = ""
) -> Entity:
    """An entity; evidence defaults to the name."""
    return Entity.model_validate(
        {"name": name, "type": type_, "value": value, "negated": negated, "evidence": evidence or name}
    )


def ex(*entities: Entity) -> Extraction:
    """An extraction of these entities, no relations."""
    return Extraction(entities=list(entities))


def test_entity_key_normalizes_name_and_value() -> None:
    assert entity_key(ent("HER-2", "BIOMARKER", value="3 +")) == entity_key(ent("her2", "BIOMARKER", value="3+"))
    assert entity_key(ent("HER2", "BIOMARKER", value="3+")) != entity_key(ent("HER2", "BIOMARKER", value="2+"))
    assert entity_key(ent("Đái tháo đường")) == ("CONDITION", "daithaoduong", False, None)


def test_prf_two_tp_one_fp_one_fn() -> None:
    pred = [ex(ent("HER2", "BIOMARKER", value="3+"), ent("breast cancer")), ex(ent("lung cancer"), ent("anemia"))]
    gold = [
        ex(ent("HER2", "BIOMARKER", value="3+"), ent("breast cancer")),
        ex(ent("lung cancer", negated=True), ent("anemia")),
    ]
    # chunk 1: 2 TP. chunk 2: "anemia" TP, "lung cancer" differs in negated -> 1 FP + 1 FN.
    result = entity_prf(pred, gold)
    assert result.precision == pytest.approx(3 / 4) and result.recall == pytest.approx(3 / 4)

    pred = [ex(ent("a"), ent("b"), ent("c"))]
    gold = [ex(ent("a"), ent("b"), ent("d"))]
    result = entity_prf(pred, gold)
    assert result.precision == pytest.approx(2 / 3) and result.recall == pytest.approx(2 / 3)
    assert result.f1 == pytest.approx(2 / 3)


def test_prf_empty_conventions() -> None:
    assert entity_prf([ex()], [ex()]) == PRF(1.0, 1.0, 1.0)
    assert entity_prf([], []) == PRF(1.0, 1.0, 1.0)
    assert entity_prf([ex()], [ex(ent("a"))]) == PRF(1.0, 0.0, 0.0)
    assert entity_prf([ex(ent("a"))], [ex()]) == PRF(0.0, 1.0, 0.0)
    with pytest.raises(ValueError, match="predictions"):
        entity_prf([ex()], [])


def test_negation_accuracy_ignores_unmatched_entities() -> None:
    pred = [ex(ent("metastasis", negated=False), ent("HER2", "BIOMARKER"), ent("invented"))]
    gold = [ex(ent("metastasis", negated=True), ent("HER2", "BIOMARKER"), ent("missed"))]
    # matched: metastasis (disagree), HER2 (agree); "invented" and "missed" ignored
    assert negation_accuracy(pred, gold) == pytest.approx(0.5)
    # same name, other type: not matched
    assert negation_accuracy([ex(ent("HER2", "BIOMARKER"))], [ex(ent("HER2", "LAB_TEST", negated=True))]) == 1.0


def test_json_and_evidence_rates() -> None:
    good = json.dumps({"entities": [], "relations": []})
    assert json_valid_rate([good, f"```json\n{good}\n```", "not json", '{"entities": "x"}']) == pytest.approx(0.5)
    assert json_valid_rate([]) == 1.0
    pred = [ex(ent("HER2", "BIOMARKER", evidence="HER2 3+"), ent("ghost", evidence="not in text"))]
    assert evidence_valid_rate(pred, ["HER2 3+ by IHC."]) == pytest.approx(0.5)
    assert evidence_valid_rate([ex()], ["x"]) == 1.0


def test_latency_summary() -> None:
    summary = latency_summary([float(v) for v in range(1, 101)])
    assert summary["n"] == 100 and summary["p50"] == pytest.approx(50.5) and summary["p95"] == pytest.approx(95.05)
    assert latency_summary([7.0])["p95"] == 7.0
    assert latency_summary([])["n"] == 0


def scores(name: str, f1: float, negation: float, json_valid: float | None) -> Scores:
    """A results row with only the decision inputs set."""
    return Scores(name, f1, 0.0, negation, 10, json_valid, 1.0)


def test_decision_rule() -> None:
    teacher = scores("teacher", 0.80, 0.95, None)
    assert decide(teacher, scores("s", 0.72, 0.93, 0.98)) == (True, [])
    replace, failed = decide(teacher, scores("s", 0.71, 0.92, 0.97))
    assert not replace and len(failed) == 3
    assert not decide(teacher, scores("s", 0.9, 0.99, None))[0]


def test_score_validates_before_f1_and_runner_counts_broken_answers(tmp_path: Path) -> None:
    text = "No evidence of metastasis. HER2 3+."
    gold = [
        ex(
            ent("metastasis", negated=True, evidence="No evidence of metastasis"),
            ent("HER2", "BIOMARKER", value="3+", evidence="HER2 3+"),
        )
    ]
    pred = [ex(ent("metastasis", negated=True, evidence="No evidence of metastasis"), ent("ghost", evidence="nowhere"))]
    row = score("student", pred, gold, gold, [text], raw=["{}"], ms=[100.0, 300.0])
    assert row.f1_gold == pytest.approx(2 / 3)  # ghost dropped by validation: P = 1, R = 1/2
    assert row.evidence_valid == pytest.approx(0.5) and row.json_valid == 1.0
    assert row.machine_minutes_per_1k == pytest.approx(200 * 1000 / 60_000)
    assert "0 USD API" in markdown([row], {"student": (False, ["x"])})

    answers = iter([json.dumps({"entities": []}), "broken"])
    raw, parsed, ms = run_calls(lambda title, text: next(answers), [load_one(tmp_path), load_one(tmp_path)])
    assert raw[1] == "broken" and parsed[1] == Extraction() and len(ms) == 2


def load_one(tmp_path: Path) -> GoldChunk:
    """A GoldChunk read back from files, through load_gold (the teacher target joined on chunk_id)."""
    gold_path, examples_path = tmp_path / "gold.jsonl", tmp_path / "test.examples.jsonl"
    gold_path.write_text(json.dumps({"chunk_id": 5, "title": "T", "text": "x", "gold": {"entities": []}}) + "\n")
    examples_path.write_text(
        json.dumps({"chunk_id": 5, "source_id": "d", "title": "T", "text": "x", "target": {}}) + "\n"
    )
    chunks = load_gold(gold_path, examples_path)
    assert len(chunks) == 1 and chunks[0].teacher == Extraction()
    return chunks[0]
