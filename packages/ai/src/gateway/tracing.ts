import { SpanStatusCode, trace, type Tracer } from "@opentelemetry/api";
import type { StructuredRequest, StructuredResponse } from "../providers/llm-client";
import { estimateCostUsd } from "./metering";
import { priceFor } from "./pricing";
import type { GatewayLayer, Next } from "./types";

/**
 * Tracing layer (Handout 3, Bài 24): one span `llm.<task>` per model call, the OUTERMOST layer.
 *
 * Only @opentelemetry/api is used: when no SDK is registered (tests, scripts, a deployment without
 * OTEL_EXPORTER_OTLP_ENDPOINT) every call is a no-op. apps/web registers the SDK in instrumentation.ts.
 *
 * Attributes are ids and numbers only. NEVER the system prompt, the context, the question or the
 * answer: a trace backend is read by operators and kept for weeks, outside the case access rules.
 */
export class TracingLayer implements GatewayLayer {
  readonly name = "tracing";

  /** `tracer` defaults to the global "@ccr/ai" tracer; tests pass one from their own provider. */
  constructor(private readonly tracer: Tracer = trace.getTracer("@ccr/ai")) {}

  /**
   * Open the span, run the rest of the gateway inside it (so spans of fetch calls nest under it),
   * then record route, model, attempt, tokens, cost and cache hit. An error sets status ERROR with
   * the error class name and is thrown again.
   */
  handle<T>(request: StructuredRequest<T>, next: Next): Promise<StructuredResponse<T>> {
    return this.tracer.startActiveSpan(`llm.${request.task}`, async (span) => {
      span.setAttribute("ai.task", request.task);
      if (request.scope) span.setAttribute("ai.organization_id", request.scope.organizationId);
      try {
        const response = await next(request);
        const cacheHit = response.route === "cache";
        span.setAttribute("ai.route", response.route ?? "large");
        span.setAttribute("ai.model", response.model);
        span.setAttribute("ai.attempt", response.attempt ?? 1);
        span.setAttribute("ai.cache_hit", cacheHit);
        if (response.usage?.inputTokens !== undefined) span.setAttribute("ai.input_tokens", response.usage.inputTokens);
        if (response.usage?.outputTokens !== undefined) span.setAttribute("ai.output_tokens", response.usage.outputTokens);
        const price = priceFor(response.model);
        if (cacheHit) span.setAttribute("ai.cost_usd", 0);
        else if (price && response.usage) span.setAttribute("ai.cost_usd", estimateCostUsd(response.usage, price));
        return response;
      } catch (error) {
        const kind = error instanceof Error ? error.name : "UnknownError";
        span.setAttribute("ai.error_kind", kind);
        span.setStatus({ code: SpanStatusCode.ERROR, message: kind });
        throw error;
      } finally {
        span.end();
      }
    });
  }
}
