"""Tests for the chunk store: case chunks (Handout 1, Bài 4) and knowledge sources (Handout 2, Bài 10).

Each test runs in its own empty Postgres schema (the `conn` fixture in conftest.py).
"""

import datetime as dt
from typing import Any

import numpy as np
import psycopg
import pytest
from psycopg import errors, sql

from app.ingest.chunking import Chunk, chunk_by_section
from app.ingest.knowledge import KnowledgeDoc
from app.schemas import IngestDocument
from app.store.chunks import (
    DocumentRef,
    StoredChunk,
    delete_chunks,
    dense_search,
    ensure_schema,
    get_source_hash,
    list_case_chunks,
    list_knowledge_source_ids,
    replace_chunks,
    replace_knowledge_chunks,
)

from .fakes import fake_embed
from .helpers import connect_to, first_value

pytestmark = pytest.mark.db

REPORT = (
    "CHẨN ĐOÁN:\nUng thư biểu mô thể ống xâm nhập, độ mô học 3.\n\n"
    "HÓA MÔ MIỄN DỊCH:\nER: âm tính (0%). PR: âm tính (0%). HER2: dương tính (3+). Ki-67: 45%.\n\n"
    "NHẬN XÉT: Ung thư vú thể HER2 dương tính."
)


def document(doc_id: str = "doc-1", text: str = REPORT) -> IngestDocument:
    """A synthetic case document (the pathology report REPORT by default)."""
    return IngestDocument(
        id=doc_id,
        title="Phiếu giải phẫu bệnh",
        type="PATHOLOGY_REPORT",
        date=dt.date(2026, 3, 2),
        language="vi",
        text=text,
    )


def ref(case_room_id: str = "case-1", doc_id: str = "doc-1", organization_id: str = "org-1") -> DocumentRef:
    """The DocumentRef of a document in a case room of an organization."""
    return DocumentRef(organization_id=organization_id, case_room_id=case_room_id, document_id=doc_id)


def store(
    conn: psycopg.Connection, r: DocumentRef, doc: IngestDocument, strategy: str = "section", target: int = 80
) -> int:
    """Chunk the document, embed with the fake, and replace its chunks."""
    chunks = chunk_by_section(doc.text, target)
    return replace_chunks(conn, r, doc, chunks, fake_embed([c.text for c in chunks]), strategy)


def count(conn: psycopg.Connection, where: str = "TRUE", params: tuple = ()) -> int:
    """Number of chunks matching a SQL condition."""
    n: int = first_value(conn.execute(f"SELECT count(*) FROM chunks WHERE {where}", params).fetchone())  # noqa: S608
    return n


@pytest.fixture
def db(conn: psycopg.Connection) -> psycopg.Connection:
    """The test connection with the schema created."""
    ensure_schema(conn)
    return conn


# --- replace_chunks: what gets written --------------------------------


def test_inserts_every_chunk_and_returns_how_many(db: psycopg.Connection) -> None:
    """Inserts every chunk and returns how many."""
    expected = len(chunk_by_section(REPORT, 80))
    assert expected > 1  # the report really is split
    assert store(db, ref(), document()) == expected
    assert count(db) == expected


def test_rows_carry_the_document_and_chunk_fields(db: psycopg.Connection) -> None:
    """Rows carry the document and chunk fields."""
    store(db, ref(), document())
    chunks = chunk_by_section(REPORT, 80)
    rows = db.execute(
        "SELECT kind, organization_id, case_room_id, source_id, title, doc_type, doc_date, language,"
        " strategy, part, parts, section, char_start, char_end, text FROM chunks ORDER BY part"
    ).fetchall()
    assert rows == [
        (
            "document",
            "org-1",
            "case-1",
            "doc-1",
            "Phiếu giải phẫu bệnh",
            "PATHOLOGY_REPORT",
            dt.date(2026, 3, 2),
            "vi",
            "section",
            c.part,
            c.parts,
            c.section,
            c.start,
            c.end,
            c.text,
        )
        for c in chunks
    ]


def test_stored_text_is_the_verbatim_slice_of_the_document(db: psycopg.Connection) -> None:
    """Stored text is the verbatim slice of the document."""
    store(db, ref(), document())
    for start, end, text in db.execute("SELECT char_start, char_end, text FROM chunks").fetchall():
        assert REPORT[start:end] == text


def test_each_row_stores_the_vector_of_its_own_chunk(db: psycopg.Connection) -> None:
    """Each row stores the vector of its own chunk."""
    store(db, ref(), document())
    for text, embedding in db.execute("SELECT text, embedding FROM chunks").fetchall():
        assert np.allclose(embedding.to_numpy(), fake_embed([text])[0], atol=1e-6)


def test_the_chunks_are_committed(db: psycopg.Connection, db_url: str, db_schema: str) -> None:
    """The chunks are committed."""
    store(db, ref(), document())
    with connect_to(db_url, db_schema) as other:
        assert count(other) == len(chunk_by_section(REPORT, 80))


# --- replace_chunks: replacing ----------------------------------------


def test_storing_the_same_document_twice_does_not_duplicate(db: psycopg.Connection) -> None:
    """Storing the same document twice does not duplicate."""
    n = store(db, ref(), document())
    store(db, ref(), document())
    assert count(db) == n


def test_a_shorter_new_version_leaves_no_old_parts_behind(db: psycopg.Connection) -> None:
    """A shorter new version leaves no old parts behind."""
    store(db, ref(), document())
    store(db, ref(), document(text="CHẨN ĐOÁN: Viêm mạn tính."))
    assert db.execute("SELECT text FROM chunks").fetchall() == [("CHẨN ĐOÁN: Viêm mạn tính.",)]


def test_replacing_with_no_chunks_removes_the_document(db: psycopg.Connection) -> None:
    """Replacing with no chunks removes the document."""
    store(db, ref(), document())
    assert replace_chunks(db, ref(), document(), [], fake_embed([]), "section") == 0
    assert count(db) == 0


def test_only_the_given_strategy_is_replaced(db: psycopg.Connection) -> None:
    """Only the given strategy is replaced."""
    store(db, ref(), document(), strategy="fixed")
    n_fixed = count(db)
    store(db, ref(), document(), strategy="section")
    store(db, ref(), document(), strategy="section")
    assert count(db, "strategy = 'fixed'") == n_fixed


# --- replace_chunks: tenant isolation ---------------------------------


def test_the_same_document_id_in_another_case_room_is_untouched(db: psycopg.Connection) -> None:
    """The same document id in another case room is untouched."""
    n = store(db, ref(case_room_id="case-2"), document())
    store(db, ref(case_room_id="case-1"), document())
    replace_chunks(db, ref(case_room_id="case-1"), document(), [], fake_embed([]), "section")
    assert count(db, "case_room_id = %s", ("case-2",)) == n
    assert count(db, "case_room_id = %s", ("case-1",)) == 0


def test_another_document_in_the_same_case_room_is_untouched(db: psycopg.Connection) -> None:
    """Another document in the same case room is untouched."""
    n = store(db, ref(doc_id="doc-2"), document(doc_id="doc-2"))
    store(db, ref(doc_id="doc-1"), document(doc_id="doc-1"))
    assert count(db, "source_id = %s", ("doc-2",)) == n


# --- replace_chunks: bad input changes nothing ------------------------


def test_wrong_number_of_vectors_is_rejected_before_touching_the_database(db: psycopg.Connection) -> None:
    """Wrong number of vectors is rejected before touching the database."""
    n = store(db, ref(), document())
    chunks = chunk_by_section(REPORT, 80)
    with pytest.raises(ValueError):
        replace_chunks(db, ref(), document(), chunks, fake_embed(["only one"]), "section")
    assert count(db) == n


def test_vectors_of_the_wrong_dimension_are_rejected(db: psycopg.Connection) -> None:
    """Vectors of the wrong dimension are rejected."""
    chunks = chunk_by_section(REPORT, 80)
    with pytest.raises(ValueError):
        replace_chunks(db, ref(), document(), chunks, fake_embed([c.text for c in chunks], dim=768), "section")
    assert count(db) == 0


def test_a_ref_for_another_document_is_rejected(db: psycopg.Connection) -> None:
    """A ref for another document is rejected."""
    chunks = chunk_by_section(REPORT, 80)
    with pytest.raises(ValueError):
        replace_chunks(
            db, ref(doc_id="doc-1"), document(doc_id="doc-2"), chunks, fake_embed([c.text for c in chunks]), "section"
        )
    assert count(db) == 0


def test_a_failing_insert_rolls_back_and_keeps_the_old_chunks(db: psycopg.Connection) -> None:
    """A failing insert rolls back and keeps the old chunks."""
    store(db, ref(), document())
    old = db.execute("SELECT text FROM chunks ORDER BY part").fetchall()
    db.commit()

    # `part` is NOT NULL, so the second row fails after the DELETE already ran.
    broken = [
        Chunk(part=1, parts=2, start=0, end=5, section=None, text="CHẨN"),
        Chunk(part=None, parts=2, start=5, end=10, section=None, text="ĐOÁN"),  # type: ignore[arg-type]
    ]
    with pytest.raises(errors.NotNullViolation):
        replace_chunks(db, ref(), document(), broken, fake_embed(["CHẨN", "ĐOÁN"]), "section")

    assert db.execute("SELECT text FROM chunks ORDER BY part").fetchall() == old


# --- delete_chunks ---------------------------------------------------


def test_delete_removes_every_strategy_and_returns_how_many(db: psycopg.Connection) -> None:
    """Delete removes every strategy and returns how many."""
    n_section = store(db, ref(), document(), strategy="section")
    n_fixed = store(db, ref(), document(), strategy="fixed")
    assert delete_chunks(db, ref()) == n_section + n_fixed
    assert count(db) == 0


def test_deleting_twice_is_not_an_error(db: psycopg.Connection) -> None:
    """Deleting twice is not an error."""
    store(db, ref(), document())
    delete_chunks(db, ref())
    assert delete_chunks(db, ref()) == 0


def test_deleting_an_unknown_document_returns_zero(db: psycopg.Connection) -> None:
    """Deleting an unknown document returns zero."""
    assert delete_chunks(db, ref(doc_id="never-stored")) == 0


def test_delete_leaves_other_case_rooms_and_documents_alone(db: psycopg.Connection) -> None:
    """Delete leaves other case rooms and documents alone."""
    store(db, ref(case_room_id="case-1", doc_id="doc-1"), document(doc_id="doc-1"))
    n_other_case = store(db, ref(case_room_id="case-2", doc_id="doc-1"), document(doc_id="doc-1"))
    n_other_doc = store(db, ref(case_room_id="case-1", doc_id="doc-2"), document(doc_id="doc-2"))

    delete_chunks(db, ref(case_room_id="case-1", doc_id="doc-1"))

    assert count(db) == n_other_case + n_other_doc
    assert count(db, "case_room_id = 'case-1' AND source_id = 'doc-1'") == 0


def test_the_delete_is_committed(db: psycopg.Connection, db_url: str, db_schema: str) -> None:
    """The delete is committed."""
    store(db, ref(), document())
    delete_chunks(db, ref())
    with connect_to(db_url, db_schema) as other:
        assert count(other) == 0


def test_delete_never_touches_shared_guidelines(db: psycopg.Connection) -> None:
    # A guideline that happens to use the same source id must survive a document delete.
    """Delete never touches shared guidelines."""
    db.execute(
        "INSERT INTO chunks (kind, source_id, title, language, strategy, part, parts,"
        " char_start, char_end, text, embedding)"
        " VALUES ('guideline', 'doc-1', 'NCCN', 'en', 'section', 1, 1, 0, 4, 'HER2', %s)",
        (fake_embed(["HER2"])[0],),
    )
    store(db, ref(), document())
    delete_chunks(db, ref())
    assert count(db, "kind = 'guideline'") == 1


# --- list_case_chunks ---------------------------------------------------

OTHER_REPORT = "KẾT LUẬN:\nKhối u phổi thùy trên phải, EGFR L858R dương tính.\n\nĐỀ NGHỊ: Hội chẩn tiểu ban u phổi."


def test_list_returns_every_chunk_of_the_case_as_stored_chunks(db: psycopg.Connection) -> None:
    """List returns every chunk of the case as stored chunks."""
    store(db, ref(), document())
    chunks = chunk_by_section(REPORT, 80)

    listed = list_case_chunks(db, "org-1", "case-1", "section")

    assert all(isinstance(c, StoredChunk) for c in listed)
    assert [(c.part, c.parts, c.section, c.text) for c in listed] == [
        (c.part, c.parts, c.section, c.text) for c in chunks
    ]


def test_list_fills_every_field_from_its_column(db: psycopg.Connection) -> None:
    """List fills every field from its column."""
    store(db, ref(), document())

    first = list_case_chunks(db, "org-1", "case-1", "section")[0]
    row_id = first_value(db.execute("SELECT id FROM chunks WHERE part = 1").fetchone())

    # Catches a SELECT whose columns are not in the same order as the StoredChunk fields.
    assert first.id == row_id
    assert first.case_room_id == "case-1"
    assert first.source_id == "doc-1"
    assert first.kind == "document"
    assert first.title == "Phiếu giải phẫu bệnh"
    assert first.doc_date == dt.date(2026, 3, 2)
    assert first.part == 1


def test_list_text_is_the_verbatim_chunk_text(db: psycopg.Connection) -> None:
    """List text is the verbatim chunk text."""
    store(db, ref(), document())

    for chunk in list_case_chunks(db, "org-1", "case-1", "section"):
        assert chunk.text in REPORT


def test_list_is_ordered_by_source_id_then_part(db: psycopg.Connection) -> None:
    # Inserted in the "wrong" order: doc-b first, then doc-a.
    """List is ordered by source id then part."""
    store(db, ref(doc_id="doc-b"), document("doc-b"))
    store(db, ref(doc_id="doc-a"), document("doc-a", OTHER_REPORT))

    listed = list_case_chunks(db, "org-1", "case-1", "section")
    keys = [(c.source_id, c.part) for c in listed]

    assert keys == sorted(keys)
    assert {c.source_id for c in listed} == {"doc-a", "doc-b"}


def test_list_of_an_empty_case_is_an_empty_list(db: psycopg.Connection) -> None:
    """List of an empty case is an empty list."""
    store(db, ref(), document())

    assert list_case_chunks(db, "org-1", "case-without-documents", "section") == []


def test_list_never_returns_another_case_room(db: psycopg.Connection) -> None:
    # The same text in two cases of the same organization.
    """List never returns another case room."""
    store(db, ref("case-1"), document())
    store(db, ref("case-2"), document())

    listed = list_case_chunks(db, "org-1", "case-1", "section")

    assert listed
    assert {c.case_room_id for c in listed} == {"case-1"}


def test_list_never_returns_another_organization_with_the_same_case_room_id(db: psycopg.Connection) -> None:
    # Two hospitals may use the same case_room_id; only organization_id tells them apart.
    """List never returns another organization with the same case room id."""
    store(db, ref("case-1", organization_id="org-1"), document())
    store(db, ref("case-1", "doc-other", organization_id="org-2"), document("doc-other", OTHER_REPORT))

    listed = list_case_chunks(db, "org-1", "case-1", "section")

    assert listed
    assert {c.source_id for c in listed} == {"doc-1"}
    assert {c.source_id for c in list_case_chunks(db, "org-2", "case-1", "section")} == {"doc-other"}


def test_list_returns_only_the_given_strategy(db: psycopg.Connection) -> None:
    """List returns only the given strategy."""
    store(db, ref(), document(), strategy="section")
    store(db, ref(), document(), strategy="fixed", target=40)

    section = list_case_chunks(db, "org-1", "case-1", "section")
    fixed = list_case_chunks(db, "org-1", "case-1", "fixed")

    assert len(section) == len(chunk_by_section(REPORT, 80))
    assert len(fixed) == len(chunk_by_section(REPORT, 40))
    assert len(section) != len(fixed)  # otherwise this test could not tell them apart


def test_list_never_returns_guidelines_of_the_same_organization(db: psycopg.Connection) -> None:
    # An org-private guideline: same organization, case_room_id NULL (the scope CHECK
    # forbids a guideline with a case). The case filter must still keep it out.
    """List never returns guidelines of the same organization."""
    db.execute(
        "INSERT INTO chunks (kind, organization_id, case_room_id, source_id, title, language, strategy,"
        " part, parts, char_start, char_end, text, embedding)"
        " VALUES ('guideline', 'org-1', NULL, 'nccn', 'NCCN', 'en', 'section', 1, 1, 0, 4, 'HER2', %s)",
        (fake_embed(["HER2"])[0],),
    )
    store(db, ref(), document())

    assert {c.kind for c in list_case_chunks(db, "org-1", "case-1", "section")} == {"document"}


# --- dense_search -------------------------------------------------------
#
# The stored vectors come from fake_embed(chunk.text), so fake_embed([some chunk text])[0]
# is exactly that chunk's vector: searching with it must find that chunk first, score 1.


def query_for(text: str) -> np.ndarray:
    """The fake vector of a text: searching with it finds the chunk holding that text first."""
    vector: np.ndarray = fake_embed([text])[0]
    return vector


def test_dense_finds_the_chunk_whose_vector_is_the_query(db: psycopg.Connection) -> None:
    """Dense finds the chunk whose vector is the query."""
    store(db, ref(), document())
    target = chunk_by_section(REPORT, 80)[1]

    results = dense_search(db, "org-1", "case-1", query_for(target.text), 3, "section")

    best, score = results[0]
    assert best.text == target.text
    assert best.part == target.part
    assert score == pytest.approx(1.0, abs=1e-5)


def test_dense_returns_stored_chunk_and_float_pairs(db: psycopg.Connection) -> None:
    """Dense returns stored chunk and float pairs."""
    store(db, ref(), document())

    results = dense_search(db, "org-1", "case-1", query_for("HER2"), 3, "section")

    assert results
    for chunk, score in results:
        assert isinstance(chunk, StoredChunk)
        assert isinstance(score, float)
        assert (chunk.case_room_id, chunk.source_id, chunk.kind) == ("case-1", "doc-1", "document")
        assert chunk.title == "Phiếu giải phẫu bệnh"
        assert chunk.doc_date == dt.date(2026, 3, 2)


def test_dense_score_is_the_cosine_similarity(db: psycopg.Connection) -> None:
    # Catches a score written as the distance (embedding <=> q) instead of 1 - distance.
    """Dense score is the cosine similarity."""
    store(db, ref(), document())
    query = query_for("Ung thư vú")

    for chunk, score in dense_search(db, "org-1", "case-1", query, 10, "section"):
        assert score == pytest.approx(float(np.dot(query, query_for(chunk.text))), abs=1e-5)


def test_dense_results_go_from_most_to_least_similar(db: psycopg.Connection) -> None:
    """Dense results go from most to least similar."""
    store(db, ref(), document())

    scores = [score for _, score in dense_search(db, "org-1", "case-1", query_for("HER2"), 10, "section")]

    assert len(scores) > 1
    assert scores == sorted(scores, reverse=True)


def test_dense_returns_at_most_k_results(db: psycopg.Connection) -> None:
    """Dense returns at most k results."""
    store(db, ref(), document())
    total = len(chunk_by_section(REPORT, 80))
    assert total > 2

    assert len(dense_search(db, "org-1", "case-1", query_for("HER2"), 2, "section")) == 2
    assert len(dense_search(db, "org-1", "case-1", query_for("HER2"), total + 5, "section")) == total


def test_dense_in_an_empty_case_is_an_empty_list(db: psycopg.Connection) -> None:
    """Dense in an empty case is an empty list."""
    store(db, ref(), document())

    assert dense_search(db, "org-1", "case-without-documents", query_for("HER2"), 5, "section") == []


def test_dense_never_returns_another_case_room(db: psycopg.Connection) -> None:
    # The same text, so the same vectors, in two cases: case-2 rows are exactly as close.
    """Dense never returns another case room."""
    store(db, ref("case-1"), document())
    store(db, ref("case-2"), document())
    target = chunk_by_section(REPORT, 80)[0]

    results = dense_search(db, "org-1", "case-1", query_for(target.text), 100, "section")

    assert results
    assert {c.case_room_id for c, _ in results} == {"case-1"}
    assert len(results) == len(chunk_by_section(REPORT, 80))


def test_dense_never_returns_another_organization_with_the_same_case_room_id(db: psycopg.Connection) -> None:
    """Dense never returns another organization with the same case room id."""
    store(db, ref("case-1", organization_id="org-1"), document())
    store(db, ref("case-1", "doc-other", organization_id="org-2"), document("doc-other"))
    target = chunk_by_section(REPORT, 80)[0]

    results = dense_search(db, "org-1", "case-1", query_for(target.text), 100, "section")

    assert results
    assert {c.source_id for c, _ in results} == {"doc-1"}


def test_dense_returns_only_the_given_strategy(db: psycopg.Connection) -> None:
    """Dense returns only the given strategy."""
    store(db, ref(), document(), strategy="section")
    store(db, ref(), document(), strategy="fixed", target=40)
    fixed_text = chunk_by_section(REPORT, 40)[0].text

    results = dense_search(db, "org-1", "case-1", query_for(fixed_text), 100, "section")

    assert len(results) == len(chunk_by_section(REPORT, 80))
    assert {c.text for c, _ in results} == {c.text for c in chunk_by_section(REPORT, 80)}


def test_dense_never_returns_guidelines_of_the_same_organization(db: psycopg.Connection) -> None:
    # The guideline's vector IS the query, so it would rank first if it were not filtered.
    # Org-private guideline: same organization, case_room_id NULL (the scope CHECK forbids a case).
    """Dense never returns guidelines of the same organization."""
    db.execute(
        "INSERT INTO chunks (kind, organization_id, case_room_id, source_id, title, language, strategy,"
        " part, parts, char_start, char_end, text, embedding)"
        " VALUES ('guideline', 'org-1', NULL, 'nccn', 'NCCN', 'en', 'section', 1, 1, 0, 4, 'HER2', %s)",
        (query_for("HER2"),),
    )
    store(db, ref(), document())

    results = dense_search(db, "org-1", "case-1", query_for("HER2"), 100, "section")

    assert {c.kind for c, _ in results} == {"document"}


# --- get_source_hash (Handout 2, Bài 10) ------------------------------------------------
#
# replace_knowledge_chunks is not written yet, so these tests insert knowledge rows directly.

HASH = "a" * 64


def insert_knowledge(conn: psycopg.Connection, **overrides: Any) -> None:
    """Insert one knowledge chunk with valid defaults; keyword arguments change columns."""
    row = {
        "kind": "guideline",
        "organization_id": None,
        "case_room_id": None,
        "source_id": "nccn-breast",
        "title": "NCCN Breast",
        "language": "en",
        "strategy": "section",
        "part": 1,
        "parts": 1,
        "char_start": 0,
        "char_end": 4,
        "text": "HER2",
        "embedding": fake_embed(["HER2"])[0],
        "content_sha256": HASH,
    } | overrides
    query = sql.SQL("INSERT INTO chunks ({}) VALUES ({})").format(
        sql.SQL(", ").join(map(sql.Identifier, row)),
        sql.SQL(", ").join(sql.Placeholder() * len(row)),
    )
    conn.execute(query, list(row.values()))


def test_source_hash_is_none_for_a_source_never_ingested(db: psycopg.Connection) -> None:
    """Source hash is none for a source never ingested."""
    assert get_source_hash(db, "nccn-breast", None, "section") is None


def test_source_hash_returns_the_stored_hash(db: psycopg.Connection) -> None:
    """Source hash returns the stored hash."""
    insert_knowledge(db)
    assert get_source_hash(db, "nccn-breast", None, "section") == HASH


def test_source_hash_reads_one_value_for_a_source_with_many_chunks(db: psycopg.Connection) -> None:
    """Source hash reads one value for a source with many chunks."""
    for part in (1, 2, 3):
        insert_knowledge(db, part=part, parts=3)
    assert get_source_hash(db, "nccn-breast", None, "section") == HASH


def test_source_hash_works_for_literature_too(db: psycopg.Connection) -> None:
    """Source hash works for literature too."""
    insert_knowledge(db, kind="literature", source_id="pmc-123")
    assert get_source_hash(db, "pmc-123", None, "section") == HASH


def test_source_hash_of_an_org_library_is_not_visible_to_another_org(db: psycopg.Connection) -> None:
    """Source hash of an org library is not visible to another org."""
    insert_knowledge(db, organization_id="org-a")
    assert get_source_hash(db, "nccn-breast", "org-a", "section") == HASH
    assert get_source_hash(db, "nccn-breast", "org-b", "section") is None


def test_shared_and_org_library_hashes_are_kept_apart(db: psycopg.Connection) -> None:
    # NULL organization_id (shared) must match only NULL: plain `= NULL` would match nothing,
    # and dropping the organization filter would mix the two.
    """Shared and org library hashes are kept apart."""
    insert_knowledge(db, organization_id=None, content_sha256="b" * 64)
    insert_knowledge(db, organization_id="org-a", content_sha256="c" * 64)
    assert get_source_hash(db, "nccn-breast", None, "section") == "b" * 64
    assert get_source_hash(db, "nccn-breast", "org-a", "section") == "c" * 64


def test_source_hash_is_per_strategy(db: psycopg.Connection) -> None:
    # Ingested with "section" only: a "fixed" ingest must not be skipped as unchanged.
    """Source hash is per strategy."""
    insert_knowledge(db, strategy="section")
    assert get_source_hash(db, "nccn-breast", None, "fixed") is None


def test_source_hash_ignores_a_case_document_with_the_same_source_id(db: psycopg.Connection) -> None:
    """Source hash ignores a case document with the same source id."""
    insert_knowledge(
        db, kind="document", organization_id="org-1", case_room_id="case-1", source_id="doc-1", content_sha256=HASH
    )
    assert get_source_hash(db, "doc-1", "org-1", "section") is None


def test_source_hash_is_none_when_the_stored_hash_is_null(db: psycopg.Connection) -> None:
    # Rows written before Bài 10 have no hash: treat them as "unknown", so they get re-ingested.
    """Source hash is none when the stored hash is null."""
    insert_knowledge(db, content_sha256=None)
    assert get_source_hash(db, "nccn-breast", None, "section") is None


# --- list_knowledge_source_ids (Handout 2, Bài 10) --------------------------------------


def test_knowledge_source_ids_is_empty_when_nothing_is_ingested(db: psycopg.Connection) -> None:
    """Knowledge source ids is empty when nothing is ingested."""
    assert list_knowledge_source_ids(db, None) == set()


def test_knowledge_source_ids_lists_each_source_once(db: psycopg.Connection) -> None:
    """Knowledge source ids lists each source once."""
    for part in (1, 2, 3):
        insert_knowledge(db, source_id="nccn-breast", part=part, parts=3)
    insert_knowledge(db, source_id="esmo-breast")
    assert list_knowledge_source_ids(db, None) == {"nccn-breast", "esmo-breast"}


def test_knowledge_source_ids_include_guidelines_and_literature(db: psycopg.Connection) -> None:
    """Knowledge source ids include guidelines and literature."""
    insert_knowledge(db, kind="guideline", source_id="nccn-breast")
    insert_knowledge(db, kind="literature", source_id="pmc-123")
    assert list_knowledge_source_ids(db, None) == {"nccn-breast", "pmc-123"}


def test_knowledge_source_ids_cover_every_strategy(db: psycopg.Connection) -> None:
    # prune_removed must delete a dropped source under every strategy, not only the current one.
    """Knowledge source ids cover every strategy."""
    insert_knowledge(db, source_id="old-only-fixed", strategy="fixed")
    insert_knowledge(db, source_id="nccn-breast", strategy="section")
    assert list_knowledge_source_ids(db, None) == {"old-only-fixed", "nccn-breast"}


def test_shared_knowledge_source_ids_do_not_include_org_libraries(db: psycopg.Connection) -> None:
    """Shared knowledge source ids do not include org libraries."""
    insert_knowledge(db, organization_id=None, source_id="shared-guideline")
    insert_knowledge(db, organization_id="org-a", source_id="org-a-protocol")
    assert list_knowledge_source_ids(db, None) == {"shared-guideline"}


def test_org_knowledge_source_ids_are_only_that_orgs_library(db: psycopg.Connection) -> None:
    # Neither the shared library nor another org's: prune for org-a must never delete them.
    """Org knowledge source ids are only that orgs library."""
    insert_knowledge(db, organization_id=None, source_id="shared-guideline")
    insert_knowledge(db, organization_id="org-a", source_id="org-a-protocol")
    insert_knowledge(db, organization_id="org-b", source_id="org-b-protocol")
    assert list_knowledge_source_ids(db, "org-a") == {"org-a-protocol"}


def test_knowledge_source_ids_never_include_case_documents(db: psycopg.Connection) -> None:
    """Knowledge source ids never include case documents."""
    store(db, ref(organization_id="org-a"), document())
    insert_knowledge(db, organization_id="org-a", source_id="org-a-protocol")
    assert list_knowledge_source_ids(db, "org-a") == {"org-a-protocol"}


# --- replace_knowledge_chunks (Handout 2, Bài 10) ---------------------------------------

GUIDELINE = "# Breast cancer\n\nHER2-positive disease: offer anti-HER2 therapy.\n\n# Follow-up\n\nEvery 6 months."


def knowledge_doc(doc_id: str = "nccn-breast", kind: str = "guideline") -> KnowledgeDoc:
    """A manifest entry (KnowledgeDoc) for a synthetic guideline."""
    return KnowledgeDoc.model_validate(
        {
            "id": doc_id,
            "kind": kind,
            "title": "NCCN Breast (synthetic)",
            "reference": "Synthetic guideline v1, 2025",
            "published": "2025-01-15",
            "language": "en",
            "license": "CC BY 4.0",
            "path": "guidelines/nccn-breast.md",
        }
    )


def store_knowledge(
    conn: psycopg.Connection,
    doc: KnowledgeDoc | None = None,
    organization_id: str | None = None,
    text: str = GUIDELINE,
    strategy: str = "section",
    sha: str = HASH,
    target: int = 40,
) -> int:
    """Chunk the text, embed with the fake, and replace the source's knowledge chunks."""
    chunks = chunk_by_section(text, target)
    return replace_knowledge_chunks(
        conn, doc or knowledge_doc(), organization_id, chunks, fake_embed([c.text for c in chunks]), sha, strategy
    )


def test_replace_knowledge_returns_the_number_of_chunks_written(db: psycopg.Connection) -> None:
    """Replace knowledge returns the number of chunks written."""
    n = store_knowledge(db)
    assert n == len(chunk_by_section(GUIDELINE, 40)) > 1
    assert count(db, "source_id = 'nccn-breast'") == n


def test_replace_knowledge_writes_the_knowledge_columns(db: psycopg.Connection) -> None:
    """Replace knowledge writes the knowledge columns."""
    store_knowledge(db, organization_id="org-a")
    rows = db.execute(
        "SELECT DISTINCT kind, organization_id, case_room_id, title, language, reference, published,"
        " content_sha256, doc_type, doc_date FROM chunks"
    ).fetchall()
    assert rows == [
        (
            "guideline",
            "org-a",
            None,
            "NCCN Breast (synthetic)",
            "en",
            "Synthetic guideline v1, 2025",
            dt.date(2025, 1, 15),
            HASH,
            None,
            None,
        )
    ]


def test_replace_knowledge_keeps_text_equal_to_the_source_span(db: psycopg.Connection) -> None:
    """Replace knowledge keeps text equal to the source span."""
    store_knowledge(db)
    for part, start, end, text in db.execute("SELECT part, char_start, char_end, text FROM chunks ORDER BY part"):
        assert text == GUIDELINE[start:end], part


def test_replace_knowledge_twice_does_not_duplicate(db: psycopg.Connection) -> None:
    """Replace knowledge twice does not duplicate."""
    n = store_knowledge(db)
    assert store_knowledge(db) == n
    assert count(db) == n


def test_replace_knowledge_drops_parts_the_new_version_no_longer_has(db: psycopg.Connection) -> None:
    """Replace knowledge drops parts the new version no longer has."""
    store_knowledge(db, text=GUIDELINE)
    n = store_knowledge(db, text="# Breast cancer\n\nShort.", sha="b" * 64)
    assert n == 1
    assert count(db) == 1
    assert get_source_hash(db, "nccn-breast", None, "section") == "b" * 64


def test_replace_knowledge_can_change_kind_with_the_same_id(db: psycopg.Connection) -> None:
    # Deleting by `kind = doc.kind` would keep the old guideline rows and hit the UNIQUE constraint.
    """Replace knowledge can change kind with the same id."""
    store_knowledge(db, doc=knowledge_doc(kind="guideline"))
    n = store_knowledge(db, doc=knowledge_doc(kind="literature"))
    assert {r[0] for r in db.execute("SELECT DISTINCT kind FROM chunks")} == {"literature"}
    assert count(db) == n


def test_replace_knowledge_leaves_other_strategies_alone(db: psycopg.Connection) -> None:
    """Replace knowledge leaves other strategies alone."""
    fixed = store_knowledge(db, strategy="fixed", target=20)
    store_knowledge(db, strategy="section")
    assert count(db, "strategy = 'fixed'") == fixed


def test_replace_knowledge_leaves_the_same_id_in_another_library_alone(db: psycopg.Connection) -> None:
    """Replace knowledge leaves the same id in another library alone."""
    shared = store_knowledge(db, organization_id=None)
    org_b = store_knowledge(db, organization_id="org-b", target=20)
    store_knowledge(db, organization_id="org-a")
    assert count(db, "organization_id IS NULL") == shared
    assert count(db, "organization_id = 'org-b'") == org_b


def test_replace_knowledge_never_touches_case_documents_with_the_same_id(db: psycopg.Connection) -> None:
    # A guideline whose id equals a case document id must not delete that patient's chunks,
    # in any case room of the organization.
    """Replace knowledge never touches case documents with the same id."""
    case_1 = store(db, ref(case_room_id="case-1", doc_id="doc-1"), document())
    case_2 = store(db, ref(case_room_id="case-2", doc_id="doc-1"), document())
    store_knowledge(db, doc=knowledge_doc(doc_id="doc-1"), organization_id="org-1")
    assert count(db, "kind = 'document'") == case_1 + case_2


def test_replace_knowledge_with_wrong_vectors_raises_and_keeps_the_old_version(db: psycopg.Connection) -> None:
    """Replace knowledge with wrong vectors raises and keeps the old version."""
    n = store_knowledge(db)
    chunks = chunk_by_section(GUIDELINE, 40)
    with pytest.raises(ValueError, match="shape"):
        replace_knowledge_chunks(db, knowledge_doc(), None, chunks, fake_embed(["only one"]), "c" * 64, "section")
    assert count(db) == n
    assert get_source_hash(db, "nccn-breast", None, "section") == HASH


def test_replace_knowledge_rolls_back_when_the_insert_fails(db: psycopg.Connection) -> None:
    # The second row breaks the UNIQUE constraint (same part twice): the DELETE must be undone too.
    """Replace knowledge rolls back when the insert fails."""
    n = store_knowledge(db)
    twice = [Chunk(part=1, parts=1, start=0, end=4, section=None, text="HER2")] * 2
    with pytest.raises(errors.UniqueViolation):
        replace_knowledge_chunks(db, knowledge_doc(), None, twice, fake_embed(["HER2", "HER2"]), "c" * 64, "section")
    assert count(db) == n
    assert get_source_hash(db, "nccn-breast", None, "section") == HASH


def test_replace_knowledge_with_no_chunks_only_deletes(db: psycopg.Connection) -> None:
    """Replace knowledge with no chunks only deletes."""
    store_knowledge(db)
    assert replace_knowledge_chunks(db, knowledge_doc(), None, [], fake_embed([]), HASH, "section") == 0
    assert count(db) == 0
