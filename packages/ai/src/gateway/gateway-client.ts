import type { LLMClient, StructuredRequest, StructuredResponse } from "../providers/llm-client";
import type { GatewayLayer } from "./types";

/**
 * The one LLM client the app uses (Handout 3, Bài 19). It implements LLMClient itself, so
 * LLMCaseAIProvider does not change: the provider calls generateStructured as before and the
 * request goes through every layer, in order, down to the terminal client.
 *
 * Final order (Bài 24): tracing → metering → exact cache → router. Tracing and metering sit
 * outside the cache so a cache hit (cost 0) and a fallback are measured like any other call.
 */
export class GatewayClient implements LLMClient {
  readonly providerId: LLMClient["providerId"];
  readonly model: string;

  /**
   * `layers` run in array order; `terminal` is the client called when the last layer calls next
   * (the large model). Its providerId and model are the ones the UI shows.
   */
  constructor(
    private readonly layers: readonly GatewayLayer[],
    private readonly terminal: LLMClient,
  ) {
    this.providerId = terminal.providerId;
    this.model = terminal.model;
  }

  /** Run the request through layer 0, whose `next` runs layer 1, and so on down to the terminal client. */
  generateStructured<T>(request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
    return this.dispatch(0, request);
  }

  /** Call layer `index` with a `next` bound to layer index + 1; past the last layer, call the terminal. */
  private dispatch<T>(index: number, request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
    const layer = this.layers[index];
    if (!layer) return this.terminal.generateStructured(request);
    return layer.handle(request, (next) => this.dispatch(index + 1, next));
  }
}
