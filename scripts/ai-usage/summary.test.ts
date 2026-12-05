import { describe, expect, it } from "vitest";
import { costByDay, markdownTable, percentile, summarizeByTask, type UsageRow } from "./summary";

/** Report arithmetic of scripts/ai-usage-report.ts (Handout 3, Bài 20). */

/** A row with defaults; override what the test is about. */
function row(overrides: Partial<UsageRow> = {}): UsageRow {
  return {
    task: "timeline",
    status: "ok",
    attempt: 1,
    inputTokens: 100,
    outputTokens: 50,
    costUsd: 0.01,
    latencyMs: 1_000,
    createdAt: new Date("2026-12-01T10:00:00Z"),
    ...overrides,
  };
}

describe("percentile", () => {
  it("uses the nearest rank and is 0 for no values", () => {
    expect(percentile([5, 1, 3, 2, 4], 50)).toBe(3);
    expect(percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95)).toBe(10);
    expect(percentile([], 95)).toBe(0);
  });
});

describe("summarizeByTask", () => {
  it("counts error, cache and fallback rates, and skips cache hits in the token means", () => {
    const rows = [
      row({ latencyMs: 100 }),
      row({ status: "error", costUsd: null, inputTokens: null, outputTokens: null, latencyMs: 300 }),
      row({ status: "cache_hit", costUsd: 0, inputTokens: null, outputTokens: null, latencyMs: 5 }),
      row({ attempt: 2, inputTokens: 300, latencyMs: 2_000 }),
    ];
    const [summary] = summarizeByTask(rows);
    expect(summary).toMatchObject({ task: "timeline", calls: 4, errorRate: 0.25, cacheHitRate: 0.25, fallbackRate: 0.25, unpricedCalls: 1 });
    expect(summary!.meanInputTokens).toBe(200);
    expect(summary!.costUsd).toBeCloseTo(0.02, 9);
    expect(summary!.p95Ms).toBe(2_000);
  });

  it("puts the most expensive task first", () => {
    const tasks = summarizeByTask([row({ task: "a", costUsd: 0.01 }), row({ task: "b", costUsd: 0.5 })]).map((s) => s.task);
    expect(tasks).toEqual(["b", "a"]);
  });
});

describe("costByDay", () => {
  it("groups by UTC day, oldest first", () => {
    const days = costByDay([
      row({ createdAt: new Date("2026-12-02T23:30:00Z"), costUsd: 0.2 }),
      row({ createdAt: new Date("2026-12-01T01:00:00Z"), costUsd: 0.1 }),
      row({ createdAt: new Date("2026-12-02T00:10:00Z"), costUsd: null }),
    ]);
    expect(days).toEqual([
      { day: "2026-12-01", calls: 1, costUsd: 0.1 },
      { day: "2026-12-02", calls: 2, costUsd: 0.2 },
    ]);
  });
});

describe("markdownTable", () => {
  it("renders a header, a separator and the rows", () => {
    expect(markdownTable(["a", "b"], [["1", "2"]])).toBe("| a | b |\n| --- | --- |\n| 1 | 2 |");
  });
});
