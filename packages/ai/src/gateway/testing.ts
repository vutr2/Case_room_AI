import type { LLMClient, StructuredRequest, StructuredResponse, LLMUsage } from "../providers/llm-client";

/**
 * Test helpers for the gateway layers. Not exported from the package: tests only.
 */

/** What the fake client does for call number `call` (1-based): a response's data and usage, or an error to throw. */
export type FakeOutcome = { data: unknown; usage?: LLMUsage; model?: string } | Error;

/** An LLMClient that records every request it receives and answers from a script. */
export class FakeLLMClient implements LLMClient {
  readonly providerId: LLMClient["providerId"];
  readonly model: string;
  readonly requests: StructuredRequest<unknown>[] = [];

  /** `respond` picks the outcome of each call; the default answers { ok: true } with 10 input and 5 output tokens. */
  constructor(
    model = "fake-large",
    private readonly respond: (call: number, request: StructuredRequest<unknown>) => FakeOutcome = () => ({
      data: { ok: true },
      usage: { inputTokens: 10, outputTokens: 5 },
    }),
    providerId: LLMClient["providerId"] = "anthropic",
  ) {
    this.model = model;
    this.providerId = providerId;
  }

  /** How many requests reached this client. */
  get calls(): number {
    return this.requests.length;
  }

  /** Record the request, then return or throw the scripted outcome. */
  async generateStructured<T>(request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
    this.requests.push(request as StructuredRequest<unknown>);
    const outcome = this.respond(this.requests.length, request as StructuredRequest<unknown>);
    if (outcome instanceof Error) throw outcome;
    return { data: outcome.data as T, model: outcome.model ?? this.model, ...(outcome.usage ? { usage: outcome.usage } : {}) };
  }
}
