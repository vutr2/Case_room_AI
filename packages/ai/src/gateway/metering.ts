import { AIError } from "../errors";
import type { LLMUsage, StructuredRequest, StructuredResponse } from "../providers/llm-client";
import { priceFor, type Price } from "./pricing";
import type { GatewayLayer, Next } from "./types";

/**
 * Metering layer (Handout 3, Bài 20): every call through the gateway becomes one AICallRecord,
 * whether it succeeded, failed, hit the cache or fell back. The record holds ids and numbers only.
 */

/** One measured call, written to the AICall table by apps/web (recordAICall). */
export interface AICallRecord {
  organizationId: string;
  caseRoomId?: string;
  aiRunId?: string;
  task: string;
  provider: string;
  model: string;
  route: string;
  attempt: number;
  status: "ok" | "error" | "cache_hit";
  errorKind?: string;
  usage?: LLMUsage;
  /** USD; undefined when the model has no price (never guessed, never 0). */
  costUsd?: number;
  latencyMs: number;
}

/** Where records go. Called fire-and-forget: its failure never reaches the user. */
export type RecordSink = (record: AICallRecord) => Promise<void>;

/**
 * Cost of one call in USD: uncached input, output, cache reads and cache writes, each at its own
 * rate (USD per million tokens). A missing count is 0.
 */
export function estimateCostUsd(usage: LLMUsage, price: Price): number {
  return (
    ((usage.inputTokens ?? 0) * price.input +
      (usage.outputTokens ?? 0) * price.output +
      (usage.cacheReadTokens ?? 0) * price.cacheRead +
      (usage.cacheWriteTokens ?? 0) * price.cacheWrite) /
    1e6
  );
}

/** Models already warned about (no price), so the log says it once per process, not per call. */
const warnedModels = new Set<string>();

/** Cost of `usage` on `model`, or undefined (with one warning per model) when the model has no price. */
function costFor(model: string, usage: LLMUsage | undefined): number | undefined {
  const price = priceFor(model);
  if (!price) {
    if (!warnedModels.has(model)) {
      warnedModels.add(model);
      console.warn("[gateway] no price for model, cost recorded as unknown", { model });
    }
    return undefined;
  }
  return usage ? estimateCostUsd(usage, price) : 0;
}

export class MeteringLayer implements GatewayLayer {
  readonly name = "metering";

  /**
   * `sink` stores the records; `provider` is the provider id written on each record ("anthropic",
   * "openai", "nvidia"); `now` is the clock (tests pass a fake one).
   */
  constructor(
    private readonly sink: RecordSink,
    private readonly provider: string,
    private readonly now: () => number = Date.now,
  ) {}

  /**
   * Time the call, then record it. Success: model, usage, cost, route and attempt from the
   * response (the router and the cache set them; "large" and 1 otherwise). Failure: the billing
   * the error carries, if any (a rejected response was still paid), and the error class name;
   * the error is ALWAYS thrown again: this layer measures, it never swallows.
   */
  async handle<T>(request: StructuredRequest<T>, next: Next): Promise<StructuredResponse<T>> {
    const started = this.now();
    const base = this.base(request);
    let response: StructuredResponse<T>;
    try {
      response = await next(request);
    } catch (error) {
      const billing = error instanceof AIError ? error.billing : undefined;
      this.emit({
        ...base,
        model: billing?.model ?? "unknown",
        route: "large",
        attempt: 1,
        status: "error",
        errorKind: error instanceof Error ? error.name : "UnknownError",
        ...(billing ? { usage: billing.usage } : {}),
        ...(billing ? optionalCost(costFor(billing.model, billing.usage)) : {}),
        latencyMs: this.now() - started,
      });
      throw error;
    }
    const cacheHit = response.route === "cache";
    this.emit({
      ...base,
      model: response.model,
      route: response.route ?? "large",
      attempt: response.attempt ?? 1,
      status: cacheHit ? "cache_hit" : "ok",
      ...(response.usage ? { usage: response.usage } : {}),
      ...(cacheHit ? { costUsd: 0 } : optionalCost(costFor(response.model, response.usage))),
      latencyMs: this.now() - started,
    });
    return response;
  }

  /** The scope and task part of a record; a request without scope is recorded as organization "unknown", with a warning. */
  private base(request: StructuredRequest<unknown>): Pick<AICallRecord, "organizationId" | "caseRoomId" | "aiRunId" | "task" | "provider"> {
    const scope = request.scope;
    if (!scope) console.warn("[gateway] request without scope, recorded as organization unknown", { task: request.task });
    return {
      organizationId: scope?.organizationId ?? "unknown",
      ...(scope?.caseRoomId ? { caseRoomId: scope.caseRoomId } : {}),
      ...(scope?.aiRunId ? { aiRunId: scope.aiRunId } : {}),
      task: request.task,
      provider: this.provider,
    };
  }

  /** Hand the record to the sink without waiting; a failing sink (sync or async) is only logged. */
  private emit(record: AICallRecord): void {
    try {
      this.sink(record).catch((error: unknown) => logSinkError(record, error));
    } catch (error) {
      logSinkError(record, error);
    }
  }
}

/** `{ costUsd }` when the cost is known, `{}` otherwise (exactOptionalPropertyTypes-safe). */
function optionalCost(costUsd: number | undefined): { costUsd?: number } {
  return costUsd === undefined ? {} : { costUsd };
}

/** Log a failed write: ids only, never the request. */
function logSinkError(record: AICallRecord, error: unknown): void {
  console.error("[gateway] could not record AI call", {
    task: record.task,
    organizationId: record.organizationId,
    error: error instanceof Error ? error.message : String(error),
  });
}
