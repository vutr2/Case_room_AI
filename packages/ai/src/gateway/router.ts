import { AIOutputError, AIProviderError, AIRefusalError } from "../errors";
import type { LLMClient, StructuredRequest, StructuredResponse } from "../providers/llm-client";
import type { RoutePolicy, Tier } from "./routes";
import { isTaskName, type GatewayLayer, type Next } from "./types";

/**
 * Cost routing and fallback (Handout 3, Bài 21). The router is the LAST layer: it never calls
 * `next`, it calls the client of each tier itself, in the order of the task's policy.
 */

export interface RoutedResponse<T> extends StructuredResponse<T> {
  route: Tier;
  attempt: number;
}

/**
 * Whether another tier may try after this error.
 * - AIProviderError (timeout, 5xx, 429): yes, another model may be up.
 * - AIOutputError (invalid JSON, truncated): yes, another model may manage.
 * - AIRefusalError: NO. Retrying a safety refusal on another model is "model shopping"; the
 *   refusal goes back to the user.
 * - anything else (a programming error): no.
 */
export function isFallbackable(error: unknown): boolean {
  if (error instanceof AIRefusalError) return false;
  return error instanceof AIProviderError || error instanceof AIOutputError;
}

/**
 * Per-tier circuit breaker. Counts CONSECUTIVE failures of each tier; at `failureThreshold` the
 * tier is open (skipped) for `cooldownMs`. After the cooldown requests may try it again: a success
 * resets the count, a failure opens it again at once (the count is still above the threshold).
 *
 * State lives in this process's memory: with several replicas each one has its own breaker, so a
 * failing tier is tried up to failureThreshold times per replica (see the README).
 */
export class CircuitBreaker {
  private readonly failures = new Map<Tier, number>();
  private readonly openedAt = new Map<Tier, number>();

  /** Suggested: 5 failures, 60 000 ms. `now` is the clock (tests pass a fake one). */
  constructor(
    private readonly failureThreshold: number,
    private readonly cooldownMs: number,
    private readonly now: () => number = Date.now,
  ) {}

  /** True while the tier has failed failureThreshold times in a row and its cooldown is not over. */
  isOpen(tier: Tier): boolean {
    if ((this.failures.get(tier) ?? 0) < this.failureThreshold) return false;
    return this.now() - (this.openedAt.get(tier) ?? 0) < this.cooldownMs;
  }

  /** The tier answered: forget its failures. */
  recordSuccess(tier: Tier): void {
    this.failures.delete(tier);
    this.openedAt.delete(tier);
  }

  /** One more failure in a row; at the threshold (or above, after a failed trial) the cooldown restarts. */
  recordFailure(tier: Tier): void {
    const failures = (this.failures.get(tier) ?? 0) + 1;
    this.failures.set(tier, failures);
    if (failures >= this.failureThreshold) this.openedAt.set(tier, this.now());
  }
}

export class RouterLayer implements GatewayLayer {
  readonly name = "router";

  /** `clients` per tier (a tier without a client is skipped); `policy` per task; one shared breaker. */
  constructor(
    private readonly clients: Readonly<Partial<Record<Tier, LLMClient>>>,
    private readonly policy: RoutePolicy,
    private readonly breaker: CircuitBreaker,
  ) {}

  /**
   * Try the task's tiers in order, skipping those without a client or with an open breaker.
   * Success: record it and return the response with its route and attempt. A fallbackable error:
   * record the failure and try the next tier. Any other error is thrown at once. When every tier
   * failed, the last error is thrown; when none could be tried, a retryable AIProviderError.
   */
  async handle<T>(request: StructuredRequest<T>, _next: Next): Promise<RoutedResponse<T>> {
    const chain = this.chainFor(request.task);
    let attempt = 0;
    let lastError: unknown;
    for (const tier of chain) {
      const client = this.clients[tier];
      if (!client || this.breaker.isOpen(tier)) continue;
      attempt += 1;
      try {
        const response = await client.generateStructured(request);
        this.breaker.recordSuccess(tier);
        return { ...response, route: tier, attempt };
      } catch (error) {
        if (!isFallbackable(error)) throw error;
        this.breaker.recordFailure(tier);
        lastError = error;
        console.warn("[gateway] tier failed, trying the next one", { task: request.task, tier, attempt, error: error instanceof Error ? error.name : "unknown" });
      }
    }
    if (lastError !== undefined) throw lastError;
    throw new AIProviderError(`No model tier available for task ${request.task}`, true);
  }

  /** The policy chain of the task; an unknown task uses the large model only, with a warning. */
  private chainFor(task: string): readonly Tier[] {
    if (isTaskName(task)) return this.policy[task];
    console.warn("[gateway] unknown task, using the large model only", { task });
    return ["large"];
  }
}
