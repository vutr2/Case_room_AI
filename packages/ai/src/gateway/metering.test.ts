import { describe, expect, it } from "vitest";
import { z } from "zod";
import { AIOutputError, AIProviderError } from "../errors";
import type { StructuredRequest } from "../providers/llm-client";
import { GatewayClient } from "./gateway-client";
import { estimateCostUsd, MeteringLayer, type AICallRecord } from "./metering";
import { PRICES } from "./pricing";
import { FakeLLMClient } from "./testing";

/** Metering (Handout 3, Bài 20): cost arithmetic, error rows, sink failures, unknown models. */

const schema = z.object({ ok: z.boolean() });

/** A scoped request for task `task`. */
function request(task = "timeline", scoped = true): StructuredRequest<{ ok: boolean }> {
  return {
    task,
    system: "rules",
    context: [{ text: "record" }],
    prompt: "do it",
    schema,
    schemaName: "ok",
    ...(scoped ? { scope: { organizationId: "org1", caseRoomId: "c1" } } : {}),
  };
}

/** A gateway with only the metering layer over `client`, a clock advancing 25 ms per read, and the records it wrote. */
function metered(client: FakeLLMClient, sink?: (record: AICallRecord) => Promise<void>) {
  const records: AICallRecord[] = [];
  let clock = 1_000;
  const layer = new MeteringLayer(sink ?? (async (record) => void records.push(record)), "anthropic", () => (clock += 25));
  return { gateway: new GatewayClient([layer], client), records };
}

describe("estimateCostUsd", () => {
  it("adds the four parts at their own rates, per million tokens", () => {
    const usage = { inputTokens: 1_200, outputTokens: 800, cacheReadTokens: 10_000, cacheWriteTokens: 2_000 };
    const price = { input: 3, output: 15, cacheRead: 0.3, cacheWrite: 3.75 };
    // 1200*3 + 800*15 + 10000*0.3 + 2000*3.75 = 3600 + 12000 + 3000 + 7500 = 26100 -> /1e6
    expect(estimateCostUsd(usage, price)).toBeCloseTo(0.0261, 6);
    expect(estimateCostUsd({}, price)).toBe(0);
  });
});

describe("MeteringLayer", () => {
  it("records a successful call with its model, usage, cost and latency", async () => {
    const { gateway, records } = metered(
      new FakeLLMClient("claude-opus-5-5", () => ({ data: { ok: true }, usage: { inputTokens: 1_000, outputTokens: 500 } })),
    );
    await gateway.generateStructured(request());
    expect(records).toHaveLength(1);
    const record = records[0]!;
    expect(record).toMatchObject({ organizationId: "org1", caseRoomId: "c1", task: "timeline", provider: "anthropic", model: "claude-opus-5-5", route: "large", attempt: 1, status: "ok", latencyMs: 25 });
    expect(record.costUsd).toBeCloseTo(estimateCostUsd({ inputTokens: 1_000, outputTokens: 500 }, PRICES["claude-opus-5-5"]!), 9);
  });

  it("records a billed failure with its usage and throws the error again", async () => {
    const error = new AIOutputError("truncated");
    error.billing = { model: "claude-opus-5-5", usage: { inputTokens: 2_000, outputTokens: 16_000 } };
    const { gateway, records } = metered(new FakeLLMClient("claude-opus-5-5", () => error));
    await expect(gateway.generateStructured(request())).rejects.toBe(error);
    expect(records).toHaveLength(1);
    expect(records[0]).toMatchObject({ status: "error", errorKind: "AIOutputError", usage: { inputTokens: 2_000, outputTokens: 16_000 } });
    expect(records[0]!.costUsd).toBeGreaterThan(0);
  });

  it("records an unbilled failure without usage or cost", async () => {
    const { gateway, records } = metered(new FakeLLMClient("claude-opus-5-5", () => new AIProviderError("429", true)));
    await expect(gateway.generateStructured(request())).rejects.toBeInstanceOf(AIProviderError);
    expect(records[0]).toMatchObject({ status: "error", errorKind: "AIProviderError" });
    expect(records[0]!.usage).toBeUndefined();
    expect(records[0]!.costUsd).toBeUndefined();
  });

  it("returns the answer even when the sink fails, synchronously or not", async () => {
    const rejecting = metered(new FakeLLMClient(), async () => {
      throw new Error("database down");
    });
    expect((await rejecting.gateway.generateStructured(request())).data).toEqual({ ok: true });
    const throwing = metered(new FakeLLMClient(), () => {
      throw new Error("sync failure");
    });
    expect((await throwing.gateway.generateStructured(request())).data).toEqual({ ok: true });
  });

  it("leaves the cost of a model with no price undefined, not 0", async () => {
    const { gateway, records } = metered(new FakeLLMClient("nvidia/some-model"));
    await gateway.generateStructured(request());
    expect(records[0]!.costUsd).toBeUndefined();
    expect("costUsd" in records[0]!).toBe(false);
  });

  it("records a cache hit at cost 0 and keeps route and attempt set by the layers below", async () => {
    const cached = new FakeLLMClient();
    cached.generateStructured = async <T>() => ({ data: { ok: true } as T, model: "claude-opus-5-5", route: "cache" });
    const { gateway, records } = metered(cached);
    await gateway.generateStructured(request());
    expect(records[0]).toMatchObject({ status: "cache_hit", route: "cache", costUsd: 0 });
  });

  it("still measures a request without scope, as organization unknown", async () => {
    const { gateway, records } = metered(new FakeLLMClient());
    await gateway.generateStructured(request("timeline", false));
    expect(records[0]!.organizationId).toBe("unknown");
  });
});
