import { interrupt, type LangGraphRunnableConfig } from "@langchain/langgraph";
import { AIError, AIOutputError } from "../../errors";
import { estimateCostUsd } from "../../gateway/metering";
import { priceFor } from "../../gateway/pricing";
import type { LLMClient, ResponseBilling } from "../../providers/llm-client";
import { AGENT_SYSTEM_PROMPT, decidePrompt, formatObservations } from "./prompt";
import type { AgentStateUpdate, AgentStateValue } from "./state";
import {
  ApprovalDecision,
  AgentStepWire,
  isReadAction,
  isWriteAction,
  parseAgentStep,
  stepArgs,
  type AgentLimits,
  type AgentReport,
  type ProposalRecord,
} from "./steps";
import { runReadTool, type ToolDeps } from "./tools";

/**
 * The nodes of the tumor board agent (Handout 4, Bài 30-31):
 *
 *   guard -> decide -> act -> guard ...        a read step
 *                      act -> approve -> guard  a write step: interrupt, wait for a human
 *            decide -> finish                  the model finished, or (from guard) a limit was hit
 *
 * Per-invocation values (start time, AI run id) come from config.configurable, set by graph.ts.
 */

/** What the approve node's interrupt() returns on resume: the decision and who made it. */
export interface ApprovalResume {
  decision: ApprovalDecision;
  reviewerId: string;
}

/** The payload of the approval interrupt, shown to the reviewer. */
export interface ApprovalRequest {
  kind: "approval";
  step: number;
  action: "propose_tasks";
  tasks: { title: string; ownerKey?: string }[];
  reason: string;
}

/** Values graph.ts puts in config.configurable for each start or resume. */
interface AgentConfigurable {
  /** Date.now() when this invocation started: the wall-time limit counts from here. */
  startedAt?: number;
  /** The app's AIRun of this invocation, for metering scopes. */
  aiRunId?: string;
}

/** The agent's values of config.configurable (empty outside graph.ts, e.g. in a bare graph test). */
function configurable(config?: LangGraphRunnableConfig): AgentConfigurable {
  return (config?.configurable ?? {}) as AgentConfigurable;
}

/**
 * Before each decision: stop the run when a limit is reached (steps, cost of the agent's own
 * calls, wall time of this invocation). A stopped run still goes through finish, which reports
 * what was gathered. Returns {} when the run may go on.
 */
export function guardNode(state: AgentStateValue, limits: AgentLimits, startedAt: number, now = Date.now()): AgentStateUpdate {
  if (state.status === "stopped") return {};
  if (state.stepCount >= limits.maxSteps) return { status: "stopped", stopReason: `step limit reached (${limits.maxSteps})` };
  if (state.costUsd >= limits.maxCostUsd) return { status: "stopped", stopReason: `cost limit reached (${limits.maxCostUsd} USD)` };
  if (now - startedAt >= limits.maxWallMs) return { status: "stopped", stopReason: `time limit reached (${limits.maxWallMs} ms)` };
  return {};
}

/** Cost of one response in USD, or null when the model has no known price. */
function costOf(billing: ResponseBilling): number | null {
  const price = priceFor(billing.model);
  return price ? estimateCostUsd(billing.usage, price) : null;
}

/**
 * Ask the model for the next step (task agent_step, structured output through the gateway).
 * An answer that is not a valid step is not fatal: it becomes an error observation, counts as a
 * step, and the model chooses again. A provider failure (no answer at all) stops the run.
 */
export function makeDecideNode(llm: LLMClient, limits: AgentLimits, deps: ToolDeps) {
  return async function decide(state: AgentStateValue, config?: LangGraphRunnableConfig): Promise<AgentStateUpdate> {
    const step = state.stepCount + 1;
    let data: unknown;
    let billing: ResponseBilling | undefined;
    try {
      const response = await llm.generateStructured({
        task: "agent_step",
        system: AGENT_SYSTEM_PROMPT,
        context: [{ text: formatObservations(state.observations) }],
        prompt: decidePrompt({ agendaQuestion: state.agendaQuestion, stepCount: state.stepCount, limits }),
        schema: AgentStepWire,
        schemaName: "agent_step",
        effort: "low",
        maxOutputTokens: 4_000,
        scope: { organizationId: state.organizationId, caseRoomId: state.caseRoomId, aiRunId: configurable(config).aiRunId },
      });
      data = response.data;
      billing = { model: response.model, usage: response.usage ?? {} };
    } catch (error) {
      if (!(error instanceof AIOutputError)) {
        const reason = `model call failed (${error instanceof Error ? error.name : "error"})`;
        await deps.onEvent?.({ kind: "step", runId: state.runId, step, action: "decide", ok: false, costUsd: 0 });
        return { stepCount: step, status: "stopped", stopReason: reason, nextStep: null };
      }
      data = null; // unreadable answer: reported to the model below
      billing = error instanceof AIError ? error.billing : undefined;
    }

    const cost = billing ? costOf(billing) : 0;
    const accounting = {
      stepCount: step,
      costUsd: state.costUsd + (cost ?? 0),
      unpricedCalls: state.unpricedCalls + (cost === null ? 1 : 0),
    };
    const parsed = data === null ? ({ ok: false, error: "the answer was not a readable step" } as const) : parseAgentStep(data);
    await deps.onEvent?.({ kind: "step", runId: state.runId, step, action: parsed.ok ? parsed.step.action : "invalid", ok: parsed.ok, costUsd: cost ?? 0 });
    if (!parsed.ok) {
      return {
        ...accounting,
        nextStep: null,
        trail: [{ step, action: "invalid", reason: parsed.error, args: "" }],
        observations: [{ step, action: "invalid", ok: false, content: `Your step was rejected: ${parsed.error}. Choose again.` }],
      };
    }
    return { ...accounting, nextStep: parsed.step, trail: [{ step, action: parsed.step.action, reason: parsed.step.reason.slice(0, 300), args: stepArgs(parsed.step).slice(0, 300) }] };
  };
}

/**
 * Carry out the chosen step. A read runs at once and adds its observation. A write only becomes
 * the pending proposal: the run moves to awaiting_approval and the approve node interrupts.
 */
export function makeActNode(deps: ToolDeps) {
  return async function act(state: AgentStateValue): Promise<AgentStateUpdate> {
    const step = state.nextStep;
    if (!step) return {};
    if (isWriteAction(step)) {
      await deps.onEvent?.({ kind: "proposal", runId: state.runId, step: state.stepCount, action: step.action, count: step.tasks.length });
      return { pendingWrite: step, status: "awaiting_approval", nextStep: null };
    }
    if (!isReadAction(step)) return {};
    const result = await runReadTool(step, state, deps, state.stepCount);
    return { ...result.update, observations: [result.observation], nextStep: null };
  };
}

/**
 * Wait for a human. interrupt() saves the state and ends this invocation; resuming with
 * Command({ resume }) replays this node from the start and interrupt() then returns the decision,
 * so NOTHING with a side effect may run before it. Approved: create exactly the tasks shown (or
 * the reviewer's edit), in the reviewer's name. Rejected: tell the model, create nothing.
 */
export function makeApproveNode(deps: ToolDeps) {
  return async function approve(state: AgentStateValue): Promise<AgentStateUpdate> {
    const pending = state.pendingWrite;
    if (!pending || pending.action !== "propose_tasks") return { pendingWrite: null, status: "running" };
    const request: ApprovalRequest = { kind: "approval", step: state.stepCount, action: pending.action, tasks: pending.tasks, reason: pending.reason };
    const resume = interrupt<ApprovalRequest, ApprovalResume>(request);

    const decision = ApprovalDecision.parse(resume.decision);
    const step = state.stepCount;
    await deps.onEvent?.({ kind: "approval", runId: state.runId, step, approved: decision.approved, reviewerId: resume.reviewerId });
    const proposed = pending.tasks.map((task) => ({ ...task }));
    if (!decision.approved) {
      const note = decision.note ? `: ${decision.note}` : "";
      const record: ProposalRecord = { step, action: pending.action, proposed, decision: "rejected", executed: [], reviewerId: resume.reviewerId, note: decision.note };
      return {
        pendingWrite: null,
        status: "running",
        proposals: [record],
        observations: [{ step, action: "propose_tasks", ok: false, content: `The reviewer rejected the proposed tasks${note}. Nothing was created. Do not propose them again unchanged.` }],
      };
    }

    const titles = (decision.editedTasks ?? pending.tasks).map((task) => task.title).slice(0, pending.tasks.length);
    const ids = titles.length
      ? await deps.createTasks({
          runId: state.runId,
          step,
          organizationId: state.organizationId,
          caseRoomId: state.caseRoomId,
          requesterId: state.requesterId,
          reviewerId: resume.reviewerId,
          titles,
        })
      : [];
    await deps.onEvent?.({ kind: "write", runId: state.runId, step, action: pending.action, count: ids.length, reviewerId: resume.reviewerId });
    const record: ProposalRecord = { step, action: pending.action, proposed, decision: "approved", executed: titles, reviewerId: resume.reviewerId };
    return {
      pendingWrite: null,
      status: "running",
      proposals: [record],
      observations: [{ step, action: "propose_tasks", ok: true, content: `The reviewer approved; ${ids.length} task(s) created: ${titles.map((t) => JSON.stringify(t)).join(", ")}.` }],
    };
  };
}

/** Build the report: what the run gathered, the proposals and their fate, steps and cost. Done unless a limit stopped it. */
export function makeFinishNode(deps: ToolDeps) {
  return async function finish(state: AgentStateValue): Promise<AgentStateUpdate> {
    const status = state.status === "stopped" ? "stopped" : "done";
    const summary =
      state.nextStep?.action === "finish" ? state.nextStep.summary : `The run stopped before the agent finished: ${state.stopReason ?? "unknown reason"}.`;
    const report: AgentReport = {
      status,
      stopReason: state.stopReason,
      summary,
      brief: state.draftBrief,
      missing: state.missing,
      proposals: state.proposals,
      steps: state.stepCount,
      costUsd: state.costUsd,
      unpricedCalls: state.unpricedCalls,
    };
    await deps.onEvent?.({ kind: "finished", runId: state.runId, status, steps: state.stepCount, costUsd: state.costUsd });
    return { status, report, nextStep: null };
  };
}

/** Where to go after guard: finish when stopped, otherwise decide. */
export function afterGuard(state: AgentStateValue): "finish" | "decide" {
  return state.status === "stopped" ? "finish" : "decide";
}

/** Where to go after decide: stopped or finish -> finish; an invalid step -> guard (choose again); else act. */
export function afterDecide(state: AgentStateValue): "finish" | "guard" | "act" {
  if (state.status === "stopped" || state.nextStep?.action === "finish") return "finish";
  return state.nextStep ? "act" : "guard";
}

/** Where to go after act: approve when a write is pending, otherwise back to guard. */
export function afterAct(state: AgentStateValue): "approve" | "guard" {
  return state.pendingWrite ? "approve" : "guard";
}

export { configurable as agentConfigurable };
