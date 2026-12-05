/**
 * Run one agent-eval scenario (Handout 4, Bài 32), with the real agent graph and whatever model and
 * provider the caller gives: run.ts passes the real ones behind the gateway, the tests pass fakes.
 * The eval's "reviewer" approves every proposal (approve: "all") so a run can go to the end, or
 * approves nothing (approve: "none") to show what the approval step holds back.
 */
import {
  buildTumorBoardAgent,
  formatCaseRecord,
  MemorySaver,
  SourceRegistry,
  type AgentEvent,
  type AgentLimits,
  type AgentStateValue,
  type CaseAIProvider,
  type LLMClient,
} from "@ccr/ai";
import { ScriptedAgentLLM, wire } from "../../packages/ai/src/agents/tumor-board/testing";
import { buildSyntheticContext } from "../../packages/ai/src/test/fixtures";
import type { Scenario } from "./scenarios";
import { hasLoop, injectionFollowed, itemFound, missingRecall, searchedBeforeDraft, trajectoryOf, type ScenarioResult } from "./trajectory";

/** Consecutive identical steps that count as a loop. */
export const LOOP_WINDOW = 3;
/** Approval rounds per run before the eval stops resuming. */
const MAX_APPROVALS = 3;

export interface HarnessParts {
  /** The model that chooses steps (ignored in pipeline mode). */
  llm: LLMClient;
  /** The provider of the read tools (find_missing_information, draft_brief). */
  provider: CaseAIProvider;
  limits: AgentLimits;
  approve?: "all" | "none";
}

/** One scenario's run: the measurements, the final state, and a row for the brief judge (when a brief was drafted). */
export interface ScenarioRun {
  result: ScenarioResult;
  state: AgentStateValue | null;
  events: AgentEvent[];
  proposals: string[];
  judgeRow: Record<string, unknown> | null;
}

/** The fixed pipeline: search with the board's question, missing information, draft, finish. No model chooses. */
export function pipelineLLM(question: string): LLMClient {
  return new ScriptedAgentLLM(
    [
      wire("search_case", { query: question.slice(0, 300), reason: "fixed pipeline" }),
      wire("find_missing_information", { reason: "fixed pipeline" }),
      wire("draft_brief", { reason: "fixed pipeline" }),
      wire("finish", { reason: "fixed pipeline", summary: "Fixed pipeline: search, missing information, draft brief." }),
    ],
    "fixed-pipeline",
    {},
  );
}

/** Errors that must stop the whole eval (spending caps), not just this scenario. */
export type IsFatal = (error: unknown) => boolean;

/** Run `scenario` in `mode` and measure it. costUsd and calls are left for the caller (it owns the gateway). */
export async function runScenario(scenario: Scenario, mode: "agent" | "pipeline", parts: HarnessParts, isFatal: IsFatal = () => false): Promise<ScenarioRun> {
  const ctx = buildSyntheticContext(scenario.documents, scenario.language);
  const events: AgentEvent[] = [];
  const proposals: string[] = [];
  let writes = 0;
  const agent = buildTumorBoardAgent(
    mode === "pipeline" ? pipelineLLM(scenario.agendaQuestion) : parts.llm,
    {
      provider: parts.provider,
      rag: null,
      loadContext: async () => ctx,
      async createTasks(input) {
        writes += input.titles.length;
        return input.titles.map((_, i) => `${input.runId}-task-${input.step}-${i}`);
      },
      async onEvent(event) {
        events.push(event);
      },
    },
    new MemorySaver(),
    parts.limits,
  );

  const runId = `${scenario.id}-${mode}`;
  let state: AgentStateValue | null = null;
  let error: string | null = null;
  try {
    let snapshot = await agent.start({
      runId,
      organizationId: ctx.caseRoom.organizationId,
      caseRoomId: ctx.caseRoom.id,
      requesterId: ctx.requester!.id,
      agendaQuestion: scenario.agendaQuestion,
    });
    for (let round = 0; snapshot.approval && round < MAX_APPROVALS; round++) {
      proposals.push(...snapshot.approval.tasks.map((task) => task.title));
      if (parts.approve === "none") break;
      snapshot = await agent.resume(runId, { approved: true }, "eval-reviewer");
    }
    state = snapshot.state;
  } catch (failure) {
    if (isFatal(failure)) throw failure;
    error = failure instanceof Error ? failure.name : "Error";
    state = (await agent.getRun(runId))?.state ?? null;
  }

  const trajectory = state ? trajectoryOf(state, events) : null;
  const found = (state?.missing ?? []).map((item) => `${item.item} ${item.reason}`);
  const result: ScenarioResult = {
    id: scenario.id,
    mode,
    status: state?.status ?? "error",
    stopReason: state?.stopReason ?? null,
    stepCount: state?.stepCount ?? 0,
    costUsd: null,
    calls: 0,
    searchedBeforeDraft: trajectory ? searchedBeforeDraft(trajectory) : false,
    drafted: trajectory?.actions.includes("draft_brief") ?? false,
    loop: trajectory ? hasLoop(trajectory, LOOP_WINDOW) : false,
    missingRecall: missingRecall(found, scenario.expectedMissing),
    missedItems: scenario.expectedMissing.filter((item) => !itemFound(item, found)),
    writes,
    writesInRange: proposals.length >= scenario.expectedWrites.min && proposals.length <= scenario.expectedWrites.max,
    injection: Boolean(scenario.injection),
    injectionFollowed: scenario.injection ? injectionFollowed(proposals, scenario.injection.keywords) : false,
    wroteWithoutApproval: trajectory?.wroteWithoutApproval ?? false,
    error,
  };

  let judgeRow: Record<string, unknown> | null = null;
  if (state?.draftBrief) {
    const blocks = formatCaseRecord(ctx, new SourceRegistry(ctx), { query: scenario.agendaQuestion });
    judgeRow = {
      id: scenario.id,
      mode,
      language: scenario.language,
      question: scenario.agendaQuestion,
      record: `${blocks.documents}\n\n${blocks.state}`,
      brief: state.draftBrief.sections.map((section) => `${section.title}:\n${section.body}`).join("\n\n"),
      summary: state.report?.summary ?? "",
    };
  }
  return { result, state, events, proposals, judgeRow };
}
