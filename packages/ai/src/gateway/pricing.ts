/**
 * Model prices for the gateway and the live-check meter (Handout 3, Bài 20).
 *
 * Moved here from scripts/ai-check/meter.ts so the app, the scripts and the meter share one table.
 * A model that is not in the table has NO price: callers record cost as unknown, never guess it.
 */

export interface Price {
  /** USD per million uncached input tokens. */
  input: number;
  output: number;
  cacheRead: number;
  /** Five-minute cache write. */
  cacheWrite: number;
}

/**
 * Anthropic first-party rates, USD per million tokens. Checked 2026-10-14
 * against platform.claude.com model pages (Opus 5.5, Sonnet 5.5, Fable 5.1).
 * Update this table, with its date, when prices change. NVIDIA's hosted API catalog has no
 * per-token price for the free tier, so its models are deliberately absent (cost = unknown).
 */
export const PRICES: Readonly<Record<string, Price>> = {
  "claude-opus-5-5": { input: 4, output: 20, cacheRead: 0.2, cacheWrite: 5 },
  "claude-sonnet-5-5": { input: 2, output: 10, cacheRead: 0.1, cacheWrite: 2.5 },
  "claude-fable-5-1": { input: 10, output: 50, cacheRead: 0.25, cacheWrite: 12.5 },
};

/**
 * The price of `model`, matching the table id exactly or as a prefix followed by "-"
 * (a dated snapshot such as "claude-opus-5-5-20261001"); undefined when unknown.
 */
export function priceFor(model: string, prices: Readonly<Record<string, Price>> = PRICES): Price | undefined {
  const known = Object.keys(prices).find((id) => model === id || model.startsWith(`${id}-`));
  return known ? prices[known] : undefined;
}
