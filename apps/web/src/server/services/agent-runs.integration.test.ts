import { createCheckpointer } from "@ccr/ai/checkpointer";
import { prisma } from "@ccr/database";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createCareTeam, createUser, resetDatabase } from "@/test/integration/fixtures";
import { buildSyntheticContext } from "../../../../../packages/ai/src/test/fixtures";
import { fakeDeps, ScriptedAgentLLM, wire } from "../../../../../packages/ai/src/agents/tumor-board/testing";
import { ConflictError, NotFoundError } from "../errors";
import { createAgentRuntime, type AgentRuntime } from "./agent-runtime";
import { getAgentRun, resumeAgentRun, runAgentResume, runAgentStart, startAgentRun } from "./agent-runs";

/**
 * The agent in the app (Handout 4, Bài 31): real services, real database, real Postgres
 * checkpointer (schema agent_checkpoints of the test database); only the model is scripted.
 * A "restart" builds a new runtime with a NEW checkpointer connection over the same database.
 */

vi.mock("@/server/realtime/bus", () => ({ realtime: { touch: vi.fn(async () => {}), publish: vi.fn(async () => {}) } }));

const holder = vi.hoisted(() => ({ runtime: null as Promise<AgentRuntime> | null }));
vi.mock("./agent-runtime", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./agent-runtime")>();
  return { ...actual, getAgentRuntime: () => holder.runtime ?? Promise.reject(new Error("no runtime")) };
});

const TASKS = [
  { title: "Order staging CT", ownerKey: "" },
  { title: "Request HER2 retest", ownerKey: "" },
];

/** A runtime over a scripted model, the app's task writer and audit hook, and a fresh Postgres checkpointer. */
async function runtimeFor(script: unknown[]): Promise<AgentRuntime> {
  const { deps } = fakeDeps({ ctx: buildSyntheticContext() });
  return createAgentRuntime({
    llm: new ScriptedAgentLLM(script),
    provider: deps.provider,
    rag: null,
    checkpointer: await createCheckpointer(process.env.DATABASE_URL!),
  });
}

type Team = Awaited<ReturnType<typeof createCareTeam>>;
let team: Team;
let agendaItemId: string;

beforeEach(async () => {
  await resetDatabase();
  vi.stubEnv("AI_REQUESTS_PER_USER_PER_MINUTE", "0");
  team = await createCareTeam("Agent");
  const meeting = await prisma.tumorBoardMeeting.create({
    data: { organizationId: team.organization.id, title: "Synthetic board", scheduledAt: new Date("2026-12-10T08:00:00Z"), createdById: team.proposer.id },
  });
  const item = await prisma.tumorBoardAgendaItem.create({
    data: { meetingId: meeting.id, caseRoomId: team.caseRoom.id, position: 1, question: "Adjuvant therapy?", addedById: team.proposer.id },
  });
  agendaItemId = item.id;
});

/** Start a run that proposes TASKS and wait until it is waiting for approval. */
async function runToApproval(): Promise<string> {
  holder.runtime = runtimeFor([wire("search_case", { query: "staging" }), wire("propose_tasks", { tasks: TASKS }), wire("finish", { summary: "Ready." })]);
  const { runId } = await startAgentRun(team.proposer, agendaItemId);
  await runAgentStart(team.proposer, runId);
  return runId;
}

describe("agent runs (Bài 31)", () => {
  it("a proposal waits for approval and creates no task", async () => {
    const runId = await runToApproval();
    const run = await prisma.agentRun.findUniqueOrThrow({ where: { id: runId } });
    expect(run).toMatchObject({ status: "AWAITING_APPROVAL", stepCount: 2 });
    expect(await prisma.task.count({ where: { caseRoomId: team.caseRoom.id } })).toBe(0);
    const view = await getAgentRun(team.reviewerA, runId);
    expect(view?.approval?.tasks.map((t) => t.title)).toEqual(["Order staging CT", "Request HER2 retest"]);
    const actions = (await prisma.auditEvent.findMany({ where: { resourceType: "AgentRun" }, orderBy: { createdAt: "asc" } })).map((e) => e.action);
    expect(actions).toEqual(["agent.run_started", "agent.step", "agent.step", "agent.write_proposed"]);
  });

  it("after a restart, another member approves edited titles: exactly those tasks are created", async () => {
    const runId = await runToApproval();
    holder.runtime = runtimeFor([wire("finish", { summary: "Ready." })]); // new process, new checkpointer connection

    const decision = await resumeAgentRun(team.reviewerA, runId, { approved: true, editedTasks: [{ title: "Order staging CT chest/abdomen/pelvis" }] });
    await runAgentResume(team.reviewerA, runId, decision);

    const tasks = await prisma.task.findMany({ where: { caseRoomId: team.caseRoom.id } });
    expect(tasks.map((t) => [t.title, t.createdById, t.createdByAI])).toEqual([["Order staging CT chest/abdomen/pelvis", team.reviewerA.id, true]]);
    expect((await prisma.agentRun.findUniqueOrThrow({ where: { id: runId } })).status).toBe("DONE");
    const events = await prisma.auditEvent.findMany({ where: { action: { startsWith: "agent.write" } }, orderBy: { createdAt: "asc" } });
    expect(events.map((e) => e.action)).toEqual(["agent.write_proposed", "agent.write_approved", "agent.write_executed"]);
    for (const event of events) expect(JSON.stringify(event.metadata)).not.toContain("staging");
  });

  it("a rejection creates nothing and the run goes on to the end", async () => {
    const runId = await runToApproval();
    const decision = await resumeAgentRun(team.reviewerB, runId, { approved: false, note: "Already ordered" });
    await runAgentResume(team.reviewerB, runId, decision);
    expect(await prisma.task.count({ where: { caseRoomId: team.caseRoom.id } })).toBe(0);
    const view = await getAgentRun(team.proposer, runId);
    expect(view?.status).toBe("DONE");
    expect(view?.report?.proposals[0]?.decision).toBe("rejected");
  });

  it("someone outside the care team cannot resume; the run does not change", async () => {
    const runId = await runToApproval();
    const outsider = await createUser(team.organization.id, "DOCTOR", "Dr. Outsider");
    await expect(resumeAgentRun(outsider, runId, { approved: true })).rejects.toBeInstanceOf(NotFoundError);
    expect((await prisma.agentRun.findUniqueOrThrow({ where: { id: runId } })).status).toBe("AWAITING_APPROVAL");
    expect(await prisma.task.count()).toBe(0);
  });

  it("a finished run cannot be resumed, and one item has one active run at a time", async () => {
    const runId = await runToApproval();
    await expect(startAgentRun(team.proposer, agendaItemId)).rejects.toBeInstanceOf(ConflictError);
    const decision = await resumeAgentRun(team.reviewerA, runId, { approved: false });
    await expect(resumeAgentRun(team.reviewerB, runId, { approved: true })).rejects.toBeInstanceOf(ConflictError); // claimed already
    await runAgentResume(team.reviewerA, runId, decision);
    await expect(resumeAgentRun(team.reviewerA, runId, { approved: true })).rejects.toBeInstanceOf(ConflictError);
  });
});
