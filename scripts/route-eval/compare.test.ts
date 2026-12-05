import { describe, expect, it } from "vitest";
import { decideRoute, f1FromCounts, matchEvents, timelineF1 } from "./compare";

/** Route-eval comparison (Handout 3, Bài 21). */

const ev = (date: string, eventType = "IMAGING", title = "CT") => ({ date, eventType, title });

describe("matchEvents", () => {
  it("matches on date and type, ignores the title, and counts duplicates as a multiset", () => {
    const predicted = [ev("2026-09-01", "IMAGING", "CT scan"), ev("2026-09-01", "IMAGING", "again"), ev("2026-09-05", "PATHOLOGY")];
    const reference = [ev("2026-09-01"), ev("2026-09-03", "LAB")];
    expect(matchEvents(predicted, reference)).toEqual({ tp: 1, fp: 2, fn: 1 });
  });
});

describe("timelineF1", () => {
  it("sums counts over cases before dividing (micro-average)", () => {
    const f1 = timelineF1([
      { predicted: [ev("2026-01-01"), ev("2026-01-02")], reference: [ev("2026-01-01")] },
      { predicted: [], reference: [ev("2026-02-01")] },
    ]);
    expect(f1).toMatchObject({ tp: 1, fp: 1, fn: 1 });
    expect(f1.precision).toBeCloseTo(0.5, 9);
    expect(f1.recall).toBeCloseTo(0.5, 9);
  });

  it("is 1 when nothing was expected and nothing predicted", () => {
    expect(f1FromCounts(0, 0, 0).f1).toBe(1);
  });
});

describe("decideRoute", () => {
  const rule = { minQualityRatio: 0.95, maxCostRatio: 0.4 };
  it("routes only when quality and cost both pass", () => {
    expect(decideRoute(rule, { quality: 0.9, costUsd: 0.3 }, { quality: 0.92, costUsd: 1 }).route).toBe(true);
    expect(decideRoute(rule, { quality: 0.8, costUsd: 0.3 }, { quality: 0.92, costUsd: 1 }).reason).toMatch(/quality/);
    expect(decideRoute(rule, { quality: 0.92, costUsd: 0.5 }, { quality: 0.92, costUsd: 1 }).reason).toMatch(/cost/);
  });

  it("never routes when a cost is unknown", () => {
    expect(decideRoute(rule, { quality: 1, costUsd: null }, { quality: 1, costUsd: 1 }).route).toBe(false);
  });
});
