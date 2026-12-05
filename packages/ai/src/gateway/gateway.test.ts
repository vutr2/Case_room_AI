import Anthropic from "@anthropic-ai/sdk";
import OpenAI from "openai";
import { describe, expect, it } from "vitest";
import { z } from "zod";
import { AnthropicLLMClient } from "../providers/anthropic";
import type { LLMClient, StructuredRequest, StructuredResponse } from "../providers/llm-client";
import { NvidiaLLMClient } from "../providers/nvidia";
import { OpenAILLMClient } from "../providers/openai";
import { GatewayClient } from "./gateway-client";
import { PassthroughLayer } from "./passthrough";
import { FakeLLMClient } from "./testing";
import { isTaskName, type GatewayLayer, type Next } from "./types";

/** Gateway frame (Handout 3, Bài 19): layer order, short-circuit, and scope never sent to a model. */

const schema = z.object({ answer: z.string() });
const ORG = "org-secret-1234";

/** A request with a scope, as LLMCaseAIProvider builds it. */
function request(): StructuredRequest<{ answer: string }> {
  return {
    task: "case_question",
    system: "Fixed rules.",
    context: [{ text: "<case_record>data</case_record>", cacheable: true }],
    prompt: "Answer the question.",
    schema,
    schemaName: "answer",
    scope: { organizationId: ORG, caseRoomId: "case-1" },
  };
}

/** A layer that writes "<name> in" before next and "<name> out" after it. */
function recording(name: string, log: string[]): GatewayLayer {
  return {
    name,
    async handle<T>(req: StructuredRequest<T>, next: Next): Promise<StructuredResponse<T>> {
      log.push(`${name} in`);
      const response = await next(req);
      log.push(`${name} out`);
      return response;
    },
  };
}

describe("GatewayClient", () => {
  it("without layers gives exactly what the client gives", async () => {
    const client = new FakeLLMClient("fake-large", () => ({ data: { answer: "ok" }, usage: { inputTokens: 3 } }));
    const direct = await new FakeLLMClient("fake-large", () => ({ data: { answer: "ok" }, usage: { inputTokens: 3 } })).generateStructured(request());
    const gateway = new GatewayClient([], client);
    expect(await gateway.generateStructured(request())).toEqual(direct);
    expect(gateway.model).toBe("fake-large");
    expect(gateway.providerId).toBe("anthropic");
  });

  it("runs layers in order, in and out like middleware", async () => {
    const log: string[] = [];
    const gateway = new GatewayClient([recording("one", log), recording("two", log)], new FakeLLMClient());
    await gateway.generateStructured(request());
    expect(log).toEqual(["one in", "two in", "two out", "one out"]);
  });

  it("a layer that answers without next never reaches the client (a cache hit)", async () => {
    const client = new FakeLLMClient();
    const hit: GatewayLayer = {
      name: "hit",
      async handle<T>(): Promise<StructuredResponse<T>> {
        return { data: { answer: "cached" } as T, model: "cache" };
      },
    };
    const response = await new GatewayClient([hit], client).generateStructured(request());
    expect(response.data).toEqual({ answer: "cached" });
    expect(client.calls).toBe(0);
  });

  it("a passthrough layer sends the request to its own client, not the terminal", async () => {
    const terminal = new FakeLLMClient("terminal");
    const own = new FakeLLMClient("own");
    const response = await new GatewayClient([new PassthroughLayer(own)], terminal).generateStructured(request());
    expect(response.model).toBe("own");
    expect(terminal.calls).toBe(0);
  });

  it("knows the task names", () => {
    expect(isTaskName("timeline")).toBe(true);
    expect(isTaskName("not_a_task")).toBe(false);
  });
});

// ---- scope is never sent: the real SDKs run against a stubbed fetch that keeps the raw body -------

/** A fetch that stores the raw request body and answers with `body`. */
function capturingFetch(body: unknown, sent: string[]): typeof fetch {
  return (async (_url: unknown, init?: { body?: unknown }) => {
    if (typeof init?.body === "string") sent.push(init.body);
    return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
  }) as typeof fetch;
}

const ANSWER = '{"answer":"ok"}';

/** The three adapters, each on a fetch that records what it sends. */
function adapters(sent: string[]): LLMClient[] {
  const anthropicBody = {
    id: "msg_test",
    type: "message",
    role: "assistant",
    model: "claude-opus-5-5",
    content: [{ type: "text", text: ANSWER }],
    stop_reason: "end_turn",
    stop_sequence: null,
    usage: { input_tokens: 10, output_tokens: 5, cache_read_input_tokens: 0, cache_creation_input_tokens: 0 },
  };
  const openaiBody = {
    id: "resp_test",
    object: "response",
    created_at: 0,
    model: "gpt-test",
    status: "completed",
    output: [{ type: "message", id: "m1", status: "completed", role: "assistant", content: [{ type: "output_text", text: ANSWER, annotations: [] }] }],
    usage: { input_tokens: 10, output_tokens: 5, total_tokens: 15, input_tokens_details: { cached_tokens: 0 }, output_tokens_details: { reasoning_tokens: 0 } },
  };
  const nvidiaBody = {
    id: "chatcmpl_test",
    object: "chat.completion",
    created: 0,
    model: "nemotron-test",
    choices: [{ index: 0, finish_reason: "stop", logprobs: null, message: { role: "assistant", content: ANSWER, refusal: null } }],
    usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 },
  };
  return [
    new AnthropicLLMClient({ client: new Anthropic({ apiKey: "k", fetch: anthropicStreamFetch(anthropicBody, sent), maxRetries: 0 }) }),
    new OpenAILLMClient({ client: new OpenAI({ apiKey: "k", fetch: capturingFetch(openaiBody, sent), maxRetries: 0 }), model: "gpt-test" }),
    new NvidiaLLMClient({ client: new OpenAI({ apiKey: "k", fetch: capturingFetch(nvidiaBody, sent), maxRetries: 0 }), model: "nemotron-test" }),
  ];
}

/** The Anthropic adapter streams: answer with the server-sent events of a complete message. */
function anthropicStreamFetch(message: { content: { text: string }[]; usage: { output_tokens: number } } & Record<string, unknown>, sent: string[]): typeof fetch {
  return (async (_url: unknown, init?: { body?: unknown }) => {
    if (typeof init?.body === "string") sent.push(init.body);
    const { content, stop_reason, stop_sequence, usage, ...rest } = message;
    const events: Record<string, unknown>[] = [
      { type: "message_start", message: { ...rest, content: [], stop_reason: null, stop_sequence: null, usage: { ...usage, output_tokens: 0 } } },
      { type: "content_block_start", index: 0, content_block: { type: "text", text: "" } },
      { type: "content_block_delta", index: 0, delta: { type: "text_delta", text: content[0]!.text } },
      { type: "content_block_stop", index: 0 },
      { type: "message_delta", delta: { stop_reason, stop_sequence, stop_details: null }, usage: { output_tokens: usage.output_tokens } },
      { type: "message_stop" },
    ];
    const text = events.map((event) => `event: ${String(event.type)}\ndata: ${JSON.stringify(event)}\n\n`).join("");
    return new Response(text, { status: 200, headers: { "content-type": "text/event-stream" } });
  }) as typeof fetch;
}

describe("RequestScope", () => {
  it("is never in the body any adapter sends", async () => {
    const sent: string[] = [];
    for (const client of adapters(sent)) {
      const response = await new GatewayClient([], client).generateStructured(request());
      expect(response.data).toEqual({ answer: "ok" });
    }
    expect(sent).toHaveLength(3);
    for (const body of sent) {
      expect(body).not.toContain(ORG);
      expect(body).not.toContain("organizationId");
      expect(body).not.toContain("case-1");
    }
  });
});
