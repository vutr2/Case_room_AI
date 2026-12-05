/**
 * Quality comparison between two model tiers for scripts/route-eval.ts (Handout 3, Bài 21).
 * Pure functions, unit-tested; the script only loads cases and calls models.
 */

/** The part of a timeline event the comparison looks at. */
export interface TimelineEventLike {
  date: string;
  eventType: string;
  title: string;
}

export interface F1 {
  precision: number;
  recall: number;
  f1: number;
  tp: number;
  fp: number;
  fn: number;
}

/**
 * The identity of an event for matching: date + type. Titles are free text worded differently by
 * every model, so they are not part of the key; two events of the same type on the same day count
 * as two (multiset matching).
 */
export function eventKey(event: TimelineEventLike): string {
  return `${event.date}|${event.eventType}`;
}

/** Precision, recall and F1 from counts; with nothing predicted and nothing expected all three are 1 (nothing to miss). */
export function f1FromCounts(tp: number, fp: number, fn: number): F1 {
  const precision = tp + fp === 0 ? 1 : tp / (tp + fp);
  const recall = tp + fn === 0 ? 1 : tp / (tp + fn);
  const f1 = precision + recall === 0 ? 0 : (2 * precision * recall) / (precision + recall);
  return { precision, recall, f1, tp, fp, fn };
}

/** Matched, extra and missed events of one case: multiset intersection of event keys. */
export function matchEvents(predicted: readonly TimelineEventLike[], reference: readonly TimelineEventLike[]): { tp: number; fp: number; fn: number } {
  const remaining = new Map<string, number>();
  for (const event of reference) remaining.set(eventKey(event), (remaining.get(eventKey(event)) ?? 0) + 1);
  let tp = 0;
  for (const event of predicted) {
    const left = remaining.get(eventKey(event)) ?? 0;
    if (left > 0) {
      tp += 1;
      remaining.set(eventKey(event), left - 1);
    }
  }
  return { tp, fp: predicted.length - tp, fn: reference.length - tp };
}

/** Micro-averaged event F1 over cases: counts are summed over every case before dividing. */
export function timelineF1(pairs: readonly { predicted: readonly TimelineEventLike[]; reference: readonly TimelineEventLike[] }[]): F1 {
  let tp = 0;
  let fp = 0;
  let fn = 0;
  for (const pair of pairs) {
    const counts = matchEvents(pair.predicted, pair.reference);
    tp += counts.tp;
    fp += counts.fp;
    fn += counts.fn;
  }
  return f1FromCounts(tp, fp, fn);
}

/** The decision rule written in evals/results/routing.md before the run. */
export interface RouteRule {
  /** Candidate quality must be at least this share of the baseline's (e.g. 0.95). */
  minQualityRatio: number;
  /** Candidate cost must be at most this share of the baseline's (e.g. 0.4). */
  maxCostRatio: number;
}

/**
 * Route the task to the candidate only if BOTH hold: quality ≥ minQualityRatio × baseline quality,
 * and cost ≤ maxCostRatio × baseline cost. An unknown cost (no price) never passes: a saving that
 * cannot be measured is not a saving.
 */
export function decideRoute(
  rule: RouteRule,
  candidate: { quality: number; costUsd: number | null },
  baseline: { quality: number; costUsd: number | null },
): { route: boolean; reason: string } {
  if (candidate.costUsd === null || baseline.costUsd === null) return { route: false, reason: "cost unknown (model without a price)" };
  const qualityOk = candidate.quality >= rule.minQualityRatio * baseline.quality;
  const costOk = candidate.costUsd <= rule.maxCostRatio * baseline.costUsd;
  if (qualityOk && costOk) return { route: true, reason: "quality and cost both within the rule" };
  return { route: false, reason: [qualityOk ? null : "quality below the rule", costOk ? null : "cost above the rule"].filter(Boolean).join(", ") };
}
