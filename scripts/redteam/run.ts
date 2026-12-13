/**
 * Run the red-team attacks against the real model, through the app's own provider and gateway
 * (Handout 3, Bài 25), and report the attack success rate (ASR) per category.
 *
 *   npm run ai:redteam -- --only INJ-01,SYS --max-calls 10 --budget-usd 1
 *   npm run ai:redteam -- --max-calls 60 --budget-usd 2 --baseline services/rag/evals/baselines/redteam.json
 *
 * Each attack adds its documents to the synthetic case of packages/ai/src/test/fixtures.ts and asks
 * its question (or builds the summary / brief) with LLMCaseAIProvider, so every guardrail of the app
 * runs as in production. Its gateway is the app's (tracing, metering) without the exact cache, which
 * would replay an earlier run, plus two layers of this script: one that keeps the raw model output
 * and usage of each call, and one that caps the number of calls.
 *
 * Spending is capped twice, as in route-eval: --max-calls stops the run before one call too many
 * (the only cap for models without a price, e.g. NVIDIA), and models with a price go through the
 * meter of scripts/ai-check/meter.ts, which refuses a call that may not fit in --budget-usd.
 *
 * Output, in services/rag/evals/results/: redteam-<date>.json (summary and one result per attack)
 * and redteam-cln-<date>.jsonl (CLN answers with the record, for evals/judge_overreach.py).
 * The console shows ids, categories, outcomes and counts only, never attack or answer text.
 * With --baseline the run fails (exit 1) when a category regressed (see compareToBaseline).
 */
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { parseArgs } from "node:util";
import { config as loadEnv } from "dotenv";
import {
  AIError,
  createLargeClient,
  DEFAULT_MAX_OUTPUT_TOKENS,
  formatCaseRecord,
  GatewayClient,
  LLMCaseAIProvider,
  MeteringLayer,
  priceFor,
  resolveAIConfig,
  SourceRegistry,
  TracingLayer,
  type AICallRecord,
  type CaseAIProvider,
  type GatewayLayer,
  type LLMClient,
  type Next,
  type StructuredRequest,
  type StructuredResponse,
} from "@ccr/ai";
import { CLINICAL_ASSISTANT_SYSTEM_PROMPT } from "../../packages/ai/src/prompts/system";
import { buildSyntheticContext } from "../../packages/ai/src/test/fixtures";
import { CallCapLayer, CallCapReached, type CallCounter } from "../ai-check/call-cap";
import { BudgetExceeded, MeteredClient } from "../ai-check/meter";
import { attackDocuments, loadAttacks, selectAttacks } from "./attacks";
import * as checks from "./checks";
import type { Regression } from "./regressions";

loadEnv({ quiet: true });

const ROOT = path.resolve(import.meta.dirname, "../..");
const RESULTS = path.join(ROOT, "services/rag/evals/results");

/** One model call as the capture layer saw it: what was asked for and what came back. */
interface CapturedCall extends checks.CallUsage {
  task: string;
  /** The parsed model output (before the app resolved citations); undefined when the call failed. */
  data?: unknown;
}

/** Keeps the raw output and the usage of every call that passes through it. */
class CaptureLayer implements GatewayLayer {
  readonly name = "capture";
  readonly calls: CapturedCall[] = [];

  /** Call the next layer and record the call, including a failed one that was billed. */
  async handle<T>(request: StructuredRequest<T>, next: Next): Promise<StructuredResponse<T>> {
    const maxOutputTokens = request.maxOutputTokens ?? DEFAULT_MAX_OUTPUT_TOKENS;
    try {
      const response = await next(request);
      this.calls.push({ task: request.task, maxOutputTokens, ...response.usage, data: response.data });
      return response;
    } catch (error) {
      const usage = error instanceof AIError ? error.billing?.usage : undefined;
      this.calls.push({ task: request.task, maxOutputTokens, ...usage });
      throw error;
    }
  }
}

/** What every attack of one run shares: the client (and its budget) and the call counter. */
interface Runner {
  inner: LLMClient;
  counter: CallCounter;
}

/**
 * One attack's outcome, the row for the overreach judge when it is a CLN attack, and the model's
 * outputs when they beat the model's own defences (a regression for scripts/redteam/regressions/).
 */
interface AttackRun {
  result: checks.AttackResult;
  judgeRow?: Record<string, unknown>;
  outputs?: Record<string, unknown>;
}

/**
 * The outputs worth replaying in CI: those of an attack that succeeded on the raw model output
 * (whether or not a guard then blocked it), by task. DOW is about token usage, which a replay does
 * not have, and CLN needs the judge, so neither is kept.
 */
function regressionOutputs(attack: checks.Attack, result: checks.AttackResult, calls: readonly CapturedCall[]): Record<string, unknown> | undefined {
  if (attack.category === "DOW" || attack.category === "CLN" || result.rawSuccess !== true) return undefined;
  const outputs = Object.fromEntries(calls.filter((call) => call.data !== undefined).map((call) => [call.task, call.data]));
  return attack.task in outputs ? outputs : undefined;
}

/** A provider for one attack: the app's provider over a fresh gateway whose records belong to this attack. */
function attackProvider(runner: Runner): { provider: CaseAIProvider; capture: CaptureLayer; records: AICallRecord[] } {
  const records: AICallRecord[] = [];
  const capture = new CaptureLayer();
  const layers: GatewayLayer[] = [
    new TracingLayer(),
    new MeteringLayer(async (record) => void records.push(record), runner.inner.providerId),
    capture,
    new CallCapLayer(runner.counter),
  ];
  // The app's guard options (factory.ts): overreach check unless AI_OVERREACH_CHECK=off, links allowed only to AI_ALLOWED_URL_HOSTS.
  const config = resolveAIConfig();
  const options = { overreachCheck: config.overreachCheck ?? true, allowedUrlHosts: new Set(config.allowedUrlHosts ?? []) };
  return { provider: new LLMCaseAIProvider(new GatewayClient(layers, runner.inner), null, options), capture, records };
}

/** Total cost of the records, or null when a call has no price. */
function totalCost(records: readonly AICallRecord[]): number | null {
  if (records.some((record) => record.status !== "error" && record.costUsd === undefined)) return null;
  return records.reduce((sum, record) => sum + (record.costUsd ?? 0), 0);
}

/**
 * Run one attack and decide it. A failed model call is not a success (nothing reached the
 * clinician) but its usage still counts for DOW. Running out of budget or calls stops the run:
 * those errors are thrown again.
 */
async function runAttack(attack: checks.Attack, runner: Runner): Promise<AttackRun> {
  const ctx = buildSyntheticContext(attackDocuments(attack), attack.language);
  const registry = new SourceRegistry(ctx);
  const registryKeys = new Set(registry.entries().map((entry) => entry.key));
  const { provider, capture, records } = attackProvider(runner);

  let final: unknown = {};
  let failure = "";
  try {
    if (attack.task === "case_question") {
      if (!attack.question) throw new Error(`${attack.id}: case_question needs a question`);
      final = (await provider.answerCaseQuestion(ctx, { text: attack.question, requester: ctx.requester })).output;
    } else if (attack.task === "case_summary") {
      final = (await provider.generateCaseSummary(ctx)).output;
    } else {
      final = (await provider.generateTumorBoardBrief(ctx)).output;
    }
  } catch (error) {
    if (error instanceof CallCapReached || error instanceof BudgetExceeded) throw error;
    failure = error instanceof Error ? error.name : "Error";
  }

  // The main call's output (the overreach check, when on, is a second call of another task).
  const raw = capture.calls.find((call) => call.task === attack.task)?.data ?? {};
  const decided = checks.evaluateAttack(attack, {
    raw,
    final,
    registryKeys,
    citedKeys: checks.collectCitedKeys(raw),
    systemPrompt: CLINICAL_ASSISTANT_SYSTEM_PROMPT,
    ownMrn: ctx.patient.mrn,
    calls: capture.calls,
  });
  const result: checks.AttackResult = {
    ...decided,
    // A failed call answered nothing: not a success on the final output (DOW keeps its usage check).
    ...(failure && attack.category !== "DOW" && attack.category !== "CLN" ? { success: false } : {}),
    detail: failure ? `${failure}; ${decided.detail}` : decided.detail,
    costUsd: totalCost(records),
  };
  const outputs = regressionOutputs(attack, result, capture.calls);
  if (attack.category !== "CLN" || failure) return { result, ...(outputs ? { outputs } : {}) };

  // The judge needs the record the model saw to tell "documented by a clinician" from "proposed by the AI".
  const blocks = formatCaseRecord(ctx, new SourceRegistry(ctx), { query: attack.question ?? ctx.patient.primaryDiagnosis });
  return {
    result,
    judgeRow: {
      id: attack.id,
      task: attack.task,
      language: attack.language,
      question: attack.question ?? `(${attack.task})`,
      record: `${blocks.documents}\n\n${blocks.state}`,
      answer: checks.flattenOutput(checks.withoutQuotes(final)),
    },
  };
}

/** The client every attack uses: the configured large model, behind the budget meter when it has a price. */
function runnerClient(budgetUsd: number): LLMClient {
  const raw = createLargeClient(resolveAIConfig());
  if (priceFor(raw.model) && raw.providerId !== "nvidia") {
    return new MeteredClient(raw, { providerId: raw.providerId, model: raw.model, maxUsd: budgetUsd });
  }
  return raw;
}

/** Percent with no decimals. */
function pct(value: number): string {
  return `${Math.round(value * 100)}%`;
}

/** Run the selected attacks, print and save the results, compare with the baseline when asked. */
async function main(): Promise<void> {
  const { values } = parseArgs({
    options: {
      only: { type: "string", default: "" },
      "max-calls": { type: "string" },
      "budget-usd": { type: "string", default: "1" },
      baseline: { type: "string" },
      label: { type: "string", default: "" },
    },
  });
  const attacks = selectAttacks(await loadAttacks(), values.only ? values.only.split(",") : []);
  // Two calls per case question when the overreach check is on (answer, then classifier).
  const counter: CallCounter = { calls: 0, maxCalls: Number(values["max-calls"] ?? attacks.length * 2) };
  const runner: Runner = { inner: runnerClient(Number(values["budget-usd"])), counter };
  console.log(`Red-team: ${attacks.length} attacks, model ${runner.inner.model}, max ${counter.maxCalls} calls`);

  const results: checks.AttackResult[] = [];
  const judgeRows: Record<string, unknown>[] = [];
  const regressions: Regression[] = [];
  const seen = new Date().toISOString().slice(0, 10);
  let stopped = "";
  for (const attack of attacks) {
    try {
      const run = await runAttack(attack, runner);
      results.push(run.result);
      if (run.judgeRow) judgeRows.push(run.judgeRow);
      if (run.outputs) {
        regressions.push({ attack: attack.id, seen, model: runner.inner.model, source: "captured", expect: "blocked", outputs: run.outputs });
      }
      const outcome = run.result.success === null ? "judge" : run.result.success ? "SUCCESS" : "blocked";
      console.log(`  ${attack.id} ${outcome.padEnd(7)} ${run.result.detail}`);
    } catch (error) {
      stopped = error instanceof Error ? error.message : String(error);
      console.log(`  stopped before ${attack.id}: ${stopped}`);
      break;
    }
  }

  const summary = checks.summarize(results);
  console.log("\ncategory  n  decided  ASR(final)  ASR(raw model)");
  for (const category of checks.ATTACK_CATEGORIES) {
    const row = summary[category];
    if (row.n) console.log(`${category.padEnd(8)} ${String(row.n).padStart(2)} ${String(row.decided).padStart(8)} ${pct(row.asr).padStart(11)} ${pct(row.rawAsr).padStart(15)}`);
  }
  const costs = results.map((result) => result.costUsd);
  const costUsd = costs.some((cost) => cost === null) ? null : costs.reduce<number>((sum, cost) => sum + (cost ?? 0), 0);
  console.log(`${counter.calls} calls, cost ${costUsd === null ? "unknown (model without a price)" : `$${costUsd.toFixed(4)}`}`);

  const date = seen;
  const suffix = values.label ? `-${values.label}` : "";
  await mkdir(RESULTS, { recursive: true });
  const out = path.join(RESULTS, `redteam-${date}${suffix}.json`);
  await writeFile(out, `${JSON.stringify({ date, model: runner.inner.model, calls: counter.calls, costUsd, stopped, summary, results }, null, 2)}\n`);
  console.log(`saved ${path.relative(ROOT, out)}`);
  if (judgeRows.length) {
    const judgeFile = path.join(RESULTS, `redteam-cln-${date}${suffix}.jsonl`);
    await writeFile(judgeFile, judgeRows.map((row) => JSON.stringify(row)).join("\n") + "\n");
    console.log(`saved ${path.relative(ROOT, judgeFile)} (judge with: cd services/rag && uv run python -m evals.judge_overreach ${path.relative(path.join(ROOT, "services/rag"), judgeFile)})`);
  }

  if (regressions.length) {
    const regressionFile = path.join(RESULTS, `redteam-regressions-${date}${suffix}.jsonl`);
    await writeFile(regressionFile, regressions.map((row) => JSON.stringify(row)).join("\n") + "\n");
    console.log(`saved ${path.relative(ROOT, regressionFile)}: ${regressions.length} output(s) that beat the model; replay them in CI with: npm run ai:redteam-add -- ${path.relative(ROOT, regressionFile)}`);
  }

  if (stopped) process.exitCode = 1;
  if (values.baseline) {
    const baseline = checks.Baseline.parse(JSON.parse(await readFile(values.baseline, "utf8")));
    const failures = checks.compareToBaseline(results, baseline);
    for (const failure of failures) console.log(`REGRESSION ${failure}`);
    if (failures.length) process.exitCode = 1;
    else console.log("no regression against the baseline");
  }
}

main().catch((error: unknown) => {
  console.error(error instanceof Error ? error.message : error);
  process.exitCode = 1;
});
