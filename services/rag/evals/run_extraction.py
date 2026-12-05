"""Handout 2, Bài 12, test 7: run the real extraction model on a few synthetic case chunks.

Manual, not in CI: it calls the LLM configured in EXTRACTION_MODEL (default
"ollama:qwen2.5:7b"; install the provider package first, e.g. `uv add langchain-ollama`).
It does not read or write the extraction cache, so every run really calls the model.

    uv run python -m evals.run_extraction            # 10 chunks
    uv run python -m evals.run_extraction --limit 20

Copy the summary into evals/results/extraction.md.
"""

from __future__ import annotations

import argparse
import time
from collections import Counter

from app.config import Settings
from app.graph.extract import PROMPT_VERSION, ExtractInput, validate_extraction
from app.graph.ontology import Extraction
from app.resources import Resources
from app.store.chunks import StoredChunk


def sample_chunks(res: Resources, limit: int) -> list[StoredChunk]:
    """The first `limit` case-document chunks of the configured strategy, spread over documents."""
    with res.pool().connection() as conn:
        rows = conn.execute(
            """SELECT DISTINCT ON (source_id) id, case_room_id, organization_id, source_id, kind, title, doc_date,
                      part, parts, section, text, reference, published
               FROM chunks WHERE kind = 'document' AND strategy = %s
               ORDER BY source_id, part
               LIMIT %s""",
            (res.settings.chunk_strategy, limit),
        ).fetchall()
    return [StoredChunk(*row) for row in rows]


def main() -> None:
    """Run the real extractor on --limit chunks, validate each result, and print what was kept and dropped."""
    parser = argparse.ArgumentParser(description="Run the real extractor on a few chunks and count what is dropped.")
    parser.add_argument("--limit", type=int, default=10, help="number of chunks (default 10)")
    args = parser.parse_args()

    res = Resources(Settings())
    try:
        chunks = sample_chunks(res, args.limit)
        inputs: list[ExtractInput] = [{"title": chunk.title, "text": chunk.text} for chunk in chunks]
        started = time.perf_counter()
        outputs = res.extractor().batch(
            inputs, config={"max_concurrency": res.settings.extraction_concurrency}, return_exceptions=True
        )
        elapsed = time.perf_counter() - started

        totals: Counter[str] = Counter()
        for chunk, output in zip(chunks, outputs, strict=True):
            if isinstance(output, Exception):
                totals["failed calls"] += 1
                print(f"  chunk {chunk.id}: FAILED {output!r}")
                continue
            raw: Extraction = output
            kept, reasons = validate_extraction(raw, chunk.text)
            totals["entities returned"] += len(raw.entities)
            totals["entities kept"] += len(kept.entities)
            totals["relations returned"] += len(raw.relations)
            totals["relations kept"] += len(kept.relations)
            for reason in reasons:
                kind = "entity" if reason.startswith("entity") else "relation"
                cause = "evidence not in chunk" if "evidence not in chunk" in reason else "other"
                totals[f"{kind} dropped: {cause}"] += 1
                print(f"  chunk {chunk.id}: dropped {reason}")

        returned = totals["entities returned"]
        bad_evidence = totals["entity dropped: evidence not in chunk"]
        print(
            f"\nModel {res.settings.extraction_model}, prompt {PROMPT_VERSION}, {len(chunks)} chunks, {elapsed:.1f} s"
        )
        for name, count in sorted(totals.items()):
            print(f"  {name}: {count}")
        if returned:
            print(f"  entities dropped for evidence: {bad_evidence / returned:.1%}")
    finally:
        res.close()


if __name__ == "__main__":
    main()
