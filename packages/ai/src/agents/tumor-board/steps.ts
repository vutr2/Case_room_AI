import type { MissingInformationItem } from "../../services/types";
import type { SectionsContent } from "@ccr/types";
import { z } from "zod";

/**
 * The tumor board preparation agent's vocabulary (Handout 4, Bài 30-31): what the model may ask
 * for at each step, what a step leaves behind, the limits of a run and the reviewer's decision.
 *
 * The model never names the organization, the case or the user: those live in the run's state,
 * set by the server when the run starts, and every tool reads them from there.
 */

export const AGENT_ACTIONS = [
  "get_case_overview",
  "search_case",
  "find_missing_information",
  "draft_brief",
  "propose_tasks",
  "finish",
] as const;

export type AgentAction = (typeof AGENT_ACTIONS)[number];

/** One validated step chosen by the model. */
export const AgentStep = z.discriminatedUnion("action", [
  z.object({ action: z.literal("get_case_overview"), reason: z.string() }),
  z.object({ action: z.literal("search_case"), reason: z.string(), query: z.string().trim().min(3).max(300) }),
  z.object({ action: z.literal("find_missing_information"), reason: z.string() }),
  z.object({ action: z.literal("draft_brief"), reason: z.string() }),
  z.object({
    action: z.literal("propose_tasks"),
    reason: z.string(),
    tasks: z
      .array(z.object({ title: z.string().trim().min(3).max(200), ownerKey: z.string().optional() }))
      .min(1)
      .max(8),
  }),
  z.object({ action: z.literal("finish"), reason: z.string(), summary: z.string().max(2000) }),
]);
export type AgentStep = z.infer<typeof AgentStep>;

/**
 * What the model fills in at each step: one flat object. OpenAI strict mode accepts neither a union
 * at the root nor optional fields, so every field is present and the ones an action does not use are
 * empty. No length limits here: a step that breaks them must reach parseAgentStep, which turns it
 * into an error observation the model can correct, instead of a provider error that ends the run.
 */
export const AgentStepWire = z.object({
  action: z.enum(AGENT_ACTIONS),
  reason: z.string(),
  query: z.string(),
  tasks: z.array(z.object({ title: z.string(), ownerKey: z.string() })),
  summary: z.string(),
});
export type AgentStepWire = z.infer<typeof AgentStepWire>;

export type ParsedStep = { ok: true; step: AgentStep } | { ok: false; error: string };

/**
 * Turn the model's answer into an AgentStep, keeping only the fields its action uses.
 * Never throws: an invalid answer (unknown action, short query, too many tasks) becomes an error
 * message for the next observation.
 */
export function parseAgentStep(raw: unknown): ParsedStep {
  const wire = z.looseObject({ action: z.string() }).safeParse(raw);
  if (!wire.success) return { ok: false, error: "the step must be an object with an action" };
  const data = wire.data as Partial<AgentStepWire> & { action: string };
  const candidate: Record<string, unknown> = { action: data.action, reason: data.reason ?? "" };
  if (data.action === "search_case") candidate.query = data.query;
  if (data.action === "finish") candidate.summary = data.summary ?? "";
  if (data.action === "propose_tasks") {
    candidate.tasks = Array.isArray(data.tasks)
      ? data.tasks.map((task) => ({ title: task?.title, ...(task?.ownerKey ? { ownerKey: task.ownerKey } : {}) }))
      : data.tasks;
  }
  const parsed = AgentStep.safeParse(candidate);
  if (parsed.success) return { ok: true, step: parsed.data };
  const issue = parsed.error.issues[0];
  return { ok: false, error: `invalid ${data.action} step: ${issue ? `${issue.path.join(".") || "action"}: ${issue.message}` : "invalid"}` };
}

/** Actions that change the case: they only create a proposal, executed after a human approves it. */
export const WRITE_ACTIONS = ["propose_tasks"] as const;
export type WriteAction = (typeof WRITE_ACTIONS)[number];
export type ReadAction = Exclude<AgentAction, WriteAction | "finish">;

/** Whether `step` changes the case (and must therefore wait for a human). */
export function isWriteAction(step: AgentStep): step is Extract<AgentStep, { action: WriteAction }> {
  return (WRITE_ACTIONS as readonly string[]).includes(step.action);
}

/** Whether `step` only reads (runs at once, no approval). */
export function isReadAction(step: AgentStep): step is Extract<AgentStep, { action: ReadAction }> {
  return !isWriteAction(step) && step.action !== "finish";
}

/** What one step left for the model to read next time ("invalid" when the model's step was rejected). */
export interface Observation {
  step: number;
  action: AgentAction | "invalid";
  ok: boolean;
  content: string;
}

/** One decision of the model, as shown to the team: which action and why (no tool output). */
export interface TrailEntry {
  step: number;
  action: AgentAction | "invalid";
  reason: string;
  /** The step's arguments in one string (search query, proposed titles); "" for actions without any. */
  args: string;
}

/** The arguments of a step as one string, to show it and to detect repeated steps. */
export function stepArgs(step: AgentStep): string {
  if (step.action === "search_case") return step.query;
  if (step.action === "propose_tasks") return step.tasks.map((task) => task.title).join(" | ");
  return "";
}

/** A proposed write and what the reviewer did with it. */
export interface ProposalRecord {
  step: number;
  action: WriteAction;
  /** The tasks exactly as shown to the reviewer. */
  proposed: { title: string; ownerKey?: string }[];
  decision: "approved" | "rejected";
  /** The titles actually created (the reviewer's edited version when they edited). */
  executed: string[];
  reviewerId: string;
  note?: string;
}

export type AgentStatus = "running" | "awaiting_approval" | "done" | "stopped";

/** The result of a run, built by the finish node; a stopped run reports what it had so far. */
export interface AgentReport {
  status: "done" | "stopped";
  stopReason: string | null;
  summary: string;
  brief: SectionsContent | null;
  missing: MissingInformationItem[];
  proposals: ProposalRecord[];
  steps: number;
  costUsd: number;
  /** Model calls whose price is unknown (NVIDIA free tier): costUsd does not include them. */
  unpricedCalls: number;
}

export interface AgentLimits {
  /** Model decisions per run, including rejected (invalid) ones. */
  maxSteps: number;
  /** Cost of the agent's own decide calls; added on top of the app's AI quota, never instead of it. */
  maxCostUsd: number;
  /** Wall time per invocation (a start or a resume): time spent waiting for the reviewer does not count. */
  maxWallMs: number;
}

export const DEFAULT_LIMITS: AgentLimits = { maxSteps: 8, maxCostUsd: 0.5, maxWallMs: 120_000 };

/** The reviewer's answer to a pending write. */
export const ApprovalDecision = z.discriminatedUnion("approved", [
  z.object({
    approved: z.literal(true),
    /** The reviewer's edited titles (they may also drop tasks); the proposal as shown when absent. */
    editedTasks: z
      .array(z.object({ title: z.string().trim().min(3).max(200) }))
      .max(8)
      .optional(),
  }),
  z.object({ approved: z.literal(false), note: z.string().trim().max(500).optional() }),
]);
export type ApprovalDecision = z.infer<typeof ApprovalDecision>;
