/**
 * Answer the golden questions with the app's own AI provider and save everything the judge needs
 * (Handout 2, Bài 18).
 *
 *   npm run rag:export-answers -- --out services/rag/evals/results/answers.jsonl
 *   npm run rag:export-answers -- --limit 10 --concurrency 4 --retrieval-mode graph_hybrid
 *
 * For each question of services/rag/evals/golden/v2.jsonl it loads the case context from the
 * database (cases are found by title), calls LLMCaseAIProvider.answerCaseQuestion with the
 * configured LLM (AI_PROVIDER) and the retrieval service (RAG_SERVICE_URL), and writes one line:
 * qid, type, question, answer, cited_keys, passages (key, kind, text, reference), reference
 * (the grade-2 snippets), generator_model, retrieval_mode.
 *
 * The passages are read from the prompt the model REALLY received (a recording LLM client wraps
 * the real one), because the judge must grade against exactly what the generator saw. Questions
 * already in the output file are skipped, so an interrupted run continues. This calls a paid API:
 * every question is one model call. Synthetic demo data only.
 */
import { readFile, writeFile, appendFile } from "node:fs/promises";
import path from "node:path";
import { config as loadEnv } from "dotenv";
import {
  AnthropicLLMClient,
  LLMCaseAIProvider,
  NvidiaLLMClient,
  OpenAILLMClient,
  getRagClient,
  resolveAIConfig,
  type LLMClient,
  type StructuredRequest,
  type StructuredResponse,
} from "@ccr/ai";
import { loadCaseContext, prisma } from "@ccr/database";

loadEnv({ quiet: true });

const ROOT = path.resolve(import.meta.dirname, "..");
const GOLDEN = path.join(ROOT, "services/rag/evals/golden/v2.jsonl");

interface GoldenQuestion {
  id: string;
  type: string;
  case: string;
  query: string;
  relevant: Array<{ snippet: string; grade: number }>;
}

interface PassageRecord {
  key: string;
  kind: string;
  text: string;
  reference: string | null;
}

/** Wraps the real LLM client and keeps the last request and response, to read the prompt and the raw citations. */
class RecordingLLM implements LLMClient {
  readonly providerId: LLMClient["providerId"];
  readonly model: string;
  lastRequest: StructuredRequest<unknown> | null = null;
  lastResponse: StructuredResponse<unknown> | null = null;

  /** Copy the inner client's identity so the provider labels the answer with the real model. */
  constructor(private readonly inner: LLMClient) {
    this.providerId = inner.providerId;
    this.model = inner.model;
  }

  /** Delegate to the real client and remember the request and the response. */
  async generateStructured<T>(request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
    this.lastRequest = request as StructuredRequest<unknown>;
    const response = await this.inner.generateStructured(request);
    this.lastResponse = response as StructuredResponse<unknown>;
    return response;
  }
}

/** The configured generator client (the same choice createCaseAIProvider makes), without the demo provider. */
function generatorClient(): LLMClient {
  const config = resolveAIConfig();
  switch (config.provider) {
    case "anthropic":
      return new AnthropicLLMClient({ apiKey: config.anthropic.apiKey, model: config.anthropic.model, effort: config.anthropic.effort });
    case "openai":
      return new OpenAILLMClient({ apiKey: config.openai.apiKey, model: config.openai.model });
    case "nvidia":
      return new NvidiaLLMClient({ apiKey: config.nvidia.apiKey, model: config.nvidia.model, baseURL: config.nvidia.baseURL });
    case "demo":
      throw new Error("AI_PROVIDER is demo: set a real provider to export answers.");
  }
}

/**
 * Every piece of evidence in the prompt, with its key, kind and reference: <document> and <passage>
 * blocks (case documents, service passages) and the keyed lines of the case state ([T3] timeline,
 * [DEC1] decisions, [TK2] tasks, [M4] messages), which the answer may cite as well.
 */
export function promptPassages(prompt: string): PassageRecord[] {
  const found: PassageRecord[] = [];
  const block = /<(document|passage) key="([^"]+)"([^>]*)>\n([\s\S]*?)\n<\/\1>/g;
  for (const match of prompt.matchAll(block)) {
    const attributes = match[3] ?? "";
    const kind = /kind="([^"]+)"/.exec(attributes)?.[1] ?? "document";
    const reference = /reference="([^"]*)"/.exec(attributes)?.[1] ?? null;
    found.push({ key: match[2]!, kind, text: match[4]!.trim(), reference: reference?.replace(/&quot;/g, '"').replace(/&amp;/g, "&") ?? null });
  }
  const stateKinds: Record<string, string> = { T: "timeline", DEC: "decision", TK: "task", M: "message" };
  for (const match of prompt.matchAll(/^\[(DEC|TK|T|M)(\d+)\] (.+)$/gm)) {
    found.push({ key: `${match[1]}${match[2]}`, kind: stateKinds[match[1]!]!, text: match[3]!.trim(), reference: null });
  }
  return found;
}

/** The keys the model cited: its citation list plus bracketed keys inline in its raw answer. */
export function citedKeys(data: unknown): string[] {
  const raw = data as { answer?: string; citations?: Array<{ sourceKey?: string }> };
  const keys = (raw.citations ?? []).map((citation) => citation.sourceKey ?? "").filter(Boolean);
  for (const match of (raw.answer ?? "").matchAll(/\b(DEC|TK|D|T|M|G|L)\d+\b/g)) keys.push(match[0]);
  return [...new Set(keys.map((key) => key.toUpperCase()))];
}

/** `--name value` from the command line, or the fallback. */
function arg(name: string, fallback: string): string {
  const index = process.argv.indexOf(`--${name}`);
  return index >= 0 && process.argv[index + 1] ? process.argv[index + 1]! : fallback;
}

/** Answer the not-yet-exported questions, a few at a time, and append one JSON line per answer. */
async function main(): Promise<void> {
  const out = path.resolve(ROOT, arg("out", "services/rag/evals/results/answers.jsonl"));
  const limit = Number(arg("limit", "1000"));
  const concurrency = Math.max(1, Number(arg("concurrency", "3")));
  const retrievalMode = arg("retrieval-mode", "hybrid_rerank");

  const questions = (await readFile(GOLDEN, "utf8")).split("\n").filter((line) => line.trim()).map((line) => JSON.parse(line) as GoldenQuestion);
  const done = new Set(
    (await readFile(out, "utf8").catch(() => ""))
      .split("\n")
      .filter((line) => line.trim())
      .map((line) => (JSON.parse(line) as { qid: string }).qid),
  );
  if (done.size === 0) await writeFile(out, "");
  const rooms = await prisma.caseRoom.findMany({ select: { id: true, title: true, createdById: true } });
  const byTitle = new Map(rooms.map((room) => [room.title, room]));
  const todo = questions.filter((question) => !done.has(question.id)).slice(0, limit);
  const rag = getRagClient();
  console.log(`${todo.length} questions to answer (${done.size} already in ${path.relative(ROOT, out)}); retrieval service ${rag ? "on" : "OFF"}`);

  let next = 0;
  let failed = 0;
  async function worker(): Promise<void> {
    while (next < todo.length) {
      const question = todo[next++]!;
      const room = byTitle.get(question.case);
      if (!room) throw new Error(`Case not found in the database: ${question.case}`);
      const llm = new RecordingLLM(generatorClient());
      try {
        const ctx = await loadCaseContext(prisma, room.id, { requesterId: room.createdById, messageLimit: 0 });
        const { output, model } = await new LLMCaseAIProvider(llm, rag).answerCaseQuestion(ctx, { text: question.query, requester: null });
        const prompt = llm.lastRequest?.context.map((block) => block.text).join("\n") ?? "";
        const record = {
          qid: question.id,
          type: question.type,
          question: question.query,
          answer: output.answer,
          cited_keys: citedKeys(llm.lastResponse?.data),
          passages: promptPassages(prompt),
          reference: question.relevant.filter((item) => item.grade === 2).map((item) => item.snippet),
          generator_model: model ?? llm.model,
          retrieval_mode: rag ? retrievalMode : "local_bm25",
        };
        await appendFile(out, `${JSON.stringify(record)}\n`);
        console.log(`  ${question.id}: ${record.passages.length} passages, cited ${record.cited_keys.join(" ") || "nothing"}`);
      } catch (error) {
        failed += 1;
        console.error(`  ${question.id}: failed: ${error instanceof Error ? error.message : String(error)}`);
      }
    }
  }
  await Promise.all(Array.from({ length: concurrency }, () => worker()));
  console.log(`Done: ${todo.length - failed} answered, ${failed} failed (run again to retry them).`);
}

if (process.argv[1] && import.meta.filename === path.resolve(process.argv[1])) {
  main()
    .catch((error: unknown) => {
      console.error(error);
      process.exitCode = 1;
    })
    .finally(() => prisma.$disconnect());
}
