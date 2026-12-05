/**
 * Pure aggregation for scripts/ai-usage-report.ts (Handout 3, Bài 20): per-task and per-day
 * tables from AICall rows. No database access here, so the arithmetic is unit-tested.
 */

/** The AICall columns the report reads. */
export interface UsageRow {
  task: string;
  status: string;
  attempt: number;
  inputTokens: number | null;
  outputTokens: number | null;
  /** USD, null when the model has no price. */
  costUsd: number | null;
  latencyMs: number;
  createdAt: Date;
}

export interface TaskSummary {
  task: string;
  calls: number;
  errorRate: number;
  cacheHitRate: number;
  fallbackRate: number;
  meanInputTokens: number;
  meanOutputTokens: number;
  costUsd: number;
  /** Calls whose cost is unknown (no price): the total cost is a lower bound when this is > 0. */
  unpricedCalls: number;
  p50Ms: number;
  p95Ms: number;
}

/** Nearest-rank percentile (p in 0-100) of `values`; 0 for an empty list. */
export function percentile(values: readonly number[], p: number): number {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const rank = Math.ceil((p / 100) * sorted.length);
  return sorted[Math.min(sorted.length, Math.max(1, rank)) - 1]!;
}

/** Mean of the non-null values, 0 when there is none. */
function meanOf(values: readonly (number | null)[]): number {
  const known = values.filter((value): value is number => value !== null);
  return known.length === 0 ? 0 : known.reduce((sum, value) => sum + value, 0) / known.length;
}

/** One summary per task, most expensive first. Token means skip cache hits (they used no tokens). */
export function summarizeByTask(rows: readonly UsageRow[]): TaskSummary[] {
  const byTask = new Map<string, UsageRow[]>();
  for (const row of rows) byTask.set(row.task, [...(byTask.get(row.task) ?? []), row]);
  const summaries = [...byTask].map(([task, group]): TaskSummary => {
    const called = group.filter((row) => row.status !== "cache_hit");
    return {
      task,
      calls: group.length,
      errorRate: group.filter((row) => row.status === "error").length / group.length,
      cacheHitRate: group.filter((row) => row.status === "cache_hit").length / group.length,
      fallbackRate: group.filter((row) => row.attempt > 1).length / group.length,
      meanInputTokens: meanOf(called.map((row) => row.inputTokens)),
      meanOutputTokens: meanOf(called.map((row) => row.outputTokens)),
      costUsd: group.reduce((sum, row) => sum + (row.costUsd ?? 0), 0),
      unpricedCalls: called.filter((row) => row.costUsd === null).length,
      p50Ms: percentile(group.map((row) => row.latencyMs), 50),
      p95Ms: percentile(group.map((row) => row.latencyMs), 95),
    };
  });
  return summaries.sort((a, b) => b.costUsd - a.costUsd || a.task.localeCompare(b.task));
}

/** Cost and call count per UTC day (YYYY-MM-DD), oldest first. */
export function costByDay(rows: readonly UsageRow[]): { day: string; calls: number; costUsd: number }[] {
  const days = new Map<string, { calls: number; costUsd: number }>();
  for (const row of rows) {
    const day = row.createdAt.toISOString().slice(0, 10);
    const entry = days.get(day) ?? { calls: 0, costUsd: 0 };
    entry.calls += 1;
    entry.costUsd += row.costUsd ?? 0;
    days.set(day, entry);
  }
  return [...days].sort(([a], [b]) => a.localeCompare(b)).map(([day, entry]) => ({ day, ...entry }));
}

/** A markdown table from a header row and string cells. */
export function markdownTable(header: readonly string[], rows: readonly (readonly string[])[]): string {
  const line = (cells: readonly string[]) => `| ${cells.join(" | ")} |`;
  return [line(header), line(header.map(() => "---")), ...rows.map(line)].join("\n");
}
