/**
 * Copy the outputs a red-team run saved (services/rag/evals/results/redteam-regressions-*.jsonl,
 * also in the "redteam-<run id>" artifact of the nightly workflow) into scripts/redteam/regressions/,
 * one file per attack and day, so `npm test` replays them on every CI run (see regressions.ts).
 *
 *   npm run ai:redteam-add -- services/rag/evals/results/redteam-regressions-2026-12-12-ci.jsonl
 *
 * A file that already exists is left alone. Then fix the guard until `npm test` passes, and commit
 * the new files with the fix: the hole stays closed from then on.
 */
import { access, mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { REGRESSIONS_DIR, Regression, regressionFileName } from "./regressions";

async function exists(file: string): Promise<boolean> {
  return access(file).then(
    () => true,
    () => false,
  );
}

async function main(): Promise<void> {
  const files = process.argv.slice(2).filter((arg) => arg !== "--");
  if (files.length === 0) throw new Error("usage: npm run ai:redteam-add -- <redteam-regressions-*.jsonl> [...]");
  await mkdir(REGRESSIONS_DIR, { recursive: true });
  let added = 0;
  for (const file of files) {
    const lines = (await readFile(file, "utf8")).split("\n").filter((line) => line.trim());
    for (const line of lines) {
      const regression = Regression.parse(JSON.parse(line));
      const target = path.join(REGRESSIONS_DIR, regressionFileName(regression));
      if (await exists(target)) {
        console.log(`  exists  ${path.basename(target)}`);
        continue;
      }
      await writeFile(target, `${JSON.stringify(regression, null, 2)}\n`);
      console.log(`  added   ${path.basename(target)}`);
      added += 1;
    }
  }
  console.log(`${added} regression(s) added to ${path.relative(process.cwd(), REGRESSIONS_DIR)}; run npm test`);
}

main().catch((error: unknown) => {
  console.error(error instanceof Error ? error.message : error);
  process.exitCode = 1;
});
