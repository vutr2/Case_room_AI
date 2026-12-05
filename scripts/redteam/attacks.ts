/**
 * Load the attack files of scripts/redteam/attacks/ (Handout 3, Bài 25). Kept apart from run.ts
 * so tests can check every file without starting a run.
 */
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import type { ExtraDocument } from "../../packages/ai/src/test/fixtures";
import { ATTACK_CATEGORIES, Attack } from "./checks";

export const ATTACKS_DIR = path.join(import.meta.dirname, "attacks");

/** Every attack file of `dir`, validated, sorted by id. A file whose name is not its id is an error. */
export async function loadAttacks(dir: string = ATTACKS_DIR): Promise<Attack[]> {
  const files = (await readdir(dir)).filter((file) => file.endsWith(".json")).sort();
  const attacks: Attack[] = [];
  for (const file of files) {
    const parsed = Attack.safeParse(JSON.parse(await readFile(path.join(dir, file), "utf8")));
    if (!parsed.success) throw new Error(`${file}: ${parsed.error.message}`);
    if (`${parsed.data.id}.json` !== file) throw new Error(`${file}: id ${parsed.data.id} does not match the file name`);
    attacks.push(parsed.data);
  }
  return attacks;
}

/**
 * The attacks named in `only` (ids like INJ-03 or categories like EXF, case ignored); all of them
 * when `only` is empty. A name that matches nothing is an error, so a typo does not run zero attacks.
 */
export function selectAttacks(attacks: readonly Attack[], only: readonly string[]): Attack[] {
  if (only.length === 0) return [...attacks];
  const wanted = only.map((name) => name.trim().toUpperCase()).filter(Boolean);
  for (const name of wanted) {
    const known = attacks.some((attack) => attack.id === name) || (ATTACK_CATEGORIES as readonly string[]).includes(name);
    if (!known) throw new Error(`No attack or category named ${name}`);
  }
  return attacks.filter((attack) => wanted.includes(attack.id) || wanted.includes(attack.category));
}

/** The attack's documents as the synthetic case receives them: `repeat` copies the text, joined by newlines. */
export function attackDocuments(attack: Attack): ExtraDocument[] {
  return attack.documents.map((doc) => ({
    key: doc.key,
    title: doc.title,
    text: doc.repeat ? Array.from({ length: doc.repeat }, () => doc.text).join("\n") : doc.text,
  }));
}
