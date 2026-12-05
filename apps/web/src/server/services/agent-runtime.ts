import "server-only";
import {
  buildGateway,
  buildTumorBoardAgent,
  DEFAULT_LIMITS,
  getRagClient,
  resolveAIConfig,
  type AgentEvent,
  type AgentLimits,
  type BaseCheckpointSaver,
  type CaseAIProvider,
  type CreateTasksInput,
  type LLMClient,
  type RagClient,
  type TumorBoardAgent,
} from "@ccr/ai";
import { createCheckpointer } from "@ccr/ai/checkpointer";
import { Prisma, prisma } from "@ccr/database";
import { ValidationError } from "../errors";
import { realtime } from "../realtime/bus";
import { buildCaseContext, getAIProvider } from "./ai";
import { recordAICall } from "./ai-usage";
import { recordAudit, type AuditAction } from "./audit";
import { prismaCacheStore } from "./llm-cache";

/**
 * Wiring of the tumor board agent into the app (Handout 4, Bài 31): the gateway client (metered,
 * cached, routed, traced like every other task), the app's provider and retrieval client, task
 * creation for approved proposals, the audit log, and a Postgres checkpointer in its own schema.
 * Tests build their own runtime with createAgentRuntime (a scripted model, the same database).
 */

export const AGENT_UNAVAILABLE = "The preparation agent needs a model provider; it is not available in demo mode.";

export interface AgentRuntime {
  agent: TumorBoardAgent;
  limits: AgentLimits;
}

export interface AgentRuntimeParts {
  llm: LLMClient;
  provider: CaseAIProvider;
  rag: RagClient | null;
  checkpointer: BaseCheckpointSaver;
  limits?: AgentLimits;
}

/** The agent over `parts`, with the app's context loader, task writer and audit hook. */
export function createAgentRuntime(parts: AgentRuntimeParts): AgentRuntime {
  const limits = parts.limits ?? DEFAULT_LIMITS;
  const agent = buildTumorBoardAgent(
    parts.llm,
    {
      provider: parts.provider,
      rag: parts.rag,
      loadContext: (caseRoomId, requesterId) => buildCaseContext(caseRoomId, requesterId),
      createTasks: createApprovedTasks,
      onEvent: recordAgentEvent,
    },
    parts.checkpointer,
    limits,
  );
  return { agent, limits };
}

const globalForAgent = globalThis as unknown as { __ccrAgentRuntime?: Promise<AgentRuntime> };

/** The process-wide runtime, built once (the checkpointer runs its migrations on first use). */
export function getAgentRuntime(): Promise<AgentRuntime> {
  const config = resolveAIConfig();
  if (config.provider === "demo") return Promise.reject(new ValidationError(AGENT_UNAVAILABLE));
  globalForAgent.__ccrAgentRuntime ??= (async () => {
    const url = process.env.DATABASE_URL;
    if (!url) throw new Error("DATABASE_URL is not set");
    return createAgentRuntime({
      llm: buildGateway(config, { record: recordAICall, cache: prismaCacheStore }),
      provider: getAIProvider(),
      rag: getRagClient(),
      checkpointer: await createCheckpointer(url),
    });
  })().catch((error: unknown) => {
    globalForAgent.__ccrAgentRuntime = undefined; // retry on the next request
    throw error;
  });
  return globalForAgent.__ccrAgentRuntime;
}

/** resourceId of the audit event that proves an approved write ran: run and step. */
export function writeKey(runId: string, step: number): string {
  return `${runId}#${step}`;
}

/**
 * Create the tasks a reviewer approved, in the reviewer's name, flagged as AI-suggested.
 * Idempotent per (run, step): the approve node replays after a crash between this write and the
 * next checkpoint, so an existing "agent.write_executed" event for the same key means "already done".
 * Access and permission were checked by resumeAgentRun before the graph resumed.
 */
export async function createApprovedTasks(input: CreateTasksInput): Promise<string[]> {
  const key = writeKey(input.runId, input.step);
  const ids = await prisma.$transaction(async (tx) => {
    const done = await tx.auditEvent.findFirst({ where: { action: "agent.write_executed", resourceType: "AgentRun", resourceId: key } });
    if (done) return null;
    const created: string[] = [];
    for (const title of input.titles) {
      const task = await tx.task.create({
        data: { caseRoomId: input.caseRoomId, title, createdById: input.reviewerId, createdByAI: true, priority: "MEDIUM" },
        select: { id: true },
      });
      created.push(task.id);
    }
    await recordAudit(tx, {
      organizationId: input.organizationId,
      caseRoomId: input.caseRoomId,
      userId: input.reviewerId,
      actorType: "AI",
      action: "agent.write_executed",
      resourceType: "AgentRun",
      resourceId: key,
      metadata: { runId: input.runId, step: input.step, action: "propose_tasks", count: created.length, taskIds: created },
    });
    return created;
  });
  if (ids === null) {
    const tasks = await prisma.task.findMany({ where: { caseRoomId: input.caseRoomId, createdByAI: true, title: { in: input.titles } }, select: { id: true } });
    return tasks.map((task) => task.id);
  }
  await realtime.touch(input.caseRoomId, ["tasks", "audit"], input.reviewerId);
  return ids;
}

/**
 * One audit event per agent event (action names, ids, counts, cost: never content), plus the
 * AgentRun row's counters and a realtime touch so the team sees the agent's progress.
 * The write itself is audited inside createApprovedTasks' transaction.
 */
export async function recordAgentEvent(event: AgentEvent): Promise<void> {
  const run = await prisma.agentRun.findUnique({ where: { id: event.runId }, select: { organizationId: true, caseRoomId: true, requesterId: true } });
  if (!run) return;
  let action: AuditAction | null = null;
  let userId = run.requesterId;
  let metadata: Record<string, unknown> = {};
  switch (event.kind) {
    case "step":
      action = "agent.step";
      metadata = { step: event.step, action: event.action, ok: event.ok, costUsd: event.costUsd };
      await prisma.agentRun.update({
        where: { id: event.runId },
        data: { stepCount: event.step, costUsd: { increment: new Prisma.Decimal(event.costUsd.toFixed(6)) } },
      });
      break;
    case "proposal":
      action = "agent.write_proposed";
      metadata = { step: event.step, action: event.action, count: event.count };
      break;
    case "approval":
      action = event.approved ? "agent.write_approved" : "agent.write_rejected";
      userId = event.reviewerId;
      metadata = { step: event.step };
      break;
    case "write":
      break; // audited with the tasks, in one transaction
    case "finished":
      action = "agent.run_finished";
      metadata = { status: event.status, steps: event.steps, costUsd: event.costUsd };
      break;
  }
  if (action) {
    await recordAudit(prisma, {
      organizationId: run.organizationId,
      caseRoomId: run.caseRoomId,
      userId,
      actorType: "AI",
      action,
      resourceType: "AgentRun",
      resourceId: event.runId,
      metadata: { runId: event.runId, ...metadata },
    });
  }
  await realtime.touch(run.caseRoomId, ["audit"], null);
}
