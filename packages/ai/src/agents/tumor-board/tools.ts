import type { CaseContext } from "@ccr/types";
import { DOCUMENT_TYPE_LABELS } from "@ccr/types";
import { SourceRegistry } from "../../context/source-registry";
import { retrievePassages } from "../../retrieval/local/passages";
import type { RagClient } from "../../retrieval/remote/rag-client";
import type { CaseAIProvider } from "../../services/types";
import type { AgentStateUpdate, AgentStateValue } from "./state";
import type { AgentStep, Observation, ReadAction } from "./steps";

/**
 * The agent's tools (Handout 4, Bài 30). Read tools run at once; the only write tool
 * (propose_tasks) is executed by the approve node, after a human approved it, through
 * ToolDeps.createTasks. Every tool takes the organization, case and user from the run's state:
 * the model's step carries only a query or task titles.
 */

/** Passages returned by search_case, and characters kept of each. */
export const SEARCH_LIMIT = 5;
export const PASSAGE_CHAR_LIMIT = 600;

/** What happened, for the app's audit log: ids, action names, counts and costs, never content. */
export type AgentEvent =
  | { kind: "step"; runId: string; step: number; action: string; ok: boolean; costUsd: number }
  | { kind: "proposal"; runId: string; step: number; action: string; count: number }
  | { kind: "approval"; runId: string; step: number; approved: boolean; reviewerId: string }
  | { kind: "write"; runId: string; step: number; action: string; count: number; reviewerId: string }
  | { kind: "finished"; runId: string; status: "done" | "stopped"; steps: number; costUsd: number };

export interface CreateTasksInput {
  runId: string;
  /** The step that proposed them: with runId, an idempotency key (a resume may replay the approve node). */
  step: number;
  organizationId: string;
  caseRoomId: string;
  requesterId: string;
  /** The clinician who approved: the tasks are created in their name. */
  reviewerId: string;
  titles: string[];
}

export interface ToolDeps {
  provider: CaseAIProvider;
  /** The retrieval service; null uses BM25 over the case documents in this process. */
  rag: RagClient | null;
  /** The authorized case context; the app checks access before starting or resuming a run. */
  loadContext: (caseRoomId: string, requesterId: string) => Promise<CaseContext>;
  /** Execute an APPROVED propose_tasks; returns the created task ids. */
  createTasks: (input: CreateTasksInput) => Promise<string[]>;
  /** Audit hook, called after each step, proposal, approval, write and at the end. */
  onEvent?: (event: AgentEvent) => Promise<void>;
}

type ReadStep = Extract<AgentStep, { action: ReadAction }>;

/** Result of a read tool: the observation, plus state the finish node needs (the full brief, the missing items). */
export interface ToolResult {
  observation: Observation;
  update?: AgentStateUpdate;
}

/** Run one read tool for the run in `state`. Never throws: a failure is an observation with ok=false. */
export async function runReadTool(step: ReadStep, state: AgentStateValue, deps: ToolDeps, stepNumber: number): Promise<ToolResult> {
  const observe = (ok: boolean, content: string): Observation => ({ step: stepNumber, action: step.action, ok, content });
  try {
    const ctx = await deps.loadContext(state.caseRoomId, state.requesterId);
    switch (step.action) {
      case "get_case_overview":
        return { observation: observe(true, caseOverview(ctx)) };
      case "search_case":
        return { observation: observe(true, await searchCase(step.query, state, ctx, deps.rag)) };
      case "find_missing_information": {
        const { output } = await deps.provider.identifyMissingInformation(ctx);
        const lines = output.map((item) => `- [${item.priority}] ${item.item}: ${item.reason}`);
        return { observation: observe(true, lines.length ? lines.join("\n") : "Nothing missing was found."), update: { missing: output } };
      }
      case "draft_brief": {
        const { output } = await deps.provider.generateTumorBoardBrief(ctx);
        const lines = output.sections.map((section) => `${section.title}:\n${section.body}`);
        return { observation: observe(true, `Draft brief (not saved):\n${lines.join("\n\n")}`), update: { draftBrief: output } };
      }
    }
  } catch (error) {
    // The error class only: a message may quote the record.
    return { observation: observe(false, `${step.action} failed (${error instanceof Error ? error.name : "error"}); try another action.`) };
  }
}

/** A structured overview of the case, without a model call: diagnosis, documents with keys, open decisions and tasks. */
export function caseOverview(ctx: CaseContext): string {
  const registry = new SourceRegistry(ctx);
  const documents = registry
    .entries("document")
    .map((entry) => `- ${entry.key}: ${entry.label} (${entry.documentType ? DOCUMENT_TYPE_LABELS[entry.documentType] : "document"}, ${entry.date ?? "undated"})`);
  const openDecisions = ctx.decisions
    .filter((decision) => decision.status !== "APPROVED" && decision.status !== "REJECTED")
    .map((decision) => `- DEC${decision.number}: ${decision.title} (${decision.status})`);
  const openTasks = ctx.tasks.filter((task) => task.status !== "DONE").map((task) => `- ${task.title} (${task.status})`);
  return [
    `Recorded diagnosis: ${ctx.patient.primaryDiagnosis || "not recorded"}`,
    `Documents (${documents.length}):`,
    ...(documents.length ? documents : ["- none"]),
    `Open decisions (${openDecisions.length}):`,
    ...(openDecisions.length ? openDecisions : ["- none"]),
    `Open tasks (${openTasks.length}):`,
    ...(openTasks.length ? openTasks : ["- none"]),
  ].join("\n");
}

/**
 * Up to SEARCH_LIMIT passages for `query`, each with its record key and cut to PASSAGE_CHAR_LIMIT.
 * The retrieval service is asked for the organization and case of the STATE; if it is not
 * configured or fails, BM25 over the case documents is used instead.
 */
export async function searchCase(query: string, state: AgentStateValue, ctx: CaseContext, rag: RagClient | null): Promise<string> {
  const registry = new SourceRegistry(ctx);
  let passages: { key: string; title: string; text: string }[] | null = null;
  if (rag) {
    try {
      const response = await rag.retrieve({ organizationId: state.organizationId, caseRoomId: state.caseRoomId, query, limit: SEARCH_LIMIT });
      passages = response.passages.map((p) => ({ key: registry.registerPassage(p), title: p.title, text: p.text }));
    } catch {
      passages = null; // fall back to local BM25 below
    }
  }
  passages ??= retrievePassages(ctx, query, SEARCH_LIMIT).map(({ item }) => ({
    key: registry.keyFor(item.documentId) ?? "?",
    title: item.documentTitle,
    text: item.text,
  }));
  if (passages.length === 0) return `No passage matches ${JSON.stringify(query)}.`;
  return passages
    .slice(0, SEARCH_LIMIT)
    .map((p) => `[${p.key}] ${p.title}\n${p.text.length > PASSAGE_CHAR_LIMIT ? `${p.text.slice(0, PASSAGE_CHAR_LIMIT)}...` : p.text}`)
    .join("\n\n");
}
