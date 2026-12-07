"""Tests for the knowledge library ingest (Handout 2, Bài 10).

load_manifest and content_hash need no database. The ingest and prune tests are marked `db`:
each one runs in its own empty Postgres schema, with FakeEmbedder instead of the NVIDIA model.
"""

import hashlib
import json
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from pgvector.psycopg import register_vector
from psycopg import errors
from psycopg_pool import ConnectionPool

from app.config import Settings
from app.ingest.knowledge import (
    KnowledgeDoc,
    ManifestLoadError,
    content_hash,
    ingest_knowledge_doc,
    load_manifest,
    prune_removed,
)
from app.ingest.service import ingest_document
from app.schemas import IngestRequest
from app.store.chunks import ensure_schema
from app.text import normalize

from .fakes import FakeResources, fake_embed
from .helpers import TOKEN

GUIDELINE = (
    "# HER2-positive breast cancer (synthetic summary)\n\n"
    "## Baseline workup\n\n"
    "Measure LVEF by echocardiogram before the first dose of trastuzumab.\n\n"
    "## Monitoring\n\n"
    "Repeat the echocardiogram every 3 months during anti-HER2 therapy.\n"
)
LITERATURE = (
    "# A synthetic cohort study\n\n"
    "## Abstract\n\n"
    "We followed 120 patients treated with trastuzumab for two years.\n\n"
    "## Results\n\n"
    "Cardiotoxicity occurred in 9 patients (7.5%).\n"
)


def entry(doc_id: str, path: str, kind: str = "guideline", **overrides: Any) -> dict[str, Any]:
    """One manifest line with valid values; keyword arguments change fields."""
    return {
        "id": doc_id,
        "kind": kind,
        "title": f"Title of {doc_id}",
        "reference": f"Reference of {doc_id}",
        "published": "2025-01-15",
        "language": "en",
        "license": "CC BY 4.0",
        "path": path,
    } | overrides


def write_library(base: Path, entries: list[dict[str, Any]], files: dict[str, str]) -> Path:
    """Write the .md files and a manifest.jsonl under `base`; return the manifest path."""
    for relative, text in files.items():
        (base / relative).parent.mkdir(parents=True, exist_ok=True)
        (base / relative).write_text(text, encoding="utf-8")
    manifest = base / "manifest.jsonl"
    manifest.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")
    return manifest


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """A knowledge folder with one guideline and one literature file; returns the manifest path."""
    return write_library(
        tmp_path / "knowledge",
        [
            entry("gl-her2", "guidelines/gl-her2.md"),
            entry("lit-cohort", "literature/lit-cohort.md", kind="literature", published=None),
        ],
        {"guidelines/gl-her2.md": GUIDELINE, "literature/lit-cohort.md": LITERATURE},
    )


# --- load_manifest ----------------------------------------------------------------


def test_load_manifest_returns_the_validated_documents_in_order(library: Path) -> None:
    """Load manifest returns the validated documents in order."""
    docs = load_manifest(library)
    assert [d.id for d in docs] == ["gl-her2", "lit-cohort"]
    assert [d.kind for d in docs] == ["guideline", "literature"]
    assert docs[0].published is not None and docs[0].published.isoformat() == "2025-01-15"
    assert docs[1].published is None


def test_load_manifest_skips_blank_lines(library: Path) -> None:
    """Load manifest skips blank lines."""
    library.write_text("\n" + library.read_text(encoding="utf-8").replace("\n", "\n\n"), encoding="utf-8")
    assert len(load_manifest(library)) == 2


def test_a_duplicate_id_is_refused_with_its_line_number(tmp_path: Path) -> None:
    # Handout test 1.
    """A duplicate id is refused with its line number."""
    manifest = write_library(
        tmp_path,
        [entry("gl-a", "a.md"), entry("gl-b", "b.md"), entry("gl-a", "a.md")],
        {"a.md": GUIDELINE, "b.md": GUIDELINE},
    )
    with pytest.raises(ManifestLoadError, match="Line 3"):
        load_manifest(manifest)


def test_invalid_json_is_refused_with_its_line_number(library: Path) -> None:
    """Invalid json is refused with its line number."""
    library.write_text(library.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8")
    with pytest.raises(ManifestLoadError, match="Line 3"):
        load_manifest(library)


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "pdf"},  # not guideline or literature
        {"published": "15/01/2025"},  # not YYYY-MM-DD
        {"extra_field": "x"},  # extra="forbid"
    ],
)
def test_a_line_that_does_not_match_the_model_is_refused(tmp_path: Path, overrides: dict[str, Any]) -> None:
    """A line that does not match the model is refused."""
    manifest = write_library(tmp_path, [entry("gl-a", "a.md", **overrides)], {"a.md": GUIDELINE})
    with pytest.raises(ManifestLoadError, match="Line 1"):
        load_manifest(manifest)


def test_a_missing_field_is_refused(tmp_path: Path) -> None:
    """A missing field is refused."""
    line = entry("gl-a", "a.md")
    del line["license"]
    manifest = write_library(tmp_path, [line], {"a.md": GUIDELINE})
    with pytest.raises(ManifestLoadError, match="Line 1"):
        load_manifest(manifest)


def test_a_path_to_a_missing_file_is_refused(tmp_path: Path) -> None:
    """A path to a missing file is refused."""
    manifest = write_library(tmp_path, [entry("gl-a", "guidelines/missing.md")], {})
    with pytest.raises(ManifestLoadError, match="Line 1"):
        load_manifest(manifest)


def test_paths_are_relative_to_the_manifest_not_the_working_directory(
    library: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paths are relative to the manifest not the working directory."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert len(load_manifest(library)) == 2


def test_a_missing_manifest_raises_file_not_found(tmp_path: Path) -> None:
    """A missing manifest raises file not found."""
    with pytest.raises(FileNotFoundError):
        load_manifest(tmp_path / "manifest.jsonl")


# --- content_hash -----------------------------------------------------------------


def test_content_hash_is_the_sha256_of_the_utf8_text() -> None:
    """Content hash is the sha256 of the utf8 text."""
    text = "Đái tháo đường type 2"
    assert content_hash(text) == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_a_line_ending_change_does_not_change_the_hash_after_normalize() -> None:
    """A line ending change does not change the hash after normalize."""
    assert content_hash(normalize("a\r\nb")) == content_hash(normalize("a\nb"))


def test_one_changed_character_changes_the_hash() -> None:
    """One changed character changes the hash."""
    assert content_hash("HER2 3+") != content_hash("HER2 2+")


# --- Database fixtures ------------------------------------------------------------


def settings(**overrides: Any) -> Settings:
    """Settings without the .env file, small chunks (80 characters) so a document has several."""
    return Settings(_env_file=None, rag_service_token=TOKEN, **({"chunk_target_chars": 80} | overrides))


@pytest.fixture
def pool(db_url: str, db_schema: str) -> Iterator[ConnectionPool]:
    """A pool like the one in app/resources.py, pointed at the test schema."""
    with ConnectionPool(
        db_url,
        kwargs={"options": f"-c search_path={db_schema},public"},
        min_size=1,
        max_size=2,
        configure=register_vector,
        open=True,
    ) as p:
        with p.connection() as conn:
            ensure_schema(conn)
        yield p


@pytest.fixture
def res(pool: ConnectionPool) -> FakeResources:
    """FakeResources on the test pool."""
    return FakeResources(settings(), pool=pool)


def count(res: FakeResources, where: str = "TRUE", params: tuple[Any, ...] = ()) -> int:
    """Number of chunks matching a SQL condition."""
    with res.pool().connection() as conn:
        row = conn.execute(f"SELECT count(*) FROM chunks WHERE {where}", params).fetchone()  # noqa: S608
    assert row is not None
    n: int = row[0]
    return n


def doc_of(manifest: Path, doc_id: str) -> KnowledgeDoc:
    """The manifest entry with this id."""
    return next(d for d in load_manifest(manifest) if d.id == doc_id)


def ingest_case_document(res: FakeResources, doc_id: str = "gl-her2") -> None:
    """A case document whose id equals a knowledge source id: knowledge code must not touch it."""
    request = IngestRequest.model_validate(
        {
            "organizationId": "org-1",
            "caseRoomId": "case-1",
            "document": {
                "id": doc_id,
                "title": "Echocardiogram report",
                "type": "IMAGING_REPORT",
                "date": "2026-03-02",
                "language": "en",
                "text": "LVEF 62%. No regional wall motion abnormality.",
            },
        }
    )
    ingest_document(request, res)


# --- ingest_knowledge_doc ------------------------------------------------------------


@pytest.mark.db
def test_ingest_writes_the_chunks_of_a_new_document(res: FakeResources, library: Path) -> None:
    """Ingest writes the chunks of a new document."""
    written = ingest_knowledge_doc(res, doc_of(library, "gl-her2"), library.parent, None)
    assert written > 1
    assert count(res, "source_id = 'gl-her2' AND kind = 'guideline' AND case_room_id IS NULL") == written


@pytest.mark.db
def test_ingesting_an_unchanged_document_again_does_nothing(res: FakeResources, library: Path) -> None:
    # Handout test 2: the second run returns 0, the table is unchanged and nothing is embedded.
    """Ingesting an unchanged document again does nothing."""
    doc = doc_of(library, "gl-her2")
    first = ingest_knowledge_doc(res, doc, library.parent, None)
    embed_calls = len(res.embedder().calls)

    assert ingest_knowledge_doc(res, doc, library.parent, None) == 0
    assert count(res) == first
    assert len(res.embedder().calls) == embed_calls


@pytest.mark.db
def test_an_edited_document_is_ingested_again_with_exact_spans(res: FakeResources, library: Path) -> None:
    # Handout test 3: change one sentence; the new chunks must still satisfy text == doc[start:end].
    """An edited document is ingested again with exact spans."""
    doc = doc_of(library, "gl-her2")
    ingest_knowledge_doc(res, doc, library.parent, None)
    path = library.parent / doc.path
    path.write_text(GUIDELINE.replace("every 3 months", "every 6 weeks"), encoding="utf-8")

    written = ingest_knowledge_doc(res, doc, library.parent, None)

    assert written > 0
    assert count(res) == written  # the old version is gone, not kept next to the new one
    text = normalize(path.read_text(encoding="utf-8"))
    with res.pool().connection() as conn:
        rows = conn.execute("SELECT char_start, char_end, text FROM chunks").fetchall()
    assert all(chunk_text == text[start:end] for start, end, chunk_text in rows)
    assert any("every 6 weeks" in chunk_text for _, _, chunk_text in rows)


@pytest.mark.db
def test_a_line_ending_change_alone_is_not_re_ingested(res: FakeResources, library: Path) -> None:
    """A line ending change alone is not re ingested."""
    doc = doc_of(library, "gl-her2")
    ingest_knowledge_doc(res, doc, library.parent, None)
    (library.parent / doc.path).write_bytes(GUIDELINE.replace("\n", "\r\n").encode("utf-8"))
    assert ingest_knowledge_doc(res, doc, library.parent, None) == 0


@pytest.mark.db
def test_a_unicode_form_change_alone_is_not_re_ingested(res: FakeResources, tmp_path: Path) -> None:
    # The same Vietnamese text saved as NFD (accents as separate code points, as some macOS tools do)
    # must hash like the NFC original: the hash is taken after normalize, not on the raw file.
    """A unicode form change alone is not re ingested."""
    text = "# Đái tháo đường type 2 (synthetic)\n\n## Theo dõi\n\nĐo đường huyết mỗi ngày khi dùng corticoid.\n"
    manifest = write_library(tmp_path, [entry("gl-dtd", "gl-dtd.md", language="vi")], {"gl-dtd.md": text})
    doc = doc_of(manifest, "gl-dtd")
    ingest_knowledge_doc(res, doc, tmp_path, None)
    (tmp_path / "gl-dtd.md").write_text(unicodedata.normalize("NFD", text), encoding="utf-8")
    assert ingest_knowledge_doc(res, doc, tmp_path, None) == 0


@pytest.mark.db
def test_a_different_chunk_strategy_is_not_skipped(pool: ConnectionPool, library: Path) -> None:
    """A different chunk strategy is not skipped."""
    doc = doc_of(library, "gl-her2")
    ingest_knowledge_doc(FakeResources(settings(chunk_strategy="section"), pool=pool), doc, library.parent, None)
    fixed = FakeResources(settings(chunk_strategy="fixed"), pool=pool)
    assert ingest_knowledge_doc(fixed, doc, library.parent, None) > 0


@pytest.mark.db
def test_an_org_library_and_the_shared_library_are_ingested_separately(res: FakeResources, library: Path) -> None:
    """An org library and the shared library are ingested separately."""
    doc = doc_of(library, "gl-her2")
    shared = ingest_knowledge_doc(res, doc, library.parent, None)
    org = ingest_knowledge_doc(res, doc, library.parent, "org-a")  # not skipped: another library
    assert org == shared
    assert count(res, "organization_id IS NULL") == shared
    assert count(res, "organization_id = 'org-a'") == org


@pytest.mark.db
def test_ingest_stores_the_manifest_metadata(res: FakeResources, library: Path) -> None:
    """Ingest stores the manifest metadata."""
    ingest_knowledge_doc(res, doc_of(library, "lit-cohort"), library.parent, None)
    with res.pool().connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT kind, title, reference, published, language, content_sha256 FROM chunks"
        ).fetchall()
    sha = content_hash(normalize(LITERATURE))
    assert rows == [("literature", "Title of lit-cohort", "Reference of lit-cohort", None, "en", sha)]


@pytest.mark.db
def test_ingest_never_touches_a_case_document_with_the_same_id(res: FakeResources, library: Path) -> None:
    """Ingest never touches a case document with the same id."""
    ingest_case_document(res, doc_id="gl-her2")
    case_chunks = count(res, "kind = 'document'")
    ingest_knowledge_doc(res, doc_of(library, "gl-her2"), library.parent, "org-1")
    assert count(res, "kind = 'document'") == case_chunks


# --- The CHECK constraint ---------------------------------------------------------


@pytest.mark.db
def test_the_database_refuses_a_guideline_with_a_case_room(db_url: str, db_schema: str, pool: ConnectionPool) -> None:
    # Handout test 4: insert directly, bypassing the Python code; the CHECK must say no.
    """The database refuses a guideline with a case room."""
    with psycopg.connect(db_url, options=f"-c search_path={db_schema},public") as conn:
        register_vector(conn)
        with pytest.raises(errors.CheckViolation):
            conn.execute(
                "INSERT INTO chunks (kind, organization_id, case_room_id, source_id, title, language, strategy,"
                " part, parts, char_start, char_end, text, embedding)"
                " VALUES ('guideline', NULL, 'case-1', 'gl-x', 'X', 'en', 'section', 1, 1, 0, 4, 'HER2', %s)",
                (fake_embed(["HER2"])[0],),
            )


# --- prune_removed ----------------------------------------------------------------


@pytest.mark.db
def test_prune_deletes_only_the_source_removed_from_the_manifest(res: FakeResources, library: Path) -> None:
    # Handout test 5: the removed source goes; the other source and the case chunks stay.
    """Prune deletes only the source removed from the manifest."""
    ingest_case_document(res)
    for doc in load_manifest(library):
        ingest_knowledge_doc(res, doc, library.parent, None)
    case_chunks = count(res, "kind = 'document'")
    kept = count(res, "source_id = 'gl-her2' AND kind = 'guideline'")

    library.write_text(json.dumps(entry("gl-her2", "guidelines/gl-her2.md")) + "\n", encoding="utf-8")
    deleted = prune_removed(res, {d.id for d in load_manifest(library)}, None)

    assert deleted == 1
    assert count(res, "source_id = 'lit-cohort'") == 0
    assert count(res, "source_id = 'gl-her2' AND kind = 'guideline'") == kept
    assert count(res, "kind = 'document'") == case_chunks


@pytest.mark.db
def test_prune_deletes_every_strategy_of_a_removed_source(pool: ConnectionPool, library: Path) -> None:
    """Prune deletes every strategy of a removed source."""
    doc = doc_of(library, "lit-cohort")
    for strategy in ("section", "fixed"):
        ingest_knowledge_doc(FakeResources(settings(chunk_strategy=strategy), pool=pool), doc, library.parent, None)
    res = FakeResources(settings(), pool=pool)
    assert prune_removed(res, set(), None) == 1
    assert count(res) == 0


@pytest.mark.db
def test_prune_of_one_library_leaves_the_others_alone(res: FakeResources, library: Path) -> None:
    """Prune of one library leaves the others alone."""
    doc = doc_of(library, "gl-her2")
    shared = ingest_knowledge_doc(res, doc, library.parent, None)
    org_b = ingest_knowledge_doc(res, doc, library.parent, "org-b")

    assert prune_removed(res, set(), "org-a") == 0  # org-a has nothing stored
    assert count(res, "organization_id IS NULL") == shared
    assert count(res, "organization_id = 'org-b'") == org_b


@pytest.mark.db
def test_prune_with_nothing_removed_deletes_nothing(res: FakeResources, library: Path) -> None:
    """Prune with nothing removed deletes nothing."""
    for doc in load_manifest(library):
        ingest_knowledge_doc(res, doc, library.parent, None)
    total = count(res)
    assert prune_removed(res, {d.id for d in load_manifest(library)}, None) == 0
    assert count(res) == total
