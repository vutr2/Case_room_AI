/**
 * Keeping the retrieval service (services/rag) in sync with the app's documents (Handout 2, Bài 16).
 *
 * No "server-only" import on purpose: scripts/rag-backfill.ts runs this same code outside Next.js.
 * It only runs on the server anyway (documents.ts and the backfill script are its only callers).
 */
import { getRagClient, type RagClient } from "@ccr/ai";
import type { Prisma } from "@ccr/database";

/** A processed document with what the retrieval service needs: its case room and the organization (locale). */
export type DocumentForRag = Prisma.ClinicalDocumentGetPayload<{ include: { caseRoom: { include: { organization: true } } } }>;

/**
 * Send a document to the retrieval service (services/rag) so its passages can be retrieved.
 *
 * Returns true when the service indexed it, false when it was skipped (service not configured,
 * empty text) or failed. `rag` defaults to getRagClient(); the backfill script passes its own.
 * Never throws: a failed sync is a real error, but the upload already succeeded and must not fail
 * because of it. The failure is logged with the document id, and `npm run rag:backfill`
 * (scripts/rag-backfill.ts) sends every document again. Ingest replaces a document's chunks, so
 * sending it twice is always safe. Call it only after the transaction that saved the document
 * has committed: otherwise the service could hold a document the app rolled back.
 */
export async function syncDocumentToRag(document: DocumentForRag, rag: RagClient | null = getRagClient()): Promise<boolean> {
  if (!rag || !document.rawText.trim()) return false;
  try {
    await rag.ingest({
      organizationId: document.caseRoom.organizationId,
      caseRoomId: document.caseRoomId,
      document: {
        id: document.id,
        title: document.title,
        type: document.type,
        date: document.documentDate.toISOString().slice(0, 10),
        language: document.caseRoom.organization.locale === "vi" ? "vi" : "en",
        text: document.rawText,
      },
    });
    return true;
  } catch (error) {
    console.warn("[rag] document sync failed", { documentId: document.id, error: error instanceof Error ? error.message : String(error) });
    return false;
  }
}
