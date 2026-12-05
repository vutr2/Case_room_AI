"""Tests for the distillation data (Handout 4, Bài 27): export, split by document, chat format,
synthetic notes and the gold-label helpers. No database, no model."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from psycopg import Connection
from pydantic import ValidationError

from app.graph.extract import SYSTEM_PROMPT
from app.graph.ontology import Entity, Extraction
from distill.dataset import (
    TeacherExample,
    export_teacher_examples,
    split_by_document,
    target_json,
    to_chat_record,
    write_jsonl,
    write_splits,
)
from distill.label_gold import gold_row, next_unlabeled, rows_to_extraction, save_gold
from scripts.generate_synthetic_notes import generate_notes

HER2 = Extraction(entities=[Entity(name="HER2", type="BIOMARKER", value="3+", evidence="HER2 3+")])


def example(chunk_id: int, source_id: str, target: Extraction = HER2) -> TeacherExample:
    """A teacher example of one document."""
    return TeacherExample(
        chunk_id=chunk_id, source_id=source_id, title=f"Doc {source_id}", text="HER2 3+ by IHC.", target=target
    )


def many(documents: int = 20, chunks_per_document: int = 3) -> list[TeacherExample]:
    """Examples spread over `documents` documents."""
    return [example(d * 10 + c, f"doc-{d:02d}") for d in range(documents) for c in range(chunks_per_document)]


class FakeConnection:
    """Returns fixed rows for the export query, like psycopg's Connection.execute (an iterable cursor)."""

    def __init__(self, rows: Sequence[tuple[Any, ...]]) -> None:
        """`rows` as the query would return them: (id, source_id, title, text, payload)."""
        self.rows = rows
        self.params: tuple[Any, ...] | None = None

    def execute(self, query: str, params: tuple[Any, ...]) -> Iterator[tuple[Any, ...]]:
        """Remember the parameters and return the rows."""
        self.params = params
        return iter(self.rows)


def test_export_drops_and_counts_invalid_payloads() -> None:
    good = HER2.model_dump(mode="json")
    rows = [
        (3, "doc-b", "B", "HER2 3+", good),
        (1, "doc-a", "A", "HER2 3+", good),
        (2, "doc-a", "A", "x", {"entities": [{"name": "X", "type": "ORGAN", "evidence": "x"}]}),
        (4, "doc-c", "C", "y", {"entities": "not a list"}),
    ]
    conn = FakeConnection(rows)
    examples, invalid = export_teacher_examples(cast("Connection", conn), "teacher-model", "v1")
    assert invalid == 2
    assert [ex.chunk_id for ex in examples] == [1, 3]
    assert conn.params == ("teacher-model", "v1")


def test_split_keeps_every_document_in_one_set() -> None:
    splits = split_by_document(many(), (0.8, 0.1, 0.1), seed=13)
    sets = [{ex.source_id for ex in part} for part in (splits.train, splits.valid, splits.test)]
    assert not (sets[0] & sets[1]) and not (sets[0] & sets[2]) and not (sets[1] & sets[2])
    assert sum(len(part) for part in (splits.train, splits.valid, splits.test)) == 60
    assert (len(sets[0]), len(sets[1]), len(sets[2])) == (16, 2, 2)


def test_same_seed_same_split_and_another_seed_differs() -> None:
    first = split_by_document(many(), seed=13)
    assert split_by_document(list(reversed(many())), seed=13) == first
    assert split_by_document(many(), seed=14) != first


def test_split_gives_small_sets_at_least_one_document_and_checks_ratios() -> None:
    splits = split_by_document(many(documents=3), (0.8, 0.1, 0.1), seed=1)
    assert [len({ex.source_id for ex in part}) for part in (splits.train, splits.valid, splits.test)] == [1, 1, 1]
    with pytest.raises(ValueError, match="sum to 1"):
        split_by_document(many(), (0.5, 0.1, 0.1), seed=1)


def test_chat_record_has_three_messages_and_the_answer_parses_back() -> None:
    record = to_chat_record(example(1, "doc-a"))
    roles = [message["role"] for message in record["messages"]]
    assert roles == ["system", "user", "assistant"]
    assert record["messages"][0]["content"] == SYSTEM_PROMPT
    assert record["messages"][1]["content"] == "Document title: Doc doc-a\n\nPassage:\nHER2 3+ by IHC."
    assert Extraction.model_validate_json(record["messages"][2]["content"]) == HER2


def test_target_json_is_compact_with_sorted_keys() -> None:
    text = target_json(HER2)
    assert " " not in text.replace("HER2 3+", "")
    assert text.index('"entities"') < text.index('"relations"')
    entity = json.loads(text)["entities"][0]
    assert list(entity) == sorted(entity)


def test_write_splits_writes_chat_and_example_files(tmp_path: Path) -> None:
    counts = write_splits(split_by_document(many(), seed=13), tmp_path)
    assert counts == {"train": 48, "valid": 6, "test": 6}
    rows = [json.loads(line) for line in (tmp_path / "test.examples.jsonl").read_text().splitlines()]
    assert {"chunk_id", "source_id", "title", "text", "target"} == set(rows[0])
    assert write_jsonl(tmp_path / "x" / "empty.jsonl", []) == 0


def test_synthetic_notes_are_reproducible_bilingual_and_marked_synthetic() -> None:
    notes = generate_notes(60, seed=7)
    assert notes == generate_notes(60, seed=7)
    assert notes != generate_notes(60, seed=8)
    assert {note.language for note in notes} == {"en", "vi"}
    assert all(note.synthetic and note.title.startswith("[Synthetic]") for note in notes)
    assert all("SYNTHETIC NOTE" in note.text or "GHI CHÚ GIẢ LẬP" in note.text for note in notes)
    text = "\n".join(note.text for note in notes)
    for marker in ("No evidence of", "Không có", "Chưa dùng", "HER2", "contraindicated", "Chống chỉ định"):
        assert marker in text, marker
    assert len({note.specialty for note in notes}) >= 6


def test_gold_helpers_skip_empty_rows_and_never_store_the_teacher_output(tmp_path: Path) -> None:
    rows = [
        {"name": "HER2", "type": "BIOMARKER", "value": "3+", "negated": False, "evidence": "HER2 3+"},
        {"name": "di căn hạch", "type": "CONDITION", "value": "", "negated": True, "evidence": "Không có di căn hạch"},
        {"name": " ", "type": "CONDITION", "value": "", "negated": False, "evidence": ""},
    ]
    extraction = rows_to_extraction(rows)
    assert [(e.name, e.value, e.negated) for e in extraction.entities] == [
        ("HER2", "3+", False),
        ("di căn hạch", None, True),
    ]
    with pytest.raises(ValidationError):
        rows_to_extraction([{"name": "X", "type": "ORGAN", "evidence": "x"}])

    examples = [
        {"chunk_id": 1, "source_id": "a", "title": "A", "text": "t", "target": {"entities": []}},
        {"chunk_id": 2, "source_id": "b", "title": "B", "text": "u", "target": {}},
    ]
    path = tmp_path / "gold.jsonl"
    save_gold(path, gold_row(examples[0], extraction, "ok"))
    saved = json.loads(path.read_text())
    assert "target" not in saved and saved["gold"]["entities"][0]["name"] == "HER2"
    assert next_unlabeled(examples, {1}) == examples[1]
    assert next_unlabeled(examples, {1, 2}) is None
