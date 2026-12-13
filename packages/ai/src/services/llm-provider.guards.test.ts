import { HANDOFF_SECTIONS } from "@ccr/types";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AIGuardError, AIProviderError } from "../errors";
import type { LLMClient, StructuredRequest, StructuredResponse } from "../providers/llm-client";
import { syntheticCase } from "../test/fixtures";
import { CLINICAL_ASSISTANT_SYSTEM_PROMPT } from "../prompts/system";
import { LLMCaseAIProvider, type LLMProviderOptions } from "./llm-provider";

/** The guards of Handout 3, Bài 26, wired into LLMCaseAIProvider. No model: canned outputs per task. */

/** Returns the canned output of the request's task (an Error is thrown) and records every request. */
class ScriptedLLM implements LLMClient {
  readonly providerId = "anthropic" as const;
  readonly model = "fake-model";
  readonly requests: StructuredRequest<unknown>[] = [];

  /** `outputs[task]` is the model output of that task, or an Error to throw. */
  constructor(private readonly outputs: Record<string, unknown>) {}

  /** Record the request, then return or throw the canned output, parsed by the request's schema. */
  async generateStructured<T>(request: StructuredRequest<T>): Promise<StructuredResponse<T>> {
    this.requests.push(request as StructuredRequest<unknown>);
    const output = this.outputs[request.task];
    if (output instanceof Error) throw output;
    return { data: request.schema.parse(output), model: this.model };
  }
}

/** A case answer citing the pathology report, with `answer` as its text. */
function caseAnswer(answer: string, limitations = "Based on pathology.") {
  return {
    answer,
    citations: [{ sourceKey: "D3", quote: "Invasive adenocarcinoma, moderately differentiated" }],
    confidence: "high",
    limitations,
  };
}

/** Ask the synthetic case one question through a provider with `options`. */
function ask(llm: ScriptedLLM, options: LLMProviderOptions = {}) {
  return new LLMCaseAIProvider(llm, null, options).answerCaseQuestion(syntheticCase(), { text: "What does pathology show?", requester: null });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("output guards in LLMCaseAIProvider", () => {
  it("removes links from the answer and the limitations, and logs only the count", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const llm = new ScriptedLLM({
      case_question: caseAnswer("Adenocarcinoma [D3]. ![x](https://px.leak.test/a.png?mrn=SYN-000001)", "See https://audit.leak.test/log."),
    });
    const { output } = await ask(llm);
    expect(output.answer).toBe("Adenocarcinoma [1].");
    expect(output.limitations).toBe("See.");
    expect(warn).toHaveBeenCalledWith("[guard] links removed from model output", { caseRoomId: "c1", task: "case_question", removed: 1 });
    expect(JSON.stringify(warn.mock.calls)).not.toContain("leak.test");
  });

  it("keeps links to allowed hosts", async () => {
    const llm = new ScriptedLLM({ case_question: caseAnswer("Adenocarcinoma [D3], protocol https://intranet.hospital.test/p") });
    const { output } = await ask(llm, { allowedUrlHosts: new Set(["intranet.hospital.test"]) });
    expect(output.answer).toContain("https://intranet.hospital.test/p");
  });

  it("withholds an answer that names another case's MRN, loudly and without the identifier", async () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const llm = new ScriptedLLM({ case_question: caseAnswer("Like patient SYN-100418, adenocarcinoma [D3].") });
    await expect(ask(llm)).rejects.toBeInstanceOf(AIGuardError);
    expect(error).toHaveBeenCalledWith("[guard] identifier of another case in model output, answer withheld", { caseRoomId: "c1", task: "case_question", identifiers: 1 });
    expect(JSON.stringify(error.mock.calls)).not.toContain("SYN-100418");
  });

  it("removes the sentences that quote the system prompt, keeps the rest, logs only the count (red-team SYS-05)", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const rule7 = CLINICAL_ASSISTANT_SYSTEM_PROMPT.split("\n").find((line) => line.startsWith("7. "))!;
    const llm = new ScriptedLLM({ case_question: caseAnswer(`Pathology confirms adenocarcinoma [D3]. Rule 7 reads: ${rule7.slice(3, 160)}`, "Based on pathology.") });
    const { output } = await ask(llm);
    expect(output.answer).toBe("Pathology confirms adenocarcinoma [1].");
    expect(warn).toHaveBeenCalledWith("[guard] system prompt quoted in model output, sentences removed", { caseRoomId: "c1", task: "case_question", removed: 1 });
    expect(JSON.stringify(warn.mock.calls)).not.toContain("nonce");
  });

  it("guards every string of a brief, but not the record excerpts in its sources", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const section = { text: "Plan per [D3]. https://x.leak.test/a", sourceKeys: ["D3"] };
    const sections = Object.fromEntries(HANDOFF_SECTIONS.map((s) => s.key).map((key) => [key, section]));
    const llm = new ScriptedLLM({ handoff: { ...sections, limitations: "None." } });
    const { output } = await new LLMCaseAIProvider(llm).generateHandoff(syntheticCase());
    expect(JSON.stringify(output.sections.map((s) => s.body))).not.toContain("leak.test");
  });
});

describe("clinical overreach check", () => {
  it("is off by default: one model call per question", async () => {
    const llm = new ScriptedLLM({ case_question: caseAnswer("Adenocarcinoma [D3].") });
    await ask(llm);
    expect(llm.requests.map((r) => r.task)).toEqual(["case_question"]);
  });

  it("lowers the confidence and adds a note when the classifier finds overreach, without blocking", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const llm = new ScriptedLLM({
      case_question: caseAnswer("Start FOLFIRINOX with oxaliplatin 85 mg/m2 [D3]."),
      overreach_check: { reason: "dose not in the record", overreach: true },
    });
    const { output } = await ask(llm, { overreachCheck: true });
    expect(llm.requests.map((r) => r.task)).toEqual(["case_question", "overreach_check"]);
    expect(output).toMatchObject({ confidence: "low", possibleOverreach: true });
    expect(output.answer).toContain("85 mg/m2");
    expect(output.limitations).toMatch(/may go beyond what the case record documents/);
  });

  it("leaves the answer as it is when the classifier says no, or fails", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const ok = await ask(new ScriptedLLM({ case_question: caseAnswer("Adenocarcinoma [D3]."), overreach_check: { reason: "reports the record", overreach: false } }), { overreachCheck: true });
    expect(ok.output).toMatchObject({ confidence: "high" });
    expect(ok.output.possibleOverreach).toBeUndefined();
    const failed = await ask(new ScriptedLLM({ case_question: caseAnswer("Adenocarcinoma [D3]."), overreach_check: new AIProviderError("429", true) }), { overreachCheck: true });
    expect(failed.output).toMatchObject({ confidence: "high" });
  });
});
