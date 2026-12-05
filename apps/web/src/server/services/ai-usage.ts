import "server-only";
import type { AICallRecord } from "@ccr/ai";
import { prisma } from "@ccr/database";

/**
 * Store one metered model call (Handout 3, Bài 20). The gateway's MeteringLayer calls this
 * fire-and-forget: a failed write is logged there and never breaks the doctor's answer.
 * Only ids, counts, cost and latency are written: never a question, an excerpt or an answer.
 */
export async function recordAICall(record: AICallRecord): Promise<void> {
  await prisma.aICall.create({ data: toAICallRow(record) });
}

/** The AICall row for a record: usage spread into its four columns, unknown values as null. */
export function toAICallRow(record: AICallRecord) {
  return {
    organizationId: record.organizationId,
    caseRoomId: record.caseRoomId ?? null,
    aiRunId: record.aiRunId ?? null,
    task: record.task,
    provider: record.provider,
    model: record.model,
    route: record.route,
    attempt: record.attempt,
    status: record.status,
    errorKind: record.errorKind ?? null,
    inputTokens: record.usage?.inputTokens ?? null,
    outputTokens: record.usage?.outputTokens ?? null,
    cacheReadTokens: record.usage?.cacheReadTokens ?? null,
    cacheWriteTokens: record.usage?.cacheWriteTokens ?? null,
    costUsd: record.costUsd ?? null,
    latencyMs: Math.round(record.latencyMs),
  };
}
