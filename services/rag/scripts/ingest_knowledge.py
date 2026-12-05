"""Index the knowledge library (guidelines, literature) listed in a manifest (Handout 2, Bài 10).

Run from services/rag:
    uv run python -m scripts.ingest_knowledge                 # shared library
    uv run python -m scripts.ingest_knowledge --org <org-id>  # one organization's library
    uv run python -m scripts.ingest_knowledge --dry-run       # only print what would change

Running it again only re-embeds documents whose content changed, and deletes the sources
that were removed from the manifest.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from app.config import Settings
from app.ingest.knowledge import (
    KnowledgeDoc,
    ManifestLoadError,
    content_hash,
    ingest_knowledge_doc,
    load_manifest,
    prune_removed,
    read_source,
    removed_source_ids,
)
from app.resources import Resources
from app.store import chunks as chunk_store

DEFAULT_MANIFEST = Path(__file__).resolve().parent.parent / "data" / "knowledge" / "manifest.jsonl"


def parse_args() -> argparse.Namespace:
    """Command-line options: --manifest, --org (empty = shared library) and --dry-run."""
    parser = argparse.ArgumentParser(description="Index guidelines and literature listed in a manifest.")
    parser.add_argument(
        "--manifest", type=Path, default=DEFAULT_MANIFEST, help=f"manifest.jsonl (default: {DEFAULT_MANIFEST})"
    )
    parser.add_argument("--org", default=None, help="organization id of a private library; omit for the shared one")
    parser.add_argument("--dry-run", action="store_true", help="print what would be ingested, skipped and deleted")
    return parser.parse_args()


def is_unchanged(res: Resources, doc: KnowledgeDoc, base_dir: Path, organization_id: str | None) -> bool:
    """True when the stored version has the same content hash (the same check ingest_knowledge_doc makes)."""
    sha = content_hash(read_source(doc, base_dir))
    with res.pool().connection() as conn:
        return chunk_store.get_source_hash(conn, doc.id, organization_id, res.settings.chunk_strategy) == sha


def dry_run(res: Resources, docs: list[KnowledgeDoc], base_dir: Path, organization_id: str | None) -> None:
    """Print the plan without embedding or writing anything."""
    unchanged = [doc for doc in docs if is_unchanged(res, doc, base_dir, organization_id)]
    changed = [doc for doc in docs if doc not in unchanged]
    removed = removed_source_ids(res, {doc.id for doc in docs}, organization_id)
    for doc in changed:
        print(f"  ingest  {doc.id}  ({doc.kind}) {doc.title}")
    for doc in unchanged:
        print(f"  skip    {doc.id}  (unchanged)")
    for source_id in sorted(removed):
        print(f"  delete  {source_id}  (no longer in the manifest)")
    print(f"Dry run: {len(changed)} to ingest, {len(unchanged)} unchanged, {len(removed)} to delete")


def main() -> None:
    """Load the manifest, ingest every document (or print the plan with --dry-run), prune, print a summary."""
    args = parse_args()
    organization_id: str | None = args.org
    library = f"organization {organization_id}" if organization_id else "the shared library"

    try:
        docs = load_manifest(args.manifest)
    except (ManifestLoadError, FileNotFoundError) as error:
        # Every manifest problem is reported before anything is written.
        raise SystemExit(f"{args.manifest}: {error}") from error
    base_dir = args.manifest.resolve().parent

    res = Resources(Settings())
    try:
        print(f"{len(docs)} documents in the manifest for {library}, '{res.settings.chunk_strategy}' strategy")
        if args.dry_run:
            dry_run(res, docs, base_dir, organization_id)
            return

        started = time.perf_counter()
        ingested = skipped = total_chunks = 0
        for doc in docs:
            written = ingest_knowledge_doc(res, doc, base_dir, organization_id)
            if written == 0:
                skipped += 1
                print(f"  skip    {doc.id}  (unchanged)")
            else:
                ingested += 1
                total_chunks += written
                print(f"  ingest  {doc.id}  {written:3d} chunks  {doc.title}")
        deleted = prune_removed(res, {doc.id for doc in docs}, organization_id)

        elapsed = time.perf_counter() - started
        print(
            f"Done: {ingested} ingested, {skipped} skipped, {deleted} deleted, {total_chunks} chunks in {elapsed:.1f} s"
        )
    finally:
        res.close()


if __name__ == "__main__":
    main()
