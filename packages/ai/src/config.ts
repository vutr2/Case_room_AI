import { DEFAULT_ANTHROPIC_MODEL } from "./providers/anthropic";
import type { ReasoningEffort } from "./providers/llm-client";
import { DEFAULT_NVIDIA_MODEL } from "./providers/nvidia";
import { DEFAULT_OPENAI_MODEL } from "./providers/openai";
import type { AIProviderId } from "./services/types";

export interface AIConfig {
  provider: AIProviderId;
  /** `smallModel`: the cheaper "small" tier of the gateway router (Bài 21); unset means no small tier. */
  anthropic: { apiKey?: string; model: string; smallModel?: string; effort: ReasoningEffort };
  openai: { apiKey?: string; model: string; smallModel?: string };
  /** `baseURL` is set only for a self-hosted NIM; otherwise NVIDIA's hosted API is used. */
  nvidia: { apiKey?: string; model: string; smallModel?: string; baseURL?: string };
  demo: { simulatedLatencyMs: number };
  /**
   * AI_ROUTING: per-task overrides of the route policy, e.g. "timeline=small>large". Unset keeps
   * DEFAULT_POLICY (large first, small only as fallback). See packages/ai/src/gateway/routes.ts.
   */
  routing?: string;
  /** SEMANTIC_CACHE=on: reuse answers to close questions on the same record version (Bài 22). Off by default. */
  semanticCache?: boolean;
  /** AI_OVERREACH_CHECK (default on; "off" disables): classify each case answer for clinical overreach (Bài 26). */
  overreachCheck?: boolean;
  /** AI_ALLOWED_URL_HOSTS: comma-separated hosts whose links may stay in AI output; empty removes every link (Bài 26). */
  allowedUrlHosts?: string[];
}

type Env = Record<string, string | undefined>;

const EFFORTS: ReasoningEffort[] = ["low", "medium", "high"];

/**
 * Resolve which provider to use:
 *  1. AI_PROVIDER if set to anthropic | openai | nvidia | demo
 *  2. anthropic when ANTHROPIC_API_KEY is present
 *  3. openai when OPENAI_API_KEY is present
 *  4. nvidia when NVIDIA_API_KEY or NVIDIA_BASE_URL (a self-hosted NIM) is present
 *  5. the offline demo engine
 */
export function resolveAIConfig(env: Env = process.env): AIConfig {
  const explicit = env.AI_PROVIDER?.trim().toLowerCase();
  const anthropicKey = env.ANTHROPIC_API_KEY?.trim() || undefined;
  const openaiKey = env.OPENAI_API_KEY?.trim() || undefined;
  const nvidiaKey = env.NVIDIA_API_KEY?.trim() || undefined;
  const nvidiaBaseURL = env.NVIDIA_BASE_URL?.trim() || undefined;

  let provider: AIProviderId;
  if (explicit === "anthropic" || explicit === "openai" || explicit === "nvidia" || explicit === "demo") provider = explicit;
  else if (anthropicKey) provider = "anthropic";
  else if (openaiKey) provider = "openai";
  else if (nvidiaKey || nvidiaBaseURL) provider = "nvidia";
  else provider = "demo";

  const effort = env.ANTHROPIC_EFFORT?.trim().toLowerCase() as ReasoningEffort | undefined;

  return {
    provider,
    routing: env.AI_ROUTING?.trim() || undefined,
    semanticCache: env.SEMANTIC_CACHE?.trim().toLowerCase() === "on",
    overreachCheck: env.AI_OVERREACH_CHECK?.trim().toLowerCase() !== "off",
    allowedUrlHosts: (env.AI_ALLOWED_URL_HOSTS ?? "")
      .split(",")
      .map((host) => host.trim().toLowerCase())
      .filter(Boolean),
    anthropic: {
      apiKey: anthropicKey,
      model: env.ANTHROPIC_MODEL?.trim() || DEFAULT_ANTHROPIC_MODEL,
      smallModel: env.ANTHROPIC_SMALL_MODEL?.trim() || undefined,
      effort: effort && EFFORTS.includes(effort) ? effort : "medium",
    },
    openai: {
      apiKey: openaiKey,
      model: env.OPENAI_MODEL?.trim() || DEFAULT_OPENAI_MODEL,
      smallModel: env.OPENAI_SMALL_MODEL?.trim() || undefined,
    },
    nvidia: {
      apiKey: nvidiaKey,
      model: env.NVIDIA_MODEL?.trim() || DEFAULT_NVIDIA_MODEL,
      smallModel: env.NVIDIA_SMALL_MODEL?.trim() || undefined,
      baseURL: nvidiaBaseURL,
    },
    demo: {
      simulatedLatencyMs: Number.parseInt(env.DEMO_AI_LATENCY_MS ?? "", 10) || 900,
    },
  };
}
