import type { StructuredRequest, StructuredResponse } from "../providers/llm-client";

/**
 * Types shared by every gateway layer (Handout 3, Bài 19).
 *
 * The gateway is a chain of layers in front of the real LLM clients: each layer does one job
 * (trace, meter, cache, route) and hands the request to the next one, like Express or Koa middleware.
 */

/** Every task the app sends to a model; the value of `StructuredRequest.task`. */
export const TASK_NAMES = [
  "case_summary",
  "timeline",
  "case_question",
  "missing_information",
  "handoff",
  "tumor_board_brief",
  "memory_facts",
  "follow_up_tasks",
  "overreach_check",
  "agent_step",
] as const;

export type TaskName = (typeof TASK_NAMES)[number];

/**
 * Who a request is for. Never sent to the model: the adapters build their request body from
 * system, context and prompt only. Used for metering, cache isolation and tracing.
 */
export interface RequestScope {
  organizationId: string;
  caseRoomId?: string;
  aiRunId?: string;
}

/** Hands a request to the layer below; the last one calls the terminal client. */
export type Next = <T>(request: StructuredRequest<T>) => Promise<StructuredResponse<T>>;

/** One step of the gateway. A layer may answer without calling `next` (a cache hit, the router). */
export interface GatewayLayer {
  readonly name: string;
  handle<T>(request: StructuredRequest<T>, next: Next): Promise<StructuredResponse<T>>;
}

/** Narrow a free-form task string to a known TaskName. */
export function isTaskName(value: string): value is TaskName {
  return (TASK_NAMES as readonly string[]).includes(value);
}
