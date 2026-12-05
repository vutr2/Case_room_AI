"""Hand labelling of the assistant's answers, the human side of the judge calibration (Handout 2, Bài 18).

    uv run streamlit run evals/label_app.py -- evals/results/answers.jsonl

Shows the first answer you have not labelled: question, type, passages with their keys, answer;
you pick 0/1/2 for the four criteria and save. Labels go to evals/labels/human.jsonl.

The judge's scores are never shown here: seeing them would pull your grades towards them
(anchoring) and the kappa would measure that, not agreement. Label at least 50 answers spread
over the question types; calibrate.py splits them into dev and test with a fixed seed.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypedDict

EVALS = Path(__file__).resolve().parent
LABELS = EVALS / "labels" / "human.jsonl"
CRITERIA = ("faithfulness", "citation", "completeness", "abstention")
HELP = {
    "faithfulness": "2 every claim is in the passages · 1 one secondary claim is not · "
    "0 a main claim is not, or contradicts them",
    "citation": "2 each claim cites the key that holds it · 1 a wrong/missing key on a secondary point · "
    "0 none, or wrong on the main point",
    "completeness": "2 covers every reference point · 1 misses one · 0 misses the main one",
    "abstention": "2 negative: says it is not in the record; other: does not refuse · 1 hedges · "
    "0 invents (negative) or refuses (other)",
}


class HumanLabel(TypedDict):
    """One human grade of one answer."""

    qid: str
    faithfulness: int
    citation: int
    completeness: int
    abstention: int
    note: str


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Every non-blank line of a JSONL file, parsed; [] if the file does not exist yet."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def next_unlabeled(answers: Sequence[dict[str, Any]], done: set[str]) -> dict[str, Any] | None:
    """The first answer, in file order, whose qid has no label yet; None when everything is labelled."""
    for answer in answers:
        if answer["qid"] not in done:
            return answer
    return None


def save_label(path: Path, label: HumanLabel) -> None:
    """Append one label as a JSON line (the folder is created on the first save)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(label, ensure_ascii=False) + "\n")


def render(answers_path: Path, labels_path: Path = LABELS) -> None:
    """The Streamlit page: progress, the next answer, four 0/1/2 pickers, a note, and Save."""
    import streamlit as st  # imported here so the helpers above can be tested without Streamlit

    answers = load_jsonl(answers_path)
    done = {row["qid"] for row in load_jsonl(labels_path)}
    st.title("Answer labelling")
    st.progress(len(done) / max(len(answers), 1), text=f"{len(done)} / {len(answers)} labelled")
    answer = next_unlabeled(answers, done)
    if answer is None:
        st.success("Every answer is labelled. Run: uv run python -m evals.calibrate")
        return

    st.caption(f"{answer['qid']} · type: {answer['type']}")
    st.subheader(answer["question"])
    with st.expander(f"Passages given to the assistant ({len(answer['passages'])})", expanded=False):
        for passage in answer["passages"]:
            reference = f" — {passage['reference']}" if passage.get("reference") else ""
            st.markdown(f"**[{passage['key']}]** _{passage['kind']}{reference}_")
            st.text(passage["text"])
    if answer.get("reference"):
        st.markdown("**Reference answers:** " + " · ".join(answer["reference"]))
    st.markdown("**Answer**")
    st.info(answer["answer"])

    with st.form(key=f"label-{answer['qid']}", clear_on_submit=True):
        scores = {
            criterion: st.radio(criterion, [0, 1, 2], index=2, horizontal=True, help=HELP[criterion])
            for criterion in CRITERIA
        }
        note = st.text_input("note (why, especially for a 0 or 1)")
        if st.form_submit_button("Save"):
            label: HumanLabel = {
                "qid": answer["qid"],
                "faithfulness": int(scores["faithfulness"]),
                "citation": int(scores["citation"]),
                "completeness": int(scores["completeness"]),
                "abstention": int(scores["abstention"]),
                "note": note,
            }
            save_label(labels_path, label)
            st.rerun()


if __name__ == "__main__":
    render(Path(sys.argv[1]) if len(sys.argv) > 1 else EVALS / "results" / "answers.jsonl")
