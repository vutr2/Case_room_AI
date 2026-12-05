import { getNodeAutoInstrumentations } from "@opentelemetry/auto-instrumentations-node";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { NodeSDK } from "@opentelemetry/sdk-node";

/**
 * Start the OpenTelemetry Node SDK (Handout 3, Bài 24): traces go to `endpoint` over OTLP/HTTP.
 *
 * The auto-instrumentations create spans for incoming HTTP, outgoing fetch (undici) and pg, and add
 * the `traceparent` header to the fetch calls to the RAG service, so its spans join the same trace.
 * fs and dns spans are turned off (noise). The pg instrumentation records statement text only, not
 * the bound values; outgoing URLs to the RAG service hold ids only. Clinical text never reaches a span.
 */
export function startTracing(endpoint: string): void {
  const sdk = new NodeSDK({
    serviceName: process.env.OTEL_SERVICE_NAME ?? "case-room-web",
    traceExporter: new OTLPTraceExporter({ url: `${endpoint.replace(/\/+$/, "")}/v1/traces` }),
    instrumentations: [
      getNodeAutoInstrumentations({
        "@opentelemetry/instrumentation-fs": { enabled: false },
        "@opentelemetry/instrumentation-dns": { enabled: false },
        "@opentelemetry/instrumentation-net": { enabled: false },
      }),
    ],
  });
  sdk.start();
  process.once("SIGTERM", () => void sdk.shutdown());
}
