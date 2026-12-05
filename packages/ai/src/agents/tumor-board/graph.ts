import { Command, END, START, StateGraph, type BaseCheckpointSaver } from "@langchain/langgraph";
import type { LLMClient } from "../../providers/llm-client";
import {
  afterAct,
  afterDecide,
  afterGuard,
  agentConfigurable,
  guardNode,
  makeActNode,
  makeApproveNode,
  makeDecideNode,
  makeFinishNode,
  type ApprovalRequest,
  type ApprovalResume,
} from "./nodes";
import { AgentState, type AgentStateValue } from "./state";
import { ApprovalDecision, DEFAULT_LIMITS, type AgentLimits } from "./steps";
import type { ToolDeps } from "./tools";

/**
 * The tumor board preparation agent as a LangGraph.js graph (Handout 4, Bài 30-31).
 *
 * The thread id of a run is its runId, so the checkpointer keeps one history per run: a run that
 * waits for approval survives a restart when the checkpointer is Postgres (createCheckpointer).
 * Tests and the eval use MemorySaver.
 */

/** Thrown when a run is resumed in a state that does not allow it (unknown, done, not waiting). */
export class AgentRunStateError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "AgentRunStateError";
  }
}

/** What the server sets when a run starts. None of it ever comes from the model. */
export interface AgentStartInput {
  runId: string;
  organizationId: string;
  caseRoomId: string;
  requesterId: string;
  agendaQuestion: string;
}

/** Per-invocation options: the app's AIRun id, for metering scopes. */
export interface AgentInvokeOptions {
  aiRunId?: string;
}

/** A run's state, plus the approval request when it is waiting for one. */
export interface AgentRunSnapshot {
  state: AgentStateValue;
  approval: ApprovalRequest | null;
}

/** Build the graph (not compiled): guard -> decide -> act -> (approve) -> guard ... -> finish. */
export function buildTumorBoardGraph(llm: LLMClient, deps: ToolDeps, limits: AgentLimits = DEFAULT_LIMITS) {
  return new StateGraph(AgentState)
    .addNode("guard", (state, config) => guardNode(state, limits, agentConfigurable(config).startedAt ?? Date.now()))
    .addNode("decide", makeDecideNode(llm, limits, deps))
    .addNode("act", makeActNode(deps))
    .addNode("approve", makeApproveNode(deps))
    .addNode("finish", makeFinishNode(deps))
    .addEdge(START, "guard")
    .addConditionalEdges("guard", afterGuard, ["finish", "decide"])
    .addConditionalEdges("decide", afterDecide, ["finish", "guard", "act"])
    .addConditionalEdges("act", afterAct, ["approve", "guard"])
    .addEdge("approve", "guard")
    .addEdge("finish", END);
}

export type CompiledAgent = ReturnType<ReturnType<typeof buildTumorBoardGraph>["compile"]>;

export interface TumorBoardAgent {
  readonly graph: CompiledAgent;
  /** Run until the agent finishes, a limit stops it, or a write waits for approval. */
  start(input: AgentStartInput, options?: AgentInvokeOptions): Promise<AgentRunSnapshot>;
  /** Give the reviewer's decision to a run waiting for one, and run on. */
  resume(runId: string, decision: ApprovalDecision, reviewerId: string, options?: AgentInvokeOptions): Promise<AgentRunSnapshot>;
  /** The saved state of a run, or null when the checkpointer has none. */
  getRun(runId: string): Promise<AgentRunSnapshot | null>;
}

/**
 * Compile the agent with a checkpointer and wrap it: start, resume (checked) and getRun.
 * The recursion limit leaves room for maxSteps rounds of guard, decide, act and approve.
 */
export function buildTumorBoardAgent(
  llm: LLMClient,
  deps: ToolDeps,
  checkpointer: BaseCheckpointSaver,
  limits: AgentLimits = DEFAULT_LIMITS,
): TumorBoardAgent {
  const graph = buildTumorBoardGraph(llm, deps, limits).compile({ checkpointer });
  const recursionLimit = limits.maxSteps * 5 + 10;

  /** The run config of one invocation: thread = run, start time for the wall-time guard. */
  const configFor = (runId: string, options?: AgentInvokeOptions) => ({
    configurable: { thread_id: runId, startedAt: Date.now(), aiRunId: options?.aiRunId },
    recursionLimit,
  });

  async function getRun(runId: string): Promise<AgentRunSnapshot | null> {
    const snapshot = await graph.getState({ configurable: { thread_id: runId } });
    const state = snapshot.values as AgentStateValue | undefined;
    if (!state || !state.runId) return null;
    const pending = snapshot.tasks.flatMap((task) => task.interrupts).find((i) => (i.value as ApprovalRequest | undefined)?.kind === "approval");
    return { state, approval: pending ? (pending.value as ApprovalRequest) : null };
  }

  /** The snapshot after an invocation; a run always has one once started. */
  async function after(runId: string): Promise<AgentRunSnapshot> {
    const run = await getRun(runId);
    if (!run) throw new AgentRunStateError(`agent run ${runId} has no saved state`);
    return run;
  }

  return {
    graph,
    getRun,
    async start(input, options) {
      if (await getRun(input.runId)) throw new AgentRunStateError(`agent run ${input.runId} already exists`);
      await graph.invoke({ ...input, status: "running" }, configFor(input.runId, options));
      return after(input.runId);
    },
    async resume(runId, rawDecision, reviewerId, options) {
      const run = await getRun(runId);
      if (!run) throw new AgentRunStateError("This agent run does not exist.");
      if (run.state.status !== "awaiting_approval" || !run.approval) {
        throw new AgentRunStateError(`This agent run is ${run.state.status}, not waiting for approval.`);
      }
      const decision = ApprovalDecision.parse(rawDecision);
      if (decision.approved && decision.editedTasks && decision.editedTasks.length > run.approval.tasks.length) {
        throw new AgentRunStateError("An approval may edit or remove the proposed tasks, not add new ones.");
      }
      const resume: ApprovalResume = { decision, reviewerId };
      await graph.invoke(new Command({ resume }), configFor(runId, options));
      return after(runId);
    },
  };
}
