/**
 * Compare two model tiers on one task before routing it (Handout 3, Bài 21).
 *
 *   npm run ai:route-eval -- --task timeline --candidate small --baseline large --n 8 \
 *     --max-calls 16 --budget-usd 1 --labels services/rag/evals/routing/timeline-labels.jsonl
 *
 * For `n` synthetic demo cases it extracts the timeline of every document with both tiers, through
 * the gateway with metering, and reports event F1 of the candidate against the baseline's output
 * and, when a labels file is given, of both tiers against the hand labels. The decision follows the
 * rule passed as --min-quality-ratio and --max-cost-ratio, which must be the rule written in
 * services/rag/evals/results/routing.md BEFORE the run.
 *
 * Spending is capped twice: --max-calls stops the run before one call too many (the only cap for
 * models without a price, e.g. NVIDIA's catalog), and models with a price go through the meter of
 * scripts/ai-check/meter.ts, which refuses any call that may not fit in --budget-usd. Only timeline
 * is supported: other tasks need their own measure (case_question: export answers, judge them).
 */
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { parseArgs } from "node:util";
import { config as loadEnv } from "dotenv";
import {
  createLargeClient,
  createSmallClient,
  GatewayClient,
  isTier,
  LLMCaseAIProvider,
  MeteringLayer,
  priceFor,
  resolveAIConfig,
  type AICallRecord,
  type ExtractedTimelineEvent,
  type LLMClient,
  type Tier,
} from "@ccr/ai";
import { loadCaseContext, prisma } from "@ccr/database";
import { CallCapLayer } from "./ai-check/call-cap";
import { MeteredClient } from "./ai-check/meter";
import { decideRoute, timelineF1, type F1, type TimelineEventLike } from "./route-eval/compare";

loadEnv({ quiet: true });

const ROOT = path.resolve(import.meta.dirname, "..");
const RESULTS = path.join(ROOT, "services/rag/evals/results");

/** A metered, capped client of `tier`, and the records of its calls. */
function tierClient(tier: Tier, counter: { calls: number; maxCalls: number }, budgetUsd: number): { client: LLMClient; records: AICallRecord[] } {
  const config = resolveAIConfig();
  const raw = tier === "large" ? createLargeClient(config) : tier === "small" ? createSmallClient(config) : undefined;
  if (!raw) throw new Error(`Tier ${tier} has no model configured (set ${config.provider.toUpperCase()}_SMALL_MODEL)`);
  // A priced model also goes through the budget meter, which reserves the worst case before each call.
  const inner: LLMClient =
    priceFor(raw.model) && raw.providerId !== "nvidia" ? new MeteredClient(raw, { providerId: raw.providerId, model: raw.model, maxUsd: budgetUsd }) : raw;
  const records: AICallRecord[] = [];
  const layers = [new MeteringLayer(async (record) => void records.push(record), raw.providerId), new CallCapLayer(counter)];
  return { client: new GatewayClient(layers, inner), records };
}

/** Total cost of the records, or null when any call has no price. */
function totalCost(records: readonly AICallRecord[]): number | null {
  if (records.some((record) => record.status !== "error" && record.costUsd === undefined)) return null;
  return records.reduce((sum, record) => sum + (record.costUsd ?? 0), 0);
}

/** Hand labels: one JSON line per case, { "caseTitle": ..., "events": [{ date, eventType, title }] }. */
async function loadLabels(file: string | undefined): Promise<Map<string, TimelineEventLike[]>> {
  if (!file) return new Map();
  const lines = (await readFile(file, "utf8")).split("\n").filter((line) => line.trim());
  return new Map(lines.map((line) => JSON.parse(line) as { caseTitle: string; events: TimelineEventLike[] }).map((row) => [row.caseTitle, row.events]));
}

/** F1 as three decimals. */
function fmt(f1: F1 | null): string {
  return f1 ? `${f1.f1.toFixed(3)} (P ${f1.precision.toFixed(3)}, R ${f1.recall.toFixed(3)})` : "n/a";
}

/** Run both tiers on n cases, compare, print and save the result with the decision. */
async function main(): Promise<void> {
  const { values } = parseArgs({
    options: {
      task: { type: "string", default: "timeline" },
      candidate: { type: "string", default: "small" },
      baseline: { type: "string", default: "large" },
      n: { type: "string", default: "8" },
      "max-calls": { type: "string" },
      "budget-usd": { type: "string", default: "1" },
      labels: { type: "string" },
      "min-quality-ratio": { type: "string", default: "0.95" },
      "max-cost-ratio": { type: "string", default: "0.4" },
    },
  });
  if (values.task !== "timeline") throw new Error("Only --task timeline is supported; see the header of this script");
  if (!isTier(values.candidate) || !isTier(values.baseline)) throw new Error("--candidate and --baseline must be large, small or local");
  const n = Number(values.n);
  const counter = { calls: 0, maxCalls: Number(values["max-calls"] ?? 2 * n) };
  const budgetUsd = Number(values["budget-usd"]);
  const rule = { minQualityRatio: Number(values["min-quality-ratio"]), maxCostRatio: Number(values["max-cost-ratio"]) };

  const candidate = tierClient(values.candidate, counter, budgetUsd);
  const baseline = tierClient(values.baseline, counter, budgetUsd);
  const labels = await loadLabels(values.labels);
  const rooms = await prisma.caseRoom.findMany({ select: { id: true, title: true, createdById: true }, orderBy: { createdAt: "asc" }, take: n });

  const runs: { caseTitle: string; candidate: ExtractedTimelineEvent[]; baseline: ExtractedTimelineEvent[] }[] = [];
  for (const room of rooms) {
    const ctx = await loadCaseContext(prisma, room.id, { requesterId: room.createdById, messageLimit: 0 });
    if (ctx.documents.length === 0) continue;
    const base = await new LLMCaseAIProvider(baseline.client).generateTimeline(ctx, ctx.documents);
    const cand = await new LLMCaseAIProvider(candidate.client).generateTimeline(ctx, ctx.documents);
    runs.push({ caseTitle: room.title, candidate: cand.output, baseline: base.output });
    console.log(`  case ${room.id}: ${base.output.length} baseline events, ${cand.output.length} candidate events`);
  }

  const vsBaseline = timelineF1(runs.map((run) => ({ predicted: run.candidate, reference: run.baseline })));
  const labelled = runs.filter((run) => labels.has(run.caseTitle));
  const candVsGold = labelled.length ? timelineF1(labelled.map((run) => ({ predicted: run.candidate, reference: labels.get(run.caseTitle)! }))) : null;
  const baseVsGold = labelled.length ? timelineF1(labelled.map((run) => ({ predicted: run.baseline, reference: labels.get(run.caseTitle)! }))) : null;
  const costs = { candidate: totalCost(candidate.records), baseline: totalCost(baseline.records) };
  // Quality is measured on the hand labels when there are some; otherwise agreement with the baseline (baseline = 1).
  const decision = decideRoute(
    rule,
    { quality: candVsGold?.f1 ?? vsBaseline.f1, costUsd: costs.candidate },
    { quality: baseVsGold?.f1 ?? 1, costUsd: costs.baseline },
  );

  console.log(`\nTask timeline, ${runs.length} cases, ${counter.calls} calls`);
  console.log(`  candidate (${values.candidate}) vs baseline (${values.baseline}) output: F1 ${fmt(vsBaseline)}`);
  console.log(`  vs ${labelled.length} labelled cases: candidate ${fmt(candVsGold)}, baseline ${fmt(baseVsGold)}`);
  console.log(`  cost USD: candidate ${costs.candidate ?? "unknown"}, baseline ${costs.baseline ?? "unknown"}`);
  console.log(`  decision: ${decision.route ? "ROUTE" : "keep"} (${decision.reason})`);

  await mkdir(RESULTS, { recursive: true });
  const out = path.join(RESULTS, `routing-timeline-${new Date().toISOString().slice(0, 10)}.json`);
  await writeFile(out, `${JSON.stringify({ rule, cases: runs.length, calls: counter.calls, vsBaseline, candVsGold, baseVsGold, costs, decision }, null, 2)}\n`);
  console.log(`  saved ${path.relative(ROOT, out)}`);
}

main()
  .catch((error: unknown) => {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  })
  .finally(() => prisma.$disconnect());
