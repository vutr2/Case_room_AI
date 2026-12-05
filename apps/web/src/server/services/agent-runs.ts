import "server-only";
import { AgentRunStateError, ApprovalDecision, type AgentRunSnapshot, type AgentReport, type TrailEntry } from "@ccr/ai";
import { prisma, type AgentRunStatus } from "@ccr/database";
import type { SessionUser } from "../auth/session";
import { assertCaseAccess } from "../authz/case-access";
import { assertCan } from "../authz/permissions";
import { ConflictError, NotFoundError, ValidationError } from "../errors";
import { realtime } from "../realtime/bus";
import { withAIRun } from "./ai-quota";
import { getAgentRuntime } from "./agent-runtime";
import { recordAudit } from "./audit";

/**
 * Runs of the tumor board preparation agent (Handout 4, Bài 31).
 *
 * startAgentRun and resumeAgentRun check access and claim the run synchronously, then return; the
 * model work runs in a background job (the action hands it to `after()`), inside one AIRun
 * reservation per invocation, so the agent counts against the app's quota like every other task.
 * The agent's own limits (steps, cost, time) are on top of the quota, never instead of it.
 */

export const AGENT_RUN_ACTIVE = "The preparation agent is already working on this agenda item.";
export const AGENT_RUN_NOT_WAITING = "This agent run is not waiting for approval.";
export const AGENT_RUN_NOT_FOUND = "Agent run not found.";

/** Model calls one invocation may make: a decision per step plus the tools that call a model. */
const unitsFor = (maxSteps: number) => maxSteps * 2;

/** The row status that mirrors the agent's status. */
function rowStatus(snapshot: AgentRunSnapshot): AgentRunStatus {
  switch (snapshot.state.status) {
    case "awaiting_approval":
      return "AWAITING_APPROVAL";
    case "done":
      return "DONE";
    case "stopped":
      return "STOPPED";
    default:
      return "RUNNING";
  }
}

/** Copy the agent's status and counters into the AgentRun row and tell the case's viewers. */
async function syncRun(runId: string, caseRoomId: string, snapshot: AgentRunSnapshot): Promise<void> {
  const status = rowStatus(snapshot);
  await prisma.agentRun.update({
    where: { id: runId },
    data: {
      status,
      stepCount: snapshot.state.stepCount,
      costUsd: snapshot.state.costUsd.toFixed(6),
      unpricedCalls: snapshot.state.unpricedCalls,
      finishedAt: status === "DONE" || status === "STOPPED" ? new Date() : null,
    },
  });
  await realtime.touch(caseRoomId, ["audit", "tasks"], null);
}

/** Mark a run FAILED (the job, not the model's choice) with the error class only, and audit it. */
async function failRun(runId: string, error: unknown): Promise<void> {
  const name = error instanceof Error ? error.name : "Error";
  const run = await prisma.agentRun.update({ where: { id: runId }, data: { status: "FAILED", error: name, finishedAt: new Date() } });
  await recordAudit(prisma, {
    organizationId: run.organizationId,
    caseRoomId: run.caseRoomId,
    userId: run.requesterId,
    actorType: "AI",
    action: "agent.run_failed",
    resourceType: "AgentRun",
    resourceId: runId,
    metadata: { error: name },
  });
  await realtime.touch(run.caseRoomId, ["audit"], null);
}

/**
 * Check and record a new run for an agenda item: the agenda item must be in the user's organization,
 * the user must have access to its case and may use AI, and no other run of this item may be active.
 * Returns the run id; call runAgentStart (in the background) to do the work.
 */
export async function startAgentRun(user: SessionUser, agendaItemId: string): Promise<{ runId: string }> {
  assertCan(user, "ai.ask");
  const item = await prisma.tumorBoardAgendaItem.findFirst({
    where: { id: agendaItemId, meeting: { organizationId: user.organizationId } },
    select: { id: true, caseRoomId: true },
  });
  if (!item) throw new NotFoundError("Agenda item not found.");
  await assertCaseAccess(user, item.caseRoomId);
  await getAgentRuntime(); // fails early (demo mode, no database) before anything is recorded

  const run = await prisma.$transaction(async (tx) => {
    const active = await tx.agentRun.findFirst({ where: { agendaItemId: item.id, status: { in: ["RUNNING", "AWAITING_APPROVAL"] } }, select: { id: true } });
    if (active) throw new ConflictError(AGENT_RUN_ACTIVE);
    const created = await tx.agentRun.create({
      data: { organizationId: user.organizationId, caseRoomId: item.caseRoomId, agendaItemId: item.id, requesterId: user.id },
    });
    await recordAudit(tx, {
      organizationId: user.organizationId,
      caseRoomId: item.caseRoomId,
      userId: user.id,
      actorType: "AI",
      action: "agent.run_started",
      resourceType: "AgentRun",
      resourceId: created.id,
      metadata: { runId: created.id, agendaItemId: item.id },
    });
    return created;
  });
  await realtime.touch(item.caseRoomId, ["audit"], user.id);
  return { runId: run.id };
}

/** The background job of a new run: run the graph until it finishes, stops or waits for approval. */
export async function runAgentStart(user: SessionUser, runId: string): Promise<void> {
  const run = await prisma.agentRun.findUnique({
    where: { id: runId },
    select: { organizationId: true, caseRoomId: true, requesterId: true, agendaItem: { select: { question: true } } },
  });
  if (!run) return;
  try {
    const runtime = await getAgentRuntime();
    const snapshot = await withAIRun(user, { task: "agent_run", units: unitsFor(runtime.limits.maxSteps) }, (aiRunId) =>
      runtime.agent.start(
        {
          runId,
          organizationId: run.organizationId,
          caseRoomId: run.caseRoomId,
          requesterId: run.requesterId,
          agendaQuestion: run.agendaItem?.question ?? "Prepare this case for the tumor board.",
        },
        { aiRunId },
      ),
    );
    await syncRun(runId, run.caseRoomId, snapshot);
  } catch (error) {
    console.error("[agent] run failed", runId, error instanceof Error ? error.name : "error");
    await failRun(runId, error);
  }
}

/**
 * Check a reviewer's decision and claim the run: the reviewer must have access to the case (they
 * may differ from the requester) and may manage tasks; the run must be waiting for approval. The
 * claim (AWAITING_APPROVAL -> RUNNING) is atomic, so two reviewers cannot both resume it.
 * Call runAgentResume (in the background) with the parsed decision.
 */
export async function resumeAgentRun(user: SessionUser, runId: string, rawDecision: unknown): Promise<ApprovalDecision> {
  const run = await prisma.agentRun.findFirst({ where: { id: runId, organizationId: user.organizationId }, select: { caseRoomId: true, status: true } });
  if (!run) throw new NotFoundError(AGENT_RUN_NOT_FOUND);
  await assertCaseAccess(user, run.caseRoomId);
  assertCan(user, "task.manage");
  const decision = ApprovalDecision.safeParse(rawDecision);
  if (!decision.success) throw new ValidationError("The approval is not valid: each task title needs 3 to 200 characters.");
  const claimed = await prisma.agentRun.updateMany({ where: { id: runId, status: "AWAITING_APPROVAL" }, data: { status: "RUNNING" } });
  if (claimed.count === 0) throw new ConflictError(AGENT_RUN_NOT_WAITING);
  return decision.data;
}

/** The background job of a resume: give the decision to the graph and run on. */
export async function runAgentResume(user: SessionUser, runId: string, decision: ApprovalDecision): Promise<void> {
  const run = await prisma.agentRun.findUnique({ where: { id: runId }, select: { caseRoomId: true } });
  if (!run) return;
  try {
    const runtime = await getAgentRuntime();
    const snapshot = await withAIRun(user, { task: "agent_run", units: unitsFor(runtime.limits.maxSteps) }, (aiRunId) =>
      runtime.agent.resume(runId, decision, user.id, { aiRunId }),
    );
    await syncRun(runId, run.caseRoomId, snapshot);
  } catch (error) {
    if (error instanceof AgentRunStateError) console.warn("[agent] resume refused", runId);
    await failRun(runId, error);
  }
}

/** What the UI shows of a run. Text from the record (summary, brief, tasks) only reaches case members. */
export interface AgentRunView {
  id: string;
  status: AgentRunStatus;
  stepCount: number;
  costUsd: number;
  unpricedCalls: number;
  createdAt: Date;
  finishedAt: Date | null;
  requesterName: string;
  trail: TrailEntry[];
  approval: { step: number; reason: string; tasks: { title: string }[] } | null;
  report: Pick<AgentReport, "summary" | "stopReason" | "missing" | "proposals" | "brief"> | null;
}

/** A run as the UI shows it; null when the user may not see it. */
export async function getAgentRun(user: SessionUser, runId: string): Promise<AgentRunView | null> {
  const run = await prisma.agentRun.findFirst({ where: { id: runId, organizationId: user.organizationId }, include: { requester: { select: { name: true } } } });
  if (!run) return null;
  await assertCaseAccess(user, run.caseRoomId);
  let snapshot: AgentRunSnapshot | null = null;
  try {
    snapshot = await (await getAgentRuntime()).agent.getRun(run.id);
  } catch {
    snapshot = null; // no runtime (demo mode): show the row only
  }
  const report = snapshot?.state.report ?? null;
  return {
    id: run.id,
    status: run.status,
    stepCount: run.stepCount,
    costUsd: Number(run.costUsd),
    unpricedCalls: run.unpricedCalls,
    createdAt: run.createdAt,
    finishedAt: run.finishedAt,
    requesterName: run.requester.name,
    trail: snapshot?.state.trail ?? [],
    approval:
      run.status === "AWAITING_APPROVAL" && snapshot?.approval
        ? { step: snapshot.approval.step, reason: snapshot.approval.reason, tasks: snapshot.approval.tasks.map((task) => ({ title: task.title })) }
        : null,
    report: report ? { summary: report.summary, stopReason: report.stopReason, missing: report.missing, proposals: report.proposals, brief: report.brief } : null,
  };
}

/** The latest run of an agenda item, or null (also when the user cannot see the case). */
export async function getLatestAgentRunForAgendaItem(user: SessionUser, agendaItemId: string): Promise<AgentRunView | null> {
  const run = await prisma.agentRun.findFirst({
    where: { agendaItemId, organizationId: user.organizationId },
    orderBy: { createdAt: "desc" },
    select: { id: true },
  });
  if (!run) return null;
  try {
    return await getAgentRun(user, run.id);
  } catch (error) {
    if (error instanceof NotFoundError) return null;
    throw error;
  }
}
