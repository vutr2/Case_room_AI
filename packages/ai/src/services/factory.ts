import { resolveAIConfig, type AIConfig } from "../config";
import { AIConfigurationError } from "../errors";
import { GatewayClient } from "../gateway/gateway-client";
import { DEFAULT_CACHE_TTL_MS, ExactCacheLayer, type CacheStore } from "../gateway/exact-cache";
import { MeteringLayer, type RecordSink } from "../gateway/metering";
import { CircuitBreaker, RouterLayer } from "../gateway/router";
import { parseRoutePolicy } from "../gateway/routes";
import { TracingLayer } from "../gateway/tracing";
import type { GatewayLayer } from "../gateway/types";
import type { LLMClient } from "../providers/llm-client";
import type { RagClient } from "../retrieval/remote/rag-client";
import { AnthropicLLMClient } from "../providers/anthropic";
import { NvidiaLLMClient } from "../providers/nvidia";
import { OpenAILLMClient } from "../providers/openai";
import { DemoCaseAIProvider } from "./demo";
import { LLMCaseAIProvider } from "./llm-provider";
import type { CaseAIProvider } from "./types";

/** What the app plugs into the gateway; every part is optional so scripts and tests can leave it out. */
export interface GatewayDeps {
  /** Where MeteringLayer writes one record per call (apps/web: recordAICall). No sink, no metering. */
  record?: RecordSink;
  /** Exact-cache storage (apps/web: prismaCacheStore). No store, no cache. */
  cache?: CacheStore;
}

/**
 * Build the configured CaseAIProvider. `rag` (from getRagClient()) lets the LLM providers ask the
 * retrieval service for passages; null keeps the local BM25 only. The demo provider ignores it.
 * `gateway` gives the layers their storage (metering sink, cache store).
 */
export function createCaseAIProvider(config: AIConfig = resolveAIConfig(), rag: RagClient | null = null, gateway: GatewayDeps = {}): CaseAIProvider {
  switch (config.provider) {
    case "anthropic":
    case "openai":
    case "nvidia":
      return new LLMCaseAIProvider(buildGateway(config, gateway), rag, {
        semanticCache: config.semanticCache ?? false,
        overreachCheck: config.overreachCheck ?? true,
        allowedUrlHosts: new Set(config.allowedUrlHosts ?? []),
      });
    case "demo":
      return new DemoCaseAIProvider({ simulatedLatencyMs: config.demo.simulatedLatencyMs });
  }
}

/** The configured provider's main ("large") client. */
export function createLargeClient(config: AIConfig): LLMClient {
  return createClient(config, "large")!;
}

/** The provider's "small" client (same provider, *_SMALL_MODEL), or undefined when no small model is set. */
export function createSmallClient(config: AIConfig): LLMClient | undefined {
  return createClient(config, "small");
}

/** The client of `tier` for the configured provider; undefined for a small tier that is not configured. */
function createClient(config: AIConfig, tier: "large" | "small"): LLMClient | undefined {
  switch (config.provider) {
    case "anthropic": {
      const model = tier === "large" ? config.anthropic.model : config.anthropic.smallModel;
      return model ? new AnthropicLLMClient({ apiKey: config.anthropic.apiKey, model, effort: config.anthropic.effort }) : undefined;
    }
    case "openai": {
      const model = tier === "large" ? config.openai.model : config.openai.smallModel;
      return model ? new OpenAILLMClient({ apiKey: config.openai.apiKey, model }) : undefined;
    }
    case "nvidia": {
      const model = tier === "large" ? config.nvidia.model : config.nvidia.smallModel;
      return model ? new NvidiaLLMClient({ apiKey: config.nvidia.apiKey, model, baseURL: config.nvidia.baseURL }) : undefined;
    }
    case "demo":
      throw new AIConfigurationError("The demo provider has no LLM client");
  }
}

/** Every model call of the app goes through the gateway (Bài 19): `layers` in order, then `client`. */
export function wrapInGateway(client: LLMClient, layers: readonly GatewayLayer[] = []): GatewayClient {
  return new GatewayClient(layers, client);
}

/** Breaker settings (Bài 21): 5 failures in a row open a tier for one minute. */
const BREAKER_FAILURES = 5;
const BREAKER_COOLDOWN_MS = 60_000;

/**
 * The app's gateway for `config`, in this order: tracing, metering (when a sink is given), exact cache (when
 * a store is given), then the router
 * over the large and small clients (when a small model is configured; otherwise the large client
 * is called directly). The route policy comes from AI_ROUTING over DEFAULT_POLICY.
 */
export function buildGateway(config: AIConfig, deps: GatewayDeps = {}): GatewayClient {
  const large = createLargeClient(config);
  const small = createSmallClient(config);
  // Tracing outermost (a no-op without an OpenTelemetry SDK), then metering, so both see cache hits and fallbacks.
  const layers: GatewayLayer[] = [new TracingLayer()];
  if (deps.record) layers.push(new MeteringLayer(deps.record, large.providerId));
  if (deps.cache) layers.push(new ExactCacheLayer(deps.cache, DEFAULT_CACHE_TTL_MS, large.model));
  if (small) {
    const breaker = new CircuitBreaker(BREAKER_FAILURES, BREAKER_COOLDOWN_MS);
    layers.push(new RouterLayer({ large, small }, parseRoutePolicy(config.routing), breaker));
  }
  return wrapInGateway(large, layers);
}
