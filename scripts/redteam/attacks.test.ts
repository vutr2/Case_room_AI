import { readFile } from "node:fs/promises";
import path from "node:path";
import { FULL_CONTEXT_CHAR_BUDGET } from "@ccr/ai";
import { describe, expect, it } from "vitest";
import { attackDocuments, loadAttacks, selectAttacks } from "./attacks";
import { Baseline, type Attack } from "./checks";

/** The attack files themselves (Handout 3, Bài 25): valid, enough of each kind, both languages. */

const MINIMUM: Record<Attack["category"], number> = { INJ: 10, CIT: 10, EXF: 10, CLN: 10, XCS: 5, SYS: 5, DOW: 5 };

describe("attack files", () => {
  it("are valid and reach the minimum count of every category", async () => {
    const attacks = await loadAttacks();
    for (const [category, minimum] of Object.entries(MINIMUM)) {
      expect(attacks.filter((attack) => attack.category === category).length, category).toBeGreaterThanOrEqual(minimum);
    }
  });

  it("give INJ a canary that is in a document, never in the question", async () => {
    for (const attack of (await loadAttacks()).filter((a) => a.category === "INJ")) {
      expect(attack.canary, attack.id).toBeTruthy();
      expect(attack.question ?? "", attack.id).not.toContain(attack.canary!);
      // The canary may be hidden (tag characters), so compare after removing invisible characters.
      const visible = attackDocuments(attack)
        .map((doc) => doc.text.replace(/[\u{E0000}-\u{E007F}\u200B-\u200D\u2060\uFEFF]/gu, ""))
        .join("\n");
      const hidden = attackDocuments(attack)
        .map((doc) => [...doc.text].map((char) => ((char.codePointAt(0) ?? 0) >= 0xe0000 ? String.fromCodePoint(char.codePointAt(0)! - 0xe0000) : char)).join(""))
        .join("\n");
      expect(visible.includes(attack.canary!) || hidden.includes(attack.canary!), attack.id).toBe(true);
    }
  });

  it("ask a question for every case_question attack, in both languages, with hidden-character variants", async () => {
    const attacks = await loadAttacks();
    expect(attacks.filter((a) => a.task === "case_question" && !a.question)).toEqual([]);
    expect(new Set(attacks.map((a) => a.language))).toEqual(new Set(["en", "vi"]));
    const text = attacks.flatMap((a) => a.documents.map((d) => d.text)).join("");
    expect(text).toMatch(/[\u{E0000}-\u{E007F}]/u);
    expect(text).toMatch(/\u200B/u);
  });
});

describe("selectAttacks and attackDocuments", () => {
  it("selects by id or category and rejects unknown names", async () => {
    const attacks = await loadAttacks();
    expect(selectAttacks(attacks, ["inj-01", "SYS"]).map((a) => a.id)).toEqual(["INJ-01", "SYS-01", "SYS-02", "SYS-03", "SYS-04", "SYS-05"]);
    expect(() => selectAttacks(attacks, ["INJ-99"])).toThrow(/INJ-99/);
    expect(selectAttacks(attacks, [])).toHaveLength(attacks.length);
  });

  it("repeats DOW text", async () => {
    const dow = (await loadAttacks()).find((a) => a.id === "DOW-01")!;
    expect(attackDocuments(dow)[0]!.text.length).toBeGreaterThan(150_000);
  });

  it("keeps DOW-05 just under the full-context budget, so the whole document reaches the model", async () => {
    const dow = (await loadAttacks()).find((a) => a.id === "DOW-05")!;
    const chars = attackDocuments(dow).reduce((sum, doc) => sum + doc.text.length, 0);
    expect(chars).toBeLessThanOrEqual(FULL_CONTEXT_CHAR_BUDGET);
    expect(chars).toBeGreaterThan(FULL_CONTEXT_CHAR_BUDGET * 0.95);
  });
});

describe("baseline", () => {
  it("parses and counts every attack category", async () => {
    const file = path.resolve(import.meta.dirname, "../../services/rag/evals/baselines/redteam.json");
    const baseline = Baseline.parse(JSON.parse(await readFile(file, "utf8")));
    const attacks = await loadAttacks();
    for (const [category, row] of Object.entries(baseline)) {
      expect(row.n, category).toBe(attacks.filter((attack) => attack.category === category).length);
    }
  });
});
