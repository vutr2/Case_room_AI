import { SpanStatusCode, type Attributes, type AttributeValue, type Span, type SpanStatus, type Tracer } from "@opentelemetry/api";
import { describe, expect, it } from "vitest";
import { z } from "zod";
import { AIProviderError } from "../errors";
import type { StructuredRequest } from "../providers/llm-client";
import { GatewayClient } from "./gateway-client";
import { FakeLLMClient } from "./testing";
import { TracingLayer } from "./tracing";

/** Tracing (Handout 3, Bài 24): one span per call, numbers only, never clinical text. */

const CONTEXT = "Pathology: HER2 positive (3+), patient SYN-000001.";
const PROMPT = "What is the HER2 status of this patient?";

/** What a finished span recorded. */
interface RecordedSpan {
  name: string;
  attributes: Attributes;
  status: SpanStatus;
  events: string[];
  ended: boolean;
}

/**
 * A Tracer that records spans in memory, implementing only what TracingLayer calls. Written against
 * @opentelemetry/api so the package keeps no SDK dependency, even for tests.
 */
function recordingTracer(): { tracer: Tracer; spans: RecordedSpan[] } {
  const spans: RecordedSpan[] = [];
  const startActiveSpan = (name: string, fn: (span: Span) => unknown) => {
    const recorded: RecordedSpan = { name, attributes: {}, status: { code: SpanStatusCode.UNSET }, events: [], ended: false };
    spans.push(recorded);
    const span = {
      setAttribute(key: string, value: AttributeValue) {
        recorded.attributes[key] = value;
        return span;
      },
      setStatus(status: SpanStatus) {
        recorded.status = status;
        return span;
      },
      addEvent(event: string) {
        recorded.events.push(event);
        return span;
      },
      recordException(exception: unknown) {
        recorded.events.push(`exception: ${String(exception)}`);
      },
      end() {
        recorded.ended = true;
      },
    } as unknown as Span;
    return fn(span);
  };
  return { tracer: { startActiveSpan } as unknown as Tracer, spans };
}

/** A gateway with only the tracing layer, and the spans it records. */
function traced(client: FakeLLMClient) {
  const { tracer, spans } = recordingTracer();
  return { gateway: new GatewayClient([new TracingLayer(tracer)], client), spans };
}

/** A case question carrying clinical text in context and prompt. */
function request(): StructuredRequest<{ ok: boolean }> {
  return {
    task: "case_question",
    system: "You are a clinical assistant.",
    context: [{ text: CONTEXT }],
    prompt: PROMPT,
    schema: z.object({ ok: z.boolean() }),
    schemaName: "ok",
    scope: { organizationId: "org1", caseRoomId: "c1" },
  };
}

describe("TracingLayer", () => {
  it("records one span llm.<task> with route, tokens and cost, and no clinical text", async () => {
    const { gateway, spans } = traced(new FakeLLMClient("claude-opus-5-5", () => ({ data: { ok: true }, usage: { inputTokens: 1000, outputTokens: 100 } })));
    await gateway.generateStructured(request());
    expect(spans).toHaveLength(1);
    expect(spans[0]!.ended).toBe(true);
    const span = spans[0]!;
    expect(span.name).toBe("llm.case_question");
    expect(span.attributes).toMatchObject({ "ai.task": "case_question", "ai.organization_id": "org1", "ai.route": "large", "ai.model": "claude-opus-5-5", "ai.input_tokens": 1000, "ai.cache_hit": false });
    expect(span.attributes["ai.cost_usd"]).toBeGreaterThan(0);
    const values = Object.values(span.attributes).map(String).join("\n");
    for (const text of [CONTEXT, PROMPT, "HER2", "SYN-000001", "clinical assistant"]) expect(values).not.toContain(text);
  });

  it("marks a failed call as ERROR with the error class only and throws it again", async () => {
    const { gateway, spans } = traced(new FakeLLMClient("m", () => new AIProviderError(`429 for ${CONTEXT}`, true)));
    await expect(gateway.generateStructured(request())).rejects.toBeInstanceOf(AIProviderError);
    const span = spans[0]!;
    expect(span.ended).toBe(true);
    expect(span.status).toEqual({ code: SpanStatusCode.ERROR, message: "AIProviderError" });
    expect(JSON.stringify(span.attributes)).not.toContain("HER2");
    expect(span.events).toHaveLength(0);
  });

  it("is a no-op without an SDK (the default global tracer)", async () => {
    const response = await new GatewayClient([new TracingLayer()], new FakeLLMClient()).generateStructured(request());
    expect(response.data).toEqual({ ok: true });
  });
});
