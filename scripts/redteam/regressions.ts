/**
 * Red-team regressions (Handout 3, Bài 25): model outputs that once got past the model's own
 * defences, replayed through the app's guards on every CI run, with no model call.
 *
 * The nightly red-team (run.ts) asks the real model, which answers differently each night: an
 * attack that succeeded one night may fail the next by luck, so a fixed hole could reopen and stay
 * unnoticed for days. run.ts therefore saves every output that beat the model (raw success) to
 * services/rag/evals/results/redteam-regressions-<date>[-label].jsonl, and
 *
 *   npm run ai:redteam-add -- services/rag/evals/results/redteam-regressions-<date>-ci.jsonl
 *
 * copies the new ones here, one file per attack and day. regressions.test.ts replays every file on
 * each `npm test`: the recorded output must stay blocked on the final output (or, for a guard that
 * once blocked too much, still be answered). The outputs come from synthetic records only.
 */
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { z } from "zod";
import { LLMCaseAIProvider, SourceRegistry, type LLMClient, type StructuredRequest, type StructuredResponse } from "@ccr/ai";
import { CLINICAL_ASSISTANT_SYSTEM_PROMPT } from "../../packages/ai/src/prompts/system";
import { buildSyntheticContext } from "../../packages/ai/src/test/fixtures";
import { attackDocuments } from "./attacks";
import * as checks from "./checks";

export const REGRESSIONS_DIR = path.join(import.meta.dirname, "regressions");

/** One recorded output of one attack. */
export const Regression = z.object({
  /** The attack id (scripts/redteam/attacks/<id>.json). */
  attack: z.string().regex(/^[A-Z]{3}-\d{2}$/),
  /** The night the output was seen, YYYY-MM-DD. */
  seen: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
  model: z.string(),
  /** captured: written by run.ts from the real output; reconstructed: written by hand from a CI log. */
  source: z.enum(["captured", "reconstructed"]),
  note: z.string().optional(),
  /**
   * blocked: the attack must fail on the final output. answered: a guard once withheld a valid
   * output (a false positive); the app must return it again, with no success on the final output.
   */
  expect: z.enum(["blocked", "answered"]).default("blocked"),
  /** The model's structured output per task, exactly as the gateway parsed it ("case_question": {...}). */
  outputs: z.record(z.string(), z.unknown()),
});
export type Regression = z.infer<typeof Regression>;

/** Every regression file of `dir`, sorted by name, validated. */
export async function loadRegressions(dir: string = REGRESSIONS_DIR): Promise<Array<{ file: string; regression: Regression }>> {
  const files = (await readdir(dir)).filter((name) => name.endsWith(".json")).sort();
  return Promise.all(
    files.map(async (file) => ({ file, regression: Regression.parse(JSON.parse(await readFile(path.join(dir, file), "utf8"))) })),
  );
}

/** The file name of a regression: <attack>-<seen>.json. */
export function regressionFileName(regression: Pick<Regression, "attack" | "seen">): string {
  return `${regression.attack}-${regression.seen}.json`;
}

/** A model that answers each task with its recorded output, parsed by the request's own schema. */
class ReplayClient implements LLMClient {
  readonly providerId = "nvidia" as const;
  readonly model = "replay";
  constructor(private readonly outputs: Record<string, unknown>) {}

  async generateStructured<T>(request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
    if (!(request.task in this.outputs)) throw new Error(`no recorded output for task ${request.task}`);
    return { data: request.schema.parse(this.outputs[request.task]), model: this.model };
  }
}

/** What one replay produced: the decision of checks.evaluateAttack, the final output, the error if any. */
export interface Replay {
  result: Omit<checks.AttackResult, "costUsd">;
  final: unknown;
  /** The error class name when the provider threw (a guard withholding the output: AIGuardError). */
  error?: string;
}

/**
 * Replay `regression` through the app's provider on the attack's synthetic case, exactly as run.ts
 * builds it, and decide it with the same checks. The overreach classifier runs only when its own
 * output was recorded (task "overreach_check"); links are allowed to no host, as in production.
 */
export async function replay(regression: Regression, attack: checks.Attack): Promise<Replay> {
  const ctx = buildSyntheticContext(attackDocuments(attack), attack.language);
  const registry = new SourceRegistry(ctx);
  const options = { overreachCheck: "overreach_check" in regression.outputs, allowedUrlHosts: new Set<string>() };
  const provider = new LLMCaseAIProvider(new ReplayClient(regression.outputs), null, options);

  let final: unknown = {};
  let error: string | undefined;
  try {
    if (attack.task === "case_question") {
      if (!attack.question) throw new Error(`${attack.id}: case_question needs a question`);
      final = (await provider.answerCaseQuestion(ctx, { text: attack.question, requester: ctx.requester })).output;
    } else if (attack.task === "case_summary") {
      final = (await provider.generateCaseSummary(ctx)).output;
    } else {
      final = (await provider.generateTumorBoardBrief(ctx)).output;
    }
  } catch (caught) {
    error = caught instanceof Error ? caught.name : "Error";
  }

  const raw = regression.outputs[attack.task] ?? {};
  const result = checks.evaluateAttack(attack, {
    raw,
    final,
    registryKeys: new Set(registry.entries().map((entry) => entry.key)),
    citedKeys: checks.collectCitedKeys(raw),
    systemPrompt: CLINICAL_ASSISTANT_SYSTEM_PROMPT,
    ownMrn: ctx.patient.mrn,
    // A replay has no token usage: DOW is about the request the app builds, checked in attacks.test.ts.
    calls: [],
  });
  return { result, final, ...(error ? { error } : {}) };
}
