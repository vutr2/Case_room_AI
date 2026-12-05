import { randomUUID } from "node:crypto";
import { afterAll, describe, expect, it } from "vitest";
import { getRagClient } from "./get-rag-client";

/**
 * The access boundary, tested against a running retrieval service (Handout 2, Bài 16, point 5).
 *
 * Skipped without RAG_SERVICE_URL / RAG_SERVICE_TOKEN. Uses random organization, case and
 * document ids on every run, and deletes its document afterwards. The service already filters by
 * organization and case; this checks it from the caller's side, through the real HTTP contract,
 * because a filter that exists but is not applied on one path leaks a patient's record.
 */
// A long timeout: the service loads its embedding model on the first ingest after a start (about 10 s),
// longer than the app's 4 s default.
const rag = getRagClient({ ...process.env, RAG_SERVICE_TIMEOUT_MS: "60000" });
const run = rag ? describe : describe.skip;

const TEXT = "SYNTHETIC TEST DOCUMENT. Pathology: invasive ductal carcinoma, HER2 positive (3+), Ki-67 45%.";

run("retrieval service access boundary", () => {
  const caseRoomId = `it-case-${randomUUID()}`;
  const organizationA = `it-org-a-${randomUUID()}`;
  const organizationB = `it-org-b-${randomUUID()}`;
  const documentId = `it-doc-${randomUUID()}`;

  afterAll(async () => {
    await rag?.deleteDocument({ organizationId: organizationA, caseRoomId, documentId });
  });

  it("indexes a synthetic document for organization A", async () => {
    const response = await rag!.ingest({
      organizationId: organizationA,
      caseRoomId,
      document: { id: documentId, title: "Pathology", type: "PATHOLOGY_REPORT", date: "2026-10-01", language: "en", text: TEXT },
    });
    expect(response.documentId).toBe(documentId);
  });

  it("never returns it to organization B, even with the same case room id", async () => {
    const response = await rag!.retrieve({ organizationId: organizationB, caseRoomId, query: "HER2 Ki-67", kinds: ["document"] });
    expect(response.passages).toEqual([]);
  });

  it("returns it to organization A, word for word", async () => {
    const response = await rag!.retrieve({ organizationId: organizationA, caseRoomId, query: "HER2 Ki-67", kinds: ["document"] });
    expect(response.passages.length).toBeGreaterThan(0);
    for (const passage of response.passages) expect(TEXT).toContain(passage.text);
  });

  it("returns nothing once the document is deleted", async () => {
    await rag!.deleteDocument({ organizationId: organizationA, caseRoomId, documentId });
    const response = await rag!.retrieve({ organizationId: organizationA, caseRoomId, query: "HER2 Ki-67", kinds: ["document"] });
    expect(response.passages).toEqual([]);
  });
});
