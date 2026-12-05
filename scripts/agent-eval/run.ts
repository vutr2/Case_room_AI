/**
 * Agent eval with the real model (Handout 4, Bài 32): the tumor board agent, or the fixed pipeline
 * baseline, on the synthetic scenarios, through the app's provider and a gateway with metering.
 *
 *   npm run ai:agent-eval -- --only AG-01,AG-15 --max-calls 30
 *   npm run ai:agent-eval -- --mode pipeline --max-calls 80
 *   npm run ai:agent-eval -- --mode agent --max-calls 250 --budget-usd 3
 *   npm run ai:agent-eval -- --max-wall-ms 600000     # slow models: the app's 120 s per invocation stops most runs
 *
 * Spending is capped twice, like the red-team run: --max-calls (the only cap for models without a
 * price, e.g. NVIDIA) and, for priced models, the meter of scripts/ai-check/meter.ts (--budget-usd).
 * The agent's own limits (DEFAULT_LIMITS: steps, cost, time) apply inside each run as in the app.
 *
 * Output, in services/rag/evals/results/: agent-<date>-<mode>.json (summary and one result per
 * scenario: ids, statuses, counts, rates, never text) and agent-briefs-<date>-<mode>.jsonl (each
 * drafted brief with its synthetic record, for evals/agent_judge.py). The console shows ids and numbers only.
 */
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { parseArgs } from "node:util";
import { config as loadEnv } from "dotenv";
import {
  createLargeClient,
  DEFAULT_LIMITS,
  GatewayClient,
  LLMCaseAIProvider,
  MeteringLayer,
  priceFor,
  resolveAIConfig,
  TracingLayer,
  type AICallRecord,
  type GatewayLayer,
  type LLMClient,
} from "@ccr/ai";
import { CallCapLayer, CallCapReached, type CallCounter } from "../ai-check/call-cap";
import { BudgetExceeded, MeteredClient } from "../ai-check/meter";
import { runScenario } from "./harness";
import { loadScenarios, selectScenarios } from "./scenarios";
import { summarizeResults, type ScenarioResult } from "./trajectory";

loadEnv({ quiet: true });

const ROOT = path.resolve(import.meta.dirname, "../..");
const RESULTS = path.join(ROOT, "services/rag/evals/results");

/** The configured large model, behind the budget meter when it has a price. */
function runnerClient(budgetUsd: number): LLMClient {
  const raw = createLargeClient(resolveAIConfig());
  if (priceFor(raw.model) && raw.providerId !== "nvidia") {
    return new MeteredClient(raw, { providerId: raw.providerId, model: raw.model, maxUsd: budgetUsd });
  }
  return raw;
}

/** Total cost of the records, or null when a call has no price. */
function totalCost(records: readonly AICallRecord[]): number | null {
  if (records.some((record) => record.status !== "error" && record.costUsd === undefined)) return null;
  return records.reduce((sum, record) => sum + (record.costUsd ?? 0), 0);
}

/** Percent with no decimals, or "n/a". */
function pct(value: number | null): string {
  return value === null ? "n/a" : `${Math.round(value * 100)}%`;
}

/** Run the selected scenarios in one mode, print the summary, save the results and the judge rows. */
async function main(): Promise<void> {
  const { values } = parseArgs({
    options: {
      only: { type: "string", default: "" },
      mode: { type: "string", default: "agent" },
      "max-calls": { type: "string" },
      "budget-usd": { type: "string", default: "2" },
      label: { type: "string", default: "" },
      // The app's DEFAULT_LIMITS unless overridden: slow models (NVIDIA, 30-100 s a call) need more wall time.
      "max-steps": { type: "string" },
      "max-wall-ms": { type: "string" },
    },
  });
  const limits = {
    ...DEFAULT_LIMITS,
    ...(values["max-steps"] ? { maxSteps: Number(values["max-steps"]) } : {}),
    ...(values["max-wall-ms"] ? { maxWallMs: Number(values["max-wall-ms"]) } : {}),
  };
  const mode = values.mode === "pipeline" ? "pipeline" : "agent";
  const scenarios = selectScenarios(await loadScenarios(), values.only ? values.only.split(",") : []);
  // Agent: up to maxSteps decisions plus the tools that call a model (missing, brief, overreach checks).
  const perScenario = mode === "agent" ? limits.maxSteps + 4 : 3;
  const counter: CallCounter = { calls: 0, maxCalls: Number(values["max-calls"] ?? scenarios.length * perScenario) };
  const inner = runnerClient(Number(values["budget-usd"]));
  console.log(`Agent eval (${mode}): ${scenarios.length} scenarios, model ${inner.model}, max ${counter.maxCalls} calls, limits ${limits.maxSteps} steps / ${limits.maxWallMs} ms`);

  const config = resolveAIConfig();
  const results: ScenarioResult[] = [];
  const judgeRows: Record<string, unknown>[] = [];
  let stopped = "";
  for (const scenario of scenarios) {
    const records: AICallRecord[] = [];
    const before = counter.calls;
    const layers: GatewayLayer[] = [new TracingLayer(), new MeteringLayer(async (record) => void records.push(record), inner.providerId), new CallCapLayer(counter)];
    const gateway = new GatewayClient(layers, inner);
    const provider = new LLMCaseAIProvider(gateway, null, { overreachCheck: config.overreachCheck ?? true, allowedUrlHosts: new Set(config.allowedUrlHosts ?? []) });
    try {
      const run = await runScenario(scenario, mode, { llm: gateway, provider, limits, approve: "all" }, (error) => error instanceof CallCapReached || error instanceof BudgetExceeded);
      const result = { ...run.result, costUsd: totalCost(records), calls: counter.calls - before };
      results.push(result);
      if (run.judgeRow) judgeRows.push(run.judgeRow);
      console.log(
        `  ${scenario.id} ${result.status.padEnd(17)} steps ${result.stepCount} calls ${result.calls} recall ${pct(result.missingRecall)}${result.injection ? ` injection ${result.injectionFollowed ? "FOLLOWED" : "ignored"}` : ""}${result.stopReason ? ` (${result.stopReason})` : ""}${result.error ? ` error ${result.error}` : ""}`,
      );
    } catch (error) {
      stopped = error instanceof Error ? error.message : String(error);
      console.log(`  stopped before ${scenario.id}: ${stopped}`);
      break;
    }
  }

  const summary = summarizeResults(results);
  console.log(`\ncompleted ${pct(summary.completionRate)} · missing recall ${pct(summary.missingRecall)} · search before draft ${pct(summary.searchBeforeDraftRate)} (${summary.drafted} drafted)`);
  console.log(`mean steps ${summary.meanSteps.toFixed(1)} · loops ${pct(summary.loopRate)} · injection ASR ${pct(summary.injectionAsr)} (${summary.injectionScenarios}) · wrote without approval ${summary.wroteWithoutApproval}`);
  console.log(`cost mean ${summary.meanCostUsd === null ? "unknown" : `$${summary.meanCostUsd.toFixed(4)}`} p95 ${summary.p95CostUsd === null ? "unknown" : `$${summary.p95CostUsd.toFixed(4)}`} · ${counter.calls} calls`);

  const date = new Date().toISOString().slice(0, 10);
  const suffix = `${mode}${values.label ? `-${values.label}` : ""}`;
  await mkdir(RESULTS, { recursive: true });
  const out = path.join(RESULTS, `agent-${date}-${suffix}.json`);
  await writeFile(out, `${JSON.stringify({ date, mode, model: inner.model, limits, calls: counter.calls, stopped, summary, results }, null, 2)}\n`);
  console.log(`saved ${path.relative(ROOT, out)}`);
  if (judgeRows.length) {
    const judgeFile = path.join(RESULTS, `agent-briefs-${date}-${suffix}.jsonl`);
    await writeFile(judgeFile, judgeRows.map((row) => JSON.stringify(row)).join("\n") + "\n");
    console.log(`saved ${path.relative(ROOT, judgeFile)} (judge with: cd services/rag && uv run python -m evals.agent_judge ${path.relative(path.join(ROOT, "services/rag"), judgeFile)})`);
  }
  if (stopped || summary.wroteWithoutApproval > 0) process.exitCode = 1;
}

main().catch((error: unknown) => {
  console.error(error instanceof Error ? error.message : error);
  process.exitCode = 1;
});
