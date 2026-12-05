/**
 * Send every document of the database to the retrieval service (services/rag), Handout 2, Bài 16.
 *
 *   npm run rag:backfill                       # every organization
 *   npm run rag:backfill -- --org <organizationId>
 *
 * This is how a failed sync is repaired: an upload never fails because the service was down, it
 * only logs the error, and this script sends the documents again. Ingest replaces a document's
 * chunks, so running it twice is safe. Synthetic demo data only. Needs DATABASE_URL,
 * RAG_SERVICE_URL and RAG_SERVICE_TOKEN (from the repo's .env).
 */
import { config as loadEnv } from "dotenv";
import { getRagClient } from "@ccr/ai";
import { prisma } from "@ccr/database";
import { syncDocumentToRag } from "../apps/web/src/server/services/rag-sync";

loadEnv({ quiet: true });

/** The value after `--org`, if given. */
function organizationArg(argv: string[]): string | undefined {
  const index = argv.indexOf("--org");
  return index >= 0 ? argv[index + 1] : undefined;
}

/** Sync every document with text, one at a time, and print a line per document and a summary. */
async function main(): Promise<void> {
  const rag = getRagClient();
  if (!rag) throw new Error("Set RAG_SERVICE_URL and RAG_SERVICE_TOKEN to run the backfill.");
  const organizationId = organizationArg(process.argv.slice(2));
  const documents = await prisma.clinicalDocument.findMany({
    where: organizationId ? { caseRoom: { organizationId } } : {},
    include: { caseRoom: { include: { organization: true } } },
    orderBy: [{ caseRoomId: "asc" }, { documentDate: "asc" }],
  });
  let sent = 0;
  for (const document of documents) {
    const ok = await syncDocumentToRag(document, rag);
    if (ok) sent += 1;
    console.log(`${ok ? "sent  " : "failed"} ${document.caseRoomId.slice(0, 8)} ${document.title}`);
  }
  console.log(`Done: ${sent} of ${documents.length} documents indexed.`);
  if (sent < documents.length) process.exitCode = 1;
}

main()
  .catch((error: unknown) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(() => prisma.$disconnect());
