import { createRagClient, type RagClient } from "./rag-client";

/** Default time the app waits for the retrieval service before answering without it. */
export const DEFAULT_RAG_TIMEOUT_MS = 4_000;

let cached: { configKey: string; client: RagClient } | null = null;

/**
 * The retrieval service client configured by environment variables, or null when the feature is off.
 *
 * Reads RAG_SERVICE_URL, RAG_SERVICE_TOKEN and RAG_SERVICE_TIMEOUT_MS (default 4000). Without the URL
 * or the token it returns null and the app keeps its local BM25, exactly as before. The client is
 * created once per configuration and reused. `env` exists so tests can pass a fake environment
 * instead of changing process.env.
 *
 * Server-side only: the token must never get a NEXT_PUBLIC_ prefix.
 */
export function getRagClient(env: NodeJS.ProcessEnv = process.env): RagClient | null {
  const baseUrl = env.RAG_SERVICE_URL?.trim();
  const token = env.RAG_SERVICE_TOKEN?.trim();
  if (!baseUrl || !token) return null;
  const parsedTimeout = Number(env.RAG_SERVICE_TIMEOUT_MS);
  const timeoutMs = Number.isFinite(parsedTimeout) && parsedTimeout > 0 ? parsedTimeout : DEFAULT_RAG_TIMEOUT_MS;

  const configKey = `${baseUrl}\n${token}\n${timeoutMs}`;
  if (cached?.configKey !== configKey) {
    cached = { configKey, client: createRagClient({ baseUrl, token, timeoutMs }) };
  }
  return cached.client;
}
