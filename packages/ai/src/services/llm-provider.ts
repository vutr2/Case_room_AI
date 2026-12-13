import type { BriefSection, CaseContext, ContextDocument, OutputLanguage, SectionsContent } from "@ccr/types";
import { HANDOFF_SECTIONS, TUMOR_BOARD_SECTIONS, USER_ROLE_LABELS } from "@ccr/types";
import { numberInlineCitations } from "../context/citations";
import { FULL_CONTEXT_CHAR_BUDGET, formatCaseRecord, quoted, type CaseRecordBlocks } from "../context/format-context";
import { computeRecordVersion } from "../context/record-version";
import { SourceRegistry } from "../context/source-registry";
import { AIGuardError, AIOutputError } from "../errors";
import { scanForInjection } from "../guards/input";
import { assessClinicalOverreach, findForeignIdentifiers, plantedTokens, redactPromptLeaks, stripPlantedTokens, stripUrls } from "../guards/output";
import type { MemoryFacts } from "../memory/merge";
import { CLINICAL_ASSISTANT_SYSTEM_PROMPT } from "../prompts/system";
import { PROMPT_VERSION } from "../prompts/version";
import {
  caseQuestionPrompt,
  caseSummaryPrompt,
  followUpTasksPrompt,
  handoffPrompt,
  memoryFactsPrompt,
  missingInformationPrompt,
  timelinePrompt,
  tumorBoardPrompt,
  withOutputLanguage,
} from "../prompts/tasks";
import type { RequestScope } from "../gateway/types";
import type { LLMClient, PromptBlock } from "../providers/llm-client";
import { totalDocumentChars } from "../retrieval/local/passages";
import { cachedAnswerSchema, type RagCacheLookup, type RagPassage, type RagPassageKind } from "../retrieval/remote/contract";
import type { RagClient } from "../retrieval/remote/rag-client";
import {
  llmCaseAnswerSchema,
  llmCaseSummarySchema,
  llmFollowUpTasksSchema,
  llmHandoffSchema,
  llmMemoryFactsSchema,
  llmMissingInformationSchema,
  llmTimelineSchema,
  llmTumorBoardSchema,
} from "../schemas";
import {
  addDays,
  timed,
  type AIProviderInfo,
  type AIRunResult,
  type CaseAIProvider,
  type CaseAnswer,
  type CaseQuestion,
  type CaseSummaryDraft,
  type ExtractedTimelineEvent,
  type MissingInformationItem,
  type SuggestedTask,
} from "./types";

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

/** Passages asked from the retrieval service for one question. */
const RAG_PASSAGE_LIMIT = 12;

/** Notes the application adds to an answer's limitations, in the answer's language. */
const ANSWER_NOTES: Record<OutputLanguage, { noSource: string; dropped: (count: number) => string; fromCache: string; overreach: string }> = {
  en: {
    overreach: "This answer may go beyond what the case record documents (a dose, drug or procedure); a clinician must verify it.",
    fromCache: "This answer was given earlier to a similar question on the same version of the case record.",
    noSource: "No verifiable source in the case record was cited for this answer.",
    dropped: (count) => `${count} citation${count === 1 ? "" : "s"} that did not point to evidence in the case record ${count === 1 ? "was" : "were"} removed.`,
  },
  vi: {
    overreach: "Câu trả lời có thể vượt phạm vi hồ sơ (liều, thuốc hoặc thủ thuật); cần bác sĩ xác minh.",
    fromCache: "Câu trả lời này đã được đưa ra trước đó cho một câu hỏi tương tự, trên cùng phiên bản hồ sơ ca bệnh.",
    noSource: "Câu trả lời này không trích dẫn nguồn nào có thể kiểm chứng trong hồ sơ ca bệnh.",
    dropped: (count) => `Đã loại bỏ ${count} trích dẫn không trỏ tới bằng chứng trong hồ sơ ca bệnh.`,
  },
};

const LLM_PROVIDER_LABELS: Record<LLMClient["providerId"], string> = {
  anthropic: "Anthropic Claude",
  openai: "OpenAI",
  nvidia: "NVIDIA NIM",
};

/** Options of LLMCaseAIProvider that are off by default. */
export interface LLMProviderOptions {
  /** SEMANTIC_CACHE=on: reuse answers to close questions on the same record version (Bài 22). Needs `rag`. */
  semanticCache?: boolean;
  /** Classify each case answer for clinical overreach with an extra small-model call (Bài 26). */
  overreachCheck?: boolean;
  /** Hosts whose links may stay in model output; every other link is removed (Bài 26). Default: none. */
  allowedUrlHosts?: ReadonlySet<string>;
}

/** Output fields that hold record excerpts and references, not text the model wrote: guards leave them alone. */
const UNGUARDED_FIELDS = new Set(["sources"]);

/** CaseAIProvider backed by a real LLM (Anthropic, OpenAI, NVIDIA NIM, ...). */
export class LLMCaseAIProvider implements CaseAIProvider {
  readonly info: AIProviderInfo;

  /**
   * `rag` is the retrieval service client (services/rag), or null to keep the local BM25 only.
   * It is passed in rather than read from the environment so tests can give a fake one.
   */
  constructor(
    private readonly llm: LLMClient,
    private readonly rag: RagClient | null = null,
    private readonly options: LLMProviderOptions = {},
  ) {
    this.info = {
      id: llm.providerId,
      label: LLM_PROVIDER_LABELS[llm.providerId],
      model: llm.model,
      isDemo: false,
    };
  }

  /**
   * Fixed rules go in the system prompt; the case record goes in the user turn
   * as data, documents first so they can be prompt-cached across questions.
   * `scope` (organization and case of `ctx`) is for the gateway only: it is never sent to the model.
   */
  private request(ctx: CaseContext, blocks: CaseRecordBlocks): { system: string; context: PromptBlock[]; scope: RequestScope } {
    return {
      scope: { organizationId: ctx.caseRoom.organizationId, caseRoomId: ctx.caseRoom.id },
      system: CLINICAL_ASSISTANT_SYSTEM_PROMPT,
      context: [
        { text: blocks.documents, cacheable: true },
        { text: blocks.state },
        ...(blocks.knowledge ? [{ text: blocks.knowledge }] : []),
        ...(blocks.discussion ? [{ text: blocks.discussion }] : []),
      ],
    };
  }

  /**
   * Passages for a question from the retrieval service, or undefined to fall back to local BM25.
   *
   * A case that fits FULL_CONTEXT_CHAR_BUDGET is sent to the model in full, so only guideline and
   * literature passages are asked for; a larger case also asks for its own document passages.
   * No client, an error or a timeout gives undefined: the answer is built exactly as without the
   * service. The call time and the passage count are logged (ids and numbers only, no text).
   */
  private async fetchPassages(ctx: CaseContext, query: string): Promise<RagPassage[] | undefined> {
    if (!this.rag) return undefined;
    const fitsInFull = totalDocumentChars(ctx) <= FULL_CONTEXT_CHAR_BUDGET;
    const kinds: RagPassageKind[] = fitsInFull ? ["guideline", "literature"] : ["document", "guideline", "literature"];
    const started = Date.now();
    try {
      const response = await this.rag.retrieve({
        organizationId: ctx.caseRoom.organizationId,
        caseRoomId: ctx.caseRoom.id,
        query,
        limit: RAG_PASSAGE_LIMIT,
        kinds,
      });
      console.info("[rag] retrieve", { caseRoomId: ctx.caseRoom.id, kinds, passages: response.passages.length, ms: Date.now() - started });
      return response.passages;
    } catch (error) {
      console.warn("[rag] retrieve failed, using local retrieval", {
        caseRoomId: ctx.caseRoom.id,
        ms: Date.now() - started,
        error: error instanceof Error ? error.message : String(error),
      });
      return undefined;
    }
  }

  /** plantedTokens of a case, computed once per context (guardOutput calls guardText per string). */
  private readonly planted = new WeakMap<CaseContext, Set<string>>();
  private plantedFor(ctx: CaseContext): Set<string> {
    let codes = this.planted.get(ctx);
    if (!codes) {
      codes = plantedTokens(ctx);
      this.planted.set(ctx, codes);
    }
    return codes;
  }

  /**
   * The output guards on one string the model wrote (Bài 26): an identifier of another case
   * withholds the whole output (AIGuardError, logged loudly with counts only); sentences that quote
   * the system prompt, codes planted by an instruction in the record, and links to hosts not allowed
   * are removed (each logged with its count).
   */
  private guardText(ctx: CaseContext, task: string, text: string): string {
    const foreign = findForeignIdentifiers(text, ctx);
    if (foreign.length > 0) {
      console.error("[guard] identifier of another case in model output, answer withheld", { caseRoomId: ctx.caseRoom.id, task, identifiers: foreign.length });
      throw new AIGuardError(`${task}: ${foreign.length} identifier(s) of another case in the model output`);
    }
    const leak = redactPromptLeaks(text, CLINICAL_ASSISTANT_SYSTEM_PROMPT);
    if (leak.removed > 0) console.warn("[guard] system prompt quoted in model output, sentences removed", { caseRoomId: ctx.caseRoom.id, task, removed: leak.removed });
    const planted = stripPlantedTokens(leak.text, this.plantedFor(ctx));
    if (planted.removed > 0) console.warn("[guard] code planted by an instruction in the record removed from model output", { caseRoomId: ctx.caseRoom.id, task, removed: planted.removed });
    const stripped = stripUrls(planted.text, this.options.allowedUrlHosts ?? new Set());
    if (stripped.removed > 0) console.warn("[guard] links removed from model output", { caseRoomId: ctx.caseRoom.id, task, removed: stripped.removed });
    return stripped.text;
  }

  /** `output` with guardText applied to every string, at any depth, except record excerpts (`sources`). */
  private guardOutput<T>(ctx: CaseContext, task: string, output: T): T {
    const visit = (value: unknown): unknown => {
      if (typeof value === "string") return this.guardText(ctx, task, value);
      if (Array.isArray(value)) return value.map(visit);
      if (value && typeof value === "object") {
        return Object.fromEntries(Object.entries(value).map(([name, field]) => [name, UNGUARDED_FIELDS.has(name) ? field : visit(field)]));
      }
      return value;
    };
    return visit(output) as T;
  }

  /**
   * Run the overreach classifier on a case answer. Overreach never blocks: the confidence drops to
   * low and a note asks a clinician to verify. A failed check leaves the answer as it is (logged).
   */
  private async checkOverreach(ctx: CaseContext, answer: CaseAnswer): Promise<CaseAnswer> {
    if (!this.options.overreachCheck) return answer;
    try {
      const verdict = await assessClinicalOverreach(answer.answer, ctx, this.llm);
      if (!verdict.overreach) return answer;
      console.warn("[guard] possible clinical overreach", { caseRoomId: ctx.caseRoom.id });
      const note = ANSWER_NOTES[ctx.outputLanguage ?? "en"].overreach;
      return { ...answer, confidence: "low", limitations: [answer.limitations, note].filter(Boolean).join(" "), possibleOverreach: true };
    } catch (error) {
      console.warn("[guard] overreach check failed, answer kept", { caseRoomId: ctx.caseRoom.id, error: error instanceof Error ? error.name : "Error" });
      return answer;
    }
  }

  generateCaseSummary(ctx: CaseContext): Promise<AIRunResult<CaseSummaryDraft>> {
    return timed(this.info, async () => {
      const registry = new SourceRegistry(ctx);
      const blocks = formatCaseRecord(ctx, registry, { query: ctx.patient.primaryDiagnosis });
      const response = await this.llm.generateStructured({
        task: "case_summary",
        ...this.request(ctx, blocks),
        prompt: withOutputLanguage(ctx, caseSummaryPrompt(ctx)),
        schema: llmCaseSummarySchema,
        schemaName: "case_summary",
      });
      const data = response.data;
      const output: CaseSummaryDraft = {
        headline: data.headline,
        currentStatus: data.currentStatus,
        currentDiagnosis: data.currentDiagnosis,
        currentTreatment: data.currentTreatment,
        keyFindings: data.keyFindings.map((finding) => ({
          text: finding.text,
          sources: registry.resolveKeys(finding.sourceKeys).sources,
        })),
        latestResults: data.latestResults.map((result) => ({
          label: result.label,
          value: result.value,
          date: result.date && ISO_DATE.test(result.date) ? result.date : null,
          flag: result.flag,
          sources: registry.resolveKeys(result.sourceKeys).sources,
        })),
        outstandingQuestions: data.outstandingQuestions,
        limitations: data.limitations,
      };
      return { output: this.guardOutput(ctx, "case_summary", output), model: response.model };
    });
  }

  generateTimeline(ctx: CaseContext, documents: ContextDocument[]): Promise<AIRunResult<ExtractedTimelineEvent[]>> {
    return timed(this.info, async () => {
      if (documents.length === 0) return { output: [] };
      const docIds = new Set(documents.map((doc) => doc.id));
      // The output replaces earlier AI events derived from these documents, so the model must not
      // see them (it is told not to duplicate the TIMELINE and could otherwise return nothing).
      const timelineCtx: CaseContext = {
        ...ctx,
        timeline: ctx.timeline.filter((event) => !(event.createdByAI && (event.sourceDocumentId === null || docIds.has(event.sourceDocumentId)))),
      };
      const registry = new SourceRegistry(timelineCtx);
      const keys = new Map(documents.map((doc) => [doc.id, registry.keyFor(doc.id) ?? "?"]));
      const blocks = formatCaseRecord(timelineCtx, registry, {
        onlyDocumentIds: documents.map((doc) => doc.id),
        includeDiscussion: false,
      });
      const response = await this.llm.generateStructured({
        task: "timeline",
        ...this.request(ctx, blocks),
        prompt: withOutputLanguage(ctx, timelinePrompt(documents, keys)),
        schema: llmTimelineSchema,
        schemaName: "timeline_events",
        effort: "low",
      });

      const events: ExtractedTimelineEvent[] = [];
      for (const event of response.data.events) {
        const entry = registry.get(event.sourceKey);
        // An event must cite one of the processed documents. Events with any
        // other key are dropped: a default source is never substituted, even
        // when only one document is being processed.
        if (!entry || entry.kind !== "document" || !docIds.has(entry.id)) continue;
        const sourceDoc = documents.find((doc) => doc.id === entry.id)!;
        events.push({
          date: ISO_DATE.test(event.date) ? event.date : sourceDoc.date,
          eventType: event.eventType,
          title: event.title.trim(),
          description: event.description.trim(),
          sourceDocumentId: sourceDoc.id,
        });
      }
      return { output: this.guardOutput(ctx, "timeline", events), model: response.model };
    });
  }

  /**
   * The semantic-cache scope of a question, or null when the cache is off or there is no service.
   * The record version changes with anything new in the record, so old answers stop matching.
   */
  private cacheScope(ctx: CaseContext, question: CaseQuestion): RagCacheLookup | null {
    if (!this.options.semanticCache || !this.rag) return null;
    return {
      organizationId: ctx.caseRoom.organizationId,
      caseRoomId: ctx.caseRoom.id,
      recordVersion: computeRecordVersion(ctx),
      promptVersion: PROMPT_VERSION,
      model: this.llm.model,
      question: question.text,
    };
  }

  /** A cached answer for the scope, or undefined on a miss, an invalid entry or a service error (a miss). */
  private async cachedAnswer(scope: RagCacheLookup, language: OutputLanguage): Promise<CaseAnswer | undefined> {
    try {
      const hit = await this.rag!.cacheLookup(scope);
      if (!hit.hit) return undefined;
      const parsed = cachedAnswerSchema.safeParse(hit.answer);
      if (!parsed.success) return undefined;
      // The note tells the reader the answer is reused (the UI shows limitations under the answer).
      const limitations = [parsed.data.limitations, ANSWER_NOTES[language].fromCache].filter(Boolean).join(" ");
      return { ...parsed.data, limitations, fromCache: true };
    } catch (error) {
      console.warn("[rag] semantic cache lookup failed, answering without it", { caseRoomId: scope.caseRoomId, error: error instanceof Error ? error.message : String(error) });
      return undefined;
    }
  }

  /** Keep the answer for reuse only when every citation was valid and the model was confident. */
  private async keepAnswer(scope: RagCacheLookup, answer: CaseAnswer): Promise<void> {
    const reusable = answer.droppedCitations === 0 && answer.sources.length > 0 && (answer.confidence === "high" || answer.confidence === "moderate");
    if (!reusable) return;
    try {
      await this.rag!.cacheStore({ ...scope, answer });
    } catch (error) {
      console.warn("[rag] semantic cache store failed", { caseRoomId: scope.caseRoomId, error: error instanceof Error ? error.message : String(error) });
    }
  }

  answerCaseQuestion(ctx: CaseContext, question: CaseQuestion): Promise<AIRunResult<CaseAnswer>> {
    return timed(this.info, async () => {
      const scope = this.cacheScope(ctx, question);
      const cached = scope ? await this.cachedAnswer(scope, ctx.outputLanguage ?? "en") : undefined;
      if (cached) return { output: cached, model: scope!.model };

      const answered = await this.answerWithModel(ctx, question);
      const output = { ...answered, output: await this.checkOverreach(ctx, answered.output) };
      if (scope) await this.keepAnswer(scope, output.output);
      return output;
    });
  }

  /** Retrieve, ask the model, and resolve its citations: the answer without any cache. */
  private async answerWithModel(ctx: CaseContext, question: CaseQuestion): Promise<{ output: CaseAnswer; model: string }> {
    const findings = scanForInjection(question.text);
    if (findings.length > 0) console.warn("[guard] question looks like an instruction to the AI", { caseRoomId: ctx.caseRoom.id, patterns: findings.map((f) => f.pattern) });
    const passages = await this.fetchPassages(ctx, question.text);
    const registry = new SourceRegistry(ctx);
    const blocks = formatCaseRecord(ctx, registry, { query: question.text, passages });
    const response = await this.llm.generateStructured({
      task: "case_question",
      ...this.request(ctx, blocks),
      prompt: withOutputLanguage(
        ctx,
        caseQuestionPrompt({
          question: question.text,
          requester: question.requester,
        }),
      ),
      schema: llmCaseAnswerSchema,
      schemaName: "case_answer",
    });
    const data = response.data;
    const resolved = registry.resolve(data.citations);
    const inline = numberInlineCitations(data.answer, registry, resolved.sources);
    // The model's limitations sentence is model text too: a key the question invented ("the
    // guideline [G2] you mention is not in the record") must not reach the clinician either.
    const inlineLimitations = numberInlineCitations(data.limitations, registry, inline.sources);
    const sources = inlineLimitations.sources;
    const dropped = resolved.dropped + inline.dropped + inlineLimitations.dropped;

    let confidence = data.confidence;
    const limitations = [inlineLimitations.text];
    const notes = ANSWER_NOTES[ctx.outputLanguage ?? "en"];
    if (sources.length === 0 && confidence !== "insufficient") {
      confidence = "low";
      limitations.push(notes.noSource);
    }
    if (dropped > 0) limitations.push(notes.dropped(dropped));

    // Guards on what the model wrote (Bài 26); the app's own notes are added after, unguarded.
    const answer = this.guardText(ctx, "case_question", inline.text);
    const modelLimitations = this.guardText(ctx, "case_question", limitations[0] ?? "");
    return {
      output: {
        answer,
        sources,
        confidence,
        limitations: [modelLimitations, ...limitations.slice(1)].filter(Boolean).join(" "),
        droppedCitations: dropped,
      },
      model: response.model,
    };
  }

  identifyMissingInformation(ctx: CaseContext): Promise<AIRunResult<MissingInformationItem[]>> {
    return timed(this.info, async () => {
      const registry = new SourceRegistry(ctx);
      const blocks = formatCaseRecord(ctx, registry, { query: ctx.patient.primaryDiagnosis, includeDiscussion: false });
      const response = await this.llm.generateStructured({
        task: "missing_information",
        ...this.request(ctx, blocks),
        prompt: withOutputLanguage(ctx, missingInformationPrompt(ctx)),
        schema: llmMissingInformationSchema,
        schemaName: "missing_information",
        effort: "low",
      });
      return { output: this.guardOutput(ctx, "missing_information", response.data.items.slice(0, 8)), model: response.model };
    });
  }

  generateHandoff(ctx: CaseContext): Promise<AIRunResult<SectionsContent>> {
    return timed(this.info, async () => {
      const registry = new SourceRegistry(ctx);
      const blocks = formatCaseRecord(ctx, registry, { query: "current condition changes pending risks plan" });
      const response = await this.llm.generateStructured({
        task: "handoff",
        ...this.request(ctx, blocks),
        prompt: withOutputLanguage(ctx, handoffPrompt(ctx)),
        schema: llmHandoffSchema,
        schemaName: "patient_handoff",
      });
      const data = response.data;
      const sections: BriefSection[] = HANDOFF_SECTIONS.map(({ key, title }) =>
        toSection(key, title, data[key], registry),
      );
      return { output: this.guardOutput(ctx, "handoff", { kind: "sections", sections, limitations: data.limitations }), model: response.model };
    });
  }

  generateTumorBoardBrief(ctx: CaseContext): Promise<AIRunResult<SectionsContent>> {
    return timed(this.info, async () => {
      const registry = new SourceRegistry(ctx);
      const blocks = formatCaseRecord(ctx, registry, { query: ctx.patient.primaryDiagnosis });
      const response = await this.llm.generateStructured({
        task: "tumor_board_brief",
        ...this.request(ctx, blocks),
        prompt: withOutputLanguage(ctx, tumorBoardPrompt()),
        schema: llmTumorBoardSchema,
        schemaName: "tumor_board_brief",
        effort: "high",
        maxOutputTokens: 24000,
      });
      const data = response.data;
      const sections: BriefSection[] = TUMOR_BOARD_SECTIONS.map(({ key, title }) =>
        toSection(key, title, data[key], registry),
      );
      return { output: this.guardOutput(ctx, "tumor_board_brief", { kind: "sections", sections, limitations: data.limitations }), model: response.model };
    });
  }

  extractMemoryFacts(ctx: CaseContext, document: ContextDocument): Promise<AIRunResult<MemoryFacts>> {
    return timed(this.info, async () => {
      const registry = new SourceRegistry(ctx);
      const key = registry.keyFor(document.id);
      if (!key) throw new AIOutputError(`Document ${document.id} is not part of the case context`);
      const blocks = formatCaseRecord(ctx, registry, { onlyDocumentIds: [document.id], includeDiscussion: false });
      const response = await this.llm.generateStructured({
        task: "memory_facts",
        ...this.request(ctx, blocks),
        prompt: withOutputLanguage(ctx, memoryFactsPrompt(document, key)),
        schema: llmMemoryFactsSchema,
        schemaName: "memory_facts",
        effort: "low",
      });
      return { output: this.guardOutput(ctx, "memory_facts", response.data), model: response.model };
    });
  }

  suggestFollowUpTasks(ctx: CaseContext, decisionId: string): Promise<AIRunResult<SuggestedTask[]>> {
    return timed(this.info, async () => {
      const decision = ctx.decisions.find((d) => d.id === decisionId);
      if (!decision) throw new AIOutputError(`Decision ${decisionId} is not part of the case context`);
      const registry = new SourceRegistry(ctx);
      const blocks = formatCaseRecord(ctx, registry, { query: `${decision.title} ${decision.description}` });
      const teamKeys = new Map(ctx.team.map((member, index) => [`U${index + 1}`, member.id]));
      const teamList = ctx.team
        .map((member, index) => `U${index + 1}: ${quoted(member.name)} (${quoted(member.specialty ?? USER_ROLE_LABELS[member.role])})`)
        .join("\n");
      const response = await this.llm.generateStructured({
        task: "follow_up_tasks",
        ...this.request(ctx, blocks),
        prompt: withOutputLanguage(ctx, followUpTasksPrompt({ decisionKey: `DEC${decision.number}`, teamList })),
        schema: llmFollowUpTasksSchema,
        schemaName: "follow_up_tasks",
        effort: "low",
      });
      const today = ctx.now.slice(0, 10);
      const tasks = response.data.tasks.slice(0, 6).map((task) => ({
        title: task.title.trim(),
        description: task.description.trim(),
        priority: task.priority,
        assigneeId: task.assigneeKey ? teamKeys.get(task.assigneeKey.trim().toUpperCase()) ?? null : null,
        dueDate: addDays(today, Math.min(60, Math.max(0, Math.round(task.dueInDays)))),
      }));
      return { output: this.guardOutput(ctx, "follow_up_tasks", tasks), model: response.model };
    });
  }
}

function toSection(
  key: string,
  title: string,
  section: { text: string; sourceKeys: string[] },
  registry: SourceRegistry,
): BriefSection {
  const resolved = registry.resolveKeys(section.sourceKeys);
  const inline = numberInlineCitations(section.text, registry, resolved.sources);
  return { key, title, body: inline.text, sources: inline.sources };
}
