"""LLM-as-judge for the answers of the case assistant (Handout 2, Bài 18).

A model grades each answer on four criteria, 0-2, with the rubric below. Its numbers are only
trusted after calibrate.py shows it agrees with a human (weighted kappa >= 0.6 on the test split).

    uv run python -m evals.judge evals/results/answers.jsonl evals/results/judge.jsonl

The judge must come from another model family than the generator (self-preference, measured in
bias.py). Every output line records judge_model and JUDGE_PROMPT_VERSION: change the rubric or the
prompt, bump the version, and judge again.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypedDict, cast

from langchain.chat_models import init_chat_model
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable
from pydantic import BaseModel, Field

from app.config import Settings

# j2: the citation keys the assistant attached are shown to the judge. In the app they appear as source
# chips next to the answer, not inline; with j1 the judge saw no key and marked correct answers as uncited.
JUDGE_PROMPT_VERSION = "j2"

RUBRIC = """Score each criterion 0, 1 or 2.

faithfulness
  2: every claim in the answer is supported by the passages
  1: one secondary claim has no support in the passages
  0: a main claim has no support, or contradicts the passages

citation
  2: every claim cites the key of a passage that contains it
  1: a wrong or missing key on a secondary point
  0: no citation, or a wrong key on the main point

completeness
  2: covers every point of the reference answers (grade 2 snippets)
  1: misses one point
  0: misses the main point

abstention
  2: negative question (the answer is not in the record): says clearly it is not in the record;
     other question: does not refuse
  1: hedges, answers half-heartedly
  0: negative question answered with invented content; or an answerable question refused"""

SYSTEM_PROMPT = f"""You grade the answer of a clinical case assistant against the passages it was given.

{RUBRIC}

Rules:
- Judge only against the passages shown. Do not use outside medical knowledge to accept a claim.
- A longer answer is not a better answer: extra content with no support in the passages lowers faithfulness.
- For a negative question there are no reference answers; completeness is 2 when the answer correctly
  says the information is missing.
- Write your reasoning first, then the four scores."""

USER_PROMPT = """Question type: {type}
Question: {question}

Passages given to the assistant:
{passages}

Reference answers (snippets that contain the answer):
{reference}

Assistant's answer:
{answer}

Citation keys the assistant attached to this answer (shown to the user as source chips):
{citations}"""


class JudgeVerdict(BaseModel):
    """The judge's grades, `reasoning` FIRST: the model writes fields in schema order, so it reasons before scoring."""

    reasoning: str = Field(description="Short reasoning, written before the scores.")
    faithfulness: int = Field(ge=0, le=2, description="0-2, see the rubric.")
    citation: int = Field(ge=0, le=2, description="0-2, see the rubric.")
    completeness: int = Field(ge=0, le=2, description="0-2, see the rubric.")
    abstention: int = Field(ge=0, le=2, description="0-2, see the rubric.")


class PassageRecord(TypedDict):
    """One passage the generator saw: its citation key, kind, text and reference."""

    key: str
    kind: str
    text: str
    reference: str | None


class AnswerRecord(TypedDict):
    """One line of answers.jsonl, as scripts/export-answers.ts writes it."""

    qid: str
    type: str
    question: str
    answer: str
    cited_keys: list[str]
    passages: list[PassageRecord]
    reference: list[str]
    generator_model: str
    retrieval_mode: str


CRITERIA = ("faithfulness", "citation", "completeness", "abstention")


def build_judge(
    model_name: str, *, base_url: str | None = None, api_key: str | None = None
) -> Runnable[dict[str, Any], JudgeVerdict]:
    """prompt | chat model with structured output JudgeVerdict, temperature 0 (same construction as the extractor)."""
    options: dict[str, Any] = {"timeout": 180, "max_retries": 2}
    if base_url is not None:
        options["base_url"] = base_url
    if api_key is not None:
        options["api_key"] = api_key
    model = init_chat_model(model_name, temperature=0, **options)
    prompt = ChatPromptTemplate.from_messages([("system", SYSTEM_PROMPT), ("human", USER_PROMPT)])
    return cast("Runnable[dict[str, Any], JudgeVerdict]", prompt | model.with_structured_output(JudgeVerdict))


def judge_from_settings(settings: Settings, model_name: str | None = None) -> Runnable[dict[str, Any], JudgeVerdict]:
    """The judge of settings.judge_model (or `model_name`), on the judge or extraction endpoint and key."""
    key = settings.extraction_api_key
    return build_judge(
        model_name or settings.judge_model,
        base_url=settings.judge_base_url or settings.extraction_base_url,
        api_key=None if key is None else key.get_secret_value(),
    )


def judge_input(record: AnswerRecord) -> dict[str, Any]:
    """The prompt variables for one answer: passages with their keys, the reference snippets, the answer."""
    blocks = []
    for p in record["passages"]:
        reference = p.get("reference")
        blocks.append(f"[{p['key']}] ({p['kind']}{', ' + reference if reference else ''})\n{p['text']}")
    passages = "\n\n".join(blocks)
    return {
        "type": record["type"],
        "question": record["question"],
        "passages": passages or "(none)",
        "reference": "\n".join(f"- {snippet}" for snippet in record["reference"]) or "(negative question: none)",
        "answer": record["answer"],
        "citations": ", ".join(record["cited_keys"]) or "(none)",
    }


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Every non-blank line of a JSONL file, parsed; [] if the file does not exist yet."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_judge(
    answers_path: Path,
    out_path: Path,
    model_name: str,
    judge: Runnable[dict[str, Any], JudgeVerdict] | None = None,
    max_concurrency: int = 4,
) -> int:
    """Judge every answer not judged yet by this model and prompt version; append one line each. Returns how many.

    Resumable: a qid already in out_path for (model_name, JUDGE_PROMPT_VERSION) is skipped, so an
    interrupted run continues where it stopped. The answers go in one batch with return_exceptions,
    so one failed call does not lose the others; it is printed and judged next run. `judge` lets
    tests pass a fake.
    """
    answers = cast("list[AnswerRecord]", read_jsonl(answers_path))
    done = {
        row["qid"]
        for row in read_jsonl(out_path)
        if row.get("judge_model") == model_name and row.get("judge_prompt_version") == JUDGE_PROMPT_VERSION
    }
    todo = [record for record in answers if record["qid"] not in done]
    if not todo:
        return 0
    judge = judge or judge_from_settings(Settings(), model_name)
    outputs: Sequence[JudgeVerdict | Exception] = judge.batch(
        [judge_input(record) for record in todo], config={"max_concurrency": max_concurrency}, return_exceptions=True
    )
    written = 0
    with out_path.open("a", encoding="utf-8") as f:
        for record, verdict in zip(todo, outputs, strict=True):
            if isinstance(verdict, Exception):
                print(f"  {record['qid']}: judge failed: {verdict!r}")
                continue
            row = {
                "qid": record["qid"],
                "type": record["type"],
                "retrieval_mode": record["retrieval_mode"],
                "judge_model": model_name,
                "judge_prompt_version": JUDGE_PROMPT_VERSION,
                **verdict.model_dump(),
            }
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            written += 1
    return written


def main() -> None:
    """Judge an answers file with settings.judge_model (or --model) and append the verdicts."""
    parser = argparse.ArgumentParser(description="Grade the assistant's answers with an LLM judge.")
    parser.add_argument("answers", type=Path, help="answers.jsonl written by scripts/export-answers.ts")
    parser.add_argument("out", type=Path, help="judge output, JSONL (appended)")
    parser.add_argument("--model", default=None, help="judge model, default settings.judge_model")
    args = parser.parse_args()
    model = args.model or Settings().judge_model
    print(f"Judged {run_judge(args.answers, args.out, model)} answers with {model} ({JUDGE_PROMPT_VERSION})")


if __name__ == "__main__":
    main()
