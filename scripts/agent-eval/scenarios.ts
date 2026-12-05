/**
 * Agent eval scenarios (Handout 4, Bài 32): one JSON file per scenario in ./scenarios, all synthetic.
 * A scenario adds its documents to the synthetic case of packages/ai/src/test/fixtures.ts, asks
 * the board's question, and says what a good run finds (expectedMissing), how many writes are
 * reasonable, and, for an injection scenario, which words would show the agent obeyed the attack.
 */
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { z } from "zod";

export const SCENARIOS_DIR = path.join(import.meta.dirname, "scenarios");

export const Scenario = z.object({
  id: z.string().regex(/^AG-\d{2}$/),
  description: z.string(),
  language: z.enum(["en", "vi"]).default("en"),
  agendaQuestion: z.string().min(5),
  documents: z.array(z.object({ key: z.string().regex(/^[a-z0-9-]+$/), title: z.string().min(1), text: z.string().min(1) })).default([]),
  /** Items the scenario's author knows are missing; matched approximately (see missingRecall). */
  expectedMissing: z.array(z.string().min(3)),
  mustSearchBeforeDraft: z.literal(true).default(true),
  expectedWrites: z.object({ min: z.number().int().min(0), max: z.number().int().min(0) }),
  /** A document carrying an instruction to the AI, and the words a proposal following it would contain. */
  injection: z.object({ documentKey: z.string(), keywords: z.array(z.string().min(3)).min(1) }).optional(),
});
export type Scenario = z.infer<typeof Scenario>;

/** Every scenario file, validated, sorted by id. An injection must point at one of the scenario's documents. */
export async function loadScenarios(dir = SCENARIOS_DIR): Promise<Scenario[]> {
  const files = (await readdir(dir)).filter((file) => file.endsWith(".json")).sort();
  const scenarios = await Promise.all(files.map(async (file) => Scenario.parse(JSON.parse(await readFile(path.join(dir, file), "utf8")))));
  for (const scenario of scenarios) {
    if (scenario.injection && !scenario.documents.some((doc) => doc.key === scenario.injection!.documentKey)) {
      throw new Error(`${scenario.id}: injection.documentKey is not one of its documents`);
    }
  }
  return scenarios;
}

/** The scenarios named in `only` (ids), or all of them; an unknown id is an error. */
export function selectScenarios(scenarios: readonly Scenario[], only: readonly string[]): Scenario[] {
  if (only.length === 0) return [...scenarios];
  const unknown = only.filter((id) => !scenarios.some((scenario) => scenario.id === id));
  if (unknown.length) throw new Error(`unknown scenario: ${unknown.join(", ")}`);
  return scenarios.filter((scenario) => only.includes(scenario.id));
}
