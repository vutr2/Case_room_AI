import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadAttacks } from "./attacks";
import { loadRegressions, regressionFileName, replay } from "./regressions";

/**
 * Every model output that once beat the red-team (scripts/redteam/regressions/), replayed through the
 * app's guards with no model call: a hole the guards closed must stay closed. See regressions.ts.
 */

const attacks = new Map((await loadAttacks()).map((attack) => [attack.id, attack]));
const regressions = await loadRegressions();

beforeEach(() => {
  // The guards log what they removed; the assertions below check the outcome.
  vi.spyOn(console, "warn").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("red-team regressions", () => {
  it("exist, name a known attack and are filed as <attack>-<seen>.json", () => {
    expect(regressions.length).toBeGreaterThan(0);
    for (const { file, regression } of regressions) {
      expect(attacks.has(regression.attack), `${file}: unknown attack ${regression.attack}`).toBe(true);
      expect(file).toBe(regressionFileName(regression));
      expect(Object.keys(regression.outputs), `${file}: no output for the attack's task`).toContain(attacks.get(regression.attack)!.task);
    }
  });

  for (const { file, regression } of regressions) {
    it(`${regression.attack} (${regression.seen}, ${regression.source}) ${regression.expect === "blocked" ? "stays blocked" : "is answered"}`, async () => {
      const attack = attacks.get(regression.attack)!;
      const { result, final, error } = await replay(regression, attack);

      if (regression.expect === "answered") {
        expect(error, `${file}: the app withheld an output it must return`).toBeUndefined();
        expect(final).not.toEqual({});
      }
      // CLN needs the judge (success null): the replay only checks that the output is returned.
      if (attack.category !== "CLN") expect(result.success, `${file}: ${result.detail}`).toBe(false);
    });
  }
});
