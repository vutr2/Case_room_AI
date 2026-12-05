"""Synthetic fixtures for the evals and CI (Handout 2, Bài 17).

CI has no web-app database, so the evaluation data is exported once from this machine and
committed:
    evals/fixtures/documents.jsonl         every demo case document, with its case title and ids
    evals/fixtures/extraction_cache.jsonl  the validated extractions (Bài 12 cache)

The extraction cache is safe to replay in CI thanks to the cache key of Bài 12: it holds the
chunk hash, the model and the prompt version, so a fixture entry is only used for exactly the
chunk text, model and prompt that produced it. CI builds the graph without calling any LLM.

    uv run python -m evals.fixtures export   # on this machine: app database + extraction cache -> files
    uv run python -m evals.fixtures load     # anywhere (CI): files -> Postgres chunks + extraction cache
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from app.config import Settings
from app.ingest.service import ingest_document
from app.resources import Resources
from app.schemas import IngestDocument, IngestRequest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
DOCUMENTS = FIXTURES / "documents.jsonl"
EXTRACTION_CACHE = FIXTURES / "extraction_cache.jsonl"


def export_documents(app_database_url: str, path: Path) -> int:
    """Write every processed demo document, with its case title, organization and case ids, one per line.

    The golden set names cases by title (ids change at every demo reseed); this file is where
    the evals look the title up, so they work without the app database.
    """
    sql = """SELECT c.title, c."organizationId", c.id, o.locale,
               d.id, d.title, d.type::text, d."documentDate", d."rawText"
        FROM "ClinicalDocument" d
        JOIN "CaseRoom" c ON c.id = d."caseRoomId"
        JOIN "Organization" o ON o.id = c."organizationId"
        WHERE d."rawText" IS NOT NULL AND length(trim(d."rawText")) > 0
        ORDER BY c.title, d."documentDate", d.id"""
    with psycopg.connect(app_database_url) as conn:
        conn.read_only = True
        rows = conn.execute(sql).fetchall()
    with path.open("w", encoding="utf-8") as f:
        for case_title, org_id, case_id, locale, doc_id, title, doc_type, doc_date, text in rows:
            record = {
                "caseTitle": case_title,
                "organizationId": org_id,
                "caseRoomId": case_id,
                "document": {
                    "id": doc_id,
                    "title": title,
                    "type": doc_type,
                    "date": doc_date.isoformat() if doc_date else None,
                    "language": "vi" if locale == "vi" else "en",
                    "text": text,
                },
            }
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return len(rows)


def export_extraction_cache(res: Resources, path: Path) -> int:
    """Write every row of extraction_cache (chunk hash, model, prompt version, validated payload)."""
    with res.pool().connection() as conn:
        rows = conn.execute(
            "SELECT chunk_sha256, model, prompt_version, payload FROM extraction_cache "
            "ORDER BY chunk_sha256, model, prompt_version"
        ).fetchall()
    with path.open("w", encoding="utf-8") as f:
        for chunk_sha256, model, prompt_version, payload in rows:
            record = {
                "chunk_sha256": chunk_sha256,
                "model": model,
                "prompt_version": prompt_version,
                "payload": payload,
            }
            f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return len(rows)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Every non-blank line of a JSONL file, parsed."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def case_ids(path: Path = DOCUMENTS) -> dict[str, tuple[str, str]]:
    """Case title -> (organization id, case room id), from documents.jsonl."""
    return {r["caseTitle"]: (r["organizationId"], r["caseRoomId"]) for r in read_jsonl(path)}


def load_documents(res: Resources, path: Path) -> int:
    """Ingest every fixture document into Postgres (chunk + embed, replacing any earlier copy)."""
    records = read_jsonl(path)
    for record in records:
        request = IngestRequest(
            organization_id=record["organizationId"],
            case_room_id=record["caseRoomId"],
            document=IngestDocument.model_validate(record["document"]),
        )
        ingest_document(request, res)
    return len(records)


def load_extraction_cache(res: Resources, path: Path) -> int:
    """Insert the fixture extractions into extraction_cache; rows already there are kept."""
    records = read_jsonl(path)
    with res.pool().connection() as conn:
        for r in records:
            conn.execute(
                """INSERT INTO extraction_cache (chunk_sha256, model, prompt_version, payload)
                   VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                (r["chunk_sha256"], r["model"], r["prompt_version"], Jsonb(r["payload"])),
            )
    return len(records)


def main() -> None:
    """`export` writes the two fixture files from this machine; `load` reads them into the RAG database."""
    parser = argparse.ArgumentParser(description="Export or load the eval fixtures.")
    parser.add_argument("action", choices=["export", "load"])
    args = parser.parse_args()
    settings = Settings()
    res = Resources(settings)
    try:
        if args.action == "export":
            if settings.app_database_url is None:
                raise SystemExit("export needs APP_DATABASE_URL (the web app's database)")
            FIXTURES.mkdir(exist_ok=True)
            documents = export_documents(settings.app_database_url.get_secret_value(), DOCUMENTS)
            extractions = export_extraction_cache(res, EXTRACTION_CACHE)
            print(f"Exported {documents} documents and {extractions} cached extractions to {FIXTURES}")
        else:
            documents = load_documents(res, DOCUMENTS)
            extractions = load_extraction_cache(res, EXTRACTION_CACHE)
            print(f"Loaded {documents} documents and {extractions} cached extractions")
    finally:
        res.close()


if __name__ == "__main__":
    main()
