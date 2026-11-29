"""The contract examples are also validated by packages/ai/src/retrieval/remote/rag-client.test.ts."""

from pydantic import BaseModel

from app.schemas import IngestRequest, IngestResponse, RetrieveRequest, RetrieveResponse

from .helpers import example


def test_examples_match_the_schemas() -> None:
    IngestRequest.model_validate(example("ingest-request"))
    IngestResponse.model_validate(example("ingest-response"))
    RetrieveRequest.model_validate(example("retrieve-request"))
    RetrieveResponse.model_validate(example("retrieve-response"))


def test_responses_serialize_to_the_camel_case_examples() -> None:
    cases: list[tuple[type[BaseModel], str]] = [
        (IngestResponse, "ingest-response"),
        (RetrieveResponse, "retrieve-response"),
    ]
    for model, name in cases:
        data = example(name)
        assert model.model_validate(data).model_dump(mode="json", by_alias=True) == data


def test_retrieve_defaults_to_case_documents() -> None:
    request = RetrieveRequest.model_validate({"organizationId": "org", "caseRoomId": "case", "query": "EGFR"})
    assert request.kinds == ["document"]
    assert request.limit == 12
