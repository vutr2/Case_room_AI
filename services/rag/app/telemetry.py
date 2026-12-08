"""OpenTelemetry tracing of the retrieval service (Handout 3, Bài 24).

With OTEL_EXPORTER_OTLP_ENDPOINT set (Jaeger from docker-compose: http://localhost:4318), each request
becomes a span joined to the web app's trace: FastAPIInstrumentor reads the `traceparent` header
that the web app's fetch instrumentation sends. Each LangGraph node adds a `rag.<node>` span.

Spans carry names, ids and counts only: never a question, a passage or an entity name.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from functools import wraps
from typing import TYPE_CHECKING, Any

from opentelemetry import trace
from opentelemetry.trace import Span

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

TRACER = "case-room-rag"


def setup_tracing(app: FastAPI, service_name: str, endpoint: str | None) -> None:
    """Install tracing for `app`, or do nothing when `endpoint` is None or empty (tests, no Jaeger).

    Empty counts as unset: docker-compose passes `OTEL_EXPORTER_OTLP_ENDPOINT: ""` when deploy/.env
    leaves it out, and an exporter on "" would log "Invalid URL '/v1/traces'" for every batch.

    A TracerProvider with resource service.name, a BatchSpanProcessor (spans are sent in batches by
    a background thread, never blocking a request) on an OTLP/HTTP exporter, then the FastAPI and
    psycopg instrumentations. The SDK is imported only here, so without an endpoint nothing loads.
    """
    if not endpoint:
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces")))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
    # Statement text only, never parameters: the parameters hold the question and the chunk texts.
    PsycopgInstrumentor().instrument(tracer_provider=provider, enable_commenter=False)
    logger.info("tracing to %s as %s", endpoint, service_name)


@contextmanager
def _node_span(name: str) -> Iterator[Span]:
    """The generator behind node_span."""
    with trace.get_tracer(TRACER).start_as_current_span(f"rag.{name}") as span:
        yield span


def node_span(name: str) -> AbstractContextManager[Span]:
    """A span `rag.<name>` around one pipeline node; a no-op span when tracing is not set up."""
    return _node_span(name)


def traced_node[S](name: str, node: Callable[..., S]) -> Callable[..., S]:
    """Wrap a pipeline node in node_span and record `rag.n_out` from the trace entry it returns.

    Nodes keep their own `trace` entries in the state (tests read them); the span only copies the
    output size `n`. Other trace details (entity keys, paths) are not copied: they name clinical terms.
    """

    @wraps(node)
    def wrapper(*args: Any, **kwargs: Any) -> S:
        """Run the node inside its span."""
        with node_span(name) as span:
            update = node(*args, **kwargs)
            entries = update.get("trace") if isinstance(update, dict) else None
            if entries:
                span.set_attribute("rag.n_out", int(entries[-1].get("n", 0)))
            return update

    return wrapper
