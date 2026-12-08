"""Load the committed entity extractions into extraction_cache, so building the graph calls no LLM.

Run from services/rag (or in the RAG image, where the file is copied):
    uv run python -m scripts.load_extraction_cache
    uv run python -m scripts.load_extraction_cache --file evals/fixtures/extraction_cache.jsonl

The file (exported by `python -m evals.fixtures export`) holds the validated extractions of the
synthetic demo documents. Its cache key is the chunk hash, the model and the prompt version, so a
row is only used for exactly that chunk text, EXTRACTION_MODEL and prompt: a fresh deployment with
the same synthetic documents and the same EXTRACTION_MODEL builds its graph from it for free.
Rows already in the table are kept. Prints counts only.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from app.config import Settings
from app.resources import RAG_DIR, Resources

DEFAULT_FILE = RAG_DIR / "evals" / "fixtures" / "extraction_cache.jsonl"


def load_extraction_cache(res: Resources, path: Path) -> int:
    """Insert every row of `path` into extraction_cache (ON CONFLICT DO NOTHING); return the rows read."""
    records: list[dict[str, Any]] = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    with res.pool().connection() as conn, conn.transaction():
        for r in records:
            conn.execute(
                """INSERT INTO extraction_cache (chunk_sha256, model, prompt_version, payload)
                   VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                (r["chunk_sha256"], r["model"], r["prompt_version"], Jsonb(r["payload"])),
            )
    return len(records)


def main() -> None:
    """Load the file given by --file (default: the committed fixture)."""
    parser = argparse.ArgumentParser(description="Load cached entity extractions (no LLM call).")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    args = parser.parse_args()
    res = Resources(Settings())
    try:
        count = load_extraction_cache(res, args.file)
    finally:
        res.close()
    print(f"Loaded {count} cached extractions from {args.file.name}")


if __name__ == "__main__":
    main()
