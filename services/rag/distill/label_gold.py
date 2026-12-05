"""Hand labelling of the gold set for the extractor (Handout 4, Bài 27).

    uv run streamlit run distill/label_gold.py -- data/distill/test.examples.jsonl

Shows the next unlabelled chunk of the TEST split (never train: the gold set scores the models, it
must not overlap what the student learned from), with its title and text. You fill a table of
entities (name, type, value, negated, evidence) and save. 40 chunks are enough for Bài 29.

The teacher's extraction is never shown, nor read: seeing it would anchor your labels to it, and the
gold set would then measure agreement with the teacher instead of correctness. Only entities are
labelled: the Bài 29 metrics (entity F1, negation accuracy) are entity-level.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from app.graph.ontology import ENTITY_TYPES, Entity, Extraction

DATA = Path(__file__).resolve().parent.parent / "data" / "distill"
GOLD = DATA / "gold.jsonl"
TARGET = 40


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Every non-blank line of a JSONL file, parsed; [] if the file does not exist yet."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def next_unlabeled(examples: Sequence[Mapping[str, Any]], done: set[int]) -> Mapping[str, Any] | None:
    """The first example, in file order, whose chunk_id has no gold label yet; None when all are labelled."""
    for example in examples:
        if int(example["chunk_id"]) not in done:
            return example
    return None


def rows_to_extraction(rows: Sequence[Mapping[str, Any]]) -> Extraction:
    """The table the labeller filled, as an Extraction. Rows without a name are skipped; an empty value is None.

    Raises pydantic.ValidationError on an unknown type, so a typo is shown instead of saved.
    """
    entities: list[Entity] = []
    for row in rows:
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        value = str(row.get("value") or "").strip()
        entities.append(
            Entity.model_validate(
                {
                    "name": name,
                    "type": str(row.get("type") or "").strip(),
                    "value": value or None,
                    "negated": bool(row.get("negated")),
                    "evidence": str(row.get("evidence") or "").strip(),
                }
            )
        )
    return Extraction(entities=entities, relations=[])


def gold_row(example: Mapping[str, Any], extraction: Extraction, note: str = "") -> dict[str, Any]:
    """One line of gold.jsonl: the chunk's ids and text, the hand label, a note. No teacher output."""
    return {
        "chunk_id": int(example["chunk_id"]),
        "source_id": example["source_id"],
        "title": example["title"],
        "text": example["text"],
        "gold": extraction.model_dump(mode="json"),
        "note": note,
    }


def save_gold(path: Path, row: Mapping[str, Any]) -> None:
    """Append one gold label as a JSON line (the folder is created on the first save)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def render(examples_path: Path, gold_path: Path = GOLD) -> None:
    """The Streamlit page: progress, the chunk, an editable entity table, a note, and Save."""
    import streamlit as st  # imported here so the helpers above can be tested without Streamlit
    from pydantic import ValidationError

    examples = load_jsonl(examples_path)
    done = {int(row["chunk_id"]) for row in load_jsonl(gold_path)}
    st.title("Gold labels for the extractor")
    st.progress(min(len(done) / TARGET, 1.0), text=f"{len(done)} / {TARGET} chunks labelled")
    if len(done) >= TARGET:
        st.success(f"{TARGET} chunks labelled. Next: uv run python -m distill.eval_extraction")
    example = next_unlabeled(examples, done)
    if example is None:
        st.info("Every test chunk is labelled.")
        return

    st.caption(f"chunk {example['chunk_id']} · {example['source_id']}")
    st.subheader(example["title"])
    st.text(example["text"])
    st.markdown(
        "One row per entity mention. **name** without its value (HER2, not HER2 3+), **value** as written, "
        "**negated** when the text says it is absent, **evidence** copied from the text. Types: "
        + ", ".join(ENTITY_TYPES)
    )
    with st.form(key=f"gold-{example['chunk_id']}", clear_on_submit=True):
        table = st.data_editor(
            [{"name": "", "type": "CONDITION", "value": "", "negated": False, "evidence": ""}],
            num_rows="dynamic",
            column_config={"type": st.column_config.SelectboxColumn("type", options=list(ENTITY_TYPES))},
            key=f"table-{example['chunk_id']}",
        )
        note = st.text_input("note (doubts, ambiguous mentions)")
        if st.form_submit_button("Save"):
            try:
                extraction = rows_to_extraction(table)
            except ValidationError as error:
                st.error(f"Not saved: {error.errors()[0]['msg']}")
                return
            save_gold(gold_path, gold_row(example, extraction, note))
            st.rerun()


if __name__ == "__main__":
    render(Path(sys.argv[1]) if len(sys.argv) > 1 else DATA / "test.examples.jsonl")
