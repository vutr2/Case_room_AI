import { describe, expect, it } from "vitest";
import { z } from "zod";
import type { StructuredRequest, StructuredResponse } from "../providers/llm-client";
import { ExactCacheLayer, exactCacheKey, type CacheStore } from "./exact-cache";
import { GatewayClient } from "./gateway-client";
import { MeteringLayer, type AICallRecord } from "./metering";
import { FakeLLMClient } from "./testing";

/** Exact cache (Handout 3, Bài 22). */

const schema = z.object({ facts: z.array(z.string()), confidence: z.enum(["high", "low"]).optional() });
type Out = z.infer<typeof schema>;

/** A memory_facts request for `org` with context `text`. */
function request(text = "Pathology: HER2 3+.", org = "org1", task = "memory_facts"): StructuredRequest<Out> {
  return { task, system: "rules", context: [{ text }], prompt: "extract", schema, schemaName: "memory_facts", scope: { organizationId: org } };
}

/** An in-memory CacheStore keyed by organization and key, counting writes. */
class MemoryStore implements CacheStore {
  readonly entries = new Map<string, StructuredResponse<unknown>>();
  writes = 0;

  /** The entry of (organization, key), or null. */
  async get(key: string, organizationId: string): Promise<StructuredResponse<unknown> | null> {
    return this.entries.get(`${organizationId}/${key}`) ?? null;
  }

  /** Store the entry (the TTL is ignored here). */
  async set(key: string, organizationId: string, _task: string, value: StructuredResponse<unknown>): Promise<void> {
    this.writes += 1;
    this.entries.set(`${organizationId}/${key}`, value);
  }
}

const TTL = { memory_facts: 60_000 };

describe("exactCacheKey", () => {
  it("changes with one character of the context, and with the model or prompt version", () => {
    const base = exactCacheKey(request("Pathology: HER2 3+.") as StructuredRequest<unknown>, "m", "p1");
    expect(exactCacheKey(request("Pathology: HER2 2+.") as StructuredRequest<unknown>, "m", "p1")).not.toBe(base);
    expect(exactCacheKey(request() as StructuredRequest<unknown>, "m2", "p1")).not.toBe(base);
    expect(exactCacheKey(request() as StructuredRequest<unknown>, "m", "p2")).not.toBe(base);
    expect(exactCacheKey(request() as StructuredRequest<unknown>, "m", "p1")).toBe(base);
  });

  it("does not let text move between blocks unnoticed", () => {
    const one = { ...request(), context: [{ text: "ab" }, { text: "c" }] } as StructuredRequest<unknown>;
    const two = { ...request(), context: [{ text: "a" }, { text: "bc" }] } as StructuredRequest<unknown>;
    expect(exactCacheKey(one, "m", "p1")).not.toBe(exactCacheKey(two, "m", "p1"));
  });
});

describe("ExactCacheLayer", () => {
  it("answers the second identical request from the cache, at route cache and cost 0", async () => {
    const client = new FakeLLMClient("claude-opus-5-5", () => ({ data: { facts: ["HER2 3+"] }, usage: { inputTokens: 100, outputTokens: 20 } }));
    const records: AICallRecord[] = [];
    const gateway = new GatewayClient([new MeteringLayer(async (r) => void records.push(r), "anthropic"), new ExactCacheLayer(new MemoryStore(), TTL, "claude-opus-5-5")], client);
    await gateway.generateStructured(request());
    const second = await gateway.generateStructured(request());
    expect(client.calls).toBe(1);
    expect(second).toMatchObject({ data: { facts: ["HER2 3+"] }, route: "cache" });
    expect(records.map((r) => [r.status, r.costUsd])).toEqual([
      ["ok", expect.any(Number)],
      ["cache_hit", 0],
    ]);
  });

  it("never serves one organization's entry to another, even for identical content", async () => {
    const client = new FakeLLMClient();
    const gateway = new GatewayClient([new ExactCacheLayer(new MemoryStore(), TTL, "m")], client);
    await gateway.generateStructured(request("same", "org1"));
    await gateway.generateStructured(request("same", "org2"));
    expect(client.calls).toBe(2);
  });

  it("skips tasks without a TTL and requests without scope", async () => {
    const client = new FakeLLMClient();
    const store = new MemoryStore();
    const gateway = new GatewayClient([new ExactCacheLayer(store, TTL, "m")], client);
    await gateway.generateStructured(request("x", "org1", "case_question"));
    await gateway.generateStructured(request("x", "org1", "case_question"));
    const unscoped = { ...request() };
    delete unscoped.scope;
    await gateway.generateStructured(unscoped);
    await gateway.generateStructured(unscoped);
    expect(client.calls).toBe(4);
    expect(store.writes).toBe(0);
  });

  it("does not keep a low-confidence output or an error", async () => {
    let call = 0;
    const client = new FakeLLMClient("m", () => (++call === 1 ? new Error("boom") : { data: { facts: [], confidence: "low" } }));
    const store = new MemoryStore();
    const gateway = new GatewayClient([new ExactCacheLayer(store, TTL, "m")], client);
    await expect(gateway.generateStructured(request())).rejects.toThrow("boom");
    await gateway.generateStructured(request());
    expect(store.writes).toBe(0);
  });

  it("treats a failing store as a miss", async () => {
    const broken: CacheStore = {
      get: async () => {
        throw new Error("db down");
      },
      set: async () => {
        throw new Error("db down");
      },
    };
    const gateway = new GatewayClient([new ExactCacheLayer(broken, TTL, "m")], new FakeLLMClient("m", () => ({ data: { facts: ["a"] } })));
    expect((await gateway.generateStructured(request())).data).toEqual({ facts: ["a"] });
  });
});
