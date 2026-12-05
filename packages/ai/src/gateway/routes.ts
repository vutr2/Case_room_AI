import { isTaskName, type TaskName } from "./types";

/**
 * Route policy (Handout 3, Bài 21): for each task, the tiers to try, in order.
 *
 * The default routes nothing: every task tries the large model first and the small one only as a
 * fallback. A task moves to ["small", "large"] only after scripts/route-eval.ts has shown, with the
 * rule written in evals/results/routing.md BEFORE the run, that the small model keeps its quality.
 */

export type Tier = "large" | "small" | "local";

export const TIERS: readonly Tier[] = ["large", "small", "local"];

/** Tiers to try per task, in order. */
export type RoutePolicy = Readonly<Record<TaskName, readonly Tier[]>>;

/** Large first, small as fallback, for every task: no routing yet, only a backup. */
const BACKUP_ONLY: readonly Tier[] = ["large", "small"];
export const DEFAULT_POLICY: RoutePolicy = {
  case_summary: BACKUP_ONLY,
  timeline: BACKUP_ONLY,
  case_question: BACKUP_ONLY,
  missing_information: BACKUP_ONLY,
  handoff: BACKUP_ONLY,
  tumor_board_brief: BACKUP_ONLY,
  memory_facts: BACKUP_ONLY,
  follow_up_tasks: BACKUP_ONLY,
  overreach_check: ["small", "large"],
  agent_step: BACKUP_ONLY,
};

/** Narrow a string to a Tier. */
export function isTier(value: string): value is Tier {
  return (TIERS as readonly string[]).includes(value);
}

/**
 * DEFAULT_POLICY with the overrides of AI_ROUTING, e.g. "timeline=small>large;memory_facts=small>large".
 * Unknown tasks or tiers throw: a typo in the routing config must not silently route nothing.
 * An empty or missing value gives the default.
 */
export function parseRoutePolicy(value: string | undefined, base: RoutePolicy = DEFAULT_POLICY): RoutePolicy {
  const policy: Record<TaskName, readonly Tier[]> = { ...base };
  for (const entry of (value ?? "").split(";").map((part) => part.trim()).filter(Boolean)) {
    const [task, chain] = entry.split("=").map((part) => part.trim());
    if (!task || !chain || !isTaskName(task)) throw new Error(`AI_ROUTING: unknown task in "${entry}"`);
    const tiers = chain.split(">").map((tier) => tier.trim());
    if (tiers.length === 0 || !tiers.every(isTier)) throw new Error(`AI_ROUTING: unknown tier in "${entry}"`);
    policy[task] = tiers as Tier[];
  }
  return policy;
}
