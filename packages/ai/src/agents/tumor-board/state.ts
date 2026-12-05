import { Annotation } from "@langchain/langgraph";
import type { SectionsContent } from "@ccr/types";
import type { MissingInformationItem } from "../../services/types";
import type { AgentReport, AgentStatus, AgentStep, Observation, ProposalRecord, TrailEntry } from "./steps";

/**
 * The state of one agent run, saved by the checkpointer after every node (Handout 4, Bài 30).
 *
 * runId, organizationId, caseRoomId and requesterId are set by the server when the run starts and
 * never come from the model. Fields with a reducer accumulate (each node returns only what it adds);
 * the others are replaced by the last value a node returned.
 */
export const AgentState = Annotation.Root({
  runId: Annotation<string>(),
  organizationId: Annotation<string>(),
  caseRoomId: Annotation<string>(),
  requesterId: Annotation<string>(),
  agendaQuestion: Annotation<string>(),
  observations: Annotation<Observation[]>({ reducer: (a, b) => a.concat(b), default: () => [] }),
  /** Every decision: step number, action and the model's one-sentence reason (shown in the UI). */
  trail: Annotation<TrailEntry[]>({ reducer: (a, b) => a.concat(b), default: () => [] }),
  nextStep: Annotation<AgentStep | null>({ reducer: (_, b) => b, default: () => null }),
  pendingWrite: Annotation<AgentStep | null>({ reducer: (_, b) => b, default: () => null }),
  stepCount: Annotation<number>({ reducer: (_, b) => b, default: () => 0 }),
  costUsd: Annotation<number>({ reducer: (_, b) => b, default: () => 0 }),
  unpricedCalls: Annotation<number>({ reducer: (_, b) => b, default: () => 0 }),
  status: Annotation<AgentStatus>({ reducer: (_, b) => b, default: () => "running" }),
  stopReason: Annotation<string | null>({ reducer: (_, b) => b, default: () => null }),
  /** The full draft brief of the last draft_brief (the observation holds a shortened copy). */
  draftBrief: Annotation<SectionsContent | null>({ reducer: (_, b) => b, default: () => null }),
  missing: Annotation<MissingInformationItem[]>({ reducer: (_, b) => b, default: () => [] }),
  proposals: Annotation<ProposalRecord[]>({ reducer: (a, b) => a.concat(b), default: () => [] }),
  report: Annotation<AgentReport | null>({ reducer: (_, b) => b, default: () => null }),
});

export type AgentStateValue = typeof AgentState.State;
export type AgentStateUpdate = typeof AgentState.Update;
