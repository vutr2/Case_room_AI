"""Tests for entity extraction (Handout 2, Bài 12).

The extractor is always FakeExtractor (or a fake chat model for build_extractor): no network,
no LLM. Tests marked `db` use the extraction_cache table in their own empty schema.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from typing import Any

import pytest
from langchain_core.messages import BaseMessage
from langchain_core.prompt_values import PromptValue
from langchain_core.runnables import RunnableConfig, RunnableLambda
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool
from pydantic import ValidationError

import app.graph.extract as extract_module
from app.config import Settings
from app.graph.extract import (
    PROMPT_VERSION,
    ExtractInput,
    build_extractor,
    cache_key,
    extract_chunks,
    get_cached,
    put_cached,
    validate_extraction,
)
from app.graph.fake_extractor import FakeExtractor
from app.graph.ontology import ALLOWED_PAIRS, ENTITY_TYPES, RELATION_TYPES, Entity, Extraction, Relation
from app.store.chunks import StoredChunk, ensure_schema

from .fakes import FakeResources
from .helpers import TOKEN

CHUNK = (
    "HÓA MÔ MIỄN DỊCH: HER2 dương tính (3+). Ki-67: 45%.\n"
    "Không ghi nhận di căn hạch. Bệnh nhân không dùng trastuzumab do suy tim.\n"
    "Trastuzumab được chỉ định cho ung thư vú HER2 dương tính."
)


def entity(name: str, kind: str, evidence: str, **overrides: Any) -> Entity:
    """An Entity with the given name, type and evidence; keyword arguments set value or negated."""
    return Entity.model_validate({"name": name, "type": kind, "evidence": evidence} | overrides)


def relation(source: str, target: str, kind: str, evidence: str) -> Relation:
    """A Relation between two entity names."""
    return Relation.model_validate({"source": source, "target": target, "type": kind, "evidence": evidence})


# --- Ontology -------------------------------------------------------------------------


def test_the_type_lists_come_from_the_literals() -> None:
    """The type lists come from the literals."""
    assert ENTITY_TYPES == ("CONDITION", "MEDICATION", "PROCEDURE", "BIOMARKER", "LAB_TEST")
    assert set(RELATION_TYPES) == set(ALLOWED_PAIRS)


def test_an_unknown_entity_type_is_refused() -> None:
    """An unknown entity type is refused."""
    with pytest.raises(ValidationError):
        entity("HER2", "GENE", "HER2")


def test_an_empty_extraction_is_valid() -> None:
    """An empty extraction is valid."""
    assert Extraction() == Extraction(entities=[], relations=[])


def test_field_descriptions_reach_the_json_schema_sent_to_the_llm() -> None:
    """Field descriptions reach the json schema sent to the llm."""
    schema = Extraction.model_json_schema()
    entity_fields = schema["$defs"]["Entity"]["properties"]
    assert all(field.get("description") for field in entity_fields.values())


# --- validate_extraction ------------------------------------------------------------------


def test_an_entity_whose_evidence_is_not_in_the_chunk_is_dropped_with_a_reason() -> None:
    # Handout test 1.
    """An entity whose evidence is not in the chunk is dropped with a reason."""
    raw = Extraction(
        entities=[
            entity("HER2", "BIOMARKER", "HER2 dương tính (3+)", value="3+"),
            entity("BRCA1", "BIOMARKER", "BRCA1 đột biến"),  # made up: not in the chunk
        ]
    )
    kept, reasons = validate_extraction(raw, CHUNK)
    assert [e.name for e in kept.entities] == ["HER2"]
    assert len(reasons) == 1 and "BRCA1" in reasons[0] and "evidence" in reasons[0]


def test_the_evidence_check_ignores_case_and_line_breaks() -> None:
    """The evidence check ignores case and line breaks."""
    raw = Extraction(entities=[entity("di căn hạch", "CONDITION", "KHÔNG ghi nhận  di căn hạch", negated=True)])
    kept, reasons = validate_extraction(raw, CHUNK)
    assert len(kept.entities) == 1 and reasons == []
    across_lines = Extraction(entities=[entity("Ki-67", "BIOMARKER", "Ki-67: 45%. Không ghi nhận")])
    assert len(validate_extraction(across_lines, CHUNK)[0].entities) == 1


def test_empty_evidence_is_dropped() -> None:
    """Empty evidence is dropped."""
    kept, reasons = validate_extraction(Extraction(entities=[entity("HER2", "BIOMARKER", "  ")]), CHUNK)
    assert kept.entities == [] and len(reasons) == 1


def test_duplicate_entities_are_merged() -> None:
    """Duplicate entities are merged."""
    raw = Extraction(
        entities=[
            entity("HER2", "BIOMARKER", "HER2 dương tính (3+)", value="3+"),
            entity("her2", "BIOMARKER", "ung thư vú HER2 dương tính", value="3+"),
            entity("HER2", "BIOMARKER", "ung thư vú HER2", value=None),  # another value: kept
        ]
    )
    kept, reasons = validate_extraction(raw, CHUNK)
    assert len(kept.entities) == 2
    assert reasons == ["entity 'her2' (BIOMARKER): duplicate"]


def test_a_relation_with_the_wrong_type_pair_is_dropped() -> None:
    # Handout test 2: TREATS must go MEDICATION -> CONDITION, not BIOMARKER -> CONDITION.
    """A relation with the wrong type pair is dropped."""
    raw = Extraction(
        entities=[
            entity("HER2", "BIOMARKER", "HER2 dương tính"),
            entity("ung thư vú", "CONDITION", "ung thư vú HER2"),
        ],
        relations=[relation("HER2", "ung thư vú", "TREATS", "ung thư vú HER2 dương tính")],
    )
    kept, reasons = validate_extraction(raw, CHUNK)
    assert kept.relations == []
    assert "not allowed for TREATS" in reasons[0]


def test_a_stated_relation_with_the_right_types_is_kept() -> None:
    """A stated relation with the right types is kept."""
    raw = Extraction(
        entities=[
            entity("Trastuzumab", "MEDICATION", "Trastuzumab được chỉ định"),
            entity("ung thư vú", "CONDITION", "ung thư vú HER2 dương tính"),
        ],
        relations=[relation("trastuzumab", "Ung thư vú", "TREATS", "Trastuzumab được chỉ định cho ung thư vú")],
    )
    kept, reasons = validate_extraction(raw, CHUNK)
    assert len(kept.relations) == 1 and reasons == []


def test_a_relation_to_an_unknown_or_dropped_entity_is_dropped() -> None:
    """A relation to an unknown or dropped entity is dropped."""
    raw = Extraction(
        entities=[
            entity("Trastuzumab", "MEDICATION", "Trastuzumab được chỉ định"),
            entity("ung thư phổi", "CONDITION", "ung thư phổi"),  # dropped: not in the chunk
        ],
        relations=[relation("Trastuzumab", "ung thư phổi", "TREATS", "Trastuzumab được chỉ định")],
    )
    kept, reasons = validate_extraction(raw, CHUNK)
    assert kept.relations == []
    assert any("not one of the kept entities" in reason for reason in reasons)


def test_a_relation_with_a_negated_end_is_dropped() -> None:
    # "không dùng trastuzumab do suy tim" must not become trastuzumab -TREATS-> suy tim.
    """A relation with a negated end is dropped."""
    raw = Extraction(
        entities=[
            entity("trastuzumab", "MEDICATION", "không dùng trastuzumab", negated=True),
            entity("suy tim", "CONDITION", "do suy tim"),
        ],
        relations=[relation("trastuzumab", "suy tim", "TREATS", "không dùng trastuzumab do suy tim")],
    )
    kept, reasons = validate_extraction(raw, CHUNK)
    assert kept.relations == []
    assert "negated" in reasons[-1]


def test_a_relation_whose_evidence_is_not_in_the_chunk_is_dropped() -> None:
    """A relation whose evidence is not in the chunk is dropped."""
    raw = Extraction(
        entities=[
            entity("Trastuzumab", "MEDICATION", "Trastuzumab được chỉ định"),
            entity("ung thư vú", "CONDITION", "ung thư vú HER2"),
        ],
        relations=[relation("Trastuzumab", "ung thư vú", "TREATS", "trastuzumab điều trị ung thư vú")],
    )
    assert validate_extraction(raw, CHUNK)[0].relations == []


def test_diagnosed_by_accepts_a_lab_test_or_a_procedure_target() -> None:
    """Diagnosed by accepts a lab test or a procedure target."""
    text = "Đái tháo đường type 2 chẩn đoán bằng HbA1c 7.5% và sinh thiết lõi kim."
    raw = Extraction(
        entities=[
            entity("Đái tháo đường type 2", "CONDITION", "Đái tháo đường type 2"),
            entity("HbA1c", "LAB_TEST", "HbA1c 7.5%", value="7.5%"),
        ],
        relations=[relation("Đái tháo đường type 2", "HbA1c", "DIAGNOSED_BY", "chẩn đoán bằng HbA1c")],
    )
    assert len(validate_extraction(raw, text)[0].relations) == 1


# --- FakeExtractor --------------------------------------------------------------------


def test_a_negated_mention_is_marked_negated() -> None:
    # Handout test 3.
    """A negated mention is marked negated."""
    result = FakeExtractor().invoke({"title": "GPB", "text": "Không ghi nhận di căn hạch."})
    (mention,) = result.entities
    assert (mention.name, mention.type, mention.negated) == ("di căn hạch", "CONDITION", True)


def test_the_fake_reads_values_and_keeps_names_without_them() -> None:
    """The fake reads values and keeps names without them."""
    entities = FakeExtractor().invoke({"title": "GPB", "text": CHUNK}).entities
    by_name = {e.name: e for e in entities}
    assert by_name["HER2"].value == "dương tính"
    assert by_name["Ki-67"].value == "45%"
    assert by_name["di căn hạch"].negated and by_name["trastuzumab"].negated
    assert not by_name["Trastuzumab"].negated


def test_the_fakes_evidence_always_passes_validation() -> None:
    # CHUNK names "HER2 dương tính" twice, so one duplicate is merged; nothing is dropped for evidence.
    """The fakes evidence always passes validation."""
    raw = FakeExtractor().invoke({"title": "GPB", "text": CHUNK})
    kept, reasons = validate_extraction(raw, CHUNK)
    assert not [reason for reason in reasons if "evidence" in reason]
    assert len(kept.entities) == len(raw.entities) - 1


def test_short_acronyms_match_exactly() -> None:
    # "ER" must not hit inside "HER2" or a lowercase English word.
    """Short acronyms match exactly."""
    entities = FakeExtractor().invoke({"title": "t", "text": "HER2 3+, ER 90%, every order"}).entities
    assert sorted(e.name for e in entities) == ["ER", "HER2"]


def test_batch_returns_exceptions_in_place_without_stopping() -> None:
    """Batch returns exceptions in place without stopping."""
    fake = FakeExtractor(fail_on=["BOOM"])
    inputs: list[ExtractInput] = [{"title": "a", "text": "HER2"}, {"title": "b", "text": "BOOM"}]
    results = fake.batch(inputs, return_exceptions=True)
    assert isinstance(results[0], Extraction) and isinstance(results[1], RuntimeError)
    assert fake.calls == 2


# --- cache_key ------------------------------------------------------------------------


def test_cache_key_is_text_hash_model_and_prompt_version() -> None:
    """Cache key is text hash model and prompt version."""
    assert cache_key("HER2 3+", "ollama:m") == (
        hashlib.sha256(b"HER2 3+").hexdigest(),
        "ollama:m",
        PROMPT_VERSION,
    )
    assert cache_key("HER2 3+", "ollama:m") != cache_key("HER2 3+", "ollama:other")


# --- build_extractor (a fake chat model, no network) ----------------------------------------


def test_build_extractor_wires_prompt_temperature_and_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    """Build extractor wires prompt temperature and schema."""
    seen: dict[str, Any] = {}

    class FakeChatModel:
        def with_structured_output(self, schema: type) -> RunnableLambda[PromptValue, Extraction]:
            """Record the schema and return a runnable that answers an empty Extraction."""
            seen["schema"] = schema

            def answer(prompt: PromptValue) -> Extraction:
                """Record the prompt the model received and answer an empty Extraction."""
                seen["messages"] = prompt.to_messages()
                return Extraction()

            return RunnableLambda(answer)

    def fake_init_chat_model(model: str, **kwargs: Any) -> FakeChatModel:
        """Stand-in for init_chat_model: record the arguments and return the fake model."""
        seen["model"], seen["kwargs"] = model, kwargs
        return FakeChatModel()

    monkeypatch.setattr(extract_module, "init_chat_model", fake_init_chat_model)
    result = build_extractor("ollama:qwen2.5:7b").invoke({"title": "Phiếu GPB", "text": "HER2 3+"})

    assert result == Extraction()
    assert (seen["model"], seen["kwargs"], seen["schema"]) == ("ollama:qwen2.5:7b", {"temperature": 0}, Extraction)
    messages: list[BaseMessage] = seen["messages"]
    system, user = (str(m.content) for m in messages)
    assert all(kind in system for kind in ENTITY_TYPES)
    assert "Phiếu GPB" in user and "HER2 3+" in user


def test_build_extractor_passes_an_openai_compatible_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Build extractor passes an openai compatible endpoint."""
    seen: dict[str, Any] = {}

    class FakeChatModel:
        def with_structured_output(self, schema: type) -> RunnableLambda[PromptValue, Extraction]:
            """Record the schema and return a runnable that answers an empty Extraction."""
            return RunnableLambda(lambda prompt: Extraction())

    def fake_init_chat_model(model: str, **kwargs: Any) -> FakeChatModel:
        """Stand-in for init_chat_model: record the arguments and return the fake model."""
        seen.update(kwargs)
        return FakeChatModel()

    monkeypatch.setattr(extract_module, "init_chat_model", fake_init_chat_model)
    build_extractor("openai:nvidia/some-model", base_url="https://example.test/v1", api_key="secret")
    assert seen == {"temperature": 0, "base_url": "https://example.test/v1", "api_key": "secret"}


def test_the_nvidia_api_key_is_read_as_the_extraction_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The nvidia api key is read as the extraction key."""
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test")
    monkeypatch.delenv("EXTRACTION_API_KEY", raising=False)
    settings = Settings(_env_file=None, rag_service_token=TOKEN)
    assert settings.extraction_api_key is not None
    assert settings.extraction_api_key.get_secret_value() == "nvapi-test"


# --- Cache and extract_chunks (database) ------------------------------------------------


@pytest.fixture
def pool(db_url: str, db_schema: str) -> Iterator[ConnectionPool]:
    """A pool on the test schema with the schema (and extraction_cache) created."""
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


def resources(pool: ConnectionPool, extractor: FakeExtractor, extraction_model: str = "fake:model") -> FakeResources:
    """FakeResources with this extractor and extraction model."""
    settings = Settings(_env_file=None, rag_service_token=TOKEN, extraction_model=extraction_model)
    return FakeResources(settings, pool=pool, extractor=extractor)


def chunk(chunk_id: int, text: str) -> StoredChunk:
    """A case-document chunk with this id and text."""
    return StoredChunk(
        id=chunk_id,
        case_room_id="case-1",
        organization_id="org-1",
        source_id=f"doc-{chunk_id}",
        kind="document",
        title="Phiếu giải phẫu bệnh",
        doc_date=None,
        part=1,
        parts=1,
        section=None,
        text=text,
        reference=None,
        published=None,
    )


CHUNKS = [chunk(1, "HER2 dương tính (3+)."), chunk(2, "Không ghi nhận di căn hạch."), chunk(3, "Ki-67: 45%.")]


@pytest.mark.db
def test_put_then_get_returns_the_same_extraction(pool: ConnectionPool) -> None:
    """Put then get returns the same extraction."""
    extraction = FakeExtractor().invoke({"title": "t", "text": CHUNK})
    key = cache_key(CHUNK, "fake:model")
    with pool.connection() as conn:
        assert get_cached(conn, key) is None
        put_cached(conn, key, extraction)
        put_cached(conn, key, Extraction())  # a second writer: ignored, no error
        assert get_cached(conn, key) == extraction


@pytest.mark.db
def test_extract_chunks_returns_one_validated_extraction_per_chunk(pool: ConnectionPool) -> None:
    """Extract chunks returns one validated extraction per chunk."""
    results = extract_chunks(resources(pool, FakeExtractor()), CHUNKS)
    assert set(results) == {1, 2, 3}
    assert results[2].entities[0].negated


@pytest.mark.db
def test_a_second_extract_chunks_call_uses_the_cache_only(pool: ConnectionPool) -> None:
    # Handout test 4.
    """A second extract chunks call uses the cache only."""
    fake = FakeExtractor()
    first = extract_chunks(resources(pool, fake), CHUNKS)
    calls = fake.calls

    second = extract_chunks(resources(pool, fake), CHUNKS)

    assert calls == 3 and fake.calls == calls
    assert second == first


@pytest.mark.db
def test_a_new_prompt_version_ignores_the_old_cache(pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch) -> None:
    # Handout test 5.
    """A new prompt version ignores the old cache."""
    fake = FakeExtractor()
    extract_chunks(resources(pool, fake), CHUNKS)
    monkeypatch.setattr(extract_module, "PROMPT_VERSION", "v2")
    extract_chunks(resources(pool, fake), CHUNKS)
    assert fake.calls == 6


@pytest.mark.db
def test_another_model_ignores_the_old_cache(pool: ConnectionPool) -> None:
    """Another model ignores the old cache."""
    fake = FakeExtractor()
    extract_chunks(resources(pool, fake), CHUNKS)
    extract_chunks(resources(pool, fake, extraction_model="fake:other"), CHUNKS)
    assert fake.calls == 6


@pytest.mark.db
def test_one_failing_chunk_does_not_stop_the_others_and_is_not_cached(pool: ConnectionPool) -> None:
    # Handout test 6: the failed chunk is retried on the next run, and only that one.
    """One failing chunk does not stop the others and is not cached."""
    chunks = [*CHUNKS, chunk(4, "BOOM: HER2 dương tính.")]
    failing = FakeExtractor(fail_on=["BOOM"])
    results = extract_chunks(resources(pool, failing), chunks)
    assert set(results) == {1, 2, 3}

    healthy = FakeExtractor()
    retried = extract_chunks(resources(pool, healthy), chunks)
    assert set(retried) == {1, 2, 3, 4}
    assert healthy.calls == 1


@pytest.mark.db
def test_the_cache_stores_the_validated_extraction_not_the_raw_one(pool: ConnectionPool) -> None:
    """The cache stores the validated extraction not the raw one."""

    class Inventing(FakeExtractor):
        def invoke(self, input: ExtractInput, config: RunnableConfig | None = None, **kwargs: Any) -> Extraction:
            """The real fake's extraction plus one invented entity whose evidence is not in the text."""
            real = super().invoke(input, config)
            return Extraction(entities=[*real.entities, entity("BRCA1", "BIOMARKER", "BRCA1 made up")])

    extract_chunks(resources(pool, Inventing()), CHUNKS[:1])
    with pool.connection() as conn:
        cached = get_cached(conn, cache_key(CHUNKS[0].text, "fake:model"))
    assert cached is not None
    assert [e.name for e in cached.entities] == ["HER2"]


@pytest.mark.db
def test_chunks_with_the_same_text_are_extracted_once(pool: ConnectionPool) -> None:
    """Chunks with the same text are extracted once."""
    fake = FakeExtractor()
    results = extract_chunks(resources(pool, fake), [chunk(1, "HER2 3+."), chunk(2, "HER2 3+.")])
    assert fake.calls == 1
    assert results[1] == results[2]


@pytest.mark.db
def test_no_chunks_means_no_extractor_call(pool: ConnectionPool) -> None:
    """No chunks means no extractor call."""
    fake = FakeExtractor()
    assert extract_chunks(resources(pool, fake), []) == {}
    assert fake.calls == 0
