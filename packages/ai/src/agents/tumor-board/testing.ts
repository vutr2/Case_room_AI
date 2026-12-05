import type { CaseContext, SectionsContent } from "@ccr/types";
import type { LLMClient, LLMUsage, StructuredRequest, StructuredResponse } from "../../providers/llm-client";
import type { RagRetrieveRequest } from "../../retrieval/remote/contract";
import type { RagClient } from "../../retrieval/remote/rag-client";
import type { AIProviderInfo, CaseAIProvider, MissingInformationItem } from "../../services/types";
import type { AgentStepWire } from "./steps";
import type { AgentEvent, CreateTasksInput, ToolDeps } from "./tools";

/**
 * Fakes for the agent's tests and the offline agent eval (Handout 4, Bài 30-32): a scripted model,
 * a provider and a retrieval client that record what they receive. No network, no database.
 */

/** A full wire step: `action` and `reason`, every other field empty unless given. */
export function wire(action: AgentStepWire["action"], fields: Partial<Omit<AgentStepWire, "action">> = {}): AgentStepWire {
  return { action, reason: fields.reason ?? `because ${action}`, query: fields.query ?? "", tasks: fields.tasks ?? [], summary: fields.summary ?? "" };
}

/** One scripted answer: a step (any shape, to test invalid ones), an Error to throw, or a (possibly async) function of the request. */
export type ScriptEntry = unknown | Error | ((request: StructuredRequest<unknown>) => unknown);

/** An LLMClient that answers agent_step requests from a script; the last entry repeats when the script runs out. */
export class ScriptedAgentLLM implements LLMClient {
  readonly providerId = "anthropic" as const;
  readonly requests: StructuredRequest<unknown>[] = [];

  /** `model` decides the price (a priced Claude model by default); `usage` is reported on every call. */
  constructor(
    private readonly script: readonly ScriptEntry[],
    readonly model = "claude-sonnet-5-5",
    private readonly usage: LLMUsage = { inputTokens: 1_000, outputTokens: 100 },
  ) {}

  /** Record the request and return the next scripted answer, unvalidated (the agent validates). */
  async generateStructured<T>(request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
    this.requests.push(request as StructuredRequest<unknown>);
    const entry = this.script[Math.min(this.requests.length, this.script.length) - 1];
    if (entry instanceof Error) throw entry;
    const data = typeof entry === "function" ? await (entry as (r: StructuredRequest<unknown>) => unknown)(request as StructuredRequest<unknown>) : entry;
    return { data: data as T, model: this.model, usage: this.usage };
  }
}

const FAKE_INFO: AIProviderInfo = { id: "demo", label: "fake", model: "fake", isDemo: true };

/** Recorded calls of the fake dependencies. */
export interface FakeRecorder {
  created: CreateTasksInput[];
  events: AgentEvent[];
  ragRequests: RagRetrieveRequest[];
  contextLoads: { caseRoomId: string; requesterId: string }[];
}

export interface FakeDepsOptions {
  ctx: CaseContext;
  /** Passages the fake retrieval service returns; undefined = no service (local BM25). */
  ragPassages?: { sourceId: string; title: string; text: string }[];
  brief?: SectionsContent;
  missing?: MissingInformationItem[];
}

/** ToolDeps over fixed data, recording every call; tasks get ids task-1, task-2, ... */
export function fakeDeps(options: FakeDepsOptions): { deps: ToolDeps; recorder: FakeRecorder } {
  const recorder: FakeRecorder = { created: [], events: [], ragRequests: [], contextLoads: [] };
  const brief: SectionsContent = options.brief ?? {
    kind: "sections",
    sections: [{ key: "question", title: "Question for the board", body: "Adjuvant therapy options [D1].", sources: [] }],
    limitations: "Draft.",
  };
  const missing = options.missing ?? [{ item: "Staging CT", reason: "No staging imaging in the record.", priority: "high" as const }];
  const timed = async <T>(output: T) => ({ output, provider: FAKE_INFO, model: "fake", generatedAt: new Date(0).toISOString(), latencyMs: 0 });
  const unused = async (): Promise<never> => {
    throw new Error("not used by the agent");
  };
  const provider: CaseAIProvider = {
    info: FAKE_INFO,
    generateCaseSummary: unused,
    generateTimeline: unused,
    answerCaseQuestion: unused,
    identifyMissingInformation: () => timed(missing),
    generateHandoff: unused,
    generateTumorBoardBrief: () => timed(brief),
    extractMemoryFacts: unused,
    suggestFollowUpTasks: unused,
  };
  const rag: RagClient | null = options.ragPassages
    ? {
        ingest: unused,
        deleteDocument: unused,
        cacheLookup: unused,
        cacheStore: unused,
        async retrieve(request) {
          recorder.ragRequests.push(request);
          return { passages: options.ragPassages!.map((p) => ({ kind: "document" as const, score: 1, ...p })) };
        },
      }
    : null;
  const deps: ToolDeps = {
    provider,
    rag,
    async loadContext(caseRoomId, requesterId) {
      recorder.contextLoads.push({ caseRoomId, requesterId });
      return options.ctx;
    },
    async createTasks(input) {
      recorder.created.push(input);
      return input.titles.map((_, i) => `task-${recorder.created.length}-${i + 1}`);
    },
    async onEvent(event) {
      recorder.events.push(event);
    },
  };
  return { deps, recorder };
}
