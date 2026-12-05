import type { LLMClient, StructuredRequest, StructuredResponse } from "../providers/llm-client";
import type { GatewayLayer, Next } from "./types";

/**
 * A layer that sends the request straight to one client and never calls `next` (Bài 19).
 *
 * It is the simplest "last layer": the router of Bài 21 replaces it with a choice between
 * several clients. Useful in tests and to pin a gateway to a single model.
 */
export class PassthroughLayer implements GatewayLayer {
  readonly name = "passthrough";

  /** `client` answers every request that reaches this layer. */
  constructor(private readonly client: LLMClient) {}

  /** Ask the client directly; the layers below (if any) are skipped. */
  handle<T>(request: StructuredRequest<T>, _next: Next): Promise<StructuredResponse<T>> {
    return this.client.generateStructured(request);
  }
}
