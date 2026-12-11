/**
 * @ccr/ai: provider-agnostic clinical AI layer.
 *
 *   providers/  low-level LLM clients (Anthropic, OpenAI, NVIDIA NIM) behind LLMClient
 *   context/    case record serialization + citation registry (source grounding)
 *   retrieval/  local/: in-process BM25 passage retrieval (used today)
 *               remote/: client for the retrieval service in services/rag (getRagClient; used when
 *                        RAG_SERVICE_URL and RAG_SERVICE_TOKEN are set, local BM25 otherwise)
 *   prompts/    system + task prompts
 *   memory/     shared patient memory merge logic
 *   services/   CaseAIProvider interface, LLM-backed and offline demo implementations
 *   gateway/    GatewayClient in front of every model call: tracing, metering, cache, routing
 */

export { resolveAIConfig, type AIConfig } from "./config";
export { AIError, AIConfigurationError, AIGuardError, AIOutputError, AIProviderError, AIRefusalError, toUserMessage, WITHHELD_ANSWER_MESSAGE } from "./errors";

export type { LLMClient, LLMUsage, ResponseBilling, StructuredRequest, StructuredResponse, PromptBlock, ReasoningEffort } from "./providers/llm-client";
export { DEFAULT_MAX_OUTPUT_TOKENS } from "./providers/llm-client";
export { AnthropicLLMClient, DEFAULT_ANTHROPIC_MODEL } from "./providers/anthropic";
export { OpenAILLMClient, DEFAULT_OPENAI_MODEL } from "./providers/openai";
export { NvidiaLLMClient, DEFAULT_NVIDIA_MODEL, DEFAULT_NVIDIA_BASE_URL } from "./providers/nvidia";

export { SourceRegistry, verifyQuote, normalizeForMatch } from "./context/source-registry";
export { numberInlineCitations } from "./context/citations";
export { formatCaseRecord, FULL_CONTEXT_CHAR_BUDGET, safe as neutralizeWrapperTags } from "./context/format-context";

export { BM25Index } from "./retrieval/local/bm25";
export { chunkDocument, retrievePassages } from "./retrieval/local/passages";
export { createRagClient, RagServiceError, type RagClient, type RagClientOptions, type RagDocumentRef } from "./retrieval/remote/rag-client";
export { getRagClient, DEFAULT_RAG_TIMEOUT_MS } from "./retrieval/remote/get-rag-client";
export {
  RAG_PASSAGE_KINDS,
  type RagIngestRequest,
  type RagIngestResponse,
  type RagPassage,
  type RagPassageKind,
  type RagRetrieveRequest,
  type RagRetrieveResponse,
} from "./retrieval/remote/contract";

export { mergeMemoryFacts, removeDocumentFromMemory, emptyMemoryFacts, type MemoryFacts } from "./memory/merge";

export type {
  AIProviderId,
  AIProviderInfo,
  AIRunResult,
  CaseAIProvider,
  CaseAnswer,
  CaseQuestion,
  CaseSummaryDraft,
  ExtractedTimelineEvent,
  MissingInformationItem,
  SuggestedTask,
} from "./services/types";
export { LLMCaseAIProvider } from "./services/llm-provider";
export { DemoCaseAIProvider } from "./services/demo";
export { buildGateway, createCaseAIProvider, createLargeClient, createSmallClient, wrapInGateway, type GatewayDeps } from "./services/factory";

export { GatewayClient } from "./gateway/gateway-client";
export { PassthroughLayer } from "./gateway/passthrough";
export { TASK_NAMES, isTaskName, type TaskName, type RequestScope, type GatewayLayer, type Next } from "./gateway/types";
export { PRICES, priceFor, type Price } from "./gateway/pricing";
export { MeteringLayer, estimateCostUsd, type AICallRecord, type RecordSink } from "./gateway/metering";
export { CircuitBreaker, RouterLayer, isFallbackable, type RoutedResponse } from "./gateway/router";
export { DEFAULT_POLICY, TIERS, isTier, parseRoutePolicy, type RoutePolicy, type Tier } from "./gateway/routes";
export { DEFAULT_CACHE_TTL_MS, ExactCacheLayer, exactCacheKey, isLowConfidence, type CacheStore } from "./gateway/exact-cache";
export { PROMPT_VERSION } from "./prompts/version";
export { computeRecordVersion, canonicalJson } from "./context/record-version";
export { TracingLayer } from "./gateway/tracing";
export { hasInvisible, scanForInjection, stripInvisible, type InjectionFinding } from "./guards/input";
export { assessClinicalOverreach, documentedTreatmentFacts, findForeignIdentifiers, leaksPrompt, OverreachVerdict, PROMPT_LEAK_MIN_CHARS, stripUrls } from "./guards/output";

export * from "./agents/tumor-board";
