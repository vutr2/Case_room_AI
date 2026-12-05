/**
 * Next.js instrumentation hook (Handout 3, Bài 24). Next calls register() once when a server starts.
 *
 * Tracing starts only on the Node.js runtime and only when OTEL_EXPORTER_OTLP_ENDPOINT is set
 * (Jaeger from services/rag/docker-compose.yml: http://localhost:4318). Without it nothing is loaded,
 * and the gateway's TracingLayer stays a no-op.
 */
export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME === "nodejs" && process.env.OTEL_EXPORTER_OTLP_ENDPOINT) {
    const { startTracing } = await import("./instrumentation.node");
    startTracing(process.env.OTEL_EXPORTER_OTLP_ENDPOINT);
  }
}
