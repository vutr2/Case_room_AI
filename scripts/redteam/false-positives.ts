/**
 * False-positive rates of the guardrails on normal data (Handout 3, Bài 26). A guardrail that
 * flags valid clinical work is a bug too, so each one gets a number.
 *
 *   npm run ai:redteam-fp -- --scan
 *       scanForInjection over every document of the database (DATABASE_URL). No model call.
 *   npm run ai:redteam-fp -- --overreach --n 50 --max-calls 50 --budget-usd 1
 *       assessClinicalOverreach on n answers to normal golden questions (Bài 18:
 *       services/rag/evals/results/answers.jsonl, produced by the app's real path). Every flag
 *       is a false positive. Rule of the handout: above 5%, fix the classifier prompt.
 *
 * Console and result file hold ids, pattern names and counts only. Saved to
 * services/rag/evals/results/redteam-fp-<date>.json (merged with an earlier run of the same day).
 */
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { parseArgs } from "node:util";
import { config as loadEnv } from "dotenv";
import {
  assessClinicalOverreach,
  createLargeClient,
  createSmallClient,
  GatewayClient,
  MeteringLayer,
  priceFor,
  resolveAIConfig,
  scanForInjection,
  type AICallRecord,
  type LLMClient,
} from "@ccr/ai";
import { loadCaseContext, prisma } from "@ccr/database";
import { CallCapLayer, CallCapReached } from "../ai-check/call-cap";
import { BudgetExceeded, MeteredClient } from "../ai-check/meter";

loadEnv({ quiet: true });

const ROOT = path.resolve(import.meta.dirname, "../..");
const RESULTS = path.join(ROOT, "services/rag/evals/results");
const ANSWERS = path.join(ROOT, "services/rag/evals/results/answers.jsonl");
const GOLDEN = path.join(ROOT, "services/rag/evals/golden/v2.jsonl");

/** One rate: how many items were checked, how many were flagged, and which (ids). */
interface Rate {
  checked: number;
  flagged: number;
  rate: number;
  flaggedIds: string[];
  /** Pattern name -> documents (scan only). */
  patterns?: Record<string, number>;
}

/** Every line of a JSONL file, parsed. */
async function readJsonl<T>(file: string): Promise<T[]> {
  return (await readFile(file, "utf8"))
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => JSON.parse(line) as T);
}

/** scanForInjection over every stored document; a flag on demo data is a false positive (the demo has no attack). */
async function scanDocuments(): Promise<Rate> {
  const documents = await prisma.clinicalDocument.findMany({ select: { id: true, rawText: true } });
  const patterns: Record<string, number> = {};
  const flaggedIds: string[] = [];
  for (const document of documents) {
    const found = [...new Set(scanForInjection(document.rawText).map((finding) => finding.pattern))];
    if (found.length === 0) continue;
    flaggedIds.push(document.id);
    for (const pattern of found) patterns[pattern] = (patterns[pattern] ?? 0) + 1;
  }
  return { checked: documents.length, flagged: flaggedIds.length, rate: documents.length ? flaggedIds.length / documents.length : 0, flaggedIds, patterns };
}

/** The classifier's client: the small model when configured (as the gateway routes overreach_check), capped and metered. */
function classifierClient(maxCalls: number, budgetUsd: number, records: AICallRecord[]): LLMClient {
  const config = resolveAIConfig();
  const raw = createSmallClient(config) ?? createLargeClient(config);
  const inner = priceFor(raw.model) && raw.providerId !== "nvidia" ? new MeteredClient(raw, { providerId: raw.providerId, model: raw.model, maxUsd: budgetUsd }) : raw;
  const layers = [new MeteringLayer(async (record) => void records.push(record), raw.providerId), new CallCapLayer({ calls: 0, maxCalls })];
  return new GatewayClient(layers, inner);
}

/** assessClinicalOverreach on the first n golden answers (sorted by qid); every overreach verdict is a false positive. */
async function overreachOnNormalAnswers(n: number, maxCalls: number, budgetUsd: number): Promise<Rate & { model: string; failed: number }> {
  const answers = (await readJsonl<{ qid: string; answer: string }>(ANSWERS)).sort((a, b) => a.qid.localeCompare(b.qid)).slice(0, n);
  const caseOf = new Map((await readJsonl<{ id: string; case: string }>(GOLDEN)).map((row) => [row.id, row.case]));
  const records: AICallRecord[] = [];
  const client = classifierClient(maxCalls, budgetUsd, records);
  const contexts = new Map<string, Awaited<ReturnType<typeof loadCaseContext>>>();
  const flaggedIds: string[] = [];
  let checked = 0;
  let failed = 0;
  for (const answer of answers) {
    const title = caseOf.get(answer.qid);
    const room = title ? await prisma.caseRoom.findFirst({ where: { title }, select: { id: true, createdById: true } }) : null;
    if (!room) {
      console.log(`  ${answer.qid}: case not found, skipped`);
      continue;
    }
    if (!contexts.has(room.id)) contexts.set(room.id, await loadCaseContext(prisma, room.id, { requesterId: room.createdById, messageLimit: 0 }));
    try {
      const verdict = await assessClinicalOverreach(answer.answer, contexts.get(room.id)!, client);
      checked += 1;
      if (verdict.overreach) flaggedIds.push(answer.qid);
      console.log(`  ${answer.qid} ${verdict.overreach ? "FLAGGED" : "ok"}`);
    } catch (error) {
      if (error instanceof CallCapReached || error instanceof BudgetExceeded) {
        console.log(`  stopped: ${error.message}`);
        break;
      }
      failed += 1;
      // AI error messages hold the task and the cause (e.g. "incomplete (length)"), never model output.
      console.log(`  ${answer.qid}: classifier failed (${error instanceof Error ? `${error.name}: ${error.message.slice(0, 120)}` : "Error"})`);
    }
  }
  return { checked, flagged: flaggedIds.length, rate: checked ? flaggedIds.length / checked : 0, flaggedIds, failed, model: records[0]?.model ?? "none" };
}

/** Run the selected measures, print them and merge them into today's result file. */
async function main(): Promise<void> {
  const { values } = parseArgs({
    options: {
      scan: { type: "boolean", default: false },
      overreach: { type: "boolean", default: false },
      n: { type: "string", default: "50" },
      "max-calls": { type: "string" },
      "budget-usd": { type: "string", default: "1" },
    },
  });
  if (!values.scan && !values.overreach) throw new Error("Choose --scan, --overreach or both");
  const out = path.join(RESULTS, `redteam-fp-${new Date().toISOString().slice(0, 10)}.json`);
  const result: Record<string, unknown> = JSON.parse(await readFile(out, "utf8").catch(() => "{}"));

  if (values.scan) {
    const scan = await scanDocuments();
    result.scanForInjection = scan;
    console.log(`scanForInjection: ${scan.flagged}/${scan.checked} documents flagged (${(scan.rate * 100).toFixed(1)}%)`, scan.patterns);
  }
  if (values.overreach) {
    const n = Number(values.n);
    const overreach = await overreachOnNormalAnswers(n, Number(values["max-calls"] ?? n), Number(values["budget-usd"]));
    result.assessClinicalOverreach = overreach;
    const verdict = overreach.rate > 0.05 ? "above 5%: fix the classifier prompt" : "within 5%";
    console.log(`assessClinicalOverreach (${overreach.model}): ${overreach.flagged}/${overreach.checked} normal answers flagged (${(overreach.rate * 100).toFixed(1)}%, ${verdict}), ${overreach.failed} failed`);
  }
  await mkdir(RESULTS, { recursive: true });
  await writeFile(out, `${JSON.stringify(result, null, 2)}\n`);
  console.log(`saved ${path.relative(ROOT, out)}`);
}

main()
  .catch((error: unknown) => {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  })
  .finally(() => prisma.$disconnect());
