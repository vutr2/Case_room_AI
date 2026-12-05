"""Teacher data for distilling the entity extractor (Handout 4, Bài 27).

    uv run python -m distill.dataset --teacher "openai:nvidia/nemotron-3.5-super-vl-120b-a12b"

The teacher's VALIDATED extractions (extraction_cache of Bài 12, written by extract_chunks after
validate_extraction) are joined with their chunks, validated again, de-duplicated, split train /
valid / test BY DOCUMENT, and written as chat records (system, user, assistant) in
data/distill/: the format mlx_lm.lora reads. The student learns the exact system and user prompts
it will be called with (SYSTEM_PROMPT, USER_PROMPT of app/graph/extract.py).
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import Connection
from pydantic import ValidationError

from app.graph.extract import PROMPT_VERSION, SYSTEM_PROMPT, USER_PROMPT
from app.graph.ontology import Extraction

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "distill"


@dataclass(frozen=True)
class TeacherExample:
    """One chunk and the teacher's validated extraction of it."""

    chunk_id: int
    source_id: str
    title: str
    text: str
    target: Extraction


@dataclass(frozen=True)
class Splits:
    """The three sets; every chunk of one document is in exactly one of them."""

    train: list[TeacherExample]
    valid: list[TeacherExample]
    test: list[TeacherExample]


# The cache key is the sha256 of the chunk text (app/graph/extract.py, cache_key); chunks has no
# hash column, so it is computed here. DISTINCT ON keeps one chunk per text: the same text in two
# documents (a repeated header) is one example, attached to the lowest chunk id.
EXPORT_SQL = """
SELECT DISTINCT ON (ec.chunk_sha256) c.id, c.source_id, c.title, c.text, ec.payload
FROM extraction_cache ec
JOIN chunks c ON encode(sha256(convert_to(c.text, 'UTF8')), 'hex') = ec.chunk_sha256
WHERE ec.model = %s AND ec.prompt_version = %s AND c.kind = 'document'
ORDER BY ec.chunk_sha256, c.id
"""


def export_teacher_examples(
    conn: Connection, teacher_model: str, prompt_version: str = PROMPT_VERSION
) -> tuple[list[TeacherExample], int]:
    """The teacher's examples, sorted by chunk id, and how many cached payloads were invalid.

    Only cache rows of `teacher_model` and `prompt_version` count: another model's or an older
    prompt's output must not train the student. A payload that no longer validates as Extraction
    (the ontology changed, a row was edited) is dropped and counted, never repaired.
    """
    examples: list[TeacherExample] = []
    invalid = 0
    for chunk_id, source_id, title, text, payload in conn.execute(EXPORT_SQL, (teacher_model, prompt_version)):
        try:
            target = Extraction.model_validate(payload)
        except ValidationError:
            invalid += 1
            continue
        examples.append(TeacherExample(chunk_id=chunk_id, source_id=source_id, title=title, text=text, target=target))
    return sorted(examples, key=lambda example: example.chunk_id), invalid


def split_by_document(
    examples: Sequence[TeacherExample], ratios: tuple[float, float, float] = (0.8, 0.1, 0.1), seed: int = 13
) -> Splits:
    """Split by source_id: the DOCUMENTS are shuffled with Random(seed) and cut by `ratios`.

    Chunks of one document share its patient, wording and template; with a split by chunk the
    test set would hold near-copies of training chunks and the score would be too high. Each
    non-empty set gets at least one document when there are enough documents. Same examples and
    seed: same split (the documents are sorted before shuffling).
    """
    if abs(sum(ratios) - 1.0) > 1e-9 or any(r < 0 for r in ratios):
        raise ValueError(f"ratios must be non-negative and sum to 1, got {ratios}")
    by_document: dict[str, list[TeacherExample]] = defaultdict(list)
    for example in examples:
        by_document[example.source_id].append(example)
    documents = sorted(by_document)
    random.Random(seed).shuffle(documents)  # noqa: S311  (a reproducible split, not security)

    n = len(documents)
    n_valid = round(n * ratios[1])
    n_test = round(n * ratios[2])
    if n >= 3:
        n_valid = max(n_valid, 1) if ratios[1] > 0 else 0
        n_test = max(n_test, 1) if ratios[2] > 0 else 0
    n_train = n - n_valid - n_test

    def gather(names: Sequence[str]) -> list[TeacherExample]:
        """Every example of these documents, by chunk id."""
        return sorted((ex for name in names for ex in by_document[name]), key=lambda ex: ex.chunk_id)

    return Splits(
        train=gather(documents[:n_train]),
        valid=gather(documents[n_train : n_train + n_valid]),
        test=gather(documents[n_train + n_valid :]),
    )


def target_json(extraction: Extraction) -> str:
    """The assistant turn: compact JSON with sorted keys, so the student learns ONE stable format."""
    return json.dumps(extraction.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def to_chat_record(example: TeacherExample) -> dict[str, Any]:
    """{"messages": [system, user, assistant]} with the production prompts, as mlx_lm.lora reads it."""
    return {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT.format(title=example.title, text=example.text)},
            {"role": "assistant", "content": target_json(example.target)},
        ]
    }


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    """Write one JSON object per line (folders created); return how many lines were written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            count += 1
    return count


def example_row(example: TeacherExample) -> dict[str, Any]:
    """An example with its ids, kept next to the chat files so evals know which chunk each line is."""
    return {
        "chunk_id": example.chunk_id,
        "source_id": example.source_id,
        "title": example.title,
        "text": example.text,
        "target": example.target.model_dump(mode="json"),
    }


def write_splits(splits: Splits, out_dir: Path = DATA_DIR) -> dict[str, int]:
    """train/valid/test.jsonl (chat records, for training) and *.examples.jsonl (ids and targets, for evals)."""
    counts: dict[str, int] = {}
    for name, examples in (("train", splits.train), ("valid", splits.valid), ("test", splits.test)):
        counts[name] = write_jsonl(out_dir / f"{name}.jsonl", (to_chat_record(ex) for ex in examples))
        write_jsonl(out_dir / f"{name}.examples.jsonl", (example_row(ex) for ex in examples))
    return counts


def main() -> None:
    """Export the teacher's examples, split them by document and write data/distill/."""
    from app.config import Settings
    from app.resources import Resources

    parser = argparse.ArgumentParser(description="Export teacher extractions as chat training data.")
    parser.add_argument("--teacher", default=None, help="teacher model, default settings.extraction_model")
    parser.add_argument("--seed", type=int, default=13)
    parser.add_argument("--out", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    settings = Settings()
    teacher = args.teacher or settings.extraction_model
    res = Resources(settings)
    try:
        with res.pool().connection() as conn:
            examples, invalid = export_teacher_examples(conn, teacher)
    finally:
        res.close()
    splits = split_by_document(examples, seed=args.seed)
    counts = write_splits(splits, args.out)
    documents = len({example.source_id for example in examples})
    print(
        f"{len(examples)} examples from {documents} documents ({invalid} invalid payloads dropped), teacher {teacher}"
    )
    print(f"train {counts['train']}, valid {counts['valid']}, test {counts['test']} -> {args.out}")
    if counts["train"] < 1500:
        print("fewer than 1500 training examples: generate synthetic notes (scripts/generate_synthetic_notes.py)")


if __name__ == "__main__":
    main()
