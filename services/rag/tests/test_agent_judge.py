"""Tests for the agent brief judge (Handout 4, Bài 32): input building, means, the file it writes. No model."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableLambda

from evals.agent_judge import AgentBriefVerdict, judge_input, mean_scores, run_agent_judge

ROW = {
    "id": "AG-01",
    "mode": "agent",
    "language": "en",
    "question": "Neoadjuvant?",
    "record": "<document key='D1'>CA 19-9 980</document>",
    "brief": "Question: neoadjuvant [D1].",
    "summary": "Ready.",
}


def test_judge_input_has_question_record_and_brief_only() -> None:
    assert judge_input(ROW) == {"question": "Neoadjuvant?", "record": ROW["record"], "brief": ROW["brief"]}  # type: ignore[arg-type]


def test_mean_scores_and_empty() -> None:
    verdicts = [
        {"faithfulness": 2, "citation": 1, "completeness": 2, "answers_question": 0},
        {"faithfulness": 0, "citation": 1, "completeness": 1, "answers_question": 2},
    ]
    assert mean_scores(verdicts) == {"faithfulness": 1.0, "citation": 1.0, "completeness": 1.5, "answers_question": 1.0}
    assert mean_scores([]) == {"faithfulness": 0.0, "citation": 0.0, "completeness": 0.0, "answers_question": 0.0}


def test_run_writes_verdicts_without_brief_text_and_respects_limit(tmp_path: Path) -> None:
    path = tmp_path / "agent-briefs-2026-12-05-agent.jsonl"
    path.write_text("\n".join(json.dumps({**ROW, "id": f"AG-0{i}"}) for i in range(1, 4)) + "\n", encoding="utf-8")
    seen: list[dict[str, Any]] = []

    def fake(inputs: dict[str, Any]) -> AgentBriefVerdict:
        """A judge that records its input and gives fixed scores."""
        seen.append(inputs)
        return AgentBriefVerdict(reasoning="ok", faithfulness=2, citation=2, completeness=1, answers_question=2)

    means = run_agent_judge(path, RunnableLambda(fake), limit=2)
    assert len(seen) == 2 and means["completeness"] == 1.0
    judged = [json.loads(line) for line in path.with_suffix(".judged.jsonl").read_text().splitlines()]
    assert [row["id"] for row in judged] == ["AG-01", "AG-02"]
    assert all("brief" not in row and "record" not in row for row in judged)
