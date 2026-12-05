"""Tests for the Bài 17 evaluation: nDCG, rejection, the sweep, the gate and the golden set itself.

No database and no model: the metrics are plain functions, and the golden-set checks read the
committed fixtures (evals/fixtures/documents.jsonl and data/knowledge).
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

import pytest

from app.text import normalize
from evals.fixtures import DOCUMENTS, read_jsonl
from evals.gate import gate, update_baseline
from evals.metrics import RelevantSnippet, ndcg_at_k, reject_accuracy, snippet_recall
from evals.run_eval import GOLDEN, QueryResult
from evals.threshold_sweep import best, sweep

RAG_DIR = Path(__file__).resolve().parent.parent


def rel(*pairs: tuple[str, int]) -> list[RelevantSnippet]:
    """Relevant snippets from (snippet, grade) pairs."""
    return [{"snippet": snippet, "grade": grade} for snippet, grade in pairs]


# --- nDCG ---------------------------------------------------------------------------------


def test_ndcg_is_one_for_the_ideal_order() -> None:
    """The grade-2 passage first, then the grade-1 one: nDCG = 1."""
    assert ndcg_at_k(["has ANSWER", "related text"], rel(("answer", 2), ("related", 1)), 10) == pytest.approx(1.0)


def test_ndcg_rewards_the_answer_above_a_related_passage() -> None:
    """Same two passages, answer second: lower nDCG, though hit@k and MRR would not change."""
    swapped = ndcg_at_k(["related text", "has answer"], rel(("answer", 2), ("related", 1)), 10)
    assert swapped is not None and swapped < 1.0
    expected = (1 / math.log2(2) + 3 / math.log2(3)) / (3 / math.log2(2) + 1 / math.log2(3))
    assert swapped == pytest.approx(expected)


def test_ndcg_counts_each_snippet_once() -> None:
    """Two passages with the same snippet: only the first one earns its gain."""
    once = ndcg_at_k(["answer", "answer again"], rel(("answer", 2)), 10)
    assert once == pytest.approx(1.0)


def test_ndcg_is_none_for_a_negative_question_and_zero_when_nothing_matches() -> None:
    """No expected snippet: not scored (None). Expected snippets never found: 0."""
    assert ndcg_at_k(["anything"], [], 10) is None
    assert ndcg_at_k(["unrelated"], rel(("answer", 2)), 10) == 0.0


def test_ndcg_only_looks_at_the_first_k_passages() -> None:
    """The answer at rank 3 is ignored with k = 2."""
    assert ndcg_at_k(["a", "b", "answer"], rel(("answer", 2)), 2) == 0.0


def test_snippet_recall_counts_found_snippets() -> None:
    """Half of the expected snippets in the first k passages: 0.5."""
    assert snippet_recall(["first part", "x"], rel(("first", 2), ("second", 2)), 10) == 0.5
    assert snippet_recall(["x"], [], 10) is None


# --- reject_accuracy and the sweep -----------------------------------------------------------


def test_reject_accuracy_counts_both_kinds_of_mistake() -> None:
    """Negatives under the threshold are rejected; others at or above it are accepted; None is under."""
    scores = [0.1, 0.5, None, 0.8, 0.2]
    negative = [True, True, True, False, False]
    reject, accept = reject_accuracy(scores, negative, 0.3)
    assert reject == pytest.approx(2 / 3)
    assert accept == 0.5


def result(qid: str, kind: str, score: float | None) -> QueryResult:
    """A per-question result with only what the sweep reads."""
    return QueryResult(qid=qid, type=kind, mode="graph_hybrid", top_score=score, latency_ms=1.0, metrics={})


def test_the_sweep_recommends_the_threshold_that_separates_the_two_groups() -> None:
    """Negatives score <= 0.2, answerable >= 0.6: any threshold in between is perfect; the lowest wins."""
    results = [result("n1", "negative", 0.1), result("n2", "negative", 0.2)]
    results += [result("a1", "exact", 0.6), result("a2", "knowledge", 0.9)]
    rows = sweep(results, [0.1, 0.3, 0.5, 0.7])
    assert [r["balanced"] for r in rows] == [0.5, 1.0, 1.0, 0.75]
    assert best(rows)["threshold"] == 0.3


# --- gate ---------------------------------------------------------------------------------


def write_report(path: Path, mode: str, table: dict[str, dict[str, float]]) -> Path:
    """A run_eval-like JSON with one mode's summary."""
    path.write_text(json.dumps({"summary": {mode: table}}), encoding="utf-8")
    return path


def test_the_gate_passes_within_the_tolerance(tmp_path: Path) -> None:
    """A drop of 0.01 with tolerance 0.02 passes."""
    baseline = write_report(tmp_path / "base.json", "hybrid_rerank", {"exact": {"mrr": 0.80}})
    current = write_report(tmp_path / "cur.json", "hybrid_rerank", {"exact": {"mrr": 0.79}})
    assert gate(current, baseline, "hybrid_rerank") == 0


def test_the_gate_fails_on_one_bad_cell(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The overall mean may look fine; one type dropping by more than the tolerance fails the gate."""
    baseline = write_report(tmp_path / "b.json", "m", {"exact": {"mrr": 0.8}, "crosslingual": {"mrr": 0.8}})
    current = write_report(tmp_path / "c.json", "m", {"exact": {"mrr": 0.9}, "crosslingual": {"mrr": 0.6}})
    assert gate(current, baseline, "m") == 1
    assert "crosslingual" in capsys.readouterr().out


def test_a_type_missing_from_the_run_fails_the_gate(tmp_path: Path) -> None:
    """A question type must not disappear silently: missing counts as 0."""
    baseline = write_report(tmp_path / "b.json", "m", {"multihop": {"hit@5": 0.5}})
    current = write_report(tmp_path / "c.json", "m", {})
    assert gate(current, baseline, "m") == 1


def test_update_baseline_replaces_one_mode_and_keeps_the_others(tmp_path: Path) -> None:
    """--update-baseline rewrites the given mode only."""
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"other": {"exact": {"mrr": 0.1}}}), encoding="utf-8")
    current = write_report(tmp_path / "c.json", "m", {"exact": {"mrr": 0.7}})
    update_baseline(current, baseline, "m")
    assert json.loads(baseline.read_text(encoding="utf-8")) == {
        "m": {"exact": {"mrr": 0.7}},
        "other": {"exact": {"mrr": 0.1}},
    }


# --- The golden set and the fixtures ------------------------------------------------------------


def test_the_golden_set_has_the_handout_distribution() -> None:
    """100 questions: 10 exact, 10 paraphrase, 5 crosslingual, 25 knowledge, 20 relational, 10 multihop, 20 negative."""
    counts = Counter(row["type"] for row in read_jsonl(GOLDEN))
    assert counts == {
        "exact": 10,
        "paraphrase": 10,
        "crosslingual": 5,
        "knowledge": 25,
        "relational": 20,
        "multihop": 10,
        "negative": 20,
    }
    ids = [row["id"] for row in read_jsonl(GOLDEN)]
    assert len(ids) == len(set(ids))


def test_every_golden_snippet_is_in_its_case_or_the_knowledge_library() -> None:
    """A snippet that matches nothing would make a question unanswerable by construction."""

    def fold(text: str) -> str:
        """Compare as the metrics do: NFC and casefold."""
        return normalize(text).casefold()

    by_case: dict[str, list[str]] = {}
    for record in read_jsonl(DOCUMENTS):
        by_case.setdefault(record["caseTitle"], []).append(fold(record["document"]["text"]))
    manifest = read_jsonl(RAG_DIR / "data" / "knowledge" / "manifest.jsonl")
    knowledge = [fold((RAG_DIR / "data" / "knowledge" / m["path"]).read_text(encoding="utf-8")) for m in manifest]
    for row in read_jsonl(GOLDEN):
        assert row["case"] in by_case, row["id"]
        for item in row["relevant"]:
            snippet = fold(item["snippet"])
            found = any(snippet in text for text in by_case[row["case"]])
            found = found or (row["kinds"] != ["document"] and any(snippet in text for text in knowledge))
            assert found, f"{row['id']}: {item['snippet']!r}"


def test_multihop_questions_need_two_documents_and_negatives_have_no_answer() -> None:
    """A multihop question's snippets live in at least two documents; a negative one has no snippet."""
    by_case: dict[str, list[str]] = {}
    for record in read_jsonl(DOCUMENTS):
        by_case.setdefault(record["caseTitle"], []).append(normalize(record["document"]["text"]).casefold())
    for row in read_jsonl(GOLDEN):
        if row["type"] == "negative":
            assert row["relevant"] == [], row["id"]
        if row["type"] == "multihop":
            docs = {
                i
                for item in row["relevant"]
                for i, text in enumerate(by_case[row["case"]])
                if normalize(item["snippet"]).casefold() in text
            }
            assert len(docs) >= 2, row["id"]
