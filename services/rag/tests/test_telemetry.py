"""Tests for tracing of the retrieval service (Handout 3, Bài 24). No collector needed."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.telemetry import setup_tracing, traced_node

EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def provider() -> None:
    """One in-memory provider for the process (OpenTelemetry allows setting the global one once)."""
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
    trace.set_tracer_provider(tracer_provider)


def test_setup_tracing_without_an_endpoint_installs_nothing() -> None:
    """Handout test: no endpoint, no middleware, no instrumentation."""
    app = FastAPI()
    before = list(app.user_middleware)
    setup_tracing(app, "case-room-rag", None)
    assert app.user_middleware == before
    assert not getattr(app, "_is_instrumented_by_opentelemetry", False)


def test_setup_tracing_with_an_empty_endpoint_installs_nothing() -> None:
    """docker-compose passes OTEL_EXPORTER_OTLP_ENDPOINT="" when it is not set: same as no endpoint."""
    app = FastAPI()
    before = list(app.user_middleware)
    setup_tracing(app, "case-room-rag", "")
    assert app.user_middleware == before
    assert not getattr(app, "_is_instrumented_by_opentelemetry", False)


def test_a_traced_node_opens_one_span_with_its_output_size_only() -> None:
    """rag.<node>, with rag.n_out from the node's own trace entry; the keys (clinical terms) stay out."""
    EXPORTER.clear()

    def route(state: dict[str, Any]) -> dict[str, Any]:
        """A node returning a trace entry with clinical detail."""
        return {"trace": [{"node": "route", "ms": 1.0, "n": 2, "keys": ["breast cancer", "trastuzumab"]}]}

    update = traced_node("route", route)({"query": "HER2 of the patient?"})
    assert update["trace"][0]["n"] == 2  # the state keeps its trace
    (span,) = EXPORTER.get_finished_spans()
    assert span.name == "rag.route"
    assert dict(span.attributes or {}) == {"rag.n_out": 2}


def test_a_failing_node_still_ends_its_span_and_raises() -> None:
    """The exception goes through; the span is closed (with the error recorded by OpenTelemetry)."""
    EXPORTER.clear()

    def broken(state: dict[str, Any]) -> dict[str, Any]:
        """A node that fails."""
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        traced_node("grade", broken)({})
    (span,) = EXPORTER.get_finished_spans()
    assert span.name == "rag.grade" and not span.status.is_ok
