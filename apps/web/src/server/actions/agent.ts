"use server";

import { after } from "next/server";
import { runAction } from "../action-result";
import { requireUser } from "../auth/session";
import {
  getLatestAgentRunForAgendaItem,
  resumeAgentRun,
  runAgentResume,
  runAgentStart,
  startAgentRun,
  type AgentRunView,
} from "../services/agent-runs";

/**
 * Server actions of the tumor board preparation agent (Handout 4, Bài 31). Each one checks the
 * session and access in the service; the model work runs after the response (`after()`).
 */

/** Start the agent on an agenda item; it works in the background. */
export async function startAgentRunAction(agendaItemId: string) {
  return runAction(async () => {
    const user = await requireUser();
    const { runId } = await startAgentRun(user, agendaItemId);
    after(() => runAgentStart(user, runId));
    return { runId };
  });
}

/** Approve (optionally with edited titles) or reject the agent's pending proposal; the run continues in the background. */
export async function resumeAgentRunAction(runId: string, decision: unknown) {
  return runAction(async () => {
    const user = await requireUser();
    const parsed = await resumeAgentRun(user, runId, decision);
    after(() => runAgentResume(user, runId, parsed));
    return null;
  });
}

/** The latest run of an agenda item for the panel (null when none, or the case is not visible). */
export async function latestAgentRunAction(agendaItemId: string) {
  return runAction(async (): Promise<AgentRunView | null> => {
    const user = await requireUser();
    return getLatestAgentRunForAgendaItem(user, agendaItemId);
  });
}
