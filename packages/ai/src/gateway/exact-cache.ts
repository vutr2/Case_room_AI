import { createHash } from "node:crypto";
import { PROMPT_VERSION } from "../prompts/version";
import type { StructuredRequest, StructuredResponse } from "../providers/llm-client";
import type { GatewayLayer, Next } from "./types";

/**
 * Exact cache (Handout 3, Bài 22): the same task, model, prompt version and the same full content
 * sent to the model gives back the earlier result. Safe for every task, because nothing is
 * approximated: one different character anywhere is a different key.
 */

/** Separator between the parts of the key: U+0000 cannot appear in the text the app sends. */
const SEP = "\u0000";

/** Days in ms. */
const DAY_MS = 86_400_000;

/**
 * Suggested TTLs per task. Tasks read from one fixed document get 7 days; a task whose context
 * holds recent discussion or changing state is not cached (absent = 0 = never cached).
 */
export const DEFAULT_CACHE_TTL_MS: Readonly<Record<string, number>> = {
  memory_facts: 7 * DAY_MS,
  timeline: 7 * DAY_MS,
};

/**
 * sha256 of everything that decides the output: task, model, prompt version, schema name, system,
 * each context block, prompt, effort and output cap. The Zod schema itself cannot be hashed:
 * schemaName + promptVersion stand for it, which is why a schema change must bump PROMPT_VERSION.
 * The scope is NOT part of the key: the store keeps entries per organization instead.
 */
export function exactCacheKey(request: StructuredRequest<unknown>, model: string, promptVersion: string): string {
  const parts = [
    request.task,
    model,
    promptVersion,
    request.schemaName,
    request.system,
    String(request.context.length),
    ...request.context.map((block) => block.text),
    request.prompt,
    request.effort ?? "",
    String(request.maxOutputTokens ?? ""),
  ];
  return createHash("sha256").update(parts.join(SEP)).digest("hex");
}

/** Where cache entries live. Every read and write is per organization. */
export interface CacheStore {
  get(key: string, organizationId: string): Promise<StructuredResponse<unknown> | null>;
  set(key: string, organizationId: string, task: string, value: StructuredResponse<unknown>, ttlMs: number): Promise<void>;
}

/** True when the output says the model was not confident: such an answer is not kept. */
export function isLowConfidence(data: unknown): boolean {
  if (typeof data !== "object" || data === null || !("confidence" in data)) return false;
  const confidence = (data as { confidence: unknown }).confidence;
  return confidence === "low" || confidence === "insufficient";
}

export class ExactCacheLayer implements GatewayLayer {
  readonly name = "exact-cache";

  /**
   * `store` holds the entries; `ttlMs` per task (absent or 0: never cached); `model` is the
   * configured model the key is computed with; `promptVersion` defaults to PROMPT_VERSION.
   */
  constructor(
    private readonly store: CacheStore,
    private readonly ttlMs: Readonly<Record<string, number>>,
    private readonly model: string,
    private readonly promptVersion: string = PROMPT_VERSION,
  ) {}

  /**
   * No scope or no TTL for the task: straight to next. Otherwise look the key up in the
   * organization's entries; a hit comes back with route "cache" and empty usage (it cost nothing).
   * A miss calls next and stores the result, unless it is low confidence. Errors are never stored.
   * A failing store is treated as a miss and only logged: the cache must never break an answer.
   */
  async handle<T>(request: StructuredRequest<T>, next: Next): Promise<StructuredResponse<T>> {
    const ttl = this.ttlMs[request.task] ?? 0;
    const organizationId = request.scope?.organizationId;
    if (!organizationId || ttl <= 0) return next(request);

    const key = exactCacheKey(request as StructuredRequest<unknown>, this.model, this.promptVersion);
    const cached = await this.store.get(key, organizationId).catch((error: unknown) => logStoreError("get", request.task, error));
    if (cached) {
      // The cached data was validated by the schema when it was produced; parse again in case the
      // schema moved without a version bump (a mismatch is a miss, not a wrong answer).
      const parsed = request.schema.safeParse(cached.data);
      if (parsed.success) return { data: parsed.data, model: cached.model, usage: {}, route: "cache", attempt: 1 };
    }

    const response = await next(request);
    if (!isLowConfidence(response.data)) {
      const value: StructuredResponse<unknown> = { data: response.data, model: response.model };
      await this.store.set(key, organizationId, request.task, value, ttl).catch((error: unknown) => logStoreError("set", request.task, error));
    }
    return response;
  }
}

/** Log a cache store failure (task and message only) and carry on as a miss. */
function logStoreError(operation: string, task: string, error: unknown): null {
  console.warn(`[gateway] cache ${operation} failed, treated as a miss`, { task, error: error instanceof Error ? error.message : String(error) });
  return null;
}
