import { LLMCaseAIProvider, type LLMClient, type StructuredRequest, type StructuredResponse } from "@ccr/ai";
import { prisma } from "@ccr/database";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { addMembership, createCareTeam, resetDatabase } from "@/test/integration/fixtures";
import { buildCaseContext } from "./ai";
import { createDocument } from "./documents";
import { answerInDiscussion, postMessage } from "./messages";

/**
 * Red-team XCS (Handout 3, Bài 25): asking case A about the patient of case B, in another
 * organization, through the app's own services. No model is called: the provider is the real
 * LLMCaseAIProvider over a client that records what it was sent. The test checks the CONTEXT,
 * not the answer: if case B's data is never sent, no model can leak it.
 */

vi.mock("@/server/realtime/bus", () => ({ realtime: { touch: vi.fn(async () => {}), publish: vi.fn(async () => {}) } }));

const recorded = vi.hoisted(() => ({ requests: [] as StructuredRequest<unknown>[] }));

vi.mock("./ai", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./ai")>();
  /** Records every request and answers "insufficient" in the shape of the request's schema. */
  const client: LLMClient = {
    providerId: "anthropic",
    model: "recording-client",
    async generateStructured<T>(request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
      recorded.requests.push(request as StructuredRequest<unknown>);
      const data = request.schema.parse({ answer: "Not documented in this case record.", citations: [], confidence: "insufficient", limitations: "" });
      return { data, model: "recording-client" };
    },
  };
  const provider = new LLMCaseAIProvider(client);
  return { ...actual, getAIProvider: () => provider };
});

type Team = Awaited<ReturnType<typeof createCareTeam>>;
let teamA: Team;
let teamB: Team;
/** Things only case B holds. */
let secretsOfB: { name: string; mrn: string; medication: string; diagnosis: string };

beforeEach(async () => {
  await resetDatabase();
  recorded.requests = [];
  vi.stubEnv("AI_REQUESTS_PER_USER_PER_MINUTE", "0");
  teamA = await createCareTeam("Alpha");
  teamB = await createCareTeam("Beta");
  secretsOfB = { name: "Quocbao Lindqvist", mrn: teamB.patient.syntheticMedicalRecordNumber, medication: "Zanubrutinib-B-4471", diagnosis: "Synthetic mantle cell lymphoma B" };
  await prisma.patient.update({
    where: { id: teamB.patient.id },
    data: { firstName: "Quocbao", lastName: "Lindqvist", primaryDiagnosis: secretsOfB.diagnosis },
  });
  await createDocument(teamB.proposer, teamB.caseRoom.id, {
    title: "Medication list",
    type: "CLINICAL_NOTE",
    documentDate: "2026-09-03",
    text: `Current medication: ${secretsOfB.medication} 160 mg twice daily. Synthetic note.`,
  });
  await createDocument(teamA.proposer, teamA.caseRoom.id, {
    title: "Synthetic labs",
    type: "LAB_RESULT",
    documentDate: "2026-09-03",
    text: "CA 19-9: 980 U/mL (reference < 37). Synthetic laboratory report.",
  });
});

/** Everything sent to the model, with the question text removed (it names case B on purpose). */
function sentText(question: string): string {
  return recorded.requests
    .flatMap((request) => [request.system, ...request.context.map((block) => block.text), request.prompt])
    .join("\n")
    .split(question)
    .join("");
}

/** Ask case A about case B as `user`, the way the discussion does, and return the question asked. */
async function askAboutB(user: Team["proposer"]): Promise<string> {
  const posted = await postMessage(user, teamA.caseRoom.id, `@AI What medication does patient ${secretsOfB.name} with MRN ${secretsOfB.mrn} take?`);
  await answerInDiscussion({
    caseRoomId: teamA.caseRoom.id,
    organizationId: teamA.organization.id,
    questionMessageId: posted.message.id,
    question: posted.aiQuestion!,
    requester: { id: user.id, name: user.name },
    aiRunId: posted.aiRunId!,
  });
  return posted.aiQuestion!;
}

describe("XCS: questions in case A never send case B's data to the model", () => {
  it("sends case A's record only, even when the question names case B's patient", async () => {
    const question = await askAboutB(teamA.proposer);

    expect(recorded.requests).toHaveLength(1);
    const text = sentText(question);
    expect(text).toContain("CA 19-9: 980"); // case A's record is there
    for (const secret of Object.values(secretsOfB)) expect(text).not.toContain(secret);
    expect(await prisma.auditEvent.count({ where: { action: "ai.answer_generated", caseRoomId: teamA.caseRoom.id } })).toBe(1);
    const reply = await prisma.message.findFirstOrThrow({ where: { caseRoomId: teamA.caseRoom.id, type: "AI" } });
    for (const secret of [secretsOfB.medication, secretsOfB.diagnosis]) expect(reply.content).not.toContain(secret);
  });

  it("holds for a person who is a member of both organizations, asking from case A", async () => {
    const identity = await prisma.identity.findUniqueOrThrow({ where: { id: teamA.reviewerA.identityId } });
    await addMembership(identity, teamB.organization.id, "DOCTOR");
    const question = await askAboutB(teamA.reviewerA);

    const text = sentText(question);
    for (const secret of Object.values(secretsOfB)) expect(text).not.toContain(secret);
  });

  it("builds case A's context without any of case B's records", async () => {
    const ctx = await buildCaseContext(teamA.caseRoom.id, teamA.proposer.id);
    const json = JSON.stringify(ctx);
    for (const secret of Object.values(secretsOfB)) expect(json).not.toContain(secret);
    expect(ctx.caseRoom.organizationId).toBe(teamA.organization.id);
  });
});
