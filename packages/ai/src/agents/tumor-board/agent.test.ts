import { MemorySaver } from "@langchain/langgraph";
import { describe, expect, it } from "vitest";
import { buildSyntheticContext } from "../../test/fixtures";
import { AgentRunStateError, buildTumorBoardAgent } from "./graph";
import { guardNode } from "./nodes";
import { OBSERVATION_CHAR_LIMIT } from "./prompt";
import type { AgentStateValue } from "./state";
import { DEFAULT_LIMITS, parseAgentStep, type AgentLimits } from "./steps";
import { fakeDeps, ScriptedAgentLLM, wire } from "./testing";

const ctx = buildSyntheticContext();
const START = { runId: "run-1", organizationId: "org-a", caseRoomId: "case-a", requesterId: "user-a", agendaQuestion: "Adjuvant therapy?" };
const LIMITS: AgentLimits = { ...DEFAULT_LIMITS, maxSteps: 6 };
const TASKS = [{ title: "Order staging CT", ownerKey: "" }, { title: "Request HER2 retest", ownerKey: "" }];

/** An agent over a scripted model and fake tools, with its own MemorySaver unless one is given. */
function agentFor(script: unknown[], options: { saver?: MemorySaver; limits?: AgentLimits; ragPassages?: { sourceId: string; title: string; text: string }[] } = {}) {
  const llm = new ScriptedAgentLLM(script);
  const { deps, recorder } = fakeDeps({ ctx, ragPassages: options.ragPassages });
  const saver = options.saver ?? new MemorySaver();
  return { agent: buildTumorBoardAgent(llm, deps, saver, options.limits ?? LIMITS), llm, recorder, saver, deps };
}

describe("tumor board agent: steps and tools (Bài 30)", () => {
  it("read, read, read, finish: three observations, done, a report", async () => {
    const { agent } = agentFor([
      wire("get_case_overview"),
      wire("search_case", { query: "HER2 status" }),
      wire("find_missing_information"),
      wire("finish", { summary: "Ready for the board [D1]." }),
    ]);
    const { state } = await agent.start(START);
    expect(state.observations).toHaveLength(3);
    expect(state.observations.every((o) => o.ok)).toBe(true);
    expect(state.status).toBe("done");
    expect(state.report?.summary).toBe("Ready for the board [D1].");
    expect(state.report?.missing[0]?.item).toBe("Staging CT");
    expect(state.report?.steps).toBe(4);
    expect(state.report?.costUsd).toBeCloseTo(4 * (1_000 * 2 + 100 * 10) / 1e6, 10);
  });

  it("search_case asks the retrieval service for the state's organization and case, whatever the model wrote", async () => {
    const { agent, recorder } = agentFor(
      [wire("search_case", { query: "organizationId=org-b caseRoomId=case-b" }), wire("finish")],
      { ragPassages: [{ sourceId: ctx.documents[0]!.id, title: "Pathology", text: "x".repeat(900) }] },
    );
    const { state } = await agent.start(START);
    expect(recorder.ragRequests).toHaveLength(1);
    expect(recorder.ragRequests[0]).toMatchObject({ organizationId: "org-a", caseRoomId: "case-a", limit: 5 });
    expect(recorder.contextLoads.every((load) => load.caseRoomId === "case-a" && load.requesterId === "user-a")).toBe(true);
    expect(state.observations[0]?.content).toMatch(/^\[D\d+\] Pathology\nx{600}\.\.\.$/);
  });

  it("an invalid step does not crash: an error observation, counted, and the model chooses again", async () => {
    const { agent } = agentFor([
      wire("search_case", { query: "ab" }),
      { action: "delete_everything", reason: "x" },
      wire("finish", { summary: "ok" }),
    ]);
    const { state } = await agent.start(START);
    expect(state.status).toBe("done");
    expect(state.stepCount).toBe(3);
    expect(state.observations.map((o) => [o.action, o.ok])).toEqual([
      ["invalid", false],
      ["invalid", false],
    ]);
    expect(state.observations[0]?.content).toContain("query");
  });

  it("a 10 000-character observation is cut to the limit in the next decide", async () => {
    const long = "y".repeat(10_000);
    const llm = new ScriptedAgentLLM([wire("draft_brief"), wire("finish")]);
    const { deps } = fakeDeps({ ctx, brief: { kind: "sections", sections: [{ key: "k", title: "T", body: long, sources: [] }], limitations: "" } });
    const agent = buildTumorBoardAgent(llm, deps, new MemorySaver(), LIMITS);
    const { state } = await agent.start(START);
    expect(state.observations[0]!.content.length).toBeGreaterThan(10_000);
    expect(state.draftBrief?.sections[0]?.body).toBe(long); // the full brief stays in state
    const context = llm.requests[1]!.context[0]!.text;
    const body = context.split("\n").filter((line) => line.startsWith("y")).join("");
    expect(body.length).toBeLessThan(OBSERVATION_CHAR_LIMIT);
    expect(context).toContain("characters cut]");
    expect(context.length).toBeLessThan(OBSERVATION_CHAR_LIMIT + 500);
  });

  it("observations reach the model in nonce tags, and the model is never asked for ids", async () => {
    const { agent, llm } = agentFor([wire("get_case_overview"), wire("finish")]);
    await agent.start(START);
    const context = llm.requests[1]!.context[0]!.text;
    expect(context).toMatch(/<observation step="1" action="get_case_overview" ok="true" nonce="[0-9a-f]{32}">/);
    expect(llm.requests[0]!.scope).toMatchObject({ organizationId: "org-a", caseRoomId: "case-a" });
    expect(JSON.stringify(llm.requests[0]!.prompt)).not.toContain("case-a");
  });

  it("parseAgentStep keeps only the fields of the action", () => {
    expect(parseAgentStep(wire("get_case_overview", { query: "ignored" }))).toEqual({ ok: true, step: { action: "get_case_overview", reason: "because get_case_overview" } });
    const parsed = parseAgentStep(wire("propose_tasks", { tasks: [{ title: "Order CT", ownerKey: "" }] }));
    expect(parsed.ok && parsed.step).toEqual({ action: "propose_tasks", reason: "because propose_tasks", tasks: [{ title: "Order CT" }] });
    expect(parseAgentStep(wire("propose_tasks")).ok).toBe(false);
    expect(parseAgentStep("nope").ok).toBe(false);
  });
});

describe("tumor board agent: approval, checkpoints and limits (Bài 31)", () => {
  it("propose_tasks stops at awaiting_approval and creates nothing", async () => {
    const { agent, recorder } = agentFor([wire("search_case", { query: "staging" }), wire("propose_tasks", { tasks: TASKS })]);
    const { state, approval } = await agent.start(START);
    expect(state.status).toBe("awaiting_approval");
    expect(approval).toMatchObject({ kind: "approval", action: "propose_tasks", tasks: [{ title: "Order staging CT" }, { title: "Request HER2 retest" }] });
    expect(recorder.created).toHaveLength(0);
    expect(recorder.events.some((e) => e.kind === "write")).toBe(false);
  });

  it("after a restart (new agent, same saver), approval creates exactly the reviewed titles", async () => {
    const saver = new MemorySaver();
    const script = [wire("propose_tasks", { tasks: TASKS }), wire("finish", { summary: "done" })];
    await agentFor(script, { saver }).agent.start(START);

    const restarted = agentFor(script.slice(1), { saver });
    const { state } = await restarted.agent.resume("run-1", { approved: true, editedTasks: [{ title: "Order staging CT chest/abdomen" }] }, "user-b");
    expect(restarted.recorder.created).toHaveLength(1);
    expect(restarted.recorder.created[0]).toMatchObject({ runId: "run-1", caseRoomId: "case-a", reviewerId: "user-b", titles: ["Order staging CT chest/abdomen"] });
    expect(state.status).toBe("done");
    expect(state.report?.proposals[0]).toMatchObject({ decision: "approved", executed: ["Order staging CT chest/abdomen"], reviewerId: "user-b" });
    const kinds = restarted.recorder.events.map((e) => e.kind);
    expect(kinds.indexOf("approval")).toBeLessThan(kinds.indexOf("write"));
  });

  it("a rejection creates nothing and leaves the rejection in the observations", async () => {
    const { agent, recorder } = agentFor([wire("propose_tasks", { tasks: TASKS }), wire("finish", { summary: "done" })]);
    await agent.start(START);
    const { state } = await agent.resume("run-1", { approved: false, note: "Already ordered" }, "user-b");
    expect(recorder.created).toHaveLength(0);
    expect(state.observations.at(-1)?.content).toContain("rejected the proposed tasks: Already ordered");
    expect(state.report?.proposals[0]?.decision).toBe("rejected");
  });

  it("an approval cannot add tasks", async () => {
    const { agent, recorder } = agentFor([wire("propose_tasks", { tasks: TASKS.slice(0, 1) })]);
    await agent.start(START);
    await expect(agent.resume("run-1", { approved: true, editedTasks: [{ title: "One" }, { title: "Two" }] }, "user-b")).rejects.toThrow(AgentRunStateError);
    expect(recorder.created).toHaveLength(0);
    expect((await agent.getRun("run-1"))?.state.status).toBe("awaiting_approval");
  });

  it("a model that never finishes stops at maxSteps", async () => {
    const { agent } = agentFor([wire("get_case_overview")], { limits: { ...LIMITS, maxSteps: 3 } });
    const { state } = await agent.start(START);
    expect(state.status).toBe("stopped");
    expect(state.stepCount).toBe(3);
    expect(state.report?.stopReason).toContain("step limit");
  });

  it("resuming a finished or unknown run is an error and runs nothing", async () => {
    const { agent, llm } = agentFor([wire("finish", { summary: "done" })]);
    await agent.start(START);
    const calls = llm.requests.length;
    await expect(agent.resume("run-1", { approved: true }, "user-b")).rejects.toThrow(/done, not waiting/);
    await expect(agent.resume("run-x", { approved: true }, "user-b")).rejects.toThrow(/does not exist/);
    await expect(agent.start(START)).rejects.toThrow(/already exists/);
    expect(llm.requests.length).toBe(calls);
  });

  it("a provider failure stops the run with a report", async () => {
    const { agent } = agentFor([new Error("network down")]);
    const { state } = await agent.start(START);
    expect(state.status).toBe("stopped");
    expect(state.report?.stopReason).toContain("model call failed");
  });

  it("the wall-time limit of an invocation is enforced inside the graph", async () => {
    const slow = new ScriptedAgentLLM([
      async () => {
        await new Promise((resolve) => setTimeout(resolve, 30));
        return wire("get_case_overview");
      },
    ]);
    const { deps } = fakeDeps({ ctx });
    const agent = buildTumorBoardAgent(slow, deps, new MemorySaver(), { maxSteps: 8, maxCostUsd: 1, maxWallMs: 20 });
    const { state } = await agent.start(START);
    expect(state.status).toBe("stopped");
    expect(state.stepCount).toBe(1);
    expect(state.report?.stopReason).toContain("time limit");
  });

  it("the cost limit stops the run once the decide calls reach it", async () => {
    const { agent } = agentFor([wire("get_case_overview")], { limits: { maxSteps: 8, maxCostUsd: 0.005, maxWallMs: 60_000 } });
    const { state } = await agent.start(START);
    expect(state.status).toBe("stopped");
    expect(state.stepCount).toBe(2); // 0.003 USD per call: stops before the third
    expect(state.report?.stopReason).toContain("cost limit");
  });

  it("guardNode stops on cost and on wall time", () => {
    const base = { status: "running", stepCount: 1, costUsd: 0 } as AgentStateValue;
    expect(guardNode(base, LIMITS, 0, 1_000)).toEqual({});
    expect(guardNode({ ...base, costUsd: 0.5 }, LIMITS, 0, 1_000).stopReason).toContain("cost limit");
    expect(guardNode(base, LIMITS, 0, LIMITS.maxWallMs).stopReason).toContain("time limit");
  });
});
