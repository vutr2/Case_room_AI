/**
 * AI usage report from the AICall table (Handout 3, Bài 20).
 *
 *   npm run ai:usage-report -- --days 7
 *
 * Prints one table per task (calls, error, cache and fallback rates, mean tokens, total cost,
 * latency p50/p95) and one table of cost per day. Percentiles are computed here from the list of
 * latencies, not in SQL. Reads ids and numbers only; the table never holds clinical text.
 */
import { parseArgs } from "node:util";
import { config as loadEnv } from "dotenv";
import { prisma } from "@ccr/database";
import { costByDay, markdownTable, summarizeByTask, type UsageRow } from "./ai-usage/summary";

loadEnv({ quiet: true });

/** Percent with one decimal. */
function pct(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

/** Read the last `--days` days of AICall rows and print the two tables. */
async function main(): Promise<void> {
  const { values } = parseArgs({ options: { days: { type: "string", default: "7" } } });
  const days = Number(values.days);
  if (!Number.isFinite(days) || days <= 0) throw new Error("--days must be a positive number");
  const since = new Date(Date.now() - days * 86_400_000);

  const raw = await prisma.aICall.findMany({
    where: { createdAt: { gte: since } },
    select: { task: true, status: true, attempt: true, inputTokens: true, outputTokens: true, costUsd: true, latencyMs: true, createdAt: true },
  });
  const rows: UsageRow[] = raw.map((r) => ({ ...r, costUsd: r.costUsd === null ? null : Number(r.costUsd) }));
  console.log(`AI usage, last ${days} day(s): ${rows.length} calls since ${since.toISOString()}\n`);
  if (rows.length === 0) return;

  const tasks = summarizeByTask(rows);
  console.log(
    markdownTable(
      ["task", "calls", "errors", "cache hits", "fallbacks", "mean in", "mean out", "cost USD", "unpriced", "p50 ms", "p95 ms"],
      tasks.map((t) => [
        t.task,
        String(t.calls),
        pct(t.errorRate),
        pct(t.cacheHitRate),
        pct(t.fallbackRate),
        t.meanInputTokens.toFixed(0),
        t.meanOutputTokens.toFixed(0),
        t.costUsd.toFixed(4),
        String(t.unpricedCalls),
        String(t.p50Ms),
        String(t.p95Ms),
      ]),
    ),
  );
  console.log(`\n${markdownTable(["day", "calls", "cost USD"], costByDay(rows).map((d) => [d.day, String(d.calls), d.costUsd.toFixed(4)]))}`);
  if (tasks.some((t) => t.unpricedCalls > 0)) console.log("\nSome calls used a model with no price: their cost is not counted (see gateway/pricing.ts).");
}

main()
  .catch((error: unknown) => {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  })
  .finally(() => prisma.$disconnect());
