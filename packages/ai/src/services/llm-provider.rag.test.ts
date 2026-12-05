import { describe, expect, it } from "vitest";
import { SourceRegistry } from "../context/source-registry";
import { numberInlineCitations } from "../context/citations";
import type { LLMClient, StructuredRequest, StructuredResponse } from "../providers/llm-client";
import type { RagCacheHit, RagCacheLookup, RagCacheStore, RagPassage, RagRetrieveRequest } from "../retrieval/remote/contract";
import { getRagClient } from "../retrieval/remote/get-rag-client";
import { RagServiceError, type RagClient } from "../retrieval/remote/rag-client";
import { syntheticCase } from "../test/fixtures";
import { createCaseAIProvider } from "./factory";
import { LLMCaseAIProvider } from "./llm-provider";

/** A model that returns one canned answer and keeps every request, to read the prompt it was given. */
class FakeLLM implements LLMClient {
  readonly providerId = "anthropic" as const;
  readonly model = "fake-model";
  readonly requests: Array<StructuredRequest<unknown>> = [];
  constructor(private readonly answer: unknown) {}
  async generateStructured<T>(request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
    this.requests.push(request as StructuredRequest<unknown>);
    return { data: request.schema.parse(this.answer), model: this.model };
  }
  /** Every context block of the last request, joined: the text the model saw. */
  prompt(): string {
    return this.requests.at(-1)?.context.map((block) => block.text).join("\n") ?? "";
  }
}

/**
 * A retrieval service stand-in: answers with fixed passages, or fails, and records each request.
 * Its semantic cache matches the exact scope and question text (the real one compares vectors).
 */
class FakeRag implements RagClient {
  readonly requests: RagRetrieveRequest[] = [];
  readonly cache = new Map<string, unknown>();
  readonly cacheCalls: string[] = [];
  cacheDown = false;
  constructor(private readonly passages: RagPassage[] | Error) {}
  /** The cache key of a request: every scope field and the question. */
  private static key(request: RagCacheLookup): string {
    return [request.organizationId, request.caseRoomId, request.recordVersion, request.promptVersion, request.model, request.question].join("|");
  }
  async cacheLookup(request: RagCacheLookup): Promise<RagCacheHit> {
    this.cacheCalls.push("lookup");
    if (this.cacheDown) throw new RagServiceError("down");
    const answer = this.cache.get(FakeRag.key(request));
    return answer ? { hit: true, similarity: 1, answer } : { hit: false };
  }
  async cacheStore(request: RagCacheStore): Promise<void> {
    this.cacheCalls.push("store");
    this.cache.set(FakeRag.key(request), request.answer);
  }
  async ingest(): Promise<never> {
    throw new Error("not used");
  }
  async deleteDocument(): Promise<void> {}
  async retrieve(request: RagRetrieveRequest) {
    this.requests.push(request);
    if (this.passages instanceof Error) throw this.passages;
    return { passages: this.passages };
  }
}

const GUIDELINE: RagPassage = {
  kind: "guideline",
  sourceId: "gl-pancreas-ct-protocol",
  title: "Pancreas-protocol CT (synthetic summary)",
  text: "Pancreas-protocol CT uses thin-section images in at least 2 complementary phases.",
  score: 0.82,
  date: "2026-11-29",
  reference: "CaseRoom synthetic guideline, v1 (2026)",
};

const ANSWER_CITING_G1 = {
  answer: "The CT shows SMV contact [D1]. Guidance asks for at least 2 contrast phases [G1].",
  citations: [
    { sourceKey: "D1", quote: "greater than 180 degrees SMV contact" },
    { sourceKey: "G1", quote: "in at least 2 complementary phases" },
  ],
  confidence: "high",
  limitations: "",
};

describe("answerCaseQuestion with the retrieval service", () => {
  it("asks only for guidelines and literature when the whole case fits in the prompt", async () => {
    const rag = new FakeRag([GUIDELINE]);
    await new LLMCaseAIProvider(new FakeLLM(ANSWER_CITING_G1), rag).answerCaseQuestion(syntheticCase(), { text: "CT protocol?", requester: null });
    expect(rag.requests).toEqual([
      { organizationId: "org1", caseRoomId: "c1", query: "CT protocol?", limit: 12, kinds: ["guideline", "literature"] },
    ]);
  });

  it("prints guideline passages in their own block and cites them as G# with their reference", async () => {
    const llm = new FakeLLM(ANSWER_CITING_G1);
    const { output } = await new LLMCaseAIProvider(llm, new FakeRag([GUIDELINE])).answerCaseQuestion(syntheticCase(), {
      text: "CT protocol?",
      requester: null,
    });
    expect(llm.prompt()).toContain("<reference_knowledge>");
    expect(llm.prompt()).toContain('<passage key="G1" kind="guideline"');
    const guideline = output.sources.find((source) => source.kind === "guideline");
    expect(guideline).toMatchObject({ label: GUIDELINE.title, reference: GUIDELINE.reference, verified: true });
    expect(output.answer).toBe("The CT shows SMV contact [1]. Guidance asks for at least 2 contrast phases [2].");
  });

  it("answers through local retrieval when the service throws", async () => {
    // Handout Bài 16, provider unit test: a failing RagClient never breaks the answer.
    const llm = new FakeLLM({ ...ANSWER_CITING_G1, answer: "The CT shows SMV contact [D1].", citations: [] });
    const rag = new FakeRag(new RagServiceError("RAG service unreachable", undefined));
    const { output } = await new LLMCaseAIProvider(llm, rag).answerCaseQuestion(syntheticCase(), { text: "CT?", requester: null });
    expect(output.answer).toBe("The CT shows SMV contact [1].");
    expect(llm.prompt()).not.toContain("<reference_knowledge>");
    expect(rag.requests).toHaveLength(1);
  });

  it("works exactly as before without a client", async () => {
    const llm = new FakeLLM({ ...ANSWER_CITING_G1, answer: "SMV contact [D1].", citations: [] });
    const { output } = await new LLMCaseAIProvider(llm).answerCaseQuestion(syntheticCase(), { text: "CT?", requester: null });
    expect(output.sources.map((s) => s.id)).toEqual(["doc-ct"]);
    expect(llm.prompt()).not.toContain("reference_knowledge");
  });

  it("asks for case documents too, and uses the service's passages, when the case is too large", async () => {
    const ctx = syntheticCase();
    ctx.documents[0] = { ...ctx.documents[0]!, text: `${ctx.documents[0]!.text}\n${"Filler line about nothing. ".repeat(7000)}` };
    const remoteDocument: RagPassage = {
      kind: "document",
      sourceId: "doc-ct",
      title: "CT abdomen",
      text: "Vascular involvement: greater than 180 degrees SMV contact.",
      score: 0.9,
      date: "2026-09-01",
      part: 2,
      parts: 9,
    };
    const llm = new FakeLLM({ ...ANSWER_CITING_G1, citations: [] });
    const rag = new FakeRag([remoteDocument, GUIDELINE]);
    await new LLMCaseAIProvider(llm, rag).answerCaseQuestion(ctx, { text: "SMV contact?", requester: null });
    expect(rag.requests[0]?.kinds).toEqual(["document", "guideline", "literature"]);
    expect(llm.prompt()).toContain('<passage key="D1" part="2/9"');
  });

  it("is wired by the factory", async () => {
    const rag = new FakeRag([]);
    const provider = createCaseAIProvider({ provider: "demo", demo: { simulatedLatencyMs: 0 } } as never, rag);
    expect(provider.info.isDemo).toBe(true);
  });
});

describe("SourceRegistry.registerPassage", () => {
  it("gives G# and L# keys in order, the same key to the same source, and D# to case documents", () => {
    const registry = new SourceRegistry(syntheticCase());
    const literature: RagPassage = { ...GUIDELINE, kind: "literature", sourceId: "lit-1", title: "A trial", reference: "Doe 2024" };
    expect(registry.registerPassage(GUIDELINE)).toBe("G1");
    expect(registry.registerPassage(literature)).toBe("L1");
    expect(registry.registerPassage({ ...GUIDELINE, text: "Another passage of the same guideline." })).toBe("G1");
    expect(registry.registerPassage({ ...GUIDELINE, sourceId: "gl-other" })).toBe("G2");
    expect(registry.registerPassage({ ...GUIDELINE, kind: "document", sourceId: "doc-ct" })).toBe("D1");
  });

  it("verifies a quote from any passage of a source that sent several", () => {
    const registry = new SourceRegistry(syntheticCase());
    registry.registerPassage(GUIDELINE);
    registry.registerPassage({ ...GUIDELINE, text: "Report the degrees of contact with the SMA." });
    const { sources } = registry.resolve([{ sourceKey: "g1", quote: "the degrees of contact with the SMA" }]);
    expect(sources[0]?.verified).toBe(true);
  });

  it("turns inline [G1] and [L1] into numbered markers", () => {
    const registry = new SourceRegistry(syntheticCase());
    registry.registerPassage(GUIDELINE);
    const result = numberInlineCitations("Two phases are needed [G1]. Unknown [L9].", registry, []);
    expect(result.text).toBe("Two phases are needed [1]. Unknown.");
    expect(result.sources[0]?.kind).toBe("guideline");
    expect(result.dropped).toBe(1);
  });
});

describe("getRagClient", () => {
  it("is off without a URL or a token", () => {
    expect(getRagClient({})).toBeNull();
    expect(getRagClient({ RAG_SERVICE_URL: "http://localhost:8000" })).toBeNull();
    expect(getRagClient({ RAG_SERVICE_TOKEN: "t" })).toBeNull();
  });

  it("creates the client once per configuration", () => {
    const env = { RAG_SERVICE_URL: "http://localhost:8000", RAG_SERVICE_TOKEN: "token-a" };
    const first = getRagClient(env);
    expect(first).not.toBeNull();
    expect(getRagClient({ ...env })).toBe(first);
    expect(getRagClient({ ...env, RAG_SERVICE_TOKEN: "token-b" })).not.toBe(first);
  });
});

describe("answerCaseQuestion with the semantic cache (Bài 22)", () => {
  const question = { text: "CT protocol?", requester: null };

  it("is never called when SEMANTIC_CACHE is off (the default)", async () => {
    const rag = new FakeRag([GUIDELINE]);
    await new LLMCaseAIProvider(new FakeLLM(ANSWER_CITING_G1), rag).answerCaseQuestion(syntheticCase(), question);
    expect(rag.cacheCalls).toEqual([]);
  });

  it("stores a well-cited answer, then serves the same question from the cache without calling the model", async () => {
    const rag = new FakeRag([GUIDELINE]);
    const llm = new FakeLLM(ANSWER_CITING_G1);
    const provider = new LLMCaseAIProvider(llm, rag, { semanticCache: true });
    const first = await provider.answerCaseQuestion(syntheticCase(), question);
    const second = await provider.answerCaseQuestion(syntheticCase(), question);
    expect(llm.requests).toHaveLength(1);
    expect(rag.cacheCalls).toEqual(["lookup", "store", "lookup"]);
    expect(first.output.fromCache).toBeUndefined();
    expect(second.output).toMatchObject({ answer: first.output.answer, sources: first.output.sources, fromCache: true });
    expect(second.output.limitations).toMatch(/similar question/);
  });

  it("misses after anything in the record changes (new record version)", async () => {
    const rag = new FakeRag([GUIDELINE]);
    const llm = new FakeLLM(ANSWER_CITING_G1);
    const provider = new LLMCaseAIProvider(llm, rag, { semanticCache: true });
    await provider.answerCaseQuestion(syntheticCase(), question);
    const changed = syntheticCase();
    changed.messages.push({ id: "m-new", type: "USER", author: "Dr. A", authorSpecialty: null, content: "Repeat CT done.", createdAt: "2026-12-01T10:00:00Z" });
    await provider.answerCaseQuestion(changed, question);
    expect(llm.requests).toHaveLength(2);
  });

  it("does not store an answer without valid citations", async () => {
    const rag = new FakeRag([GUIDELINE]);
    const uncited = { ...ANSWER_CITING_G1, answer: "No citation here.", citations: [] };
    await new LLMCaseAIProvider(new FakeLLM(uncited), rag, { semanticCache: true }).answerCaseQuestion(syntheticCase(), question);
    expect(rag.cacheCalls).toEqual(["lookup"]);
  });

  it("treats a cache that is down as a miss and still answers", async () => {
    const rag = new FakeRag([GUIDELINE]);
    rag.cacheDown = true;
    const result = await new LLMCaseAIProvider(new FakeLLM(ANSWER_CITING_G1), rag, { semanticCache: true }).answerCaseQuestion(syntheticCase(), question);
    expect(result.output.sources.length).toBeGreaterThan(0);
  });
});
