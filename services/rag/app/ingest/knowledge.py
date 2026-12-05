from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from app.ingest.chunking import chunk_text
from app.store import chunks as chunk_store
from app.text import normalize

if TYPE_CHECKING:
    from app.resources import Resources


class ManifestLoadError(ValueError): ...


class KnowledgeDoc(BaseModel):
    id: str
    kind: Literal["guideline", "literature"]
    title: str
    reference: str
    published: date | None
    language: str
    license: str
    path: str
    model_config = ConfigDict(extra="forbid")


def load_manifest(path: Path) -> list[KnowledgeDoc]:
    """Read manifest.jsonl and return its documents, validated, in file order.

    Blank lines are skipped. Invalid JSON, a line that does not match KnowledgeDoc, a duplicate id or a
    path to a missing file raises ManifestLoadError with the line number, before anything is ingested.
    Paths are relative to the manifest's folder, not to the working directory."""
    manifest_file = path.resolve()
    base_dir = manifest_file.parent  # manifest paths are relative to this folder
    if not manifest_file.is_file():
        raise FileNotFoundError(f"Cannot find manifest file: {manifest_file}")
    validated_docs: list[KnowledgeDoc] = []
    seen_ids: set[str] = set()

    with manifest_file.open("r", encoding="utf-8") as f:
        for line_num, raw_line in enumerate(f, start=1):
            line = raw_line.strip()

            # skip the white line
            if not line:
                continue
            # parse json and validate schema
            try:
                data = json.loads(line)
                doc = KnowledgeDoc.model_validate(data)
            except json.JSONDecodeError as e:
                raise ManifestLoadError(f"Line {line_num}: Syntax error: {e.msg}") from e
            except ValidationError as e:
                raise ManifestLoadError(f"Line {line_num}: Data does not match KnowledgeDoc - {e}") from e

            if doc.id in seen_ids:
                raise ManifestLoadError(f"Line {line_num}: Duplicate Id")
            seen_ids.add(doc.id)

            doc_path = base_dir / doc.path
            if not doc_path.is_file():
                raise ManifestLoadError(f"Line {line_num}: File does not exist: {doc_path}")
            validated_docs.append(doc)

    return validated_docs


def content_hash(text: str) -> str:
    """The sha256 hex digest of the UTF-8 text; called on normalized text, so line endings do not count."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_source(doc: KnowledgeDoc, base_dir: Path) -> str:
    """The document's text, normalized like case documents so chunk spans stay exact."""
    return normalize((base_dir / doc.path).read_text(encoding="utf-8"))


def ingest_knowledge_doc(res: Resources, doc: KnowledgeDoc, base_dir: Path, organization_id: str | None) -> int:
    """Index one guideline or literature document; return the number of chunks written.

    Returns 0 without embedding anything when the stored version has the same content hash
    for the current chunk strategy. organization_id None means the shared library.
    """
    settings = res.settings
    text = read_source(doc, base_dir)
    sha = content_hash(text)

    with res.pool().connection() as conn:
        if chunk_store.get_source_hash(conn, doc.id, organization_id, settings.chunk_strategy) == sha:
            return 0

    # Chunk and embed outside the connection block: embedding takes seconds, and holding
    # a pooled connection that long would starve other requests.
    chunks = chunk_text(text, settings.chunk_strategy, settings.chunk_target_chars)
    title = normalize(doc.title)
    vectors = res.embedder().embed_documents([f"{title}\n{chunk.text}" for chunk in chunks])

    # replace_knowledge_chunks deletes the old version and inserts the new one in one transaction.
    with res.pool().connection() as conn:
        return chunk_store.replace_knowledge_chunks(
            conn, doc, organization_id, chunks, vectors, sha, settings.chunk_strategy
        )


def removed_source_ids(res: Resources, manifest_ids: set[str], organization_id: str | None) -> set[str]:
    """Knowledge sources stored for this library that the manifest no longer lists."""
    with res.pool().connection() as conn:
        stored = chunk_store.list_knowledge_source_ids(conn, organization_id)
    return stored - manifest_ids


def prune_removed(res: Resources, manifest_ids: set[str], organization_id: str | None) -> int:
    """Delete the sources of this library that are no longer in the manifest; return how many.

    Without this, removing a line from manifest.jsonl would leave its chunks behind for good.
    Only this library is pruned: the shared one, or one organization's.
    """
    removed = removed_source_ids(res, manifest_ids, organization_id)
    with res.pool().connection() as conn:
        chunk_store.delete_knowledge_sources(conn, organization_id, sorted(removed))
    return len(removed)
