import { describe, expect, it } from "vitest";
import { z } from "zod";
import { AIOutputError, AIProviderError, AIRefusalError } from "../errors";
import type { StructuredRequest } from "../providers/llm-client";
import { GatewayClient } from "./gateway-client";
import { CircuitBreaker, isFallbackable, RouterLayer } from "./router";
import { DEFAULT_POLICY, parseRoutePolicy } from "./routes";
import { FakeLLMClient } from "./testing";

/** Routing and fallback (Handout 3, Bài 21). */

const schema = z.object({ ok: z.boolean() });

/** A request for `task`. */
function request(task = "timeline"): StructuredRequest<{ ok: boolean }> {
  return { task, system: "s", context: [], prompt: "p", schema, schemaName: "ok", scope: { organizationId: "org1" } };
}

/** A client that always throws `error`. */
function failing(model: string, error: () => Error): FakeLLMClient {
  return new FakeLLMClient(model, () => error());
}

describe("isFallbackable", () => {
  it("falls back on provider and output errors, never on a refusal or a bug", () => {
    expect(isFallbackable(new AIProviderError("429", true))).toBe(true);
    expect(isFallbackable(new AIOutputError("bad json"))).toBe(true);
    expect(isFallbackable(new AIRefusalError())).toBe(false);
    expect(isFallbackable(new TypeError("bug"))).toBe(false);
  });
});

describe("RouterLayer", () => {
  it("falls back to the second tier after a provider error and says so", async () => {
    const large = failing("large-model", () => new AIProviderError("503", true));
    const small = new FakeLLMClient("small-model");
    const router = new RouterLayer({ large, small }, DEFAULT_POLICY, new CircuitBreaker(5, 60_000));
    const response = await new GatewayClient([router], large).generateStructured(request());
    expect(response).toMatchObject({ route: "small", attempt: 2, model: "small-model" });
    expect(large.calls).toBe(1);
  });

  it("never sends a refused request to another model", async () => {
    const large = failing("large-model", () => new AIRefusalError("unsafe"));
    const small = new FakeLLMClient("small-model");
    const router = new RouterLayer({ large, small }, DEFAULT_POLICY, new CircuitBreaker(5, 60_000));
    await expect(new GatewayClient([router], large).generateStructured(request())).rejects.toBeInstanceOf(AIRefusalError);
    expect(small.calls).toBe(0);
  });

  it("opens the breaker after 5 failures in a row, skips the tier, and tries it again after the cooldown", async () => {
    let clock = 0;
    let largeDown = true;
    const large = new FakeLLMClient("large-model", () => (largeDown ? new AIProviderError("503", true) : { data: { ok: true } }));
    const small = new FakeLLMClient("small-model");
    const router = new RouterLayer({ large, small }, DEFAULT_POLICY, new CircuitBreaker(5, 60_000, () => clock));
    const gateway = new GatewayClient([router], large);

    for (let i = 0; i < 5; i++) await gateway.generateStructured(request());
    expect(large.calls).toBe(5);
    const skipped = await gateway.generateStructured(request());
    expect(large.calls).toBe(5);
    expect(skipped).toMatchObject({ route: "small", attempt: 1 });

    clock += 60_001;
    largeDown = false;
    const recovered = await gateway.generateStructured(request());
    expect(large.calls).toBe(6);
    expect(recovered).toMatchObject({ route: "large", attempt: 1 });
  });

  it("skips a tier of the policy that has no client", async () => {
    const large = new FakeLLMClient("large-model");
    const policy = parseRoutePolicy("timeline=local>small>large");
    const router = new RouterLayer({ large }, policy, new CircuitBreaker(5, 60_000));
    expect(await new GatewayClient([router], large).generateStructured(request())).toMatchObject({ route: "large", attempt: 1 });
  });

  it("throws the last error when every tier failed", async () => {
    const large = failing("large-model", () => new AIProviderError("503", true));
    const small = failing("small-model", () => new AIOutputError("truncated"));
    const router = new RouterLayer({ large, small }, DEFAULT_POLICY, new CircuitBreaker(5, 60_000));
    await expect(new GatewayClient([router], large).generateStructured(request())).rejects.toBeInstanceOf(AIOutputError);
  });

  it("uses the large model only for an unknown task", async () => {
    const large = failing("large-model", () => new AIProviderError("503", true));
    const small = new FakeLLMClient("small-model");
    const router = new RouterLayer({ large, small }, DEFAULT_POLICY, new CircuitBreaker(5, 60_000));
    await expect(new GatewayClient([router], large).generateStructured(request("made_up"))).rejects.toBeInstanceOf(AIProviderError);
    expect(small.calls).toBe(0);
  });
});

describe("parseRoutePolicy", () => {
  it("overrides only the listed tasks and rejects typos", () => {
    const policy = parseRoutePolicy("timeline=small>large; memory_facts = small > large");
    expect(policy.timeline).toEqual(["small", "large"]);
    expect(policy.memory_facts).toEqual(["small", "large"]);
    expect(policy.case_question).toEqual(["large", "small"]);
    expect(() => parseRoutePolicy("timelines=small")).toThrow(/unknown task/);
    expect(() => parseRoutePolicy("timeline=tiny")).toThrow(/unknown tier/);
  });
});
